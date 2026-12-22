# Configuration

Change settings in the web app or in VS Code, or set them as environment variables in a
`.env` file. [`.env.template`](https://github.com/ruslanmv/gitpilot/blob/master/.env.template)
lists the main ones.

## AI provider

**Ollama, free and local**

```bash
GITPILOT_PROVIDER=ollama
OLLAMA_BASE_URL=http://localhost:11434
GITPILOT_OLLAMA_MODEL=llama3
```

**OpenAI**

```bash
GITPILOT_PROVIDER=openai
OPENAI_API_KEY=sk-...
GITPILOT_OPENAI_MODEL=gpt-4o-mini
```

**Anthropic Claude**

```bash
GITPILOT_PROVIDER=claude
ANTHROPIC_API_KEY=sk-ant-...
GITPILOT_CLAUDE_MODEL=claude-sonnet-4-5
```

**IBM watsonx**

```bash
GITPILOT_PROVIDER=watsonx
WATSONX_API_KEY=...
WATSONX_PROJECT_ID=...
```

For OllaBridge, Open WebUI and custom endpoints, see
[AI provider setup in VS Code](vscode/ai-providers.md).

## Execution mode

The mode decides what GitPilot may do without asking.

| Mode | API and VS Code value | What happens |
|---|---|---|
| **Ask** (default) | `normal` | Each write, edit, command and commit waits for your approval |
| **Auto** (called **Agent** in VS Code) | `auto` | Actions run without asking |
| **Plan** | `plan` | The plan is shown; writes and commands are blocked |

In VS Code, use the picker next to the message box or the `gitpilot.permissionMode`
setting. Over the API, call `PUT /api/permissions/mode`.

Simple questions, such as "explain this file", are answered directly without a plan.

## Privacy

GitPilot itself has no analytics. Three things can still send data out:

- **The AI provider.** A cloud provider receives your prompt and the code needed to answer
  it. With Ollama this stays on your computer.
- **GitHub or GitLab**, when you connect a repository.
- **CrewAI telemetry.** CrewAI, the agent library GitPilot uses, sends usage data to its
  makers by default. Turn it off by setting this in the environment that starts GitPilot:

```bash
CREWAI_DISABLE_TELEMETRY=true
```

## HTTP API

The server has a REST, streaming and WebSocket API. Full reference: open `/docs` on your
server, for example <http://localhost:8000/docs>.

| Endpoint | What it does |
|---|---|
| `GET /api/status` | Server health |
| `GET /api/repos` | Connected repositories |
| `GET /api/sessions` | Chat sessions |
| `POST /api/chat/send` | Send a message and get the answer |
| `POST /api/v2/chat/stream` | Send a message and stream events (SSE); accepts `permission_mode` |
| `WS /ws/v2/sessions/{id}` | Stream a session over WebSocket |
| `POST /api/chat/plan` | Create a plan |
| `POST /api/chat/execute` | Run a plan |
| `GET /api/permissions` | Current permissions |
| `PUT /api/permissions/mode` | Set the mode: `normal`, `auto` or `plan` |
| `POST /api/v2/approval/respond` | Approve or deny an action |

To use GitPilot from Python code, see the [public API](API_STABILITY.md).

## More settings

- [Ports](PORTS.md)
- [Authentication, sessions and tokens](auth.md)
- [GitHub setup](GITHUB_SETUP.md) and [GitLab integration](GITLAB_INTEGRATION.md)
- [Connector for Claude Code, Codex and ChatGPT](CONNECTOR.md)
- [Sandbox](SANDBOX.md)
