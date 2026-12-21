"""Synthetic MCP coverage for optional history, Muse, and selected-thread tools."""

from __future__ import annotations

import io
import json
import os
import select
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cortex import capture, host_hook
from cortex.history import Archive, import_file
from cortex.records import identify
from cortex.store import Store

try:
    import mcp
except ImportError:  # pragma: no cover
    mcp = None


def row(source: str, key: str, text: str, thread: str = "dome") -> dict[str, str]:
    return {
        "project": "sky",
        "source": source,
        "thread": thread,
        "key": key,
        "role": "assistant",
        "at": "2025-01-01T00:00:00Z",
        "text": text,
    }


@unittest.skipUnless(mcp is not None, "install the optional mcp dependency")
class ReaderToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cortex-readers-")
        root = Path(self.tmp.name)
        self.db = root / "current.sqlite3"
        self.archive = root / "history.sqlite3"
        self.planner = row("planner", "decision", "The dome uses a rain sensor.")
        self.muse = row(
            "muse", "note", "The dome note repeats the rain sensor decision.", "muse-thread"
        )
        with Store(self.db) as store:
            store.ingest([self.planner, self.muse])
        with Archive(self.archive) as archive:
            archive.import_records(
                [self.planner, self.muse],
                input_bytes=b"synthetic",
                source_location="fixture",
                format_name="records",
            )
        self.event_id, self.revision = identify(self.planner)
        self.muse_event, self.muse_revision = identify(self.muse)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def start(self, sources: list[str], *, selected_thread: str | None = None):
        args = [
            sys.executable,
            "-m",
            "cortex",
            "--db",
            str(self.db),
            "--archive",
            str(self.archive),
            "serve",
            "--project",
            "sky",
        ]
        for source in sources:
            args.extend(["--source", source])
        if selected_thread is not None:
            args.extend(["--selected-thread", selected_thread])
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).parents[1])
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

        def send(request_id: int, method: str, params: dict[str, object] | None = None) -> dict:
            request: dict[str, object] = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                request["params"] = params
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            while True:
                ready, _, _ = select.select([proc.stdout], [], [], 10)
                self.assertTrue(ready, method)
                response = json.loads(proc.stdout.readline())
                if response.get("id") == request_id:
                    return response

        def notify(method: str, params: dict[str, object] | None = None) -> None:
            request: dict[str, object] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                request["params"] = params
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()

        def call(request_id: int, name: str, arguments: dict[str, object]) -> dict:
            reply = send(request_id, "tools/call", {"name": name, "arguments": arguments})
            self.assertFalse(reply.get("result", {}).get("isError", False), reply)
            return json.loads(reply["result"]["content"][0]["text"])

        send(
            1,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        )
        notify("notifications/initialized")
        return proc, send, call

    def stop(self, proc) -> None:
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=20), 0, proc.stderr.read())
        proc.stdout.close()
        proc.stderr.close()

    def test_one_time_export_then_codex_keeps_history_opt_in(self) -> None:
        # Both stores describe the same workbench. The reader must respect
        # the boundary even if the source and project names are identical.
        review = self.db.parent / "reviewed.json"
        old = {"id": "observatory", "current_node": "answer", "mapping": {}}
        for node, parent, role, text in [
            ("question", None, "user", "Which prototype?"),
            ("answer", "question", "assistant", "The brass prototype."),
        ]:
            old["mapping"][node] = {
                "parent": parent,
                "message": {
                    "author": {"role": role},
                    "create_time": 1735689600,
                    "content": {"content_type": "text", "parts": [text]},
                },
            }
        review.write_text(json.dumps([old]), encoding="utf-8")
        for added in (2, 0):
            result = import_file(
                self.archive,
                review,
                project="sky",
                source="workbench",
                format_name="chatgpt",
                location="chatgpt-export",
            )
            self.assertEqual((result["added"], result["duplicates"]), (added, 2 - added))

        with Store(self.db) as store:
            capture.enroll(store, "sky", "workbench", "codex")
        for event in [
            dict(hook_event_name="UserPromptSubmit", prompt="Which sensor now?"),
            dict(hook_event_name="Stop", last_assistant_message="Use infrared."),
        ]:
            body = json.dumps(dict(session_id="fresh", turn_id="one", **event)).encode()
            self.assertTrue(host_hook.run(self.db, "sky", "workbench", "codex", io.BytesIO(body)))

        proc, _, call = self.start(["workbench"])
        try:
            self.assertFalse(call(2, "cortex_search", {"query": "brass"})["hits"])
            for i, (word, role) in enumerate([("sensor", "user"), ("infrared", "assistant")]):
                (hit,) = call(i + 3, "cortex_search", {"query": word})["hits"]
                self.assertEqual(hit["role"], role)
            history = {"include_history": True}
            self.assertFalse(call(5, "cortex_history", dict(query="infrared", **history))["hits"])
            (archived,) = call(6, "cortex_history", dict(query="brass", **history))["hits"]
            self.assertEqual(archived["provenance"]["source_location"], "chatgpt-export")
            exact = call(
                7,
                "cortex_history_evidence",
                dict(event_id=archived["event_id"], revision=archived["revision"], **history),
            )
            self.assertEqual(exact["text"], "The brass prototype.")
        finally:
            self.stop(proc)

    def test_history_and_muse_tools_are_opt_in_and_scoped(self) -> None:
        proc, send, call = self.start(["planner", "muse"])
        try:
            names = {tool["name"] for tool in send(2, "tools/list", {})["result"]["tools"]}
            self.assertEqual(
                names,
                {
                    "cortex_status",
                    "cortex_search",
                    "cortex_context",
                    "cortex_evidence",
                    "cortex_history",
                    "cortex_history_evidence",
                    "cortex_muse_history",
                    "cortex_muse_history_evidence",
                },
            )
            self.assertEqual(call(3, "cortex_status", {})["project"], "sky")
            self.assertTrue(call(4, "cortex_search", {"query": "rain"})["hits"])
            self.assertTrue(call(5, "cortex_context", {"query": "rain"})["hits"])
            self.assertEqual(
                call(6, "cortex_evidence", {"event_id": self.event_id, "revision": self.revision})[
                    "key"
                ],
                "decision",
            )
            self.assertTrue(
                call(7, "cortex_history", {"query": "rain", "include_history": True})["hits"]
            )
            history_hit = call(8, "cortex_history", {"query": "rain", "include_history": True})[
                "hits"
            ][0]
            self.assertEqual(
                call(
                    9,
                    "cortex_history_evidence",
                    {
                        "event_id": history_hit["event_id"],
                        "revision": history_hit["revision"],
                        "include_history": True,
                        "offset": 0,
                        "limit": 8,
                    },
                )["text_total"],
                len(history_hit["text"]),
            )
            self.assertTrue(
                call(10, "cortex_muse_history", {"query": "rain", "include_history": True})["hits"]
            )
            self.assertEqual(
                call(
                    11,
                    "cortex_muse_history_evidence",
                    {
                        "event_id": self.muse_event,
                        "revision": self.muse_revision,
                        "include_history": True,
                    },
                )["key"],
                "note",
            )
            denied = send(
                12, "tools/call", {"name": "cortex_history", "arguments": {"query": "rain"}}
            )
            self.assertTrue(denied["result"].get("isError"))
        finally:
            self.stop(proc)

    def test_current_fallback_is_opt_in_and_never_drops_filters(self):
        with Store(self.db) as store:
            store.ingest(
                [
                    row("planner", "new", "Starlight aperture"),
                    row("muse", "new", "Starlight forbidden"),
                ]
            )
        proc, _, call = self.start(["planner", "muse"])
        try:
            args = dict(include_history=True, source="planner", query="starlight")
            self.assertEqual(call(2, "cortex_history", args)["hits"], [])
            args["fallback_current"] = True
            result = call(3, "cortex_history", args)
            self.assertEqual(result["origin"], "current")
            self.assertEqual([hit["source"] for hit in result["hits"]], ["planner"])
            self.assertEqual(call(4, "cortex_history", dict(args, role="assistant"))["hits"], [])
            self.assertEqual(
                call(5, "cortex_history", dict(args, mode="personal"))["status"], "withheld"
            )
        finally:
            self.stop(proc)

    def test_selected_tools_are_single_source_and_thread_bound(self) -> None:
        with Store(self.db) as store:
            store.ingest(
                [
                    {
                        **row(
                            "planner",
                            f"decoy-{index}",
                            "rain decoy unrelated to the selected thread",
                            "other",
                        ),
                        "at": f"2025-01-02T00:{index:02d}:00Z",
                    }
                    for index in range(60)
                ]
            )
            store.ingest(
                [
                    row("planner", "adjacent", "Close the shutter"),
                    row("muse", "adjacent", "Other source"),
                ]
            )
        proc, send, call = self.start(["planner"], selected_thread="dome")
        try:
            names = {tool["name"] for tool in send(2, "tools/list", {})["result"]["tools"]}
            self.assertEqual(
                names,
                {
                    "cortex_status",
                    "cortex_search",
                    "cortex_context",
                    "cortex_evidence",
                    "cortex_history",
                    "cortex_history_evidence",
                    "cortex_selected_search",
                    "cortex_selected_evidence",
                },
            )
            self.assertEqual(
                call(3, "cortex_selected_search", {"query": "rain"})["hits"][0]["thread"], "dome"
            )
            self.assertEqual(
                call(
                    4,
                    "cortex_selected_evidence",
                    {"event_id": self.event_id, "revision": self.revision, "offset": 0, "limit": 5},
                )["text_total"],
                len(self.planner["text"]),
            )
            close = call(
                5,
                "cortex_selected_evidence",
                {"event_id": self.event_id, "revision": self.revision, "nearby": 2},
            )
            self.assertEqual([item["text"] for item in close["nearby"]], ["Close the shutter"])
        finally:
            self.stop(proc)

    def test_selected_thread_requires_one_source(self) -> None:
        with self.assertRaisesRegex(ValueError, "exactly one"):
            from cortex.mcp_server import create_server

            create_server(self.db, "sky", ["planner", "muse"], selected_thread="dome")


class DeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_deadline_does_not_reopen_slot_while_worker_is_running(self):
        import threading

        from cortex.mcp_server import _archive_read

        slots = threading.BoundedSemaphore(1)
        release = threading.Event()
        try:
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                await _archive_read(slots, release.wait, 3, deadline=0.01)
            with self.assertRaisesRegex(RuntimeError, "busy"):
                await _archive_read(slots, lambda: None)
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
