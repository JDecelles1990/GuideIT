"""Isolated streaming local Ollama client and non-blocking QThread worker.

Uses Python standard library HTTP plus PySide6.QtCore only (zero QtWidgets,
zero SQLite) so streaming logic stays cleanly decoupled from UI presentation.
"""

from __future__ import annotations

import http.client
import json
import logging
import socket
import threading
import urllib.error
import urllib.parse
from collections.abc import Callable, Iterator
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from guideit_master.ai.ollama_explain_spec import (
    EXPLAIN_SYSTEM_PROMPT,
    OLLAMA_CONNECT_TIMEOUT_S,
    OLLAMA_EXPLAIN_MODEL,
    OLLAMA_EXPLAIN_NUM_PREDICT,
    OLLAMA_EXPLAIN_TEMPERATURE,
    OLLAMA_FIXED_NUM_CTX,
    OLLAMA_HOST_DEFAULT,
    OLLAMA_READ_TIMEOUT_S,
    ExplainRequest,
    build_explain_user_prompt,
    normalize_qt_text,
)

logger = logging.getLogger(__name__)

# Transport signature: (url, json_payload, connect_timeout_s, read_timeout_s) -> iterable of chunks
ExplainStreamTransport = Callable[[str, dict[str, Any], float, float], Any]


