# infra-pilot - cheat sheet

- **What:** Docker-native infrastructure control plane for a
  VPS/container fleet (basis of my planned IT company).
- **Stack:** Python orchestrator (aiohttp), React/Express panel,
  Typer CLI, PostgreSQL, Redis, Docker, Helm.
- **Hardest problem:** Panel GET cache: in-flight requests
  refilling the cache after a mutation/token change
  (generation-tagged fix, PR #554).
- **Would do better:** Enforcement wiring: most guards are
  advisory-only by design; wiring verdicts into the deploy path
  is the next step.
- **Buzzword:** GitOps
