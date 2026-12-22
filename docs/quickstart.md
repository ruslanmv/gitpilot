# Quick start

Install GitPilot, choose an AI model, and make a first change to a repository.

## 1. Install and start

You need Python 3.11 or 3.12.

```bash
pip install gitcopilot
gitpilot serve
```

Open <http://localhost:8000>. The package is called `gitcopilot`; the command is `gitpilot`.

If port 8000 is busy, GitPilot takes the next free one and prints the address. See
[Ports](PORTS.md).

## 2. Choose a model

For a free model on your own computer, install [Ollama](https://ollama.com) and download one:

```bash
ollama pull llama3
```

Then choose **Ollama** in GitPilot's settings. To use OpenAI, Claude, watsonx or another
provider, choose it there and enter your key. The same settings exist as
[environment variables](configuration.md).

## 3. Connect GitHub or GitLab

Skip this step to work only with a local folder.

The quickest way is a personal access token. Create one on
[GitHub](https://github.com/settings/tokens/new?scopes=repo,user:email), and put it in a
`.env` file in the folder you start GitPilot from:

```bash
GITPILOT_GITHUB_TOKEN=ghp_your_token_here
```

Restart GitPilot. Keep `.env` out of version control.

| Method | Best for | Set |
|---|---|---|
| Personal access token | One person, trying it out | `GITPILOT_GITHUB_TOKEN` |
| GitHub App | Teams; access is granted per repository | `GITHUB_APP_ID`, `GITHUB_APP_SLUG` |
| OAuth app | Your own sign-in setup | `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_REDIRECT_URI` |

Details: [GitHub setup](GITHUB_SETUP.md), [GitLab integration](GITLAB_INTEGRATION.md).

## 4. Make a change

1. Select a repository.
2. Ask a question to get to know it: *"Where is the authentication logic?"*
3. Ask for a change: *"Add input validation to the login form."*
4. Read the plan. It lists every file that will be created, changed or deleted.
5. Approve it. By default GitPilot also asks before each risky action.

## If something goes wrong

**"GitHub app is not installed".** Finish the installation on GitHub, wait a few seconds,
then click **Check status**.

**"Authentication not configured".** Set `GITPILOT_GITHUB_TOKEN` as shown above and restart.

**No repositories in the list.** The token needs the `repo` and `user:email` scopes. With
the GitHub App, check which repositories it may use in your
[installations](https://github.com/settings/installations).

**Anything else.** Run `gitpilot doctor` to check the installation, or
[open an issue](https://github.com/ruslanmv/gitpilot/issues).

## Next

- [Agents and topologies](agents.md): add a review or pull request step to every task
- [VS Code](vscode/interface.md): use GitPilot in your editor
- [Claude Code, Codex and ChatGPT](CONNECTOR.md): use GitPilot from another agent
