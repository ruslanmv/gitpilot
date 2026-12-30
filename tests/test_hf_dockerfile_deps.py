"""The Hugging Face Space installs dependencies by hand, then installs
gitpilot with ``--no-deps``. Every runtime dependency in pyproject.toml must
therefore be listed in its Dockerfile, or the Space fails at import time
(as it did when python-multipart was missing)."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _name(req: str) -> str:
    return re.split(r"[\[<>=!~;\s]", req.strip(), maxsplit=1)[0].lower().replace("_", "-")


def test_space_dockerfile_installs_every_runtime_dependency():
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    dockerfile = (ROOT / "deploy/huggingface/Dockerfile").read_text()
    installed = {_name(q) for q in re.findall(r'"([A-Za-z0-9_.\-]+[^"]*)"', dockerfile)}
    missing = sorted({_name(d) for d in deps} - installed)
    assert not missing, f"deploy/huggingface/Dockerfile does not install: {missing}"
