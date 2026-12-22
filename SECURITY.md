# Security policy

## Supported versions

Security fixes go into the latest release. Please update before reporting:
`pip install --upgrade gitcopilot`.

## Report a vulnerability

Please do not describe a vulnerability in a public issue.

1. Open the repository's [Security tab](https://github.com/ruslanmv/gitpilot/security) and
   choose **Report a vulnerability**. Only the maintainers can read it.
2. If that button is missing, open an issue that says only that you have a security report,
   without details, and a maintainer will arrange a private way to send it.

Please include the version, how to reproduce the problem, and what an attacker could do.
Remove real tokens and private code first.

## Running GitPilot safely

- Give access tokens only the repositories and permissions they need.
- Keep the default **Ask** mode for repositories you care about.
- Do not put a server on the internet without [authentication](docs/auth.md).
- Read what the [sandbox](docs/SANDBOX.md) does and does not isolate before running untrusted code.
