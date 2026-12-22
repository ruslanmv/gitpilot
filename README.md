<div align="center">

<img src="https://raw.githubusercontent.com/ruslanmv/gitpilot/master/docs/logo.svg" alt="GitPilot logo" width="112" />

# GitPilot

### Open-source multi-agent AI coding assistant for GitHub and GitLab

Describe a change. GitPilot reads your repository, shows you a plan, writes the code,<br />
runs your tests and opens the pull request. You approve each step.

[![PyPI version](https://img.shields.io/pypi/v/gitcopilot?style=flat-square&color=D95C3D&labelColor=1C1C1F&label=pypi)](https://pypi.org/project/gitcopilot/)
[![Python 3.11 and 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-D95C3D?style=flat-square&labelColor=1C1C1F)](https://pypi.org/project/gitcopilot/)
[![VS Code extension](https://img.shields.io/badge/VS%20Code-extension-D95C3D?style=flat-square&labelColor=1C1C1F)](https://marketplace.visualstudio.com/items?itemName=ruslanmv.gitpilot-vscode)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-D95C3D?style=flat-square&labelColor=1C1C1F)](LICENSE)

[**Try it online**](https://gitpilot.ruslanmv.com) &nbsp;·&nbsp;
[Quick start](#quick-start) &nbsp;·&nbsp;
[Documentation](https://ruslanmv.com/gitpilot/) &nbsp;·&nbsp;
[VS Code](https://marketplace.visualstudio.com/items?itemName=ruslanmv.gitpilot-vscode) &nbsp;·&nbsp;
[Claude Code and ChatGPT](#use-it-from-claude-code-codex-or-chatgpt)

</div>

<p align="center">
  <img src="https://raw.githubusercontent.com/ruslanmv/gitpilot/master/docs/assets/flow.svg" alt="How GitPilot works: ask for a change, review the plan, let the agents write and test the code, then ship it" width="900" />
</p>

## Why GitPilot

- **You see the plan first.** Every change starts as readable steps, with the files it will touch and the risks.
- **You stay in control.** By default GitPilot asks before it writes a file, runs a command or commits.
- **Specialists, not one prompt.** Ten agents explore, plan, code, review and handle issues and pull requests. A router picks the ones a request needs.
- **Any model.** OpenAI, Anthropic Claude, IBM watsonx, Ollama, OllaBridge, Open WebUI, or any OpenAI-compatible endpoint.
- **Works with local models.** With Ollama, your code and prompts go to a model on your own computer.
- **One backend, everywhere you work.** Web app, VS Code, command line, and an MCP connector for other coding agents.

## Quick start

You need Python 3.11 or 3.12.

```bash
pip install gitcopilot
gitpilot serve
```

Open [http://localhost:8000](http://localhost:8000), choose an AI provider in the settings, and ask for a change.

> The package is called **`gitcopilot`** because `gitpilot` was taken on PyPI. The command is `gitpilot`.

**Other ways to run it**

| | How |
|---|---|
| **Online** | Open [gitpilot.ruslanmv.com](https://gitpilot.ruslanmv.com). Nothing to install. |
| **VS Code** | Install [GitPilot from the Marketplace](https://marketplace.visualstudio.com/items?itemName=ruslanmv.gitpilot-vscode), then click its icon in the sidebar. |
| **Docker** | `git clone https://github.com/ruslanmv/gitpilot.git && cd gitpilot && docker compose up`, then open [localhost:3000](http://localhost:3000). |
| **Your own server** | See the [deployment guides](docs/deploy/index.md). |

Next: the [quick start guide](docs/quickstart.md) connects a model and your first repository.

## See it work

<p align="center">
  <img src="https://raw.githubusercontent.com/ruslanmv/gitpilot/master/assets/2025-11-27-00-25-53.png" alt="GitPilot web app showing a two-step action plan with the files to create, modify and delete, a risk warning, and an Approve and execute button" width="900" />
</p>

<p align="center"><em>The plan lists every file it will create, change or delete, and warns about risks before you approve.</em></p>

## How it works

A request router reads each task and sends it to the agents that fit. A normal code change goes through three:

1. **Explorer** reads the repository structure, history and key files.
2. **Planner** writes a step-by-step plan for you to approve.
3. **Coder** makes the changes, runs the tests and fixes what fails.

A review request goes straight to the **Reviewer**, and an issue goes to the **Issue Manager**. To add a review and a pull request to every task, choose a *topology* such as Feature Builder. All ten agents and nine topologies are described in [Agents and topologies](docs/agents.md).

<p align="center">
  <img src="https://raw.githubusercontent.com/ruslanmv/gitpilot/master/docs/assets/architecture.svg" alt="GitPilot architecture: the web app, VS Code extension, command line and MCP connector share one FastAPI backend, which runs the agents on any LLM provider" width="900" />
</p>

### Choose how much it does alone

| Mode | What happens |
|---|---|
| **Ask** (default) | You approve each write, edit, command and commit. |
| **Auto** | Actions run without asking. |
| **Plan** | You get the plan only. Nothing is written or run. |

## Use it from Claude Code, Codex or ChatGPT

GitPilot is also an [MCP](https://modelcontextprotocol.io) connector with a plugin. Your coding agent can search a GitHub or GitLab repository, read why CI failed, review pull requests, and propose changes as **draft** pull requests.

```bash
claude plugin marketplace add ruslanmv/gitpilot
claude plugin install gitpilot@gitpilot-tools
```

It never merges, never pushes to `main` or `master`, and stays read-only until you turn writing on. Setup for every client, ChatGPT included, is in the [connector guide](docs/CONNECTOR.md).

## AI providers

| Provider | What you need | Cost |
|---|---|---|
| **Ollama** | [Ollama](https://ollama.com) and a model, such as `ollama pull llama3` | Free, on your computer |
| **OllaBridge** | Nothing to start; sign in for more models | Free |
| **Open WebUI** | The address of your instance | Free, self-hosted |
| **OpenAI** | An API key | Paid |
| **Anthropic Claude** | An API key | Paid |
| **IBM watsonx** | An API key and a project ID | Paid |
| **Custom** | Any OpenAI-compatible URL | Depends |

Set one up in the app, or with [environment variables](docs/configuration.md).

## Documentation

| Start | Use | Run and extend |
|---|---|---|
| [Quick start](docs/quickstart.md) | [VS Code guide](docs/vscode/interface.md) | [Deployment](docs/deploy/index.md) |
| [Configuration](docs/configuration.md) | [Agents and topologies](docs/agents.md) | [Authentication](docs/auth.md) |
| [AI providers in VS Code](docs/vscode/ai-providers.md) | [Claude Code, Codex, ChatGPT](docs/CONNECTOR.md) | [MCP servers](docs/deploy/install-mcp.md) |
| [GitLab](docs/GITLAB_INTEGRATION.md) | [Sandbox](docs/SANDBOX.md) | [Python API](docs/API_STABILITY.md) |

## Questions

<details>
<summary><strong>Is GitPilot free?</strong></summary>

Yes. It is open source under Apache 2.0. With Ollama or OllaBridge the models are free too. With OpenAI, Claude or watsonx you pay the provider.
</details>

<details>
<summary><strong>Does my code leave my computer?</strong></summary>

With Ollama and a local folder, your code and prompts stay on your computer. A cloud provider receives the parts of your code needed for the request. CrewAI, the agent library GitPilot uses, sends its own usage telemetry unless you [turn it off](docs/configuration.md#privacy).
</details>

<details>
<summary><strong>Does it work with GitLab?</strong></summary>

Yes, with GitLab.com or one self-managed instance. It opens merge requests instead of pull requests. See [GitLab integration](docs/GITLAB_INTEGRATION.md).
</details>

<details>
<summary><strong>Port 8000 is already in use. What now?</strong></summary>

GitPilot takes the next free port and tells you which. If you choose a port yourself, it uses exactly that one or stops. See [Ports](docs/PORTS.md).
</details>

<details>
<summary><strong>Which part of GitPilot does Matrix Builder use?</strong></summary>

[Matrix Builder](https://github.com/agent-matrix/matrix-builder) sends a signed bundle to `POST /api/v1/gitpilot/runs`. GitPilot returns a diff and never approves or commits its own work. See [ecosystem compatibility](docs/matrix-ecosystem-compatibility.md).
</details>

## Contributing

Bug reports, ideas and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) to set up the project, and [SECURITY.md](SECURITY.md) before reporting a vulnerability. Changes are listed in the [changelog](CHANGELOG.md).

If GitPilot is useful to you, a [star](https://github.com/ruslanmv/gitpilot) helps other developers find it.

## License

[Apache 2.0](LICENSE). Made by [Ruslan Magana Vsevolodovna](https://github.com/ruslanmv).
