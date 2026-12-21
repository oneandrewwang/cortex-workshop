"""No agent or network needed. Exercise the same boundary a client would call."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex import capture, collector, relay
from cortex.records import encode
from cortex.store import Store

START = "2025-01-01T00:00:00Z"


def turn(key, text, role="user", thread="demo"):
    return dict(thread=thread, role=role, text=text, key=key, at="2025-01-02T12:00:00Z")


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "sample.db"
        self.store = Store(self.db)
        self.addCleanup(self.store.db.close)
        capture.enroll(self.store, "sky", "planner", "generic", START)

    def push(self, *items):
        return capture.capture(self.store, "sky", "planner", "generic", items)

    def read(self):
        return self.store.status("sky", ["planner"])["sources"][0]["current"]

    def test_visibility_retry_and_cross_thread_boundaries(self):
        events = [
            turn("a", "/cortex temporary"),
            turn("b", "forbidden phrase"),
            turn("c", "forbidden reply", "assistant"),
            turn("d", "public note", thread="other"),
            turn("e", "/cortex once\nstill held"),
            turn("f", "forbidden again", "assistant"),
        ]
        self.assertEqual(self.push(*events)["accepted"], 1)
        with Store(self.db) as restarted:
            result = capture.capture(
                restarted,
                "sky",
                "planner",
                "generic",
                [
                    turn("g", "/cortex resume"),
                    turn("h", "allowed now"),
                ],
            )
            self.assertEqual(result["accepted"], 1)
        self.assertEqual(self.push(*events)["retries"], len(events))
        self.assertEqual(self.read(), 2)
        self.assertNotIn(b"forbidden", self.db.read_bytes())

    def test_once_controls_and_sensitive_text_skip_both_sides(self):
        result = self.push(
            turn("a", "/cortex once\nprivate topic"),
            turn("a", "private reply", "assistant"),
            turn("b", "contact example@example.invalid"),
            turn("b", "also private", "assistant"),
            turn("c", "normal text"),
            turn("d", "/cortex typo"),
            turn("e", "private question"),
        )
        self.assertEqual((result["accepted"], result["skipped"]), (1, 6))
        self.assertNotIn(b"private", self.db.read_bytes())
        self.assertNotIn(b"example.invalid", self.db.read_bytes())

    def test_mismatched_enrollment_and_identifier_collision(self):
        self.push(turn("a", "baseline"))
        with self.assertRaises(ValueError):
            self.push(turn("b", "would be rolled back"), turn("a", "changed text"))
        self.assertEqual(self.read(), 1)
        with self.assertRaises(ValueError):
            capture.enroll(self.store, "sky", "planner", "codex")
        with self.assertRaises(ValueError):
            capture.capture(self.store, "garden", "planner", "generic", [])
        with self.assertRaises(ValueError):
            capture.enroll(self.store, "sky", "planner", "generic", START, "skybox")

    def test_forward_cutoff_during_hold(self):
        old = {**turn("a", "/cortex temporary"), "at": "2024-01-01T00:00:00Z"}
        self.push(old, turn("b", "after cutoff"), turn("c", "/cortex resume"), turn("d", "ok"))
        self.assertEqual(self.read(), 1)

    def test_atomic_inbox_replay_and_symlinks(self):
        folder = self.root / "inbox"
        folder.mkdir(mode=0o700)
        capture.enroll(self.store, "sky", "files", "export-jsonl", START)

        def scan():
            return collector.scan(self.store, "sky", "files", "jsonl", folder)

        path = folder / "one.jsonl"
        payload = encode({**turn("a", "exported"), "channels": ["main"]})
        path.write_bytes(payload + b"\n{")
        path.chmod(0o600)
        self.assertEqual(scan()["errors"], 1)
        self.assertEqual(capture.health(self.store, "sky", ["files"])["feeds"][0]["accepted"], 0)
        path.write_bytes(payload)
        self.assertEqual(scan()["accepted"], 1)
        self.assertEqual(scan()["files"], 0)
        (folder / "two.jsonl").symlink_to(path)
        self.assertEqual(scan()["errors"], 1)

    def test_ssh_retry_after_lost_receipt_and_scope_rejection(self):
        capture.enroll(self.store, "sky", "edge", "generic", START, "skybox")
        capture.capture(self.store, "sky", "edge", "generic", [turn("a", "First observation")])
        with Store(self.root / "receiver.db") as remote:
            capture.enroll(remote, "sky", "edge", "receiver", START)
            capture.enroll(remote, "sky", "other", "receiver", START)
            attempts = []

            def loopback(alias, packet):
                self.assertEqual(alias, "skybox")
                with self.assertRaises(ValueError):
                    relay.receive(remote, "sky", "other", io.BytesIO(packet))
                receipt = relay.receive(remote, "sky", "edge", io.BytesIO(packet))
                attempts.append(receipt)
                return {} if len(attempts) == 1 else receipt

            with patch("cortex.relay.send", side_effect=loopback):
                with self.assertRaises(ValueError):
                    relay.deliver(self.store, "sky", "edge")
                self.assertEqual(
                    capture.health(self.store, "sky", ["edge"])["feeds"][0]["pending"], 1
                )
                self.assertEqual(relay.deliver(self.store, "sky", "edge")["acknowledged"], 1)
                self.assertEqual(relay.deliver(self.store, "sky", "edge")["acknowledged"], 0)
            self.assertEqual(attempts[0], attempts[1])
            self.assertEqual(remote.status("sky", ["edge"])["sources"][0]["current"], 1)

    def test_queued_item_withdrawn_before_delivery_is_never_transmitted(self):
        capture.enroll(self.store, "sky", "edge", "generic", START, "skybox")
        capture.capture(self.store, "sky", "edge", "generic", [turn("a", "withdrawn note")])
        row = self.store.search("sky", ["edge"], "note")["hits"][0]
        self.store.withdraw(row["event_id"], row["revision"])
        with patch("cortex.relay.send") as send:
            self.assertEqual(relay.deliver(self.store, "sky", "edge")["cancelled"], 1)
            send.assert_not_called()

    def test_audit_detects_unindexed_history(self):
        from cortex.operations import audit

        self.push(turn("a", "first recorded observation"))
        self.assertEqual(audit(self.store)["current"], 1)
        with self.store.db:
            self.store.db.execute("DELETE FROM words")
        with self.assertRaises(ValueError):
            audit(self.store)

    def test_saved_recipes_keep_shell_arguments_separate(self):
        import shlex

        from cortex.recipes import EVENTS, recipe

        path = self.root / "my lab" / "sky.db"
        for adapter in EVENTS:
            raw = recipe(path, "sky", "notes", adapter)
            events = raw.get("hooks") or raw["cortex-workshop"]
            self.assertEqual(tuple(events), EVENTS[adapter])
            for event in events.values():
                command = event[0].get("hooks", event)[0]["command"]
                self.assertEqual(shlex.split(command)[1:], [str(path), "sky", "notes", adapter])

    def test_actual_hook_command_is_quiet_and_never_logs_stdin(self):
        cmd = [sys.executable, "-m", "cortex", "--db", str(self.db)]
        flags = ["--project", "sky", "--source", "coding", "--adapter", "codex"]
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "opaque-session",
            "turn_id": "abc",
            "prompt": "inspect the dome",
            "cwd": "untrusted-path",
            "source": "not-enrolled",
            "transcript_path": "never-open-this",
        }

        def callback(data):
            return subprocess.run(
                [*cmd, "hook", *flags], input=data, capture_output=True, timeout=10
            )

        denied = callback(encode(payload))
        self.assertNotEqual(denied.returncode, 0)
        self.assertNotIn(b"inspect the dome", denied.stderr)
        subprocess.run([*cmd, "enroll", *flags], check=True, capture_output=True)
        for _ in range(2):
            result = callback(encode(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {})
            self.assertEqual(result.stderr, b"")
        report = capture.health(self.store, "sky", ["coding"])["feeds"][0]
        self.assertEqual((report["accepted"], report["retries"]), (1, 1))
        for value in (b"opaque-session", b"never-open-this", b"untrusted-path", b"not-enrolled"):
            self.assertNotIn(value, self.db.read_bytes())
        malformed = callback(b'{"prompt":"private text"')
        self.assertNotIn(b"private text", malformed.stderr)
        self.assertNotEqual(malformed.returncode, 0)
