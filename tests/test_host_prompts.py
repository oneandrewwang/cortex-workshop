"""Exercise public control syntax inside synthetic host envelopes."""

import io
import json
import tempfile
import unittest
from pathlib import Path

from cortex import capture, host_hook
from cortex.adapters import parse
from cortex.store import Store

NOTICE = (
    "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]"
)


def envelope(text):
    return (
        "<t3_code_instructions>helper setup</t3_code_instructions>\n"
        f"<user_request>\n{NOTICE}\n\n{text}\n</user_request>"
        "<runtime_info>machine details</runtime_info>"
    )


class PromptTests(unittest.TestCase):
    def test_blank_roots_and_nested_agents(self):
        data = dict(hookEventName="PreInvocation", conversationId="demo", lastUserInput="try")
        for name in ("rootConversationId", "root_conversation_id"):
            for root in (None, "", "demo"):
                self.assertEqual(parse("antigravity", {**data, name: root})["text"], "try")
            for root in (42, "elsewhere"):
                self.assertIsNone(parse("antigravity", {**data, name: root}))
            self.assertIsNone(parse("antigravity", {**data, name: None, "isSubagent": True}))

    def test_only_the_visible_prompt_reaches_capture(self):
        for text in ("sunrise", "/cortex once\nprivate", "/cortex resume"):
            payload = dict(
                hookEventName="PreInvocation", conversationId="demo", lastUserInput=envelope(text)
            )
            self.assertEqual(parse("antigravity", payload)["text"], text)
            prompt = dict(
                hook_event_name="UserPromptSubmit", session_id="demo", prompt=NOTICE + "\n\n" + text
            )
            self.assertEqual(parse("claude", prompt)["text"], text)
            final = dict(
                hook_event_name="Stop", session_id="demo", last_assistant_message=envelope(text)
            )
            self.assertEqual(parse("claude", final)["text"], envelope(text))

    def test_malformed_envelope_pauses_only_its_source(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory).resolve() / "demo.db"
            with Store(db) as store:
                capture.enroll(store, "sky", "planner", "antigravity", "2025-01-01T00:00:00Z")

            def submit(text):
                payload = dict(
                    hookEventName="PreInvocation", conversationId="demo", lastUserInput=text
                )
                return host_hook.run(
                    db, "sky", "planner", "antigravity", io.BytesIO(json.dumps(payload).encode())
                )

            for text in ("/cortex once\nhidden", "held", "/cortex resume", "visible"):
                self.assertTrue(submit(envelope(text)))
            self.assertFalse(submit(envelope("/cortex hold")[:-10]))
            self.assertTrue(host_hook.paused(db, "sky", "planner"))
            self.assertFalse(submit("unconfirmed"))
            with Store(db, readonly=True) as store:
                hits = store.search(
                    "sky", ["planner"], "hidden held visible machine helper unconfirmed"
                )
                self.assertEqual([hit["text"] for hit in hits["hits"]], ["visible"])
