"""The OpenAI-compatible chat-completions implementation of ``ChatModel``.

Deliberately built on ``urllib`` from the standard library rather than a
vendor SDK: DR-006 makes the wire shape the integration surface, and a
hand-rolled client keeps AutoSE installable with no provider package and no
opinion about which vendor's client library is present.
"""

from __future__ import annotations

import errno
import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Iterator
from typing import Any

from ..errors import (
    InferenceError,
    InferenceTimeoutError,
    MalformedToolCallError,
    ProviderContextLengthError,
)
from .settings import InferenceSettings
from .types import CompletionResult, StreamChunk, ToolCall, Usage

__all__ = ["OpenAICompatibleChatModel"]

#: Substrings in a provider's error body that mean "your request was too long".
#: Matching on text is unavoidable — the OpenAI-compatible shape has no
#: standard machine-readable code for it — so keep this at the boundary, where
#: DR-006 says provider quirks belong.
_CONTEXT_ERROR_HINTS = ("context", "token", "length", "exceed", "maximum")
#: The statuses a context-window rejection comes back with: the request itself
#: was refused as too large. A rate limit or a gateway error is never one,
#: however its message is worded: "Rate limit exceeded" holds "exceed" (DR-079).
_CONTEXT_ERROR_CODES = frozenset({400, 413, 422})

#: Field names under which runtimes return a reasoning model's chain of
#: thought. None of these is in the OpenAI chat-completions spec, which is
#: precisely why reading them belongs here at the boundary (DR-006, DR-016).
_REASONING_FIELDS = ("reasoning", "reasoning_content", "thinking")


class _ControlTokenFilter:
    """Strips chat-template control tokens from a streamed text channel.

    Some models leak raw template markers (``<|channel>``, ``<|end|>``) into
    their reasoning output. They arrive split across deltas, so a per-delta
    regex cannot catch them: text is held back from the moment an opening
    ``<|`` is seen until its closing ``>`` arrives.
    """

    #: Longest held-back fragment before we conclude the ``<|`` was literal
    #: text rather than an unterminated marker, and release it.
    _MAX_HELD = 64

    def __init__(self) -> None:
        self._held = ""

    def feed(self, text: str) -> str:
        buffer = self._held + text
        self._held = ""
        emitted: list[str] = []
        while buffer:
            start = buffer.find("<|")
            if start < 0:
                # A trailing lone "<" could begin a marker in the next delta.
                if buffer.endswith("<"):
                    self._held = "<"
                    buffer = buffer[:-1]
                emitted.append(buffer)
                break
            emitted.append(buffer[:start])
            remainder = buffer[start:]
            end = remainder.find(">")
            if end < 0:
                if len(remainder) > self._MAX_HELD:
                    emitted.append(remainder)
                else:
                    self._held = remainder
                break
            buffer = remainder[end + 1 :]
        return "".join(emitted)

    def flush(self) -> str:
        held, self._held = self._held, ""
        return held


def _reasoning_of(payload: dict) -> str:
    for field in _REASONING_FIELDS:
        value = payload.get(field)
        if isinstance(value, str) and value:
            return value
    return ""


#: Gateway statuses a proxy in front of the runtime returns while its upstream
#: is briefly unreachable, plus 429: a rate limit (a hosted free tier's, say)
#: clears by itself, and giving up on it would end a long run on a blip.
_TRANSIENT_HTTP_CODES = frozenset({429, 502, 503, 504})
#: Seconds to wait before each retry of a transient failure (about 15 minutes
#: in all), after which the last error is raised as before.
_TRANSIENT_RETRY_DELAYS = (5, 10, 20, 40, 60, 60, 60, 60, 120, 120, 120, 120, 120)

