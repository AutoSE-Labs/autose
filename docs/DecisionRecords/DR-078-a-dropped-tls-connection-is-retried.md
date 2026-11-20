# DR-078: A Dropped TLS Connection Is Retried, and So Is a Lost Name Lookup Once the Host Has Answered

- **Status:** Accepted
- **Date:** 2026-11-20
- **Decision owners:** AutoSE maintainers
- **Scope:** which failures `OpenAICompatibleChatModel` (`src/logic/inference/openai_compatible.py`) treats as transient: `_is_connection_failure`, the new `_is_name_lookup_failure` and `_is_transient`, and the exceptions `stream` and `_post_once` catch. The backoff itself (`_TRANSIENT_RETRY_DELAYS`, about 15 minutes in all) and the rule that a read timeout is not retried are unchanged. `ollama_chat.py` and `catalog.py` are not changed. Fixes `docs/PROBLEMS.md` P16.

## Context

**The observation.** On 2026-11-20, eleven AutoSE runs went to OpenCode Go (deepseek-v4.1-flash) at once: four `craft` fixes in this repository and five stress-test requests written the way a shop owner would ask. All eleven ended part-way on a network error, not on anything the model did:

| Error | Runs | Where they were |
|---|---|---|
| `[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol` | 9 | Plan 2–15 minutes in; Execute; and Validate of a run that had already made a correct fix with passing tests |
| `[Errno 8] nodename nor servname provided, or not known` | 2 | Plan and Execute, 18 and 19 minutes in |

One run was 15 minutes and 2.0M prompt tokens into Plan. Since a turn is saved only when it ends (P1), none of that work was kept, and the person saw "could not reach the inference backend" with exit code 1, even where the change on disk was already right.

**Why.** AutoSE already retries a transient failure with backoff: HTTP 429/502/503/504, and a connection that was refused, reset or aborted, or whose remote end closed. A connection that drops part-way through a stream falls back to one retried non-streaming request. Two kinds of drop were missing:

1. **A TLS connection the server closed without a proper TLS shutdown.** Python raises `ssl.SSLEOFError`, wrapped in `urllib.error.URLError` when it happens while the request is sent, and unwrapped when it happens while the body is read. Neither was recognised by `_is_connection_failure`, and the unwrapped form was not caught at all: `stream` caught `ConnectionError`, and `_post_once` caught only `URLError` and `TimeoutError`, while `SSLEOFError` is an `OSError` that is neither.
2. **A host name that stopped resolving** (`socket.gaierror`), which is what a laptop sees for a few seconds when it wakes or changes network. It was raised at once.

Neither depends on the model. Any hosted endpoint over HTTPS can drop a TLS connection, and many requests at once from one machine make it likelier; local Ollama over plain HTTP sees "remote end closed" instead, which was already retried.

## Decision

**A dropped TLS connection is a dropped connection.** `ssl.SSLEOFError`, raw or as a `URLError`'s `.reason`, is matched by type in `_is_connection_failure`, with the message ("EOF occurred in violation of protocol") as a text fallback the way the existing checks have one. `stream` and `_post_once` now also catch `ssl.SSLError` and `ConnectionError`, so a drop while reading the body reaches the same classification instead of escaping unwrapped. A dropped stream then falls back to the retried non-streaming request, as a reset one already did.

**Other TLS errors still fail at once.** A certificate that fails verification (`ssl.SSLCertVerificationError`) is a configuration problem. Retrying it for 15 minutes would only hide it, so it raises `InferenceTimeoutError` on the first try, as before.

**A failed name lookup is retried only once the host has answered in this process.** The chat model remembers whether the endpoint has answered at least once (`_reached`, set when `urlopen` returns). After that, a host name that stops resolving is a network blip and is retried with the same backoff. Before that, it is most likely a typo in the configured address, and it fails at once. One flag decides it; no list of hosts or error strings is kept.

`_is_transient` is the one place both paths ask "is this worth retrying?".

## Consequences

### Positive

- The two failures that ended all eleven runs above are retried. Tests cover each: a TLS drop while connecting and while reading the body, for `complete` and for `stream` (first chunk received or not); a lost name lookup after a first answer, for both paths. Each fails on the previous code.
- A wrong certificate, and an address that never resolved, still fail at once, so a misconfiguration is still reported immediately. Both are tested.
- Nothing about the model or the prompts changes, so it holds for any model behind an HTTPS endpoint.

### Negative

- A run whose network is down for longer than the backoff still ends, after about 15 minutes of waiting instead of at once. That was already true of a reset connection, and the backoff is what bounds it.
- A retried request is sent in full again. The tokens the dropped request already used are paid for twice. Ending the run instead costs the whole run.
- After a first answer, a host that really has gone away for good (its DNS record removed) is retried for the backoff before failing. That is rare enough to accept.

## Alternatives considered

- **Retry every `ssl.SSLError`.** Rejected: a failed certificate check would wait out 15 minutes of backoff before saying what is wrong.
- **Retry every name-lookup failure, from the first request.** Rejected: a mistyped `base_url` is far more common than a DNS outage on the first request, and the person should hear about it at once.
- **Never retry a name-lookup failure.** Rejected: two of the eleven runs above ended this way, 18 and 19 minutes in, against a host that had answered dozens of times.
- **Save the turn as it goes, so a failed run loses less.** That is P1, and worth doing on its own. It does not stop a single blip ending the run, which is what this decision is about.
- **Run fewer requests at once.** It may make drops rarer, but it doesn't make AutoSE survive one, and a person can't be expected to know about it.
