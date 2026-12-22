# Connector and plugin: Claude Code, Codex and ChatGPT

The **connector** is a standard [MCP](https://modelcontextprotocol.io) server. It lets
a coding agent read a GitHub or GitLab repository and propose changes to it as draft pull
or merge requests. The **plugin** adds the connector to Claude Code and Codex, together
with [skills](#skills) for working on GitPilot.

| Client | Connects through | Signs in with |
|---|---|---|
| Claude Code, Codex | `gitpilot mcp` (stdio), from the plugin | your local environment |
| Claude Code, Codex, remote | `https://<host>/mcp` | a bearer token, or OAuth |
| ChatGPT | `https://<host>/mcp` | OAuth (it does not accept a fixed token) |
| ChatGPT, without a public server | OpenAI's Secure MCP Tunnel to `gitpilot mcp` | the tunnel |

## Tools

| Tool | What it does | Permission |
|---|---|---|
| `get_project_guide` | Project rules and the connector's limits | read |
| `search`, `fetch` | Find and open code, issues and pull requests | read |
| `list_files`, `read_file` | Browse one exact commit | read |
| `list_work_items` | Issues or pull requests | read |
| `get_checks` | CI results of a branch or commit | read |
| `get_check_logs` | The part of each failed check's log that shows the error | read |
| `compare_branches` | Commits, files and diffs between two branches | read |
| `list_models` | Coders and OllaBridge models that can be used | read |
| `create_issue` | Open an issue | write |
| `comment_on_pull_request` | Comment, review with line comments, or reply. Never approves | write |
| `propose_change` | Commit to a `connector/` branch and open a **draft** pull request | write |
| `generate_change` | Have GitPilot write a change and return the patch | write, [switched on separately](#having-gitpilot-write-code) |
| `run_tests` | Run the tests with a change applied | write, [switched on separately](#running-tests) |
| `get_job` | Result of those two when they take longer than 40 seconds | write |

Search reads the development branch (`ultimate`). GitHub's own code search only covers
the default branch.

## What it refuses

These rules are enforced in code, whatever the model is told:

- `master` and `main` are never a target. Nothing is ever merged or force-pushed.
- It only pushes to branches that start with `connector/`.
- Workflow files, `.env` files, keys and `secrets/` cannot be changed, and content that
  looks like a credential is refused.
- Write tools do not exist until you switch them on **and** list the repositories.
- Over HTTP it does not start without authentication and a repository list.

## Skills

| Skill | Use it to |
|---|---|
| `improve-gitpilot` | Make a change, from finding the work to a draft pull request |
| `review-gitpilot-change` | Review a pull request or a local diff |
| `fix-gitpilot-ci` | Find out why CI failed and fix the cause |
| `triage-gitpilot-issues` | Sort the open issues and suggest what to do first |
| `prepare-gitpilot-release` | Write the changelog, version bump and notes for the owner to release |
| `check-gitpilot-security` | Look for security problems in a change or an area |

## Having GitPilot write code

`generate_change` gives a task to another coder and returns its patch. Nothing is
committed: to accept the patch, pass the job's id to `propose_change`. Choose who may write
with `GITPILOT_MCP_CODERS`; the first one is the default.

| Coder | What it needs |
|---|---|
| `ollabridge` | A running OllaBridge. It sees only the files named in the call |
| `claude_code` | Claude Code installed and signed in where GitPilot runs, in a version with `--restricted` |
| `codex` | Codex installed and signed in there |
| `agent` | Your own command: see [AI coders](AI_CODERS.md) |

The model for `ollabridge` is the call's `model`, else `GITPILOT_MODEL_CODER`, else the one
in GitPilot's settings. A model of about 7B handles small, well-described edits; use a
larger one for more.

An agent works in a temporary copy, without GitPilot's credentials. Claude Code also runs
without a shell and without access to other folders. An agent still runs on GitPilot's
machine and spends your account's money, so think before you enable one on a server that
others use.

## Running tests

With `GITPILOT_MCP_ALLOW_RUN_TESTS=true`, `run_tests` applies a change to a temporary copy
and runs the test command. Callers choose tests, never the command.

- **`gitpilot mcp` on your machine** runs them there, with your Python and packages. A test
  can do whatever you can, so enable it only for repositories you trust.
- **Over HTTP** they run only in a [MatrixLab](SANDBOX.md) container, and are
  refused without one.

Jobs are kept in memory. They are lost when GitPilot restarts, and at most two run at once.

## GitLab

Add the project to `GITPILOT_MCP_REPOS` with the prefix `gitlab:`, and set
`GITPILOT_GITLAB_TOKEN` to a project access token with the `api` scope and the *Developer*
role. For your own server also set `GITLAB_BASE_URL`. Name a development branch after `@`
when it is not `GITPILOT_MCP_BASE_BRANCH`:

```bash
GITPILOT_MCP_REPOS=ruslanmv/gitpilot,gitlab:group/project@develop
```

Merge requests appear as pull requests and pipeline jobs as checks. On GitLab, line comments
are posted one at a time, so an error can leave some of them posted.

## Claude Code

GitPilot must be installed so that `gitpilot mcp` runs (from a checkout:
`pip install -e .`). Then:

```bash
claude plugin marketplace add ruslanmv/gitpilot
claude plugin install gitpilot@gitpilot-tools
```

Set these in the environment you start Claude Code from:

```bash
GITPILOT_GITHUB_TOKEN=...                    # fine-grained token, see below
GITPILOT_MCP_REPOS=ruslanmv/gitpilot
GITPILOT_MCP_SERVER_ALLOW_MUTATION=true      # only if it may open pull requests
```

To use a remote server instead of the plugin's local one:

```bash
claude mcp add --transport http gitpilot https://<host>/mcp \
  --header "Authorization: Bearer $GITPILOT_MCP_SERVER_TOKEN"
```

## Codex

```bash
codex plugin marketplace add ruslanmv/gitpilot
```

Or without the plugin, in `~/.codex/config.toml`:

```toml
[mcp_servers.gitpilot]
command = "gitpilot"
args = ["mcp"]
env_vars = ["GITPILOT_GITHUB_TOKEN", "GITPILOT_MCP_REPOS", "GITPILOT_MCP_SERVER_ALLOW_MUTATION"]
startup_timeout_sec = 30
tool_timeout_sec = 90
```

## ChatGPT

ChatGPT connects from OpenAI's servers, so it cannot reach `localhost`. Whether custom
connectors and write tools are available depends on your ChatGPT plan.

**With a public server.** Configure OAuth as below, then add a custom MCP server in
ChatGPT with the URL `https://<host>/mcp`. GitPilot checks tokens but does not issue
them: you need an identity provider (Auth0, Keycloak, Okta and so on) that

- supports the authorization code flow with PKCE (`S256`), and either Client ID
  Metadata Documents, dynamic client registration or a pre-registered client;
- puts the connector URL in the token's `aud`;
- can grant the scopes `gitpilot:read` and `gitpilot:write`;
- allows the redirect URI that ChatGPT shows when you add the server.

**Without one.** Point OpenAI's
[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
client at the command `gitpilot mcp`. Everyone who can use the tunnel acts with your
GitHub token.

## Server settings

| Variable | Meaning |
|---|---|
| `GITPILOT_EXPOSE_MCP_SERVER` | `true` serves `/mcp` (and the older `/mcp-server/mcp`). Off by default |
| `GITPILOT_MCP_REPOS` | Allowed repositories, comma-separated. The first is the default. Add `@branch` for its development branch. Required over HTTP, for writing and for the two below |
| `GITPILOT_MCP_SERVER_TOKEN` | Bearer token with read access |
| `GITPILOT_MCP_SERVER_MUTATION_TOKEN` | Bearer token with read and write access |
| `GITPILOT_MCP_SERVER_ALLOW_MUTATION` | `true` offers the write tools |
| `GITPILOT_MCP_CODERS` | Who may write code for `generate_change`, for example `ollabridge,claude_code`. Empty turns it off |
| `GITPILOT_MCP_ALLOW_RUN_TESTS` | `true` offers `run_tests` |
| `GITPILOT_MCP_TEST_COMMAND` | Test command. By default it is recognised from the project |
| `GITPILOT_MCP_TEST_TIMEOUT` | Seconds before a test run is stopped. Default 600 |
| `GITPILOT_MCP_BASE_BRANCH` | Development branch. Default `ultimate` |
| `GITPILOT_MCP_PROTECTED_BRANCHES` | More protected branches, besides `master` and `main` |
| `GITPILOT_MCP_PUBLIC_URL` | Public address, ending in `/mcp`. Needed on any host but localhost |
| `GITPILOT_MCP_OAUTH_ISSUER` | Identity provider's issuer, exactly as in its tokens |
| `GITPILOT_MCP_OAUTH_JWKS_URL` | Its signing keys |
| `GITPILOT_MCP_OAUTH_ALLOWED_USERS` | Who may sign in: `sub` values or verified emails, comma-separated |
| `GITPILOT_MCP_OAUTH_AUDIENCE` | Expected `aud`, when it is not the public URL |

**Every caller acts with the server's GitHub token**, so give it as little as possible: a
fine-grained token for the listed repositories, with *Contents*, *Pull requests* and
*Issues* set to read and write (read is enough for a read-only connector), and *Checks*
and *Actions* set to read (*Actions* is for the CI logs). Also protect `master` on GitHub: the connector refuses to touch it, and a
branch rule guarantees it.

## The older endpoint

`/mcp-server/mcp` uses GitPilot's own JSON format, not MCP, and stays for HomePilot. New
clients should use `/mcp`.
