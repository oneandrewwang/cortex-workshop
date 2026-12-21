"""Synthetic transcripts only. No agent, host, network or real log is involved."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cortex import capture, collector, delta
from cortex.store import Store

START = "2025-01-01T00:00:00Z"
CONV = "garden-example"


def line(value):
    return json.dumps(value).encode() + b"\n"


def response(step, text, **extra):
    record = dict(
        type="PLANNER_RESPONSE",
        source="MODEL",
        status="DONE",
        step_index=step,
        created_at="2025-01-02T12:00:00Z",
        content=text,
    )
    record.update(extra)
    return record


def user(step, text):
    return dict(type="USER_INPUT", source="USER", step_index=step, content={"text": text})


def tool(step):
    return dict(type="TOOL_CALL", source="MODEL", step_index=step, args={"cmd": "ls"})


class DeltaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "brain.db"
        self.store = Store(self.db)
        self.addCleanup(self.store.db.close)
        capture.enroll(self.store, "sky", "agy", "antigravity", START)
        self.file = self.root / "conversation.jsonl"
        self.file.write_bytes(b"")
        self.file.chmod(0o600)

    def append(self, *records, raw=b""):
        with open(self.file, "ab") as stream:
            stream.write(b"".join(line(r) for r in records) + raw)

    def pin(self, path=None, conv=CONV):
        return delta.pin(self.store, "sky", "agy", path or self.file, conv)

    def stop(self, path=None, conv=CONV):
        return delta.stop(self.store, "sky", "agy", path or self.file, conv)

    def texts(self):
        rows = self.store.db.execute("SELECT role, text, thread FROM revisions ORDER BY id")
        return [(r["role"], r["text"], r["thread"]) for r in rows]

    def prompt(self, text):
        payload = {"hookEventName": "PreInvocation", "conversationId": CONV, "lastUserInput": text}
        stream = io.BytesIO(json.dumps(payload).encode())
        collector.hook(self.store, "sky", "agy", "antigravity", stream)

    def test_prompt_and_final_response_share_one_thread(self):
        self.append(response(0, "before enrollment of this turn"))
        self.pin()
        self.prompt("Plan the garden")
        self.append(user(1, "Plan the garden"), response(2, "Plant tomatoes first."))
        result = self.stop()
        self.assertEqual((result["accepted"], result["records"], result["held"]), (1, 2, False))
        rows = self.texts()
        self.assertEqual(
            [r[:2] for r in rows],
            [("user", "Plan the garden"), ("assistant", "Plant tomatoes first.")],
        )
        self.assertEqual(rows[0][2], rows[1][2])
        self.assertEqual(rows[0][2], capture.digest(["sky", "agy", CONV]))
        self.assertNotIn(b"before enrollment", self.db.read_bytes())
        self.assertNotIn(str(self.file).encode(), self.db.read_bytes())
        # A second stop sees no new delta.
        self.assertEqual(self.stop()["accepted"], 0)

    def test_retry_after_lost_pin_update_is_idempotent(self):
        self.pin()
        self.append(response(3, "Water at dawn."))
        with patch("cortex.delta._write", side_effect=OSError("lost")):
            with self.assertRaises(OSError):
                self.stop()
        result = self.stop()
        self.assertEqual((result["accepted"], result["retries"]), (0, 1))
        self.assertEqual(len(self.texts()), 1)
        # The same step reappearing later is ambiguous, never a new event.
        self.pin()
        self.append(response(3, "Water at dusk."))
        self.assertEqual(self.stop()["skipped"], 1)
        self.assertNotIn(b"dusk", self.db.read_bytes())

    def test_only_the_last_complete_record_counts_as_final(self):
        cases = [
            [response(1, "draft"), tool(2)],
            [response(1, "first"), response(2, "second", thinking="hidden")],
            [response(1, "nested", content=None) | {"content": {"text": "x"}}],
            [response(1, "pending", status="RUNNING")],
            [response(1, "user said", source="USER")],
            [response(2, "twice"), response(2, "again")],
            [response(3, "back"), response(1, "out of order")],
            [response(1, "local time", created_at="2025-01-02T12:00:00+02:00")],
            [response(1, "bool step") | {"step_index": True}],
            [["PLANNER_RESPONSE"], response(1, "after a list")],
            [response(1, "x" * (delta.MAX_TEXT + 1))],
        ]
        for records in cases:
            with self.subTest(case=cases.index(records)):
                self.pin()
                self.append(*records)
                self.assertEqual(self.stop()["accepted"], 0)
        self.assertEqual(self.texts(), [])
        self.pin()
        self.append(tool(9), response(10, "Final answer."))
        self.assertEqual(self.stop()["accepted"], 1)
        self.pin()
        self.append(response(4, "Older step"))
        self.assertEqual((self.stop()["accepted"]), 0)
        self.assertNotIn(b"hidden", self.db.read_bytes())

    def test_partial_line_is_held_and_pin_refuses_it(self):
        self.pin()
        tail = line(response(1, "Complete later."))
        self.append(raw=tail[:10])
        result = self.stop()
        self.assertEqual((result["accepted"], result["held"]), (0, True))
        with self.assertRaises(ValueError):
            self.pin()
        self.append(raw=tail[10:])
        self.assertEqual(self.stop()["accepted"], 1)

    def test_replaced_shortened_rewritten_and_invalid_lines(self):
        self.append(user(0, "seed"))
        self.pin()
        # Rewriting history in place keeps the inode and the size.
        original = self.file.read_bytes()
        self.file.write_bytes(original.replace(b"seed", b"SEED"))
        with self.assertRaisesRegex(ValueError, "history changed"):
            self.stop()
        self.file.write_bytes(original[:-3] + b"\n")
        with self.assertRaisesRegex(ValueError, "shortened"):
            self.stop()
        replacement = self.root / "new.jsonl"
        replacement.write_bytes(original + line(response(1, "swapped")))
        replacement.chmod(0o600)
        os.replace(replacement, self.file)
        for action in (self.stop, self.pin):
            with self.assertRaisesRegex(ValueError, "replaced"):
                action()
        self.assertNotIn(b"swapped", self.db.read_bytes())

    def test_invalid_json_does_not_advance(self):
        self.pin()
        self.append(raw=b"{not json\n")
        with self.assertRaisesRegex(ValueError, "invalid UTF-8 JSON"):
            self.stop()
        with self.assertRaisesRegex(ValueError, "invalid UTF-8 JSON"):
            self.stop()

    def test_file_safety_and_cross_thread_rejection(self):
        link = self.root / "link.jsonl"
        link.symlink_to(self.file)
        hidden = self.root / ".hidden.jsonl"
        hidden.write_bytes(b"")
        hidden.chmod(0o600)
        shared = self.root / "shared.jsonl"
        shared.write_bytes(b"")
        shared.chmod(0o644)
        other = self.root / "other.txt"
        other.write_bytes(b"")
        other.chmod(0o600)
        for path in (link, hidden, shared, other, self.root):
            with self.subTest(path=path.name), self.assertRaises((ValueError, OSError)):
                self.pin(path)
        self.pin()
        with self.assertRaisesRegex(ValueError, "another conversation"):
            self.pin(conv="second-conversation")
        twin = self.root / "twin.jsonl"
        os.link(self.file, twin)
        with self.assertRaises(ValueError):
            self.stop()
        os.unlink(twin)
        for bad in ("../x", "a/b", "", "a.b", " x"):
            with self.subTest(conversation=bad), self.assertRaises(ValueError):
                self.pin(conv=bad)

    def test_privacy_cutoff_and_enrollment_are_honored(self):
        self.pin()
        self.prompt("/cortex once\nprivate question")
        self.append(response(1, "private reply"))
        self.assertEqual(self.stop()["skipped"], 1)
        self.pin()
        self.append(response(2, "too old", created_at="2024-06-01T00:00:00Z"))
        self.assertEqual(self.stop()["skipped"], 1)
        self.pin()
        self.append(response(3, "Fractional time ok.", created_at="2025-03-01T08:09:10.123Z"))
        self.assertEqual(self.stop()["accepted"], 1)
        self.assertNotIn(b"private", self.db.read_bytes())
        self.assertNotIn(b"too old", self.db.read_bytes())
        capture.enroll(self.store, "sky", "codex", "codex", START)
        with self.assertRaises(ValueError):
            delta.pin(self.store, "sky", "codex", self.file, "other-thread")
        with self.assertRaises(ValueError):
            delta.pin(self.store, "sky", "missing", self.file, "other-thread")
        with self.assertRaisesRegex(ValueError, "not pinned"):
            self.stop(conv="never-pinned")

    def test_stored_state_is_checked(self):
        self.pin()
        row_id = delta.pin_id("sky", "agy", CONV)
        raw = self.store.db.execute(
            "SELECT state FROM delta_pins WHERE id=?", (row_id,)
        ).fetchone()[0]
        state = json.loads(raw)
        for bad in ({**state, "path": "x"}, {**state, "id": "0" * 64}, {**state, "offset": -1}):
            with self.store.db:
                self.store.db.execute(
                    "UPDATE delta_pins SET state=? WHERE id=?", (json.dumps(bad), row_id)
                )
            with self.subTest(bad=sorted(bad)), self.assertRaisesRegex(ValueError, "corrupt"):
                self.stop()

    def test_command_line_ignores_stdin_and_keeps_output_private(self):
        argv = [
            "--db",
            str(self.db),
            "--project",
            "sky",
            "--source",
            "agy",
            "--file",
            str(self.file),
            "--conversation",
            CONV,
        ]

        class Forbidden(io.RawIOBase):
            def read(self, *args):
                raise AssertionError("stdin must not be read")

        out, err = io.BytesIO(), io.StringIO()
        stdout = type("Out", (), {"buffer": out})()
        with patch("sys.stdin", Forbidden()), patch("sys.stdout", stdout), patch("sys.stderr", err):
            self.assertEqual(delta.main([*argv, "pin"]), 0)
            self.append(response(1, "Secret-free reply."))
            self.assertEqual(delta.main([*argv, "stop"]), 0)
            self.file.chmod(0o644)
            self.assertEqual(delta.main([*argv, "stop"]), 1)
        self.assertNotIn(b"reply", out.getvalue())
        self.assertEqual(json.loads(out.getvalue().splitlines()[1])["accepted"], 1)
        self.assertNotIn(str(self.root), err.getvalue())


if __name__ == "__main__":
    unittest.main()
