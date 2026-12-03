# DR-084: Five Fixes for Small Local Models, Carried Over from the Pro Edition

- **Status:** Proposed — measured on the Pro edition with qwen3.5-9b; to be confirmed on this edition with DR-083
- **Date:** 2026-12-03
- **Decision owners:** AutoSE maintainers
- **Scope:** `Workspace.resolve` (`src/logic/common/workspace.py`), `BaseAgent._is_new_evidence` (`src/logic/common/agent.py`), the streaming reader (`src/logic/inference/openai_compatible.py`), and `run_command` and `refuse_escaping_command` (`src/logic/common/tools/shell.py`).

## Context

With Validate gone (DR-083), Execute checks its own work by running it, so the shell check and the loop guards matter more. Running the Pro edition's craft suite on qwen3.5-9b found five failures that are not tied to any stage, and the same code exists here. Each was fixed there and kept after an ablation.

## Decision

1. **A workspace path written without its leading slash means the workspace.** qwen writes `home/me/proj/app.py` for `/home/me/proj/app.py`. Read as relative, that made a nested copy of the whole path inside the workspace. When no file or folder of that name exists and the path with `/` in front lies inside the workspace, that is the path used. In the ablation this cut calls from 747 to 440 at the same correctness.
2. **A streamed reply that keeps repeating itself is stopped.** Once the latest 1,500 characters of text and tool arguments compress below 12% of their size, the stream raises a malformed-call error and DR-039's retry asks again with the reason. Real runaways compressed to 0.02–0.09; ordinary code and commands to 0.3–0.5.
3. **An error that differs only in a number is not progress.** Digits in error results are replaced before the no-progress digest, as elapsed times already were. A model asking for process `p473`, then `p474`, ... otherwise looked new every round; one Pro run went 1,089 rounds.
4. **A shell path is judged by where it lands.** The command check read any `/` after a space, quote or `=` as an absolute path, so `print(10 / 2)`, a `sed` address and `grep "/api"` were refused, and so was every `cd`. It now reads shell words (here-document bodies excluded), resolves those that start with `/`, `~` or `..`, or follow `cd`, and refuses only what lands outside the workspace. It is still not a sandbox.
5. **A command gets no terminal input, and output that is not UTF-8 is shown.** `run_command` inherited AutoSE's stdin, so an interactive program waited on the keyboard until the timeout, and strict decoding turned a binary file into a crash (21 calls in the qwen runs). It now uses `stdin=DEVNULL` and `errors="replace"`, as background processes already did.

## Not carried over

- Spark as the default tier, escalating to craft: a product change, not a fix; to be decided on its own.
- Recovering rounds lost to hidden reasoning, and replies Ollama's gemma4 parser dropped: specific to gemma4.
- Stopping to ask ("CANNOT PROCEED") and checking claims against the journal: large; worth a separate change, especially for 4B models that stop in Plan.
- The write checks (ambiguous-match line numbers, parse check on every write, twice-escaped quote repair): large, and found with gemma4 and spark, not with qwen in craft.
- Validate sizing, the loop-guard trim and the ledger changes: about Validate, which no tier runs now.

## Consequences

- Fewer wasted rounds on the three failures qwen hits most (lost paths, runaway replies, number-only errors).
- Execute can check its work with ordinary commands (`cd`, inline Python, here-documents) without being refused.
- The shell check now accepts some text it refused before; it still refuses paths outside the workspace, but like before, a subshell or an expanded variable reaches the shell unexamined.
