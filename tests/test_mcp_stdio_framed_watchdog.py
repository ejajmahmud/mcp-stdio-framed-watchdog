"""Unit tests for mcp_stdio_framed_watchdog."""
import io
import json
import unittest
from contextlib import redirect_stdout

from mcp_stdio_framed_watchdog import McpStdioWatchdog
from mcp_stdio_framed_watchdog.cli import main


class TestMcpStdioFramedWatchdog(unittest.TestCase):
    def test_partial_chunks_noise_isolation_and_latency(self) -> None:
        wd = McpStdioWatchdog(max_frame_bytes=1024, default_timeout_ms=500)
        wd.register_request("req-1", "resources/list", sent_at_ms=100)

        r1 = wd.feed_stdout(b"banner line\n{\"jsonrpc\":\"2.0\",\"id\":\"req-1\",", now_ms=120)
        self.assertEqual(r1.noise_lines, ("banner line",))
        self.assertEqual(len(r1.frames), 0)

        r2 = wd.feed_stdout(b"\"result\":{\"resources\":[]}}\n", now_ms=145)
        self.assertEqual(len(r2.frames), 1)
        self.assertEqual(r2.frames[0].kind, "response")
        self.assertEqual(r2.frames[0].latency_ms, 45)
        self.assertEqual(wd.pending_count(), 0)

    def test_oversized_frame_malformed_json_and_timeout_sweep(self) -> None:
        wd = McpStdioWatchdog(max_frame_bytes=40, default_timeout_ms=200)
        wd.register_request(9, "tools/call", sent_at_ms=1000)

        big = b"{\"jsonrpc\":\"2.0\",\"method\":\"ping\",\"x\":\"" + b"a" * 60 + b"\"}\n"
        res_big = wd.feed_stdout(big, now_ms=1010)
        self.assertEqual(res_big.errors[0].code, "FRAME_TOO_LARGE")

        # Next normal frame resynchronizes cleanly
        res_ok = wd.feed_stdout(b"{\"jsonrpc\":\"2.0\",\"method\":\"ping\"}\n{bad-json}\n", now_ms=1020)
        self.assertEqual(len(res_ok.frames), 1)
        self.assertEqual(res_ok.errors[0].code, "MALFORMED_JSON")

        timeouts = wd.sweep_timeouts(now_ms=1250)
        self.assertEqual(len(timeouts), 1)
        self.assertEqual(timeouts[0].to_jsonrpc_error()["error"]["code"], -32001)

    def test_cli_demo(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--demo"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["parsed_frames"], 1)
        self.assertEqual(len(data["timed_out_requests"]), 1)


if __name__ == "__main__":
    unittest.main()
