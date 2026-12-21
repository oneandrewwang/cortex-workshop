"""No agent or network needed. Exercise the same boundary a client would call."""

import io
import json
import sqlite3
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


def said(text, role="user", thread="demo"):
    """A callback from a client without message IDs or timestamps."""
    return dict(thread=thread, role=role, text=text, key=None, at=None)


def clock(minute, second=0):
    return patch("cortex.capture.now", return_value=f"2025-01-02T12:{minute:02d}:{second:02d}Z")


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

    def test_long_final_answer_reassembles_through_the_cli(self):
        capture.enroll(self.store, "sky", "writer", "codex", START)
        text = "rain 水 🌧 " * 2500 + "spectrograph adjustment"
        payload = dict(
            hook_event_name="Stop",
            turn_id="complete",
            session_id="sky",
            last_assistant_message=text,
        )
        collector.hook(self.store, "sky", "writer", "codex", io.BytesIO(encode(payload)))
        hit = self.store.context("sky", ["writer"], "spectrograph", 1200)["hits"][0]
        self.assertIn("spectrograph", hit["text"])
        self.assertEqual(hit["text_total"], len(text))
        args = [
            sys.executable,
            "-m",
            "cortex",
            "--db",
            str(self.db),
            "evidence",
            hit["event_id"],
            hit["revision"],
            "--project",
            "sky",
            "--source",
            "writer",
        ]
        joined = ""
        for _ in range(4):
            page = json.loads(subprocess.check_output(args))
            self.assertEqual(page["text_offset"], len(joined))
            self.assertLessEqual(len(page["text"]), 8192)
            joined += page["text"]
            if page["next_offset"] is None:
                break
            args = [*args[:12], "--offset", str(page["next_offset"])]
        self.assertEqual(joined, text)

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
                with Store(self.db) as concurrent:
                    with self.assertRaisesRegex(ValueError, "already in progress"):
                        relay.deliver(concurrent, "sky", "edge")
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

    def test_inspect_and_cancel_only_an_exact_stalled_head(self):
        capture.enroll(self.store, "sky", "edge", "generic", START, "skybox")
        turns = [turn("first", "earliest"), turn("second", "later")]
        capture.capture(self.store, "sky", "edge", "generic", turns)
        cmd = [
            sys.executable,
            "-m",
            "cortex",
            "--db",
            str(self.db),
            "deliver",
            "--project",
            "sky",
            "--source",
            "edge",
        ]
        with patch("cortex.relay.send", side_effect=ValueError):
            with self.assertRaises(ValueError):
                relay.deliver(self.store, "sky", "edge")
        row = json.loads(subprocess.check_output([*cmd, "--inspect"]))["pending_head"]
        self.assertEqual(set(row), {"event_id", "revision", "received"})
        exact = (row["event_id"], row["revision"])
        with patch("cortex.relay.send") as send:
            with self.assertRaises(ValueError):
                relay.deliver(self.store, "sky", "edge", cancel_head=(exact[0], "wrong"))
            self.assertEqual(relay.head(self.store, "sky", "edge"), row)
            result = subprocess.check_output([*cmd, "--cancel-head", *exact])
            self.assertEqual(json.loads(result), {"cancelled": 1, "acknowledged": 0})
            with self.assertRaises(ValueError):
                relay.deliver(self.store, "sky", "edge", cancel_head=exact)
            send.assert_not_called()
        self.assertTrue(self.store.evidence("sky", ["edge"], *exact)["current"])
        following = relay.head(self.store, "sky", "edge")
        self.assertNotEqual(following["event_id"], exact[0])
        with patch(
            "cortex.relay.send", return_value={k: following[k] for k in ("event_id", "revision")}
        ):
            self.assertEqual(relay.deliver(self.store, "sky", "edge")["acknowledged"], 1)
        self.assertIsNone(relay.head(self.store, "sky", "edge"))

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


