# GitPilot documentation

GitPilot is an open-source multi-agent AI coding assistant for GitHub and GitLab. It reads
your repository, plans a change, writes and tests the code, and opens the pull request.
You approve each step.

```bash
pip install gitcopilot
gitpilot serve
```

Then open <http://localhost:8000>. The [quick start](quickstart.md) covers the rest.

## Start

| Guide | What it covers |
|---|---|
| [Quick start](quickstart.md) | Install, choose a model, connect a repository, make a first change |
| [Configuration](configuration.md) | Providers, execution modes, privacy, HTTP API |
| [GitHub setup](GITHUB_SETUP.md) | Token, OAuth app or GitHub App |
| [GitLab integration](GITLAB_INTEGRATION.md) | GitLab.com or one self-managed instance |

## Use

| Guide | What it covers |
|---|---|
| [Agents and topologies](agents.md) | The ten agents, and how to change which ones run |
| [VS Code](vscode/interface.md) | The extension, its modes, and undo |
| [Claude Code, Codex and ChatGPT](CONNECTOR.md) | Use GitPilot as an MCP connector and plugin |
| [AI coders](AI_CODERS.md) | Choose which coder does the work in a run |
| [Sandbox](SANDBOX.md) | Where commands and tests run |
| [Remote control and session bridge](REMOTE_CONTROL.md) | Reach a session from your phone, or from another session |
| [Large files](large-files.md) | How GitPilot reads files that do not fit in one request |

## Run and extend

| Guide | What it covers |
|---|---|
| [Deployment](deploy/index.md) | Docker, Render, Vercel, production |
| [Authentication](auth.md) | Accounts, sessions and stored tokens |
| [MCP servers](deploy/install-mcp.md) | Give the agents more tools |
| [Python API](API_STABILITY.md) | What `gitpilot.public_api` promises |
| [Contributing](contributing/packaging.md) | Packaging and frontend reference |

## Get help

[Report a problem](https://github.com/ruslanmv/gitpilot/issues) or read the
[VS Code troubleshooting guide](vscode/troubleshooting.md).
