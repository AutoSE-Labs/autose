# DR-083: Craft and Forge Have No Validate Stage; Execute Checks Its Own Work

- **Status:** Proposed — measured on the Pro edition's code; to be confirmed on this edition with a local model before it is accepted
- **Date:** 2026-12-03
- **Decision owners:** AutoSE maintainers
- **Scope:** `CRAFT_STAGES` (`src/logic/workflows/craft.py`), `FORGE_STAGES` (`src/logic/workflows/forge.py`), the tier summaries in `src/logic/tiers.py`, the guard in `StagedWorkflow.__init__` (`src/logic/workflows/staged.py`), and the Plan and Execute prompts (`src/logic/workflows/prompts.py`). Changes DR-003's stage lists; DR-009's validation cap and DR-068 no longer apply to any tier. The Validate stage itself (`VALIDATE` in `stages.py`, `verdict.py`, the loopback code in `staged.py`) is left in place, unused, until this is confirmed; removing it is a separate change.

## Context

Validate was the third stage of `craft` and the fourth of `forge`: a model pass that checked the work, wrote a verdict, and could send it back to an earlier stage. On qwen3.5-9b it was the slowest stage, and the question was whether it earns that cost.

**What was measured.** The Pro edition's `craft` (Plan → Execute → Validate) against the same code with Validate replaced by an instant approval, on 11 everyday and shopkeeper tasks, 3 runs each, 6 at a time, qwen3.5-9b (w4a16) on vLLM, one RTX 4000 Ada:

| Variant | Correct | Total run time |
|---|---|---|
| No Validate (two batches) | 26/33 and 29/33 (55/66, 83%) | 3,214 s and ~3,230 s |
| Validate as shipped | 27/33 (82%) | 9,192 s |
| Checklist Validate (one call writes checks, one judges) | 25/33 | 9,790 s |
| Model-written assert tests, decided by exit code | 27/33 | 9,525 s |
| The same, plus expected-error handling and real signatures | 27/33 | 9,684 s |

Run-to-run noise on this suite is about ±2–3 of 33. Validate cost about three times the run time for no measurable gain in correctness, and none of the nine redesigns tried changed that.

**Why it did not help.** Across 415 Validate passes, 21–31% of its approvals were wrong, mostly because it checked the plan's narrowed ledger rather than the request (a request to "commit all" planned as one file; "round both" planned as one function). When it rejected, the reason was often its own broken check (a wrong expected number, a command run without its required input), and Execute then damaged correct work trying to satisfy it. It also left test data (test items, empty customers) in the user's data files.

Other harnesses reach the same place: DeepSeek Harness and oh-my-pi have one tool loop and no checking stage; checking is an instruction inside the loop ("verify before claiming done", "unless you see green after your last change, continue").

## Decision

**`craft` is Plan → Execute; `forge` is Design → Plan → Execute.** The run ends when Execute reports. The final answer is Execute's summary and the ledger as Execute left it (`Implemented`, `In Progress` or `Blocked`); nothing is marked `Verified`.

**Execute checks its own work.** Its prompt no longer says a later stage will verify its claims. It says nothing checks the work after it, so before finishing it checks the work against the original request, not only the plan, by running what it changed and fixing what fails, and leaves no test data or scratch files in the user's files. The paragraph about findings sent back by Validate is removed.

**Plan does not stop for a file that does not exist yet.** One sentence, carried over from the Pro edition: a file the request asks to add to or create that does not exist yet is part of the plan, not a reason to stop.

**`StagedWorkflow` no longer requires a Validate stage.** The constructor's "has no validation stage to gate on" error is removed; with no Validate in the list, the runner already completes after its last stage.

## Consequences

### Positive

- On the measured setup, runs took about a third of the time at the same correctness.
- No wrong approvals that read as checked: the answer says `Implemented`, not `Verified`.
- No test data written into the user's files by a checking pass.

### Negative

- Nothing independent re-reads the work. A run that Validate would have sent back and Execute then fixed (about one run in 33 here) now ends with the defect.
- The ledger no longer distinguishes "implemented" from "confirmed"; a person reads Execute's own evidence.
- Not yet measured on this edition, whose code differs from the Pro edition's.

### Follow-ups

- Run this edition's craft suite on a local model (qwen3.5 on Ollama) with and without this change before accepting it.
- Once accepted, remove the unused Validate code, its tuning keys (`max_validation_iterations`, kept readable for old config files) and its prompt override.
