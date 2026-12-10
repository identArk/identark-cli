# Changelog

All notable changes to `identark-cli` are documented in this file.

This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

## [0.1.1] — 2026-12-11

The first-run, credential-connect, promotion and audit-evidence commands
documented in the README ship on PyPI for the first time in this release.

### Added

- `identark init --provider openai|anthropic|ollama` generates a runnable local
  sample that stores only an `env://` reference, and `identark trail` verifies
  the resulting hash-linked local activity record.
- `identark credential connect <provider>` sends a provider key from a hidden
  prompt directly to the IdentArk vault and returns only a vault reference.
- `identark promote` moves a project to Gateway Mode: it registers the agent,
  creates a bounded session, and mints a short-lived `llm:invoke` capability
  held in the OS keychain. `--run` makes the governed provider call opt-in.
- `identark audit list`, `audit export` and `audit verify`, including the v2
  risk and policy decision evidence format.
- Public contribution, governance, support, and release documentation.
- Automated checks for public-package boundaries and release artifacts.
- A shared terminal design system with contextual home and status views,
  semantic output components, narrow-terminal support, and `--no-color`.
- Output-safety helpers that redact secret-shaped and terminal-control content
  returned by remote services and MCP tools.
- A runtime-neutral `identark exec` command with agent-bound authentication,
  structured JSON output, idempotent retries, polling, and stable exit codes.

### Changed

- Standardised the repository's GitHub issue forms, pull-request template, and
  supply-chain automation.
- Reworked high-frequency command output around plain-language human approvals,
  governed history, clear recovery steps, and safe generic failure messages.

### Fixed

- The 0.1.0 package on PyPI was built on 21 August 2026, before these commands
  were merged. Its changelog entry listed audit-evidence verification in error.

## [0.1.0] — 2026-09-01

### Added

- Initial alpha release of the IdentArk command-line client.
- Device login, scoped API-key support, credential references, agent
  registration, approval workflows, MCP server registration, and audit-evidence
  verification.

[0.1.1]: https://github.com/identark/identark-cli/releases/tag/v0.1.1
[0.1.0]: https://github.com/identark/identark-cli/releases/tag/v0.1.0
