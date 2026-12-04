# DR-085: Long Commands on Small Models

- **Status:** Proposed — found and measured on qwen3.5-4b with the SustAInd hackathon tasks; not yet reviewed
- **Date:** 2026-12-04
- **Decision owners:** AutoSE maintainers
- **Scope:** `process_output` and `run_command` (`src/logic/common/tools/background.py`, `shell.py`) and the repeat and no-progress guards in `BaseAgent` (`src/logic/common/agent.py`).

## Context

The hackathon asks people to change an agent whose only check is `python run.py`, which calls a model dozens of times and takes minutes. Running AutoSE (craft, no Validate, DR-083) on those tasks with qwen3.5-4b, the runs that failed had one thing in common: the model never saw the result of its own change. `run.py` was stopped at the two-minute limit; started in the background, it was looked at after three seconds, showed no output yet (it prints once per question), and was stopped. A third look with the same arguments was refused as a repeat. The model then finished with an agent that crashed or found nothing.

Every task AutoSE had been measured on before had a check that finished in seconds (a test suite, a short script), and the background processes it had run were servers that print a ready line at once. None of the three behaviours below showed until the only check took minutes and printed nothing until its first result.

## Decision

1. **Looking at a background process waits for news.** When it is still running and has printed nothing since the model last looked, `process_output` waits up to 120 seconds for a new line or for the end. (60 seconds was tried first: the 4B gave up after two quiet looks on a `run.py` question that needed three minutes.) A process remembers how many lines the model has been shown. A quiet process is reported as still working, with "call process_output again to keep waiting; stopping it throws its work away".
2. **Waiting is not a repeat, and not a stall.** `process_output` with the same id is exempt from the identical-call refusal. A look at a process that is still running counts as progress for the no-progress guard, up to 15 looks in one stage (about half an hour); after that the guard judges it like any other call and ends it six looks later. Before this, a full `run.py` that printed nothing for seven minutes was stopped as "learned nothing new" while the model was waiting correctly.
3. **A timeout says what to do.** "Timed out after 120 seconds" now adds: run it again with `background=true` and wait with `process_output`. The tool descriptions say to run anything slow that way.
4. **A command's own `timeout N` is honoured,** up to 10 minutes: `timeout 300 python run.py` runs for 300 seconds, not 120.

## Consequences

- A small model can see the result of its change on a task whose check takes minutes.
- A look at a quiet background process can take up to 120 seconds; one that has printed something new, or has ended, returns at once.
- A command that hangs silently is waited on for up to about 40 minutes (15 patient looks, then six more judged by the no-progress guard) before the stage is stopped. A command that crashes or ends is reported at once, as before.
- The tool list grew by two sentences; the smallest supported window (4,096 tokens) still fits.
