# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| 1.18.x | Yes |
| < 1.18 | No |

## Reporting a Vulnerability

Please **do not open a public issue** for security vulnerabilities.

Report privately through GitHub Security Advisories:

<https://github.com/halilogia/Blender-Copilot/security/advisories/new>

Include the affected version or commit, steps to reproduce, impact, and any suggested fix. You can expect an initial acknowledgment within a few days; please allow time for a fix and coordinated disclosure before publishing details.

## Scope

Blender Copilot is a Blender add-on with a local-only MCP bridge and connections to user-configured LLM providers. Relevant reports include:

- exposing the local MCP bridge beyond `127.0.0.1` or bypassing its request validation,
- path traversal or unintended file writes/reads through scene, export, or asset tools,
- arbitrary code execution or unsafe operator invocation outside the approved tool flow,
- API key or token leakage through settings, logs, diagnostics, or release archives,
- supply-chain issues in the published extension package or bundled plugin files.

General bugs and feature requests belong in the public issue tracker.
