"""MCP Stdio Framed Watchdog: NDJSON framer, noise isolator, and JSON-RPC deadline tracker."""
from .core import (
    FrameError,
    McpStdioWatchdog,
    ParsedFrame,
    StdioFeedResult,
    TimeoutEvent,
)

__version__ = "0.1.0"
__all__ = [
    "FrameError",
    "McpStdioWatchdog",
    "ParsedFrame",
    "StdioFeedResult",
    "TimeoutEvent",
]