#: OS errors that mean this machine's own network changed under an open
#: connection: Wi-Fi switched, or a laptop woke from sleep and its old address
#: is gone ("Can't assign requested address"). Nothing is wrong with the
#: endpoint. Like a lost name lookup, they are retried only once the endpoint
#: has answered in this process; before that they more likely mean a wrong
#: address (DR-082).
_NETWORK_CHANGED_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, "EADDRNOTAVAIL", None),
        getattr(errno, "ENETDOWN", None),
        getattr(errno, "ENETRESET", None),
        getattr(errno, "EHOSTDOWN", None),
    )
    if code is not None
)


class _TransientInferenceError(Exception):
    """A failure worth retrying; carries the error to raise if retries run out."""

    def __init__(self, final: Exception) -> None:
        super().__init__(str(final))
        self.final = final


def _is_connection_failure(exc: BaseException) -> bool:
    """A refused, reset, dropped or unreachable connection, not a slow response.

    Any of Python's ``ConnectionError`` kinds: refused, reset, aborted, and a
    broken pipe, where the server closed the connection while the request was
    still being sent (DR-082). A TLS connection the server closed without a proper shutdown
    (``ssl.SSLEOFError``, "EOF occurred in violation of protocol") is a
    dropped connection like a reset (DR-078). Other TLS errors, such as a
    certificate that fails verification, are not: retrying them would only
    hide a configuration problem for the length of the backoff.

    A read timeout is not retried: the request already waited the full
    configured timeout, and repeating it would double a long stall.
    """
    reason = getattr(exc, "reason", exc)
    if isinstance(
        reason,
        (ConnectionError, ssl.SSLEOFError),
    ):
        return True
    text = str(reason).lower()
    return any(
        needle in text
        for needle in ("connection refused", "connection reset", "network is unreachable",
                       "remote end closed", "no route to host", "broken pipe",
                       "eof occurred in violation of protocol")
    )


def _is_name_lookup_failure(exc: BaseException) -> bool:
    """The endpoint's host name could not be resolved (DNS), however wrapped."""
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, socket.gaierror)


def _is_network_change(exc: BaseException) -> bool:
    """This machine's network changed under the connection, however wrapped."""
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, OSError) and reason.errno in _NETWORK_CHANGED_ERRNOS


