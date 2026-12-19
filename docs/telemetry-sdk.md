# Telemetrie-SDK (PoC)

Opt-in, datensparsam, keine Inhalte. Entscheidung Nebenverdienst vs.
Datenunternehmen spaeter (Daniel, 2026-12-19).

## Regeln
- Default AUS, Senden nur mit ausdruecklichem Opt-in
  (`TELEMETRY_OPT_IN=1` oder Konstruktor-Flag).
- Verboten und technisch gefiltert: Passwoerter, API-Keys, Tokens,
  Prompts, Dokumentinhalte, IPs, Hostnames, Usernames, E-Mails,
  Pfade, URLs. Strings nur kurz und ohne Leerzeichen.
- Install-ID nur als SHA-256-Hash, nie roh.
- Collector aggregiert Zaehler, keine Rohdaten-Halde.

## Nutzung
```python
from telemetry import Telemetry
t = Telemetry("infra-pilot", "1.0.0", endpoint="https://example.invalid/collect")
t.event("deploy", {"containers": 12, "duration_bucket": "1-5m"})
t.flush()
```

## Rollout-Plan (alle-repo Kampagne)
1. PoC hier: SDK + Collector + Filter-Tests.
2. infra-pilot einbauen (Feature-Flag, default aus).
3. ai-chat-webui (Modellname/Groesse, Antwortzeit-Bucket, kein Prompt).
4. Restliche Repos nach Schema, je ein PR.
5. Erst mit echten Nutzerzahlen ueber Reports/Verkauf entscheiden.
