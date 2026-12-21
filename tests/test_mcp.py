"""Contract tests for the read-only MCP adapter.

The tests skip when the optional SDK is not installed.  Once installed, they
exercise the SDK's actual stdio JSON-RPC transport instead of only calling
Python functions.  The fixture store is synthetic and contains no personal
data.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import mcp
except ImportError:  # pragma: no cover
    mcp = None

from cortex.store import Store


@unittest.skipUnless(mcp is not None, "install the optional mcp dependency")
class MCPContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-mcp-")
        self.db = Path(self.tmp.name) / "memory.sqlite3"
        with Store(self.db) as store:
            store.ingest(
                [
                    {
                        "project": "sky",
                        "source": "planner",
                        "thread": "alpha",
                        "key": "one",
                        "role": "user",
                        "at": "2025-01-01T00:00:00Z",
                        "text": "The launch objective is a small local pilot.",
                    },
                    {
                        "project": "sky",
                        "source": "builder",
                        "thread": "alpha",
                        "key": "two",
                        "role": "assistant",
                        "at": "2025-01-01T00:01:00Z",
                        "text": "The pilot keeps citations and a bounded context.",
                    },
                    {
                        "project": "other",
                        "source": "planner",
                        "thread": "x",
                        "key": "three",
                        "role": "user",
                        "at": "2025-01-01T00:02:00Z",
                        "text": "This row must never cross the project boundary.",
                    },
                ]
            )
            hit = store.search("sky", ["planner", "builder"], "pilot", limit=1)["hits"][0]
        self.event_id = hit["event_id"]
        self.revision = hit["revision"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stdio_roundtrip_lists_all_read_tools_and_returns_citations(self) -> None:
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(Path(__file__).parents[1])
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "cortex",
                "--db",
                str(self.db),
                "serve",
                "--project",
                "sky",
                "--source",
                "planner",
                "--source",
                "builder",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
        )
        self.assertIsNotNone(proc.stdin)
        self.assertIsNotNone(proc.stdout)

        def send(request_id: int, method: str, params: dict[str, object] | None = None) -> dict:
            request = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                request["params"] = params
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            while True:
                ready, _, _ = select.select([proc.stdout], [], [], 10)
                self.assertTrue(ready, f"timed out waiting for {method}")
                line = proc.stdout.readline()
                self.assertTrue(line, f"server closed stdout while handling {method}")
                response = json.loads(line)
                if response.get("id") == request_id:
                    return response

        def notify(method: str, params: dict[str, object] | None = None) -> None:
            request = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                request["params"] = params
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()

        try:
            initialize = send(
                1,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            )
            self.assertIn("result", initialize)
            notify("notifications/initialized")
            listed_reply = send(2, "tools/list", {})
            listed = {item["name"] for item in listed_reply["result"]["tools"]}
            self.assertEqual(
                listed, {"cortex_context", "cortex_evidence", "cortex_search", "cortex_status"}
            )

            search_reply = send(
                3,
                "tools/call",
                {"name": "cortex_search", "arguments": {"query": "pilot", "limit": 5}},
            )
            search = json.loads(search_reply["result"]["content"][0]["text"])
            self.assertTrue(search["hits"])
            self.assertIn("event_id", search["hits"][0])

            context_reply = send(
                4,
                "tools/call",
                {"name": "cortex_context", "arguments": {"query": "pilot", "budget": 800}},
            )
            context = json.loads(context_reply["result"]["content"][0]["text"])
            self.assertTrue(context["hits"])

            status_reply = send(5, "tools/call", {"name": "cortex_status", "arguments": {}})
            status = json.loads(status_reply["result"]["content"][0]["text"])
            self.assertEqual(status["project"], "sky")

            evidence_reply = send(
                6,
                "tools/call",
                {
                    "name": "cortex_evidence",
                    "arguments": {"event_id": self.event_id, "revision": self.revision},
                },
            )
            evidence = json.loads(evidence_reply["result"]["content"][0]["text"])
            self.assertEqual(evidence["event_id"], self.event_id)
            self.assertEqual(evidence["revision"], self.revision)

            rejected = send(
                7,
                "tools/call",
                {
                    "name": "cortex_search",
                    "arguments": {"query": "pilot", "source": "outside-scope"},
                },
            )
            self.assertTrue(rejected["result"].get("isError"))
        finally:
            proc.stdin.close()
            try:
                returncode = proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                self.fail("MCP server did not exit after stdin closed")
            stderr = proc.stderr.read()
            # Every line consumed from stdout was parsed as JSON-RPC.  Any
            # trailing output is also protocol-checked before the process ends.
            trailing = proc.stdout.read()
            for line in trailing.splitlines():
                if line.strip():
                    json.loads(line)
            proc.stdout.close()
            proc.stderr.close()
            self.assertEqual(returncode, 0, stderr)


if __name__ == "__main__":
    unittest.main()
