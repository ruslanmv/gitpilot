# Contributing to GitPilot

Thank you for helping. Bug reports, ideas, documentation and code are all welcome.

## Report a bug or suggest an idea

Use the [issue forms](https://github.com/ruslanmv/gitpilot/issues/new/choose). For a security
problem, follow [SECURITY.md](SECURITY.md) instead.

## Set up the project

You need Python 3.11 or 3.12, [uv](https://docs.astral.sh/uv/), Node.js and `make`.

```bash
git clone https://github.com/ruslanmv/gitpilot.git
cd gitpilot
git switch ultimate
make install-dev
make run-bare
```

`make run-bare` starts GitPilot without the optional MCP servers, so it does not need Docker.
`make install` and `make run` set up and start the full stack. On Windows, work inside the WSL
file system, for example `~/workspace`: installs are much faster there than on `/mnt/c`.

For the VS Code extension:

```bash
cd extensions/vscode
npm install
make compile
```

Then press **F5** in VS Code.

| Folder | Contents |
|---|---|
| `gitpilot/` | Python backend, command line and connector |
| `frontend/` | React web app |
| `extensions/vscode/` | VS Code extension |
| `plugins/` | Plugin for Claude Code and Codex |
| `docs/` | Documentation |
| `tests/` | Backend tests |

## Send a change

1. Branch from `ultimate`, the development branch.
2. Keep the change to one topic. Add a test for new behaviour and update the docs it affects.
3. Run the checks:

   ```bash
   make test
   make lint
   ```

4. Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md) if users will notice the change.
5. Open a pull request **into `ultimate`**. `master` is production and only receives releases.

Never commit passwords, tokens or private data. This repository is public.

Coding agents must also follow [CLAUDE.md](CLAUDE.md) and [AGENTS.md](AGENTS.md).

By contributing you agree that your work is licensed under [Apache 2.0](LICENSE), and to
follow the [code of conduct](CODE_OF_CONDUCT.md).
