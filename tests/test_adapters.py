from __future__ import annotations

import unittest

from cortex.adapters import ADAPTERS, parse


class AdapterTests(unittest.TestCase):
    def test_adapter_registry_is_public_and_stable(self) -> None:
        self.assertEqual(
            ADAPTERS, ("codex", "claude", "gemini", "cursor", "antigravity", "generic")
        )

    def test_codex_visible_prompt_and_final_use_turn_key(self) -> None:
        prompt = parse(
            "codex",
            {
                "session_id": "s1",
                "turn_id": "t1",
                "hook_event_name": "UserPromptSubmit",
                "prompt": "Plan the pilot.",
            },
        )
        final = parse(
            "codex",
            {
                "session_id": "s1",
                "turn_id": "t1",
                "hook_event_name": "Stop",
                "last_assistant_message": "The pilot is ready.",
            },
        )
        self.assertEqual(
            prompt,
            {"thread": "s1", "role": "user", "text": "Plan the pilot.", "key": "t1", "at": None},
        )
        self.assertEqual(final["role"], "assistant")
        self.assertEqual(final["key"], "t1")

    def test_claude_prompt_and_stop_have_no_false_event_key(self) -> None:
        prompt = parse(
            "claude",
            {
                "session_id": "s2",
                "hook_event_name": "UserPromptSubmit",
                "prompt": "Review the change.",
            },
        )
        final = parse(
            "claude",
            {
                "session_id": "s2",
                "hook_event_name": "Stop",
                "last_assistant_message": "Review complete.",
            },
        )
        self.assertIsNone(prompt["key"])
        self.assertEqual(final["text"], "Review complete.")

    def test_gemini_only_visible_before_and_after_agent_text(self) -> None:
        prompt = parse(
            "gemini",
            {
                "session_id": "s3",
                "hook_event_name": "BeforeAgent",
                "prompt": "Explain the design.",
                "timestamp": "2025-01-01T12:00:00Z",
            },
        )
        final = parse(
            "gemini",
            {
                "session_id": "s3",
                "hook_event_name": "AfterAgent",
                "prompt_response": "Here is the design.",
                "timestamp": "2025-01-01T12:01:00+00:00",
            },
        )
        self.assertEqual(prompt["at"], "2025-01-01T12:00:00Z")
        self.assertEqual(final["role"], "assistant")
        self.assertIsNone(
            parse(
                "gemini",
                {
                    "session_id": "s3",
                    "hook_event_name": "AfterModel",
                    "llm_response": {"text": "hidden"},
                },
            )
        )

    def test_cursor_uses_generation_key_and_skips_thoughts(self) -> None:
        prompt = parse(
            "cursor",
            {
                "conversation_id": "c1",
                "generation_id": "g1",
                "hook_event_name": "beforeSubmitPrompt",
                "prompt": "Fix the tests.",
            },
        )
        final = parse(
            "cursor",
            {
                "conversation_id": "c1",
                "generation_id": "g1",
                "hook_event_name": "afterAgentResponse",
                "text": "Tests now pass.",
            },
        )
        self.assertEqual(prompt["key"], "g1")
        self.assertEqual(final["text"], "Tests now pass.")
        self.assertIsNone(
            parse(
                "cursor",
                {
                    "conversation_id": "c1",
                    "generation_id": "g1",
                    "hook_event_name": "afterAgentThought",
                    "text": "private reasoning",
                },
            )
        )

    def test_antigravity_public_hooks_expose_prompt_but_not_final_response(self) -> None:
        prompt = parse(
            "antigravity",
            {
                "conversationId": "a1",
                "invocationNum": 2,
                "hookEventName": "PreInvocation",
                "lastUserInput": "Run the checks.",
            },
        )
        self.assertEqual(prompt["thread"], "a1")
        self.assertIsNone(prompt["key"])
        self.assertIsNone(
            parse(
                "antigravity",
                {"conversationId": "a1", "hookEventName": "Stop", "result": "Final text"},
            )
        )

    def test_generic_requires_exact_shape_distinct_key_and_utc_time(self) -> None:
        event = {
            "thread": "thread-1",
            "role": "user",
            "text": "A visible message",
            "key": "message-1",
            "at": "2025-01-01T00:00:00Z",
        }
        self.assertEqual(parse("generic", event), event)
        self.assertIsNone(parse("generic", {**event, "extra": "ignored"}))
        self.assertIsNone(parse("generic", {**event, "key": "thread-1"}))
        self.assertIsNone(parse("generic", {**event, "at": "2025-01-01T00:00:00"}))
        self.assertIsNone(parse("generic", {**event, "role": ["user"]}))

    def test_parsers_ignore_paths_projects_sources_and_tools(self) -> None:
        payload = {
            "session_id": "s4",
            "turn_id": "t4",
            "hook_event_name": "PostToolUse",
            "tool_input": {"text": "secret"},
            "cwd": "/untrusted",
            "project": "wrong",
            "source": "wrong",
        }
        self.assertIsNone(parse("codex", payload))
        payload["hook_event_name"] = "UserPromptSubmit"
        payload["prompt"] = "Visible"
        parsed = parse("codex", payload)
        self.assertEqual(set(parsed), {"thread", "role", "text", "key", "at"})
        self.assertNotIn("cwd", parsed)
        self.assertNotIn("project", parsed)
        self.assertNotIn("source", parsed)

    def test_subagent_and_hidden_flags_are_never_captured(self) -> None:
        self.assertIsNone(
            parse(
                "codex",
                {
                    "session_id": "s5",
                    "turn_id": "t5",
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "visible",
                    "agent_id": "child",
                },
            )
        )
        self.assertIsNone(
            parse(
                "cursor",
                {
                    "conversation_id": "c5",
                    "generation_id": "g5",
                    "hook_event_name": "afterAgentResponse",
                    "text": "visible",
                    "hidden_reasoning": True,
                },
            )
        )
        self.assertIsNone(
            parse(
                "gemini",
                {
                    "session_id": "s5",
                    "hook_event_name": "BeforeAgent",
                    "prompt": "visible",
                    "analysis": "internal",
                },
            )
        )


if __name__ == "__main__":
    unittest.main()
