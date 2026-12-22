# GitPilot plugin

Improve [GitPilot](https://github.com/ruslanmv/gitpilot) from Claude Code or Codex. It
adds the GitPilot connector (`gitpilot mcp`, which must be on your `PATH`) and six skills:

- `improve-gitpilot`: make a change, from finding the work to a draft pull request
- `review-gitpilot-change`: review a pull request or a local diff
- `fix-gitpilot-ci`: find out why CI failed and fix the cause
- `triage-gitpilot-issues`: sort the open issues and suggest what to do first
- `prepare-gitpilot-release`: changelog, version bump and release notes, for the owner
- `check-gitpilot-security`: look for security problems in a change or an area

Setup and settings:
[docs/CONNECTOR.md](https://github.com/ruslanmv/gitpilot/blob/ultimate/docs/CONNECTOR.md)

```
/plugin install gitpilot --marketplace ruslanmv/gitpilot
```
