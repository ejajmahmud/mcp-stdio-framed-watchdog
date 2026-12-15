"""CLI entrypoint for mcp-stdio-framed-watchdog."""
import argparse
import json
from typing import List, Optional

from .core import McpStdioWatchdog


def run_demo(max_frame_bytes: int = 4096, timeout_ms: int = 1000) -> dict:
    wd = McpStdioWatchdog(max_frame_bytes=max_frame_bytes, default_timeout_ms=timeout_ms)
    wd.register_request(1, "initialize", sent_at_ms=100)
    wd.register_request(2, "tools/call", sent_at_ms=150)

    chunk1 = b"[server] starting worker...\n{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"protocolVersion\":\"2025-06-18\"}}\n"
    res1 = wd.feed_stdout(chunk1, now_ms=140)
    err_lines = wd.feed_stderr(b"WARN cache cold\n")
    expired = wd.sweep_timeouts(now_ms=1200)

    return {
        "parsed_frames": len(res1.frames),
        "first_latency_ms": res1.frames[0].latency_ms if res1.frames else None,
        "isolated_stdout_noise": list(res1.noise_lines),
        "isolated_stderr": list(err_lines),
        "timed_out_requests": [t.to_jsonrpc_error() for t in expired],
        "pending_remaining": wd.pending_count(),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mcp-stdio-framed-watchdog",
        description="Validate MCP stdio NDJSON frames, isolate noise, and track request deadlines.",
    )
    parser.add_argument("--max-frame-bytes", type=int, default=4096, help="Maximum allowed NDJSON frame size")
    parser.add_argument("--timeout-ms", type=int, default=1000, help="Default JSON-RPC request timeout in ms")
    parser.add_argument("--demo", action="store_true", help="Run built-in stdio framing & deadline watchdog demo")
    args = parser.parse_args(argv)

    print(json.dumps(run_demo(max_frame_bytes=args.max_frame_bytes, timeout_ms=args.timeout_ms), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
