# TraumaLang port

Selected modules exist as TraumaLang v2.2 programs (`.tl`, a satirical
language compiling to C via `traumalang`). This page is the verified
inventory; [TRAUMALANG-GAPS](../TRAUMALANG-GAPS.md) lists what is missing
or only sketched. Status verified 2026-12-15 against `main`.

## Honest status

- **181 `.tl` files** (3,568 lines total, 4–60 lines each):
  `services/` 80, `cli/` 42, `scripts/` 29, `tests/` 27, `infra/` 3.
- 158 have a source twin (`.py`/`.ts`/`.tsx`/`.js`/`.sh` with the same
  stem); 23 are standalone sketches (mostly CLI command summaries whose
  implementation lives in a package directory, e.g.
  `cli/ipilot/commands/gitops.tl` next to `commands/gitops/`).
- Every file carries the program frame (`IT'S SHOWTIME` …
  `YOU HAVE BEEN TERMINATED`).
- **These are sketches, not equivalents.** Bodies are keyword-mapped
  summaries, comments and output text. Constructs with no TraumaLang
  counterpart (imports, classes, async, file/JSON/env access, HTTP,
  SQL, exceptions, test fixtures — full list in
  [IDEEN-UND-TO-DOS.md](../IDEEN-UND-TO-DOS.md)) are not implemented in
  the `.tl` twins and must not be read as functional coverage.
- **Build/test status: not executed.** No TraumaLang toolchain run has
  been recorded for these files; do not claim they compile.

## Keyword mappings (as used in the twins)

| TraumaLang | Meaning in the sketch |
| --- | --- |
| `IT'S SHOWTIME` | program start |
| `YOU HAVE BEEN TERMINATED` | program end |
| `PUT IT IN JIRA <text>` | module summary comment |
| `WE NEED TO TAKE THIS OFFLINE <name>` | function/command heading |
| `TALK TO THE HAND "<text>"` | docstring / output line |
| `THIS COULD HAVE BEEN AN EMAIL` | end of a heading block |
| `WE HAVE ... EMPLOYEES AND ... ACCOUNTS <name>` | variable declaration sketch |
| `I NEED YOUR CLOTHES YOUR BOOTS AND YOUR MOTORCYCLE <name> <value>` | assignment sketch |

The frame and mappings are formatting, not evidence of functional
equivalence.

## Rules for extending the port

- Never copy secrets as literals; document environment variable names
  only.
- Unsupported source constructs stay explicit warnings, never silent
  "ported" claims.
- The management panel (`services/management-panel/`, TypeScript/React/
  Express) has **zero** `.tl` files; porting it file by file with the
  OpenAPI contract as interface source is still open (see gaps file).
