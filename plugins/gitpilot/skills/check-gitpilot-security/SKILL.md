---
name: check-gitpilot-security
description: Check GitPilot's code or a change to it (ruslanmv/gitpilot) for security problems - credential handling, injection, access control, SSRF, unsafe execution. Use when asked for a security check, audit or threat review of GitPilot.
---

# Check GitPilot's security

Agree on the scope first: one change (`fetch` with `pull:ruslanmv/gitpilot#<number>`, or
`git diff ultimate...HEAD`), or one area of the code. "Everything" gives shallow results.

Trace data from where it enters to where it is used. GitPilot's usual weak points:

1. **Credentials.** On a shared server a request must use its own user's GitHub or GitLab
   token, never fall back to the server's, and never send one service's token to the
   other. No token in a log, URL, error message, command line or commit.
2. **Prompt injection.** Model output, repository files, issues, logs and MCP results are
   untrusted. Look for a path, command, URL or tool call built from them without a check
   in code. An instruction in a prompt is not a check.
3. **Running commands.** User or model text in a shell string; a way around the sandbox
   or its approval; secrets left in a child process's environment.
4. **Files.** Paths that leave the workspace through `..`, absolute paths or links;
   archives unpacked without a check.
5. **Outgoing requests.** URLs from a client that could reach internal addresses (SSRF),
   directly or through a redirect.
6. **Access.** New routes without authentication; objects looked up by id without
   checking whose they are; permissive CORS; tokens compared with `==`.
7. **Supply chain.** New dependencies, unpinned actions, workflows that run a pull
   request's code with secrets.

**Prove each finding**: who the attacker is, what they send, the path through the code
with file and line, and what they gain. Then try to disprove it by looking for a check
earlier on the path. Rate it by real impact, and give the smallest fix and a test for it.
Put what you could not prove in a separate list. Say what you did not look at.

## Never

- Attack a running or shared deployment. Read code, and test only on your own machine.
- Put details of an unfixed problem in a public issue, comment or pull request. The
  repository is public: report to the person who asked.
- Repeat a secret you find. Say where it is and that it must be replaced.
