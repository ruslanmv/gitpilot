"""Who may call the connector over HTTP.

Two kinds of caller:

* **Claude Code and Codex** send a static bearer token chosen by the operator.
* **ChatGPT** cannot send a fixed token; it needs OAuth. GitPilot is only the
  *resource server* (RFC 9728): it checks access tokens issued by an identity
  provider the operator already runs. It never issues tokens or sees passwords.

A signed-in user acts with the server's GitHub credential, so a valid signature
is not enough: the user must also be on an explicit allowlist.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import jwt
from mcp.server.auth.provider import AccessToken

from .policy import READ_SCOPE, WRITE_SCOPE, ConnectorError

logger = logging.getLogger(__name__)

# Asymmetric only: accepting HS256 would let the public key act as a secret.
_ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"]


def _https(name: str, url: str) -> str:
    parts = urlsplit(url)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parts.hostname or not (parts.scheme == "https" or (local and parts.scheme == "http")):
        raise ConnectorError(f"{name} must be an https:// URL")
    return url


@dataclass(frozen=True)
class AuthConfig:
    read_token: str = field(default="", repr=False)
    write_token: str = field(default="", repr=False)
    public_url: str = ""
    issuer: str = ""
    jwks_url: str = ""
    audience: str = ""
    allowed_users: frozenset[str] = frozenset()

    @property
    def oauth(self) -> bool:
        return bool(self.issuer)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> AuthConfig:
        source = os.environ if env is None else env

        def get(name: str) -> str:
            return source.get(name, "").strip()

        public_url = get("GITPILOT_MCP_PUBLIC_URL").rstrip("/")
        if public_url:
            _https("GITPILOT_MCP_PUBLIC_URL", public_url)
        issuer = get("GITPILOT_MCP_OAUTH_ISSUER")
        users = frozenset(
            u.strip() for u in get("GITPILOT_MCP_OAUTH_ALLOWED_USERS").split(",") if u.strip()
        )
        jwks_url = get("GITPILOT_MCP_OAUTH_JWKS_URL")
        if issuer:
            _https("GITPILOT_MCP_OAUTH_ISSUER", issuer)
            missing = [
                name
                for name, value in (
                    ("GITPILOT_MCP_PUBLIC_URL", public_url),
                    ("GITPILOT_MCP_OAUTH_JWKS_URL", jwks_url),
                    ("GITPILOT_MCP_OAUTH_ALLOWED_USERS", users),
                )
                if not value
            ]
            if missing:
                raise ConnectorError(f"OAuth needs {', '.join(missing)}")
            _https("GITPILOT_MCP_OAUTH_JWKS_URL", jwks_url)
        config = cls(
            read_token=get("GITPILOT_MCP_SERVER_TOKEN"),
            write_token=get("GITPILOT_MCP_SERVER_MUTATION_TOKEN"),
            public_url=public_url,
            issuer=issuer,
            jwks_url=jwks_url,
            audience=get("GITPILOT_MCP_OAUTH_AUDIENCE") or public_url,
            allowed_users=users,
        )
        if not (config.read_token or config.write_token or config.oauth):
            raise ConnectorError(
                "Set GITPILOT_MCP_SERVER_TOKEN or GITPILOT_MCP_OAUTH_ISSUER: "
                "the connector does not run without authentication"
            )
        return config


def _same(presented: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(presented.encode(), expected.encode())


class ConnectorTokenVerifier:
    """Accepts an operator token or an identity provider's access token."""

    def __init__(self, config: AuthConfig, jwks: Any | None = None) -> None:
        self._config = config
        self._jwks = jwks
        if jwks is None and config.oauth:
            self._jwks = jwt.PyJWKClient(config.jwks_url, cache_keys=True, timeout=10)

    async def verify_token(self, token: str) -> AccessToken | None:
        config = self._config
        # The write token is checked first: with both set to the same value,
        # the operator has chosen one token for everything.
        if _same(token, config.write_token):
            return AccessToken(
                token=token, client_id="operator", scopes=[READ_SCOPE, WRITE_SCOPE]
            )
        if _same(token, config.read_token):
            return AccessToken(token=token, client_id="operator", scopes=[READ_SCOPE])
        if not config.oauth or token.count(".") != 2:
            return None
        try:
            return await asyncio.to_thread(self._verify_jwt, token)
        except jwt.PyJWTError as exc:
            logger.info("connector: access token refused (%s)", type(exc).__name__)
            return None

    def _verify_jwt(self, token: str) -> AccessToken | None:
        config = self._config
        assert self._jwks is not None
        claims: dict[str, Any] = jwt.decode(
            token,
            self._jwks.get_signing_key_from_jwt(token).key,
            algorithms=_ALGORITHMS,
            audience=config.audience,
            issuer=config.issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
            leeway=30,
        )
        subject = str(claims["sub"])
        names = {subject}
        if claims.get("email_verified") is True and claims.get("email"):
            names.add(str(claims["email"]))
        if not names & config.allowed_users:
            logger.warning("connector: a signed-in user is not on the allowlist")
            return None
        granted = claims.get("scope") or claims.get("scp") or []
        scopes = granted.split() if isinstance(granted, str) else [str(s) for s in granted]
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("azp") or "oauth"),
            scopes=[s for s in scopes if s in {READ_SCOPE, WRITE_SCOPE}],
            expires_at=int(claims["exp"]),
            resource=config.public_url,
        )
