# DR-082: A Broken Pipe Is Retried, So Is the Machine's Network Changing Once the Host Has Answered, and No Network Error Escapes as a Crash

- **Status:** Accepted
- **Date:** 2026-11-20
- **Decision owners:** AutoSE maintainers
- **Scope:** which failures `OpenAICompatibleChatModel` (`src/logic/inference/openai_compatible.py`) treats as transient, and which exceptions `stream` and `_post_once` catch: `_is_connection_failure`, the new `_is_network_change` and `_NETWORK_CHANGED_ERRNOS`, and `_is_transient`. Extends DR-078; the backoff (`_TRANSIENT_RETRY_DELAYS`) and the rule that a read timeout is not retried are unchanged. `ollama_chat.py` and `catalog.py` are not changed. Fixes the two open items of `docs/PROBLEMS.md` P16.

## Context

**What was seen.** Two more network failures ended runs on 2026-11-20, after DR-078 was in, on OpenCode Go (deepseek-v4.1-flash):

| Error | Run | What was lost |
|---|---|---|
| `<urlopen error [Errno 32] Broken pipe>` | the P9 fix (`craft`), in its second Execute | 130 minutes and 12.9M prompt tokens; the fix on disk was done, but Validate never ran again |
| `OSError: [Errno 49] Can't assign requested address`, with a Python traceback | a memory-experiment run, in Validate | 44 minutes; the process crashed, so no `error` line and no `result` line was written |

The second happened the moment the Mac woke from 78 minutes of sleep: the connection the run had open belonged to an address the machine no longer had.

**Why.**

1. **A broken pipe** (`BrokenPipeError`) is what the operating system reports when the server closes the connection while AutoSE is still sending the request. It is a `ConnectionError`, like a reset, but `_is_connection_failure` listed the reset, refused and aborted kinds by name and not this one, so it was raised at once.
2. **The machine's network changing under the connection** (`EADDRNOTAVAIL`, "Can't assign requested address", and its relatives) is not a `ConnectionError` and not an `ssl.SSLError`. Raised while reading the body, it is a bare `OSError`, and `stream` and `_post_once` caught `URLError`, `TimeoutError`, `ConnectionError` and `ssl.SSLError` only. So it escaped AutoSE altogether and ended the process with a traceback, which is worse than an error: the person and any script reading `--json` get no message at all.

Neither depends on the model. Both are the network under AutoSE: a hosted endpoint closing a connection, a laptop sleeping or changing Wi-Fi. A local runtime on the same machine is less exposed to the second, but the first can come from any server.

## Decision

**A broken pipe is a dropped connection.** `_is_connection_failure` now matches any `ConnectionError` (refused, reset, aborted and broken pipe, which is the whole family) instead of naming three of them, with "broken pipe" added to its text fallback. It is retried with the same backoff as a reset.

**The machine's network changing is retried once the host has answered in this process.** `_NETWORK_CHANGED_ERRNOS` holds `EADDRNOTAVAIL`, `ENETDOWN`, `ENETRESET` and `EHOSTDOWN`, the errors that say this machine's own network changed rather than that the endpoint refused. `_is_network_change` recognises them raw or as a `URLError`'s reason. `_is_transient` treats them exactly as DR-078 treats a lost name lookup: retried after the endpoint has answered at least once (`_reached`), raised at once before that, when a wrong address is the likelier cause.

**No network error escapes as a crash.** `stream` and `_post_once` now catch any `OSError` (of which `URLError`, `TimeoutError`, `ConnectionError` and `ssl.SSLError` are all kinds) and send it through the same classification. What is transient is retried; anything else becomes `InferenceTimeoutError` with the usual "could not reach the inference backend" message. The run then ends the way any failed run ends: an `error` line, the turn's `finally` stopping what it started, a non-zero exit.

## Consequences

### Positive

- Both failures above are retried. Tests cover each: a broken pipe for `complete` and for `stream`; the address vanishing after a first answer while connecting, while reading the body, and mid-stream after the first chunk (the case seen). All fail on the previous code.
- A network error that is not worth retrying now ends the run with a message instead of a traceback, for `complete` and `stream`. Tested with a plain I/O error (`EIO`) for both; both fail on the previous code.
- A network change before the endpoint ever answered still fails at once (tested), so a wrong address is still reported immediately.
- Nothing about the model or the prompts changes.

### Negative

- Catching every `OSError` is broad. An `OSError` that is not about the network, raised inside the `try`, would now be reported as "could not reach the inference backend". Only `urlopen`, reading the response and parsing it run there, and the parsing raises `ValueError`s, not `OSError`s, so in practice it is the network or the socket. Before, any such error crashed the process, which said even less.
- As with DR-078, a retried request is sent and paid for again, and a network that stays down longer than the backoff still ends the run, after about 15 minutes.
- The errno list is a judgement of which errors mean "my network changed". It may miss one; a missed one now ends the run with a clear message rather than a crash, and can be added when seen.

## Alternatives considered

- **Retry every `OSError`.** Rejected: a certificate failure or a permission error would wait out 15 minutes of backoff before saying what is wrong, the same reason DR-078 does not retry every `ssl.SSLError`.
- **Retry the network-change errors from the first request.** Rejected for the reason DR-078 gives for name lookups: before anything has answered, a wrong address is likelier than a laptop waking.
- **Catch the stray `OSError` higher up, in the session or the headless adapter.** Rejected: it would stop the crash but not tell a dropped connection from a real failure, so the run would still end instead of retrying. The model client is where DR-006 puts knowledge of the transport.
- **Leave it, since both were seen once.** Rejected: each cost a whole run (130 minutes in one case), and the second gave no message at all.