class CallbackTests(unittest.TestCase):
    """Claude, Gemini and Antigravity callbacks carry no message ID."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "sample.db"
        self.store = Store(self.db)
        self.addCleanup(self.store.db.close)
        capture.enroll(self.store, "sky", "chat", "claude", START)

    def push(self, minute, *items, second=0):
        with clock(minute, second):
            return capture.capture(self.store, "sky", "chat", "claude", items)

    def texts(self):
        rows = self.store.db.execute("SELECT text FROM revisions ORDER BY id").fetchall()
        return [row[0] for row in rows]

    def hook(self, minute, prompt=None, reply=None, thread="session"):
        if prompt is not None:
            payload = {"hook_event_name": "UserPromptSubmit", "prompt": prompt}
        else:
            payload = {"hook_event_name": "Stop", "last_assistant_message": reply}
        payload["session_id"] = thread
        with clock(minute):
            return collector.hook(self.store, "sky", "chat", "claude", io.BytesIO(encode(payload)))

    def state(self):
        row = self.store.db.execute("SELECT * FROM feed_state WHERE source='chat'").fetchone()
        return dict(row) if row else None

    def test_repeated_utterances_are_separate_messages(self):
        self.push(0, said("yes"))
        self.push(0, said("Done.", "assistant"), second=20)
        self.push(0, said("yes"), second=40)
        self.assertEqual(self.texts(), ["yes", "Done.", "yes"])

    def test_immediate_same_role_replay_is_collapsed_only_inside_the_window(self):
        self.assertEqual(self.push(0, said("yes"))["accepted"], 1)
        self.assertEqual(self.push(1, said("yes"))["retries"], 1)
        self.assertEqual(self.push(2, said("yes"), second=1)["accepted"], 1)
        # The same text in another thread or role is never a replay.
        result = self.push(2, said("yes", thread="other"), said("yes", "assistant"), second=2)
        self.assertEqual(result["accepted"], 2)
        self.assertEqual(len(self.texts()), 4)

    def test_native_ids_stay_idempotent_beyond_the_window(self):
        capture.enroll(self.store, "sky", "ids", "generic", START)
        for minute in (0, 30):
            with clock(minute):
                result = capture.capture(self.store, "sky", "ids", "generic", [turn("a", "same")])
        self.assertEqual((result["accepted"], result["retries"]), (0, 1))

    def test_delayed_replay_after_resume_never_revives_hidden_text(self):
        self.push(0, said("/cortex temporary"), said("forbidden plan"))
        self.push(1, said("forbidden answer", "assistant"), said("/cortex resume"))
        self.push(9, said("forbidden plan"), said("forbidden answer", "assistant"))
        self.push(9, said("allowed now"), second=30)
        self.assertEqual(self.texts(), ["allowed now"])
        self.assertNotIn(b"forbidden", self.db.read_bytes())

    def test_replay_of_a_once_message_rearms_the_reply_hold(self):
        self.push(0, said("/cortex once"), said("forbidden question"))
        self.push(0, said("forbidden reply", "assistant"), second=30)
        self.push(5, said("forbidden question"), said("forbidden reply", "assistant"))
        self.push(5, said("fine"), second=30)
        self.assertEqual(self.texts(), ["fine"])
        self.assertNotIn(b"forbidden", self.db.read_bytes())

    def test_control_replays_are_collapsed_and_commands_stay_ordered(self):
        self.push(0, said("/cortex temporary"))
        self.assertEqual(self.push(0, said("/cortex temporary"), second=5)["retries"], 1)
        self.push(0, said("hidden note"), second=10)
        self.push(1, said("/cortex resume"), said("visible note"))
        self.assertEqual(self.texts(), ["visible note"])

    def test_operational_tables_hold_only_opaque_fingerprints(self):
        self.push(0, said("/cortex temporary"), said("forbidden words"))
        for table in ("callbacks", "suppressed", "deliveries", "privacy"):
            for row in self.store.db.execute(f"SELECT * FROM {table}").fetchall():
                for value in tuple(row):
                    self.assertNotIn("forbidden", str(value))
        self.assertNotIn(b"forbidden", self.db.read_bytes())

    def test_v03_database_gains_tables_and_honors_old_content_receipts(self):
        db = self.store.db
        thread = capture.digest(["sky", "chat", "demo"])

        def legacy(text, disposition, role="user"):
            key = capture.digest([thread, role, ["content", capture.digest(text)]])
            db.execute(
                "INSERT INTO deliveries VALUES (?,?,?,?,?,?,?,?)",
                (
                    capture.digest(["sky", "chat", thread, key]),
                    "sky",
                    "chat",
                    capture.digest([text, None]),
                    disposition,
                    None,
                    START,
                    0,
                ),
            )

        with db:
            for table in ("callbacks", "suppressed", "feed_state"):
                db.execute(f"DROP TABLE {table}")
            legacy("old hidden", "skipped")
            legacy("old visible", "accepted")
        self.assertEqual(self.push(0, said("old visible"))["retries"], 1)
        self.assertEqual(self.push(9, said("old hidden"))["skipped"], 1)
        self.assertEqual(self.push(9, said("old visible"), second=30)["accepted"], 1)
        self.assertEqual(self.texts(), ["old visible"])

    def test_failed_hook_keeps_hold_and_suppression_with_fixed_reason(self):
        self.hook(0, prompt="ordinary start")
        boom = sqlite3.OperationalError("database is locked: forbidden detail")
        with patch("cortex.collector.capture", side_effect=boom):
            with self.assertRaises(sqlite3.OperationalError):
                self.hook(1, prompt="/cortex temporary")
        self.assertEqual(self.state()["reason"], "error")
        self.assertEqual(self.state()["failing"], 1)
        self.hook(2, prompt="forbidden while held")
        self.assertEqual(self.state()["failing"], 0)
        with patch("cortex.collector.capture", side_effect=boom):
            with self.assertRaises(sqlite3.OperationalError):
                self.hook(3, prompt="forbidden unsent")
        self.hook(4, prompt="/cortex resume")
        self.hook(9, prompt="forbidden unsent")
        self.hook(9, reply="visible reply")
        self.assertEqual(self.texts(), ["ordinary start", "visible reply"])
        self.assertNotIn(b"forbidden", self.db.read_bytes())

    def test_failed_hook_never_relaxes_a_hold(self):
        self.hook(0, prompt="/cortex temporary")
        with patch("cortex.collector.capture", side_effect=sqlite3.OperationalError("x")):
            with self.assertRaises(sqlite3.OperationalError):
                self.hook(1, prompt="/cortex resume")
        mode = self.store.db.execute("SELECT mode FROM privacy").fetchone()[0]
        self.assertEqual(mode, "hold")

    def test_hook_reasons_are_codes_and_unenrolled_sources_stay_untouched(self):
        for data, reason in ((b'{"prompt":"forbidden', "malformed"), (b"[]", "malformed")):
            with self.assertRaises(ValueError):
                collector.hook(self.store, "sky", "chat", "claude", io.BytesIO(data))
            self.assertEqual(self.state()["reason"], reason)
        with patch("cortex.collector.MAX_HOOK", 4):
            with self.assertRaises(ValueError):
                collector.hook(self.store, "sky", "chat", "claude", io.BytesIO(b"{}   "))
        self.assertEqual((self.state()["reason"], self.state()["failures"]), ("oversize", 3))
        with self.assertRaises(ValueError):
            collector.hook(self.store, "sky", "nobody", "claude", io.BytesIO(b"{}"))
        self.assertIsNone(
            self.store.db.execute("SELECT 1 FROM feed_state WHERE source='nobody'").fetchone()
        )
        self.assertNotIn(b"forbidden", self.db.read_bytes())

    def test_export_scan_failure_is_recorded_and_cleared(self):
        folder = self.root / "inbox"
        folder.mkdir(mode=0o700)
        capture.enroll(self.store, "sky", "files", "export-jsonl", START)
        path = folder / "secret-name.jsonl"
        path.write_bytes(b"{")
        path.chmod(0o600)
        self.assertEqual(collector.scan(self.store, "sky", "files", "jsonl", folder)["errors"], 1)
        row = self.store.db.execute("SELECT * FROM feed_state WHERE source='files'").fetchone()
        self.assertEqual((row["failing"], row["stage"], row["reason"]), (1, "export", "malformed"))
        self.assertNotIn("secret-name", str(tuple(row)))
        path.write_bytes(encode({**turn("a", "exported"), "channels": ["main"]}))
        self.assertEqual(collector.scan(self.store, "sky", "files", "jsonl", folder)["errors"], 0)
        row = self.store.db.execute("SELECT * FROM feed_state WHERE source='files'").fetchone()
        self.assertEqual((row["failing"], row["failures"]), (0, 1))

    def test_hook_limit_fits_a_four_megabyte_escaped_message(self):
        self.assertGreaterEqual(collector.MAX_HOOK, 26 * 1024 * 1024)
