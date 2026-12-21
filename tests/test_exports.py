"""Synthetic contract tests for the bounded public export parsers."""

from __future__ import annotations

import io
import json
import unittest
import zipfile

from cortex.exports import FORMATS, MAX_INPUT_BYTES, parse_export


def archive(name: str, payload: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(name, payload)
    return output.getvalue()


class ExportTests(unittest.TestCase):
    def test_hidden_flags_win_over_main_channel(self):
        for field in (
            {"channel": "analysis"},
            {"hidden": True},
            {"metadata": {"is_control": True}},
        ):
            row = {"role": "assistant", "content": "filtered", "channels": ["main"], **field}
            self.assertEqual(parse_export("jsonl", json.dumps(row).encode()), [])
            self.assertEqual(parse_export("muse", json.dumps({"turns": [row]}).encode()), [])

    def test_formats_are_explicit(self) -> None:
        self.assertEqual(FORMATS, ("chatgpt", "muse", "jsonl"))

    def test_chatgpt_follows_current_parent_chain_and_skips_non_visible_nodes(self) -> None:
        conversation = {
            "id": "thread-sky",
            "current_node": "node-analysis",
            "mapping": {
                "node-root": {"id": "node-root", "parent": None, "message": None},
                "node-user": {
                    "id": "node-user",
                    "parent": "node-root",
                    "message": {
                        "id": "turn-user",
                        "author": {"role": "user"},
                        "create_time": 1_735_689_600,
                        "content": {"content_type": "text", "parts": ["Keep the dome local."]},
                    },
                },
                "node-tool": {
                    "id": "node-tool",
                    "parent": "node-user",
                    "message": {
                        "id": "turn-tool",
                        "author": {"role": "assistant"},
                        "create_time": 1_735_689_601,
                        "recipient": "python",
                        "content": {"content_type": "code", "parts": ["secret"]},
                    },
                },
                "node-assistant": {
                    "id": "node-assistant",
                    "parent": "node-tool",
                    "message": {
                        "id": "turn-assistant",
                        "author": {"role": "assistant"},
                        "create_time": "2025-01-01T00:00:02+00:00",
                        "content": {"content_type": "text", "parts": ["I will keep it local."]},
                    },
                },
                "node-analysis": {
                    "id": "node-analysis",
                    "parent": "node-assistant",
                    "message": {
                        "id": "turn-analysis",
                        "author": {"role": "assistant"},
                        "channel": "analysis",
                        "create_time": "2025-01-01T00:00:03+00:00",
                        "content": {"content_type": "text", "parts": ["internal reasoning"]},
                    },
                },
                "node-sibling": {
                    "id": "node-sibling",
                    "parent": "node-user",
                    "message": {
                        "id": "turn-sibling",
                        "author": {"role": "assistant"},
                        "create_time": 1_735_689_602,
                        "content": {"content_type": "text", "parts": ["Unselected branch."]},
                    },
                },
            },
        }
        records = parse_export("chatgpt", json.dumps([conversation]).encode())
        self.assertEqual([record["key"] for record in records], ["turn-user", "turn-assistant"])
        self.assertEqual(set(records[0]), {"thread", "role", "text", "key", "at"})
        self.assertEqual(records[0]["at"], "2025-01-01T00:00:00Z")

    def test_chatgpt_zip_and_muse_manifest(self) -> None:
        chat = json.dumps(
            [
                {
                    "id": "thread-zip",
                    "current_node": "n",
                    "mapping": {
                        "n": {
                            "parent": None,
                            "message": {
                                "id": "turn-zip",
                                "author": {"role": "user"},
                                "create_time": "2025-01-02T00:00:00Z",
                                "content": {"content_type": "text", "parts": ["zip"]},
                            },
                        }
                    },
                }
            ]
        ).encode()
        self.assertEqual(
            parse_export("chatgpt", archive("conversations.json", chat))[0]["key"], "turn-zip"
        )

        manifest = json.dumps(
            {
                "turns": [
                    {
                        "turn_id": "turn-main",
                        "created_at": "2025-01-03T01:02:03Z",
                        "role": "user",
                        "content": "main",
                        "channels": ["main"],
                    },
                    {
                        "turn_id": "turn-audit",
                        "created_at": "2025-01-03T01:02:04Z",
                        "role": "assistant",
                        "content": "skip",
                        "channels": ["audit"],
                    },
                    {
                        "turn_id": "turn-tool",
                        "created_at": "2025-01-03T01:02:05Z",
                        "role": "assistant",
                        "content": "skip",
                        "channels": ["main", "tool"],
                    },
                ]
            }
        ).encode()
        parsed = parse_export("muse", archive("manifest.json", manifest))
        self.assertEqual([record["key"] for record in parsed], ["turn-main"])
        self.assertEqual(parsed[0]["thread"], "muse")

    def test_jsonl_requires_main_channel_and_skips_controls(self) -> None:
        rows = [
            {
                "thread": "thread-jsonl",
                "turn_id": "turn-visible",
                "created_at": "2025-01-04T00:00:00Z",
                "role": "user",
                "content": "visible",
                "channels": ["main"],
            },
            {
                "thread": "thread-jsonl",
                "turn_id": "turn-hidden",
                "created_at": "2025-01-04T00:00:01Z",
                "role": "assistant",
                "content": "hidden",
                "channels": ["analysis"],
            },
        ]
        parsed = parse_export("jsonl", ("\n".join(json.dumps(row) for row in rows) + "\n").encode())
        self.assertEqual([record["key"] for record in parsed], ["turn-visible"])

    def test_malformed_branch_and_archive_fail_without_payload_echo(self) -> None:
        malformed = {"id": "thread", "current_node": "n", "mapping": {"n": {"parent": "missing"}}}
        with self.assertRaisesRegex(ValueError, "conversation branch") as error:
            parse_export("chatgpt", json.dumps([malformed]).encode())
        self.assertNotIn("missing", str(error.exception))
        with self.assertRaises(ValueError):
            parse_export("chatgpt", archive("other.json", b"[]"))
        with self.assertRaises(ValueError):
            parse_export("jsonl", b"x" * (MAX_INPUT_BYTES + 1))
        with self.assertRaises(ValueError):
            parse_export("jsonl", b'{"thread":"a","thread":"b"}')


if __name__ == "__main__":
    unittest.main()
