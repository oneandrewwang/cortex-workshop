"""Entirely invented conversation arrays, including interrupted and ambiguous inputs."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from cortex import exports, history, prepare
from cortex.records import encode


def chat(number=1, text="A quiet observatory", **extra):
    message = {
        "author": {"role": "user"},
        "content": {"content_type": "text", "parts": [text]},
        "create_time": 1700000000,
        **extra,
    }
    return {
        "conversation_id": f"example-{number}",
        "current_node": "one",
        "mapping": {"one": {"parent": None, "message": message}},
    }


def bundle(parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts:
            z.writestr(name, data)
    return out.getvalue()


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "source.zip"
        self.out = self.root / "review"
        self.db = self.root / "history.db"

    def ingest(self, file, **kwargs):
        return history.import_file(
            self.db, file, project="sky", source="workbench", format_name="jsonl", **kwargs
        )

    def test_numbered_zip_in_numeric_order_ignores_unrelated_members(self):
        data = bundle(
            [
                ("files/conversations-001.json", encode([chat(2)])),
                ("media/extra.bin", b"z" * (17 * 1024**2)),
                ("account.json", b"never copy this"),
                ("files/conversations-000.json", encode([chat(1)])),
            ]
        )
        self.data.write_bytes(data)
        counts = prepare.prepare(self.data, self.out)
        self.assertEqual((counts["parts"], counts["files"], counts["messages"]), (2, 1, 2))
        self.assertEqual(counts["warnings"], [])
        file = self.out / "review-00001.jsonl"
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        self.assertFalse(self.db.exists())
        expected = exports.parse_export("chatgpt", data)
        self.assertEqual([r["thread"] for r in expected], ["example-1", "example-2"])
        self.assertEqual(exports.parse_export("jsonl", file.read_bytes()), expected)
        self.assertEqual(self.ingest(file)["added"], 2)
        self.assertEqual(
            history.import_file(
                self.db, self.data, project="sky", source="workbench", format_name="chatgpt"
            )["duplicates"],
            2,
        )
        self.assertNotIn(b"never copy", self.db.read_bytes())

    def test_review_warns_when_zero_might_be_missing(self):
        self.data.write_bytes(bundle([("conversations-001.json", encode([chat()]))]))
        counts = prepare.prepare(self.data, self.out)
        self.assertEqual(counts["messages"], 1)
        self.assertIn("part 0", counts["warnings"][0])
        self.data.write_bytes(bundle([("conversations.json", encode([chat()]))]))
        self.assertEqual(prepare.prepare(self.data, self.root / "plain")["warnings"], [])

    def test_attachment_count_has_its_own_bound(self):
        files = [("conversations.json", encode([chat()]))]
        files.extend((f"images/{i}", b"") for i in range(10_001))
        self.data.write_bytes(bundle(files))
        self.assertEqual(prepare.prepare(self.data, self.out)["messages"], 1)
        self.assertEqual(len(exports.parse_export("chatgpt", self.data.read_bytes())), 1)
        with patch.object(exports, "MAX_CHATGPT_ENTRIES", 10_000):
            with self.assertRaisesRegex(ValueError, "10000 entries"):
                prepare.prepare(self.data, self.root / "blocked")

    def test_large_member_and_split_at_complete_conversation(self):
        one = chat(1)
        one["unused"] = "x" * (9 * 1024**2)
        data = bundle([("conversations.json", encode([one]))])
        self.assertEqual(len(exports.parse_export("chatgpt", data)), 1)
        self.data.write_bytes(encode([one, chat(2), chat(3)]))
        with patch.object(exports, "MAX_ROWS", 2):
            self.assertEqual(prepare.prepare(self.data, self.out)["files"], 2)
        self.assertEqual(len((self.out / "review-00001.jsonl").read_bytes().splitlines()), 2)
        with patch.object(exports, "MAX_INPUT_BYTES", 200):
            stats = prepare.prepare(self.data, self.root / "bytes")
            self.assertEqual(stats["files"], 3)

    def test_preparation_filters_hidden_content_and_skips_empty_drafts(self):
        hidden = [
            chat(metadata={"is_user_system_message": True}),
            chat(metadata={"channel": "analysis"}),
            chat(metadata={"hidden": True}),
            chat(is_control=True),
            chat(is_hidden=True),
            chat(analysis=True),
            chat(is_visually_hidden=True),
            chat(metadata="broken"),
            {"current_node": None, "mapping": {}},
        ]
        self.data.write_bytes(encode([*hidden, chat(2, "visible")]))
        counts = prepare.prepare(self.data, self.out)
        self.assertEqual(counts["empty"], len(hidden))
        self.assertEqual(counts["messages"], 1)
        self.assertNotIn(b"observatory", (self.out / "review-00001.jsonl").read_bytes())

    def test_selection_flags_and_archive_checks(self):
        self.data.write_bytes(encode([chat(1, "password=fictional"), chat(2, "keep")]))
        counts = prepare.prepare(self.data, self.out)
        self.assertEqual(counts["flagged"], 1)
        self.assertIn("1\treview-00001.jsonl\t1\t1\t1\n", (self.out / "index.tsv").read_text())
        with self.assertRaisesRegex(ValueError, "record 1"):
            self.ingest(self.out / "review-00001.jsonl")
        self.assertFalse(self.db.exists())
        selected = self.root / "subset"
        stats = prepare.prepare(self.data, selected, only=[2])
        self.assertEqual((stats["flagged"], stats["excluded"]), (0, 1))
        file = selected / "review-00001.jsonl"
        self.assertNotIn(b"fictional", file.read_bytes())
        self.assertEqual(self.ingest(file)["added"], 1)
        self.assertEqual(self.ingest(file)["duplicates"], 1)
        self.assertEqual(
            self.ingest(self.out / "review-00001.jsonl", allow_sensitive=True)["added"], 1
        )

    def test_private_new_directory_required_and_no_overwrite(self):
        self.data.write_bytes(encode([chat()]))
        self.out.mkdir()
        with self.assertRaises(ValueError):
            prepare.prepare(self.data, self.out)
        shared = self.root / "shared"
        shared.mkdir()
        shared.chmod(0o755)
        with self.assertRaises(ValueError):
            prepare.prepare(self.data, shared / "output")
        self.db = shared / "archive.db"
        with self.assertRaises(ValueError):
            self.ingest(self.data)
        self.assertFalse(self.db.exists())
        with self.assertRaisesRegex(ValueError, "outside"):
            prepare.prepare(self.data, Path(__file__).resolve().parent / "blocked")

    def test_missing_time_is_never_invented(self):
        self.data.write_bytes(encode([chat(), chat(2, create_time=None)]))
        with self.assertRaisesRegex(ValueError, "conversation 2"):
            prepare.prepare(self.data, self.out)
        self.assertFalse(self.out.exists())
        counts = prepare.prepare(self.data, self.out, skip_invalid=True)
        self.assertEqual((counts["skipped_invalid"], counts["messages"]), (1, 1))

    def test_undated_omission_keeps_neighbors_and_never_invents_time(self):
        item = chat()
        middle = chat(text="omit this", create_time=None)["mapping"]["one"]
        last = chat(text="Keep the final answer")["mapping"]["one"]
        last["message"]["author"]["role"] = "assistant"
        item["mapping"].update(two=dict(middle, parent="one"), three=dict(last, parent="two"))
        item["current_node"] = "three"
        self.data.write_bytes(encode([item]))
        with self.assertRaisesRegex(ValueError, "--skip-undated"):
            prepare.prepare(self.data, self.out)
        with self.assertRaises(exports.MissingTimestamp):
            exports.parse_export("chatgpt", self.data.read_bytes())
        counts = prepare.prepare(self.data, self.out, skip_undated=True)
        self.assertEqual((counts["messages"], counts["skipped_undated"]), (2, 1))
        self.assertIn("1\tundated_messages\t1\n", (self.out / "omissions.tsv").read_text())
        file = self.out / "review-00001.jsonl"
        self.assertNotIn(b"omit this", file.read_bytes())
        self.assertEqual(self.ingest(file)["added"], 2)
        self.data.write_bytes(encode([chat(create_time="bad time")]))
        with self.assertRaisesRegex(ValueError, "invalid conversation"):
            prepare.prepare(self.data, self.root / "broken", skip_undated=True)

    def test_malformed_late_part_or_ambiguous_layout_publishes_no_files(self):
        valid = encode([chat()])
        for second in (
            "conversations-003.json",
            "conversations_0.json",
            "conversations.json",
            "../conversations-001.json",
            "another/conversations-001.json",
        ):
            data = bundle([("conversations-000.json", valid), (second, valid)])
            with self.assertRaises(ValueError):
                exports.parse_export("chatgpt", data)
        for broken in (b"[", b"[{},]", b'[{"field":1,"field":2}]', b"[] trailing", b"[{} {}]"):
            self.data.write_bytes(
                bundle([("conversations-000.json", valid), ("conversations-001.json", broken)])
            )
            with self.assertRaises(ValueError):
                prepare.prepare(self.data, self.out, skip_invalid=True)
            self.assertFalse(self.out.exists())

    def test_small_chunks_unicode_and_escaped_delimiters(self):
        text = '[,{一句话 "}]\\雨センサー'
        raw = encode([chat(text=text), chat(2)])
        with patch.object(prepare, "CHUNK", 3):
            self.data.write_bytes(b"\xef\xbb\xbf" + raw)
            self.assertEqual(prepare.prepare(self.data, self.out)["messages"], 2)
        records = exports.parse_export("jsonl", (self.out / "review-00001.jsonl").read_bytes())
        self.assertEqual(records[0]["text"], text)

    def test_no_private_errors_or_log_echo(self):
        self.data.write_bytes(encode([chat(text="privateword", create_time=None)]))
        for path in (self.data, self.root / "missing.json"):
            result = subprocess.run(
                [sys.executable, "-m", "cortex.prepare", path, "--out", self.out],
                text=True,
                capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            for value in ("privateword", os.fspath(self.root), "Traceback"):
                self.assertNotIn(value, result.stdout + result.stderr)
