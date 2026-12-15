"""Core MCP stdio NDJSON framer, stdout/stderr noise isolator, and request deadline watchdog."""
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Union


@dataclass(frozen=True)
class ParsedFrame:
    """Validated JSON-RPC 2.0 NDJSON frame parsed from stdio."""

    kind: str  # request | response | error | notification
    payload: Dict[str, Any]
    byte_length: int
    latency_ms: Optional[int] = None


@dataclass(frozen=True)
class FrameError:
    """Transport framing or JSON-RPC schema error."""

    code: str
    message: str
    raw_preview: str


@dataclass(frozen=True)
class TimeoutEvent:
    """JSON-RPC -32001 timeout record emitted when a tracked request misses its deadline."""

    req_id: Union[int, str]
    method: str
    sent_at_ms: int
    deadline_ms: int
    expired_at_ms: int

    def to_jsonrpc_error(self) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": self.req_id,
            "error": {
                "code": -32001,
                "message": f"Request '{self.method}' timed out after {self.deadline_ms - self.sent_at_ms}ms",
                "data": {"method": self.method, "expired_at_ms": self.expired_at_ms},
            },
        }


@dataclass(frozen=True)
class StdioFeedResult:
    """Batch output from feeding stdout or stderr chunks."""

    frames: Tuple[ParsedFrame, ...]
    noise_lines: Tuple[str, ...]
    errors: Tuple[FrameError, ...]


@dataclass
class _PendingRequest:
    req_id: Union[int, str]
    method: str
    sent_at_ms: int
    deadline_ms: int


class McpStdioWatchdog:
    """Stateful MCP stdio NDJSON framer with noise isolation and request deadline tracking."""

    def __init__(self, max_frame_bytes: int = 1024 * 1024, default_timeout_ms: int = 30000) -> None:
        if max_frame_bytes <= 0 or default_timeout_ms <= 0:
            raise ValueError("max_frame_bytes and default_timeout_ms must be positive.")
        self.max_frame_bytes = max_frame_bytes
        self.default_timeout_ms = default_timeout_ms
        self._stdout_buf = bytearray()
        self._stderr_buf = bytearray()
        self._discarding_oversized = False
        self._pending: Dict[Union[int, str], _PendingRequest] = {}
        self.noise_history: List[Tuple[str, str]] = []
        self.orphan_responses: List[Union[int, str]] = []

    def register_request(
        self,
        req_id: Union[int, str],
        method: str,
        sent_at_ms: int,
        timeout_ms: Optional[int] = None,
    ) -> None:
        if req_id in self._pending:
            raise ValueError(f"Duplicate pending request id: {req_id!r}")
        ttl = timeout_ms if timeout_ms is not None else self.default_timeout_ms
        self._pending[req_id] = _PendingRequest(
            req_id=req_id,
            method=method,
            sent_at_ms=sent_at_ms,
            deadline_ms=sent_at_ms + ttl,
        )

    def pending_count(self) -> int:
        return len(self._pending)

    def feed_stderr(self, chunk: Union[bytes, str]) -> Tuple[str, ...]:
        data = chunk.encode("utf-8") if isinstance(chunk, str) else chunk
        self._stderr_buf.extend(data)
        lines: List[str] = []
        while True:
            nl = self._stderr_buf.find(b"\n")
            if nl == -1:
                break
            raw = bytes(self._stderr_buf[:nl]).rstrip(b"\r")
            del self._stderr_buf[: nl + 1]
            text = raw.decode("utf-8", errors="replace").strip()
            if text:
                lines.append(text)
                self.noise_history.append(("stderr", text))
        return tuple(lines)

    def feed_stdout(self, chunk: Union[bytes, str], now_ms: int = 0) -> StdioFeedResult:
        data = chunk.encode("utf-8") if isinstance(chunk, str) else chunk
        frames: List[ParsedFrame] = []
        noise: List[str] = []
        errors: List[FrameError] = []

        self._stdout_buf.extend(data)

        while True:
            nl = self._stdout_buf.find(b"\n")
            if nl == -1:
                if len(self._stdout_buf) > self.max_frame_bytes and not self._discarding_oversized:
                    self._discarding_oversized = True
                    errors.append(
                        FrameError(
                            "FRAME_TOO_LARGE",
                            f"Buffered NDJSON line exceeded {self.max_frame_bytes} bytes; resyncing at next newline.",
                            bytes(self._stdout_buf[:80]).decode("utf-8", errors="replace"),
                        )
                    )
                    self._stdout_buf.clear()
                break

            raw_line = bytes(self._stdout_buf[:nl])
            del self._stdout_buf[: nl + 1]

            if self._discarding_oversized:
                self._discarding_oversized = False
                continue

            if len(raw_line) > self.max_frame_bytes:
                errors.append(
                    FrameError(
                        "FRAME_TOO_LARGE",
                        f"NDJSON frame ({len(raw_line)} bytes) exceeds max_frame_bytes ({self.max_frame_bytes}).",
                        raw_line[:80].decode("utf-8", errors="replace"),
                    )
                )
                continue

            cleaned = raw_line.rstrip(b"\r")
            if not cleaned.strip():
                continue

            text = cleaned.decode("utf-8", errors="replace")
            stripped = text.lstrip()

            # Isolate interleaved non-JSON stdout debug output
            if not stripped.startswith("{"):
                noise.append(text)
                self.noise_history.append(("stdout", text))
                continue

            # Reject embedded unescaped carriage return per MCP stdio spec
            if "\r" in text:
                errors.append(FrameError("EMBEDDED_CR", "NDJSON frame contains embedded carriage return.", text[:80]))
                continue

            try:
                obj = json.loads(text)
            except json.JSONDecodeError as exc:
                errors.append(FrameError("MALFORMED_JSON", f"Invalid JSON frame: {exc.msg}", text[:80]))
                continue

            if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
                errors.append(FrameError("INVALID_JSONRPC", "Frame must be an object with jsonrpc == '2.0'.", text[:80]))
                continue

            latency: Optional[int] = None
            if "method" in obj:
                kind = "request" if "id" in obj else "notification"
            elif "result" in obj or "error" in obj:
                kind = "error" if "error" in obj else "response"
                resp_id = obj.get("id")
                if resp_id is not None:
                    pending = self._pending.pop(resp_id, None)
                    if pending is not None:
                        latency = max(0, now_ms - pending.sent_at_ms)
                    else:
                        self.orphan_responses.append(resp_id)
            else:
                errors.append(FrameError("UNKNOWN_FRAME_KIND", "JSON-RPC object missing method/result/error.", text[:80]))
                continue

            frames.append(ParsedFrame(kind=kind, payload=obj, byte_length=len(cleaned), latency_ms=latency))

        return StdioFeedResult(frames=tuple(frames), noise_lines=tuple(noise), errors=tuple(errors))

    def sweep_timeouts(self, now_ms: int) -> List[TimeoutEvent]:
        """Expire all pending requests whose deadline_ms <= now_ms."""
        expired: List[TimeoutEvent] = []
        for req_id in list(self._pending.keys()):
            req = self._pending[req_id]
            if req.deadline_ms <= now_ms:
                del self._pending[req_id]
                expired.append(
                    TimeoutEvent(
                        req_id=req.req_id,
                        method=req.method,
                        sent_at_ms=req.sent_at_ms,
                        deadline_ms=req.deadline_ms,
                        expired_at_ms=now_ms,
                    )
                )
        return expired
