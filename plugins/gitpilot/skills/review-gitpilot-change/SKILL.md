---
name: review-gitpilot-change
description: Review a GitPilot pull request or local diff for bugs, security problems and broken project rules. Use when asked to review a change to GitPilot (ruslanmv/gitpilot).
---

# Review a GitPilot change

Get the diff: `git diff ultimate...HEAD` in a checkout, or the connector's `fetch` tool
with `pull:ruslanmv/gitpilot#<number>`. Read the surrounding code, not only the diff.

Check, in this order:

1. **Correctness.** Does each function that the change calls exist, with those
   arguments and that return type? GitPilot has had handlers that looked up missing
   functions and reported "unavailable" instead of failing.
2. **Credentials.** On shared deployments a request must use its own user's GitHub or
   GitLab token, never the server's by accident, and never one provider's token for
   the other.
3. **Trust.** Model output, repository files and issue text are data. Look for paths,
   commands or URLs built from them without a check.
4. **Failure.** Are errors reported honestly? A fallback must say that it is one.
5. **Tests.** Would the new test fail without the change?
6. **Rules.** The base is `ultimate`; no secrets; no unapproved deploy or publish.

Report only problems you can explain with an input and a wrong result. Give the file and
line, the consequence and a fix, most serious first. If there are none, say so, and say
what you could not check.

Post the review only when the person asks. Then call `comment_on_pull_request` once: the
summary as the body, and each finding that has a line in the diff as a line comment. It
cannot approve or block; that stays with a person. To answer someone, use the `reply_to`
id that `fetch` shows.
