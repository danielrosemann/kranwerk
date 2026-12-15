# TraumaLang gaps

Verified 2026-12-15 against `main` (181 `.tl` files; inventory in
[docs/TRAUMALANG.md](docs/TRAUMALANG.md)). This file replaces the
contradictory porting notes the old todo list referred to: where notes
disagreed about read/ported state, the files on `main` win.

## Verified state of the old open items

- **`test_update_flow.py`** (212 lines) has a twin
  `tests/scripts/test_update_flow.tl` of 16 lines — a sketch of the
  head of the file, not a port of its stubs, tests or assertions.
  The "fully read" vs "open from line 51" contradiction is resolved:
  neither claim is verifiable from the repo; the twin covers the
  summary only.
- **CLI remnants:** `cli/ipilot/commands/__init__.tl` (6 lines vs
  65-line `__init__.py`, so `__all__` from line 51 is not covered) and
  `cli/ipilot/commands/pet.tl` (16 lines vs 65-line `pet.py`; the
  `rename` command is named as a heading, its body is not ported).
- **Test areas:** `tests/infrastructure/` 2 `.tl`, `tests/discord/`
  1, `tests/load/` 4, `tests/orchestrator/` 1, `tests/fixtures/` 0.
  Partial sketches exist; fixtures are not ported at all.
- **Management panel:** 0 `.tl` files under
  `services/management-panel/`. Fully open, as the notes said.
- **Semantic coverage:** all twins are sketches (headings, summaries,
  output text). No twin implements imports, classes, async flows,
  file/JSON/env access, HTTP routes, SQL or test assertions.
- **Build/test:** not executed. No recorded `traumalang` toolchain
  run exists for any `.tl` file in this repo.

## Still open

- [ ] Port the management panel file by file (small modules first;
      OpenAPI contract as interface source, not a porting target).
- [ ] Decide per test area (`tests/infrastructure/`, `tests/discord/`,
      `tests/load/`, `tests/orchestrator/`, `tests/fixtures/`) whether
      sketches are enough or real ports are wanted.
- [ ] Build/test the `.tl` files with an available TraumaLang
      toolchain and record the results here.
