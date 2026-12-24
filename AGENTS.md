# AGENTS.md — CSI Lab Development Principles

## Architecture & Simplicity

- **Prefer simple, maintainable implementations.** Keep code direct, readable, and easy to audit.
- **Preserve the existing FastAPI and SQLite architecture.** Do not replace server-rendered HTML and SQLite with heavy application stacks.
- **Avoid unnecessary frameworks, dependencies, services, and abstractions.** Only add dependencies when strictly needed and locally bundleable.
- **Keep processing and storage local.** Never require external CDNs, cloud APIs, telemetry, or runtime Internet access.

## Data Ethics, Privacy & Integrity

- **Use synthetic data for repository fixtures and automated tests.**
- **Never commit personal recordings, household layouts, device identifiers, credentials, or local databases.**
- **Support explicitly initiated, consent-based research.** Preserve consent confirmation and clear experiment boundaries.
- **Clearly distinguish measured results from assumptions.** Document caveats such as state-change export semantics, open label intervals, and visualization-only downsampling.
- **Never present processed movement scores as raw CSI measurements.** Labels and UI copy must accurately describe `*_movement_score` streams as derived movement scores exported from Home Assistant.

## Security, Scope & Verification

- **Preserve existing security controls and loopback-only deployment.** Maintain CSRF checks, HTML escaping, strict Content Security Policy (no `unsafe-inline` scripts or `unsafe-eval`), import limits, and `127.0.0.1` binding.
- **Do not expand the scope of a development phase without approval.** Do not add live monitoring, prediction, localization, or respiratory estimation unless explicitly scoped.
- **Run relevant tests before committing changes.** Verify the test suite passes and existing v0.1 behavior remains intact.