class OllamaExplainError(RuntimeError):
    """Typed error mapped to concise, user-safe messages for the Explain bubble."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        is_offline: bool = False,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.is_offline = is_offline
        self.cause = cause


class OllamaExplainClient:
    """Native streaming client for local Ollama ``POST /api/chat``."""

    def __init__(
        self,
        host: str = OLLAMA_HOST_DEFAULT,
        model: str = OLLAMA_EXPLAIN_MODEL,
        num_ctx: int = OLLAMA_FIXED_NUM_CTX,
        num_predict: int = OLLAMA_EXPLAIN_NUM_PREDICT,
        temperature: float = OLLAMA_EXPLAIN_TEMPERATURE,
        connect_timeout: float = OLLAMA_CONNECT_TIMEOUT_S,
        read_timeout: float = OLLAMA_READ_TIMEOUT_S,
        transport: ExplainStreamTransport | None = None,
    ) -> None:
        self.host = host.rstrip("/")
        self.model = model
        self.num_ctx = int(num_ctx)
        self.num_predict = int(num_predict)
        self.temperature = float(temperature)
        self.connect_timeout = float(connect_timeout)
        self.read_timeout = float(read_timeout)
        self._transport = transport

    @property
    def chat_url(self) -> str:
        return f"{self.host}/api/chat"

    @property
    def host_display(self) -> str:
        stripped = self.host
        for prefix in ("https://", "http://"):
            if stripped.startswith(prefix):
                stripped = stripped[len(prefix) :]
                break
        return stripped.rstrip("/")

    def build_payload(self, req: ExplainRequest) -> dict[str, Any]:
        """Build a native /api/chat streaming payload with fixed num_ctx=16384."""
        return {
            "model": self.model,
            "think": False,
            "stream": True,
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": self.temperature,
                "num_predict": self.num_predict,
            },
            "messages": [
                {"role": "system", "content": EXPLAIN_SYSTEM_PROMPT},
                {"role": "user", "content": build_explain_user_prompt(req)},
            ],
        }

    def _offline_error(self, cause: Exception | None = None) -> OllamaExplainError:
        return OllamaExplainError(
            f"Ollama offline at {self.host_display} — start Ollama to use ✨ Explain",
            is_offline=True,
            cause=cause,
        )

    def _http_error(
        self,
        status_code: int,
        detail: str,
        cause: Exception | None = None,
    ) -> OllamaExplainError:
        clean_detail = detail.strip()
        if status_code == 404 or "not found" in clean_detail.lower():
            return OllamaExplainError(
                f"Model {self.model} not found in local Ollama",
                status_code=status_code,
                cause=cause,
            )
        message = f"Ollama HTTP {status_code}"
        if clean_detail:
            message = f"{message}: {clean_detail[:240]}"
        return OllamaExplainError(message, status_code=status_code, cause=cause)

    def _default_stream_transport(
        self,
        url: str,
        payload: dict[str, Any],
        connect_timeout: float,
        read_timeout: float,
        *,
        is_cancelled: Callable[[], bool] | None = None,
        register_abort: Callable[[Callable[[], None] | None], None] | None = None,
    ) -> Iterator[bytes]:
        parsed = urllib.parse.urlsplit(url)
        scheme = (parsed.scheme or "http").lower()
        hostname = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/api/chat"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        conn_cls = (
            http.client.HTTPSConnection
            if scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(hostname, port, timeout=connect_timeout)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        def _abort() -> None:
            try:
                sock = conn.sock
                if sock is not None:
                    sock.close()
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass

        try:
            conn.connect()
            if register_abort is not None:
                register_abort(_abort)
            if is_cancelled is not None and is_cancelled():
                return
            if conn.sock is not None:
                conn.sock.settimeout(read_timeout)
            conn.request(
                "POST",
                path,
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/x-ndjson, application/json",
                },
            )
            resp = conn.getresponse()
            if resp.status >= 400:
                err_body = ""
                try:
                    raw_err = resp.read(1024)
                    if raw_err:
                        err_body = raw_err.decode("utf-8", errors="replace")
                except OSError:
                    err_body = ""
                raise self._http_error(resp.status, err_body)

            while True:
                if is_cancelled is not None and is_cancelled():
                    return
                line = resp.readline()
                if not line:
                    break
                yield line
        finally:
            if register_abort is not None:
                register_abort(None)
            _abort()

    def _map_exception(self, exc: Exception) -> OllamaExplainError:
        if isinstance(exc, OllamaExplainError):
            return exc
        if isinstance(exc, urllib.error.HTTPError):
            detail = ""
            try:
                raw = exc.read()
                if raw:
                    detail = raw.decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            return self._http_error(exc.code, detail or str(exc.reason), cause=exc)
        if isinstance(exc, (TimeoutError, socket.timeout)):
            return OllamaExplainError(
                f"Ollama request timed out at {self.host_display}.",
                cause=exc,
            )
        if isinstance(exc, urllib.error.URLError):
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return OllamaExplainError(
                    f"Ollama request timed out at {self.host_display}.",
                    cause=exc,
                )
            return self._offline_error(cause=exc)
        if isinstance(exc, (ConnectionError, OSError)):
            return self._offline_error(cause=exc)
        return OllamaExplainError(f"Ollama error: {exc}", cause=exc)

    def _parse_chunk(self, raw_chunk: Any) -> tuple[str, bool]:
        if isinstance(raw_chunk, dict):
            parsed = raw_chunk
        else:
            if isinstance(raw_chunk, (bytes, bytearray)):
                text = raw_chunk.decode("utf-8", errors="replace").strip()
            elif isinstance(raw_chunk, str):
                text = raw_chunk.strip()
            else:
                raise OllamaExplainError(
                    f"Unexpected streaming chunk type: {type(raw_chunk).__name__}"
                )
            if not text:
                return "", False
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise OllamaExplainError(
                    "Invalid NDJSON response received from local Ollama.",
                    cause=exc,
                ) from exc

        if not isinstance(parsed, dict):
            return "", False

        err = parsed.get("error")
        if err:
            err_text = str(err).strip()
            if "not found" in err_text.lower():
                raise OllamaExplainError(
                    f"Model {self.model} not found in local Ollama"
                )
            raise OllamaExplainError(f"Ollama error: {err_text}")

        delta = ""
        message = parsed.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            delta = message["content"]
        elif isinstance(parsed.get("response"), str):
            delta = parsed["response"]

        done = bool(parsed.get("done", False))
        return delta, done

    def stream_explain(
        self,
        req: ExplainRequest,
        *,
        is_cancelled: Callable[[], bool] | None = None,
        register_abort: Callable[[Callable[[], None] | None], None] | None = None,
    ) -> Iterator[str]:
        """Yield streamed explanation text deltas from local Ollama /api/chat."""
        if not normalize_qt_text(req.selected_text):
            raise OllamaExplainError("No highlighted text selected to explain.")

        payload = self.build_payload(req)
        stream_obj: Any = None
        try:
            if self._transport is not None:
                stream_obj = self._transport(
                    self.chat_url,
                    payload,
                    self.connect_timeout,
                    self.read_timeout,
                )
            else:
                stream_obj = self._default_stream_transport(
                    self.chat_url,
                    payload,
                    self.connect_timeout,
                    self.read_timeout,
                    is_cancelled=is_cancelled,
                    register_abort=register_abort,
                )

            for raw_chunk in stream_obj:
                if is_cancelled is not None and is_cancelled():
                    return
                delta, done = self._parse_chunk(raw_chunk)
                if is_cancelled is not None and is_cancelled():
                    return
                if delta:
                    yield delta
                if done:
                    return
        except Exception as exc:
            if is_cancelled is not None and is_cancelled():
                return
            raise self._map_exception(exc) from exc
        finally:
            if stream_obj is not None and hasattr(stream_obj, "close"):
                try:
                    stream_obj.close()
                except Exception:
                    pass


class OllamaExplainWorker(QThread):
    """Non-blocking QThread streaming one ExplainRequest with cooperative cancellation."""

    chunk_received = Signal(int, str)  # (request_id, delta_text)
    completed = Signal(int, str)       # (request_id, full_text)
    failed = Signal(int, str)          # (request_id, error_message)

    def __init__(
        self,
        request_id: int,
        request: ExplainRequest,
        client: OllamaExplainClient,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.request_id = int(request_id)
        self.request = request
        self.client = client
        self._cancel_event = threading.Event()
        self._abort_lock = threading.Lock()
        self._abort_fn: Callable[[], None] | None = None

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _register_abort(self, fn: Callable[[], None] | None) -> None:
        should_abort_now = False
        with self._abort_lock:
            self._abort_fn = fn
            if fn is not None and self._cancel_event.is_set():
                should_abort_now = True
        if should_abort_now and fn is not None:
            try:
                fn()
            except Exception:
                pass

    def cancel(self) -> None:
        """Signal cooperative cancellation and abort any active socket read."""
        self._cancel_event.set()
        with self._abort_lock:
            abort_fn = self._abort_fn
        if abort_fn is not None:
            try:
                abort_fn()
            except Exception:
                pass

    def run(self) -> None:
        parts: list[str] = []
        stream_iter: Iterator[str] | None = None
        try:
            stream_iter = self.client.stream_explain(
                self.request,
                is_cancelled=self.is_cancelled,
                register_abort=self._register_abort,
            )
            for delta in stream_iter:
                if self.is_cancelled():
                    return
                parts.append(delta)
                self.chunk_received.emit(self.request_id, delta)

            if self.is_cancelled():
                return

            full_text = "".join(parts).strip()
            if not full_text:
                self.failed.emit(
                    self.request_id,
                    "Ollama returned an empty explanation.",
                )
                return
            self.completed.emit(self.request_id, full_text)
        except OllamaExplainError as exc:
            if not self.is_cancelled():
                self.failed.emit(self.request_id, str(exc))
        except Exception as exc:
            if not self.is_cancelled():
                logger.exception("Unexpected error in OllamaExplainWorker")
                self.failed.emit(self.request_id, f"Unexpected error: {exc}")
        finally:
            if stream_iter is not None and hasattr(stream_iter, "close"):
                try:
                    stream_iter.close()
                except Exception:
                    pass
