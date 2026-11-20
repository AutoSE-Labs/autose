# DR-079: A Rate Limit Is Never Read as a Context Overflow

- **Status:** Accepted
- **Date:** 2026-11-20
- **Decision owners:** AutoSE maintainers
- **Scope:** HTTP error handling in `OpenAICompatibleChatModel` (`src/logic/inference/openai_compatible.py`): `_raise_for_http_error` and the `HTTPError` branch of `stream`. `_CONTEXT_ERROR_HINTS`, the transient statuses (`_TRANSIENT_HTTP_CODES`) and the backoff are unchanged. `ollama_chat.py` is not changed. Fixes `docs/PROBLEMS.md` P17.

## Context

**The observation.** On 2026-11-20, nine AutoSE runs were started at once against OpenCode Go (deepseek-v4.1-flash). OpenCode Go answered the burst with:

```
{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}
```

Every one of the nine runs, and two of three short spark runs started next to them, ended 13–24 seconds in with that body as a `ProviderContextLengthError`, exit code 1. A request sent a few minutes later went through, so the limit was over within minutes. AutoSE already retries HTTP 429 with backoff for about 15 minutes (`_TRANSIENT_HTTP_CODES`); had it seen this one as a rate limit, the runs would have waited and gone on.

**Why.** Two things together:

1. `_raise_for_http_error` decided "context window exceeded" from the response body alone: any of `context`, `token`, `length`, `exceed`, `maximum` anywhere in it. "Rate limit **exceed**ed" matches. So would "token expired" or "maximum requests per minute".
2. The `HTTPError` branch of `stream` called `_raise_for_http_error` first, for every status, before the non-streaming fallback that knows 429 is transient. The non-streaming `_post_once` checked the status first, so only streaming requests, which is what every stage sends, were affected.

A context overflow is a refusal of the request itself: the servers AutoSE talks to return it as 400 (vLLM, llama.cpp, OpenAI), 413 (some proxies) or 422. A rate limit (429), an authentication failure (401, 403) or a server error (5xx) is never one, whatever its message says.

## Decision

**The status decides first, the words second.**

- `_raise_for_http_error` returns at once unless the status is 400, 413 or 422 (`_CONTEXT_ERROR_CODES`). Only then are the hint words looked for. The hint list itself is not changed: under those statuses it has done its job, and narrowing it would risk missing a real overflow worded in a way not seen yet.
- The `HTTPError` branch of `stream` skips the translation for a transient status (429, 502, 503, 504) and goes straight to the non-streaming fallback, which retries it with the existing backoff, as `complete` already did.

## Consequences

### Positive

- A rate limit in the middle of a stage waits and goes on instead of ending the run. A test reproduces the exact body OpenCode Go returned, on the streaming path (failed on the previous code) and on the non-streaming one.
- A 401, 403 or 500 whose message happens to contain "token" or "maximum" is reported as the error it is, not as a context overflow. Tested for 401, 403, 429, 500 and 503 with a body built to match every hint.
- A real overflow under 400, 413 or 422 is still a `ProviderContextLengthError`, on the streaming path too. Tested.
- No model and no prompt is involved, so it holds for any model behind any OpenAI-compatible endpoint.

### Negative

- A server that reports a context overflow under some other status (a 500, say) now gets a generic `InferenceError` instead of the typed one. None of the servers AutoSE is used with does that, and calling a 500 an overflow would be the same mistake this record fixes.
- While a rate limit lasts, the run waits up to about 15 minutes before giving up. That was already the case for a 429 on the non-streaming path, and waiting is the point.

## Alternatives considered

- **Narrow the hint words** (for example, require "context" and drop "exceed", "token", "maximum"). Rejected as the main fix: it only makes the same guess with fewer words, and a rate-limit message that says "context" ("rate limit for this context") would still be misread. The status code is the provider telling us what kind of error it is; reading it first is the deterministic part.
- **Look for "rate limit" in the body.** Rejected: another word list, and the status already says it.
- **Start fewer runs at once.** It avoids the burst, but a single run can still hit a provider's limit on its own, and a person has no way to know the limit in advance. The harness has to survive it either way.