class OpenAICompatibleChatModel:
    """Speaks ``POST {base_url}/chat/completions`` and nothing else."""

    def __init__(self, settings: InferenceSettings) -> None:
        self._settings = settings
        #: Whether the endpoint has answered at least once. A host name that
        #: has resolved before and stops resolving is a network blip (a laptop
        #: waking, Wi-Fi changing), worth retrying; one that never resolved is
        #: most likely a typo in the address, which should fail at once
        #: (DR-078).
        self._reached = False

    def _is_transient(self, exc: BaseException) -> bool:
        """Whether *exc* is a dropped connection worth retrying with backoff."""
        if _is_connection_failure(exc):
            return True
        return self._reached and (_is_name_lookup_failure(exc) or _is_network_change(exc))

    @property
    def model(self) -> str:
        return self._settings.model

    @property
    def settings(self) -> InferenceSettings:
        return self._settings

    # -- public API ----------------------------------------------------

    def complete(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        max_output_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> CompletionResult:
        payload = self._request_body(
            messages,
            tools,
            max_output_tokens,
            stream=False,
            reasoning_effort=reasoning_effort,
        )
        response = self._post(payload)
        return self._normalise(response)

    def stream(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        max_output_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> Iterator[StreamChunk]:
        if not self._settings.stream:
            # Same chunks a stream would end with, from one ordinary request.
            result = self.complete(
                messages,
                tools=tools,
                max_output_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
            )
            if result.reasoning:
                yield StreamChunk(reasoning=result.reasoning)
            if result.content:
                yield StreamChunk(content=result.content)
            yield StreamChunk(result=result)
            return
        payload = self._request_body(
            messages,
            tools,
            max_output_tokens,
            stream=True,
            reasoning_effort=reasoning_effort,
        )
        request = self._build_request(payload)
        accumulator = _StreamAccumulator()
        streamed = False
        try:
            # S310: the URL is the operator's own configured endpoint, not
            # anything a model supplied.
            with urllib.request.urlopen(  # noqa: S310
                request, timeout=self._settings.timeout
            ) as response:
                self._reached = True
                for raw_line in response:
                    chunk = self._parse_sse_line(raw_line)
                    if chunk is None:
                        continue
                    content, reasoning = accumulator.absorb(chunk)
                    loop = accumulator.repeating()
                    if loop:
                        # Stopped here, not at the output cap: the agent
                        # loop asks again through DR-039's malformed-call
                        # retry instead of waiting minutes for 8K tokens of
                        # the same line (DR-084).
                        raise MalformedToolCallError(
                            "the reply was stopped because it kept repeating "
                            f"itself ({loop}). Keep commands short: generate "
                            "many cases with a loop instead of writing each one out"
                        )
                    if content or reasoning:
                        streamed = True
                        yield StreamChunk(content=content, reasoning=reasoning)
        except urllib.error.HTTPError as exc:
            # A rate limit or a gateway error is retried with backoff by the
            # non-streaming path below; only a real refusal is translated here
            # (DR-079). Not every OpenAI-compatible server implements SSE
            # either, and falling back to one non-streaming call keeps those
            # usable.
            if exc.code not in _TRANSIENT_HTTP_CODES:
                self._raise_for_http_error(exc)
            result = self.complete(
                messages,
                tools=tools,
                max_output_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
            )
            if result.content:
                yield StreamChunk(content=result.content)
            yield StreamChunk(result=result)
            return
        # Any OSError (URLError, a timeout, a dropped connection and a TLS
        # error are all OSErrors): a failure part-way through the body arrives
        # unwrapped, a TLS drop (DR-078) or the machine's address vanishing on
        # wake (DR-082). One not worth retrying still ends the run with
        # AutoSE's own error, not a traceback.
        except (OSError, http.client.HTTPException) as exc:
            if not self._is_transient(exc) and not isinstance(
                exc, http.client.HTTPException
            ):
                raise InferenceTimeoutError(self._unreachable_message(exc)) from exc
            # A dropped connection, at the start or part-way through. Streaming
            # has no retry of its own, so repeat the request the way a
            # non-streaming one is repeated (with backoff). Anything already
            # shown stays shown; the final result below is authoritative.
            result = self.complete(
                messages,
                tools=tools,
                max_output_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
            )
            if result.content and not streamed:
                yield StreamChunk(content=result.content)
            yield StreamChunk(result=result)
            return
        yield StreamChunk(result=accumulator.finish())

    # -- request construction ------------------------------------------

    def _request_body(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        max_output_tokens: int | None,
        *,
        stream: bool,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "temperature": self._settings.temperature,
            **{
                key: value
                for key, value in self._settings.request_extras.items()
                if key not in ("model", "messages", "tools", "stream", "stream_options")
            },
            "model": self._settings.model,
            "messages": messages,
        }
        if tools:
            body["tools"] = tools
        if max_output_tokens and max_output_tokens > 0:
            body["max_tokens"] = max_output_tokens
        if reasoning_effort:
            # Standard OpenAI field (DR-020); a runtime that ignores it is
            # unaffected, one that honours it skips reasoning altogether.
            body["reasoning_effort"] = reasoning_effort
        if stream:
            body["stream"] = True
            # Standard OpenAI option; runtimes that ignore unknown fields are
            # unaffected, and one that rejects it falls back to the
            # non-streaming path below, which reports usage anyway.
            body["stream_options"] = {"include_usage": True}
        return body

    def _build_request(self, body: dict) -> urllib.request.Request:
        headers = {"Content-Type": "application/json"}
        if self._settings.api_key:
            headers["Authorization"] = f"Bearer {self._settings.api_key}"
        # S310: the base URL is the operator's own configured endpoint.
        return urllib.request.Request(  # noqa: S310
            f"{self._settings.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )

    def _post(self, body: dict) -> dict:
        """POST once, retrying transient gateway and connection failures.

        A proxy or tunnel between AutoSE and the runtime can drop for a few
        seconds; treating its 502 as fatal ended hour-long runs on a blip.
        """
        for delay in (*_TRANSIENT_RETRY_DELAYS, None):
            try:
                return self._post_once(body)
            except _TransientInferenceError as exc:
                if delay is None:
                    raise exc.final from exc.__cause__
                time.sleep(delay)
        raise AssertionError("unreachable")

    def _post_once(self, body: dict) -> dict:
        request = self._build_request(body)
        try:
            with urllib.request.urlopen(  # noqa: S310 - configured endpoint
                request, timeout=self._settings.timeout
            ) as response:
                self._reached = True
                # `json.loads` is typed `Any`; a provider that answers with a
                # list or a bare string is a protocol violation, and saying so
                # here beats an AttributeError three frames later.
                decoded = json.loads(response.read().decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise InferenceError(
                        "inference backend returned a "
                        f"{type(decoded).__name__}, not a JSON object"
                    )
                return decoded
        except urllib.error.HTTPError as exc:
            if exc.code in _TRANSIENT_HTTP_CODES:
                final = InferenceError(f"inference backend returned HTTP {exc.code}")
                raise _TransientInferenceError(final) from exc
            self._raise_for_http_error(exc)
            if exc.code in (401, 403):
                raise InferenceError(
                    f"inference backend returned HTTP {exc.code}: "
                    + (
                        "it refused the API key. Check AUTOSE_API_KEY, or the key saved in the dashboard."
                        if self._settings.api_key
                        else "the server needs an API key. Set AUTOSE_API_KEY, or add it in the dashboard."
                    )
                ) from exc
            raise InferenceError(f"inference backend returned HTTP {exc.code}") from exc
        # Any OSError: a connection dropped while the body was being read
        # arrives unwrapped, not as a URLError (DR-078, DR-082).
        except OSError as exc:
            final = InferenceTimeoutError(self._unreachable_message(exc))
            if self._is_transient(exc):
                raise _TransientInferenceError(final) from exc
            raise final from exc
        except json.JSONDecodeError as exc:
            raise InferenceError(
                f"inference backend returned a non-JSON response: {exc}"
            ) from exc

    def _unreachable_message(self, exc: Exception) -> str:
        return (
            f"could not reach the inference backend at {self._settings.base_url}: {exc}"
        )

    @staticmethod
    def _raise_for_http_error(exc: urllib.error.HTTPError) -> None:
        """Translate a context-window rejection into its own typed error.

        Only a refused request (``_CONTEXT_ERROR_CODES``) can be one: the
        hints are common words, and a rate limit's "Rate limit exceeded" was
        read as a context overflow and ended the run (DR-079).
        """
        if exc.code not in _CONTEXT_ERROR_CODES:
            return
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - body is best-effort diagnostics
            body = ""
        lowered = body.lower()
        if any(hint in lowered for hint in _CONTEXT_ERROR_HINTS):
            raise ProviderContextLengthError(body or f"HTTP {exc.code}") from exc

    # -- response normalisation ----------------------------------------

    @staticmethod
    def _normalise(response: dict) -> CompletionResult:
        choices = response.get("choices") or []
        if not choices:
            raise InferenceError("inference backend returned no choices")
        choice = choices[0] or {}
        message = choice.get("message") or {}
        raw_calls = message.get("tool_calls") or []
        calls = tuple(
            ToolCall.from_payload(call, fallback_index=index)
            for index, call in enumerate(raw_calls)
            if isinstance(call, dict)
        )
        return CompletionResult(
            content=str(message.get("content") or ""),
            tool_calls=calls,
            usage=Usage.from_payload(response.get("usage")),
            finish_reason=str(choice.get("finish_reason") or ""),
            reasoning=_reasoning_of(message),
        )

    @staticmethod
    def _parse_sse_line(raw_line: bytes) -> dict | None:
        """Return the decoded payload of one SSE line, or ``None`` to skip it."""
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            return None
        data = line[len("data:") :].strip()
        if not data or data == "[DONE]":
            return None
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None


#: A streamed reply is checked for a runaway loop once it has this many
#: characters of text and tool arguments, and again every
#: `_REPEAT_CHECK_EVERY` characters after that (DR-084).
_REPEAT_WINDOW = 1500
_REPEAT_CHECK_EVERY = 300
#: The latest window compressing below this share of its size is a loop.
#: Ordinary code, prose and commands compress to about 0.3-0.5; a model
#: writing one line over and over with a counter in it, below 0.1.
_REPEAT_RATIO = 0.12


class _StreamAccumulator:
    """Reassembles a streamed turn — content and tool calls — from SSE deltas.

    Tool-call arguments arrive split across arbitrarily many chunks and are
    addressed by ``index`` rather than by ``id``, so they are stitched back
    together per index here. Doing this at the provider boundary is what lets
    the agent loop treat a streamed round exactly like a non-streamed one.
    """

    def __init__(self) -> None:
        self._content: list[str] = []
        self._reasoning: list[str] = []
        self._reasoning_filter = _ControlTokenFilter()
        self._calls: dict[int, dict[str, str]] = {}
        self._finish_reason = ""
        self._usage = Usage()
        self._checked_at = 0

    def repeating(self) -> str:
        """A short sample of the reply when it has started repeating itself.

        Returns "" when it has not, or when it is too soon to tell. Reasoning
        is left out: it is not run, and the cap still bounds it.
        """
        written = sum(len(part) for part in self._content) + sum(
            len(slot["arguments"]) for slot in self._calls.values()
        )
        if written < _REPEAT_WINDOW or written - self._checked_at < _REPEAT_CHECK_EVERY:
            return ""
        self._checked_at = written
        recent = (
            "".join(self._content)
            + "".join(slot["arguments"] for slot in self._calls.values())
        )[-_REPEAT_WINDOW:].encode("utf-8", "replace")
        if len(zlib.compress(recent, 6)) >= _REPEAT_RATIO * len(recent):
            return ""
        return " ".join(recent[-120:].decode("utf-8", "replace").split())

    def absorb(self, payload: dict) -> tuple[str, str]:
        """Fold one chunk in, returning its ``(content, reasoning)`` deltas."""
        usage = payload.get("usage")
        if isinstance(usage, dict):
            self._usage = Usage.from_payload(usage)

        choices = payload.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return "", ""
        choice = choices[0]
        if choice.get("finish_reason"):
            self._finish_reason = str(choice["finish_reason"])

        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            return "", ""

        for entry in delta.get("tool_calls") or []:
            if isinstance(entry, dict):
                self._absorb_tool_call(entry)

        content = delta.get("content")
        content = content if isinstance(content, str) else ""
        if content:
            self._content.append(content)

        reasoning = self._reasoning_filter.feed(_reasoning_of(delta))
        if reasoning:
            self._reasoning.append(reasoning)

        return content, reasoning

    def _absorb_tool_call(self, entry: dict) -> None:
        index = entry.get("index")
        slot = self._calls.setdefault(
            int(index) if isinstance(index, int) else len(self._calls),
            {"id": "", "name": "", "arguments": ""},
        )
        if entry.get("id"):
            slot["id"] = str(entry["id"])
        function = entry.get("function") or {}
        if not isinstance(function, dict):
            return
        if function.get("name"):
            slot["name"] = str(function["name"])
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            slot["arguments"] += arguments

    def finish(self) -> CompletionResult:
        trailing = self._reasoning_filter.flush()
        if trailing:
            self._reasoning.append(trailing)
        calls = tuple(
            ToolCall.from_payload(
                {
                    "id": slot["id"],
                    "function": {
                        "name": slot["name"],
                        "arguments": slot["arguments"],
                    },
                },
                fallback_index=index,
            )
            for index, slot in sorted(self._calls.items())
            if slot["name"]
        )
        return CompletionResult(
            content="".join(self._content),
            tool_calls=calls,
            usage=self._usage,
            finish_reason=self._finish_reason,
            reasoning="".join(self._reasoning),
        )
