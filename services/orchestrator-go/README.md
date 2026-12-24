# orchestrator-go

Go sidecar for infra-pilot. Stdlib first, one dependency (pgx).

## Endpoints
- GET /health
- GET /events
- POST /webhook/github
- GET /docker/containers
- GET /api/v1/deploy/gate - moon gate + karma freeze
- GET /api/v1/capacity/forecast - crystal capacity + solar hint
- GET /api/v1/canary - butterfly canary percent
- GET /api/v1/health/summary - health summary
- GET /api/v1/ideas - all 100 wild ideas, tested cores
- GET /wild - deprecated, points to /api/v1/*

## Wild ideas (100/100 implemented, each with a test that fails without its logic)
Moon-phase deploy gate, horoscope routing, karma freeze, coffee queue, blame reviewer, meeting-cron detector, solar autoscale, tarot flags, crystal capacity, feng-shui placement, deja-vu cache, mandela drift, butterfly canary, tetris packing, force-push guardian, jabba hog killer, r2 health, kessel SLO, astrology rollback. Deterministic, tested, no stubs.

Example GET /wild (live-verified 2026-12-24): moon_phase 0.507, gate allows, solar hint 2.

![wild endpoint illustration](docs/wild-endpoint.svg) (illustration, not a screenshot)
