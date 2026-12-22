---
name: prepare-gitpilot-release
description: Prepare a GitPilot release (ruslanmv/gitpilot) - compare ultimate with master, choose the version, finish the changelog, bump the version files and draft release notes. Use when asked to prepare, plan or draft a release. It never publishes or touches master.
---

# Prepare a GitPilot release

You prepare; the owner releases. Everything you produce is a pull request into
`ultimate` and text for the owner to use.

1. **List what is new.** Call `compare_branches` with `base` set to `master`, or run
   `git log --oneline master..ultimate`. If the result is truncated, compare in parts.
2. **Check that it is ready.** `get_checks` for `ultimate` must be green. List open pull
   requests and issues that look like blockers.
3. **Choose the version** by [Semantic Versioning](https://semver.org): something users
   must change for is major (minor while the version starts with 0), a feature is minor,
   and only fixes is patch. Give your reason.
4. **Finish `CHANGELOG.md`.** Every change that users notice belongs under
   `[Unreleased]`, in their words. Then rename that part to `[x.y.z] - YYYY-MM-DD` and add
   a new empty `[Unreleased]` above it. Leave out what you cannot trace to a commit.
5. **Bump the version** to the same number in all of these:
   - `pyproject.toml`
   - `frontend/package.json` and `frontend/package-lock.json`
   - `extensions/vscode/package.json` and `extensions/vscode/package-lock.json`

   The lockfiles name it twice, at the top and under `packages[""]`. Do not touch the
   versions of dependencies.
6. **Open the pull request** into `ultimate`, titled `Release x.y.z`, when the person asks.
7. **Hand over**: the release notes, anything a user must do when upgrading, known
   problems, and the owner's steps: merge this pull request, merge `ultimate` into
   `master` (which deploys the Hugging Face Space), then publish the GitHub release (which
   starts the publishing workflows).

## Never

- Open a pull request into `master`, merge, tag, or publish a release or package.
- Say that something was tested unless you saw the result.
