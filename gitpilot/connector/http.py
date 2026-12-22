"""Streamable HTTP transport, mounted on the GitPilot API.

Stateless with JSON responses: any replica can answer any request, and nothing
is lost when the host restarts.
"""
from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.routes import build_resource_metadata_url, create_protected_resource_routes
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from .auth import AuthConfig, ConnectorTokenVerifier
from .policy import READ_SCOPE, WRITE_SCOPE, ConnectorError, Policy
from .server import build_server
from .service import ConnectorService

logger = logging.getLogger(__name__)

PATH = "/mcp"
#: Room for the largest accepted change once JSON-escaped.
MAX_BODY_BYTES = 4_000_000


class _Endpoint:
    """Hands requests to the session manager of the running application."""

    def __init__(self) -> None:
        self.manager: StreamableHTTPSessionManager | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.manager is None:
            await JSONResponse({"error": "starting"}, 503)(scope, receive, send)
            return
        # Read the body here so that a chunked upload is bounded as well.
        body = b""
        more = scope["method"] == "POST"
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY_BYTES:
                await JSONResponse({"error": "request too large"}, 413)(scope, receive, send)
                return
        sent = False

        async def replay() -> Any:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.manager.handle_request(scope, replay, send)


def _security(auth: AuthConfig) -> TransportSecuritySettings:
    """Accept only the hosts this server is known by (DNS rebinding protection)."""
    hosts = ["localhost", "127.0.0.1", "localhost:*", "127.0.0.1:*"]
    origins = ["http://localhost:*", "http://127.0.0.1:*"]
    if auth.public_url:
        parts = urlsplit(auth.public_url)
        hosts.append(parts.netloc)
        origins.append(f"{parts.scheme}://{parts.netloc}")
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)


def mount(app: FastAPI, env: Mapping[str, str] | None = None, *, jwks: Any | None = None) -> None:
    """Serve the connector at ``/mcp``. Raises if it is not safely configured."""
    source = os.environ if env is None else env
    auth = AuthConfig.from_env(source)
    policy = Policy.from_env(source, require_allowlist=True)
    if not policy.repos:
        raise ConnectorError("Set GITPILOT_MCP_REPOS to the repositories the connector may use")
    if auth.public_url and urlsplit(auth.public_url).path != PATH:
        raise ConnectorError(f"GITPILOT_MCP_PUBLIC_URL must end in {PATH}")

    server = build_server(ConnectorService(policy), authenticated=True, oauth=auth.oauth)
    endpoint = _Endpoint()
    metadata_url = None
    routes: list[Route] = []
    if auth.oauth:
        resource = AnyHttpUrl(auth.public_url)
        metadata_url = build_resource_metadata_url(resource)
        routes = create_protected_resource_routes(
            resource_url=resource,
            authorization_servers=[AnyHttpUrl(auth.issuer)],
            scopes_supported=[READ_SCOPE, WRITE_SCOPE] if policy.uses_write_scope else [READ_SCOPE],
            resource_name="GitPilot",
        )
    protected = AuthenticationMiddleware(
        AuthContextMiddleware(RequireAuthMiddleware(endpoint, [READ_SCOPE], metadata_url)),
        backend=BearerAuthBackend(ConnectorTokenVerifier(auth, jwks)),
    )
    # Appended here, so before the web UI's catch-all route.
    app.router.routes.extend([*routes, Route(PATH, endpoint=protected)])

    outer = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any) -> AsyncIterator[Any]:
        # A session manager runs once, so each application start gets its own.
        manager = StreamableHTTPSessionManager(
            app=server._mcp_server,
            json_response=True,
            stateless=True,
            security_settings=_security(auth),
        )
        async with outer(application) as state, manager.run():
            endpoint.manager = manager
            try:
                yield state
            finally:
                endpoint.manager = None

    app.router.lifespan_context = lifespan
    logger.info(
        "connector: serving %s (%s, %s)",
        PATH,
        "OAuth and tokens" if auth.oauth else "tokens",
        "read and propose" if policy.allow_write else "read-only",
    )
