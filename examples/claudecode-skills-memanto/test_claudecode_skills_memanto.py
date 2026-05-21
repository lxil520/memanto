from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from claudecode_skills_memanto import (
    compile_context,
    distill_memories,
    handle_event,
    load_records,
    selected_records,
)


class ClaudeCodeSkillsMemantoTests(unittest.TestCase):
    def test_stop_event_distills_typed_records_and_redacts_secrets(self):
        event = {
            "hook_event_name": "Stop",
            "cwd": "/repo",
            "skill": "handoff",
            "summary": (
                "Decision: keep auth middleware before tenant resolution.\n"
                "Always use structured errors from errors.py.\n"
                "TOKEN=ghp_secret_token_should_not_leak\n"
            ),
        }

        records = distill_memories(event)

        self.assertEqual([record.kind for record in records], ["decision", "instruction"])
        serialized = json.dumps([record.content for record in records])
        self.assertIn("auth middleware", serialized)
        self.assertIn("Always use structured errors", serialized)
        self.assertNotIn("ghp_secret", serialized)

    def test_prompt_event_injects_relevant_context_from_previous_skill(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = Path(tmpdir) / "memory.jsonl"
            handle_event(
                {
                    "hook_event_name": "Stop",
                    "cwd": "/repo",
                    "skill": "grill-with-docs",
                    "summary": (
                        "Decision: use outbox events for invoice webhooks.\n"
                        "Prefer pytest fixtures over global state.\n"
                    ),
                },
                store,
            )

            result = handle_event(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "cwd": "/repo",
                    "prompt": "Use /tdd for invoice webhook retry behavior",
                    "tool_input": {"file_path": "tests/test_invoice_webhooks.py"},
                },
                store,
            )

            context = result["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Memanto engineering profile", context)
            self.assertIn("outbox events", context)
            self.assertIn("pytest fixtures", context)

    def test_deduplicates_records_by_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = Path(tmpdir) / "memory.jsonl"
            event = {
                "hook_event_name": "Stop",
                "cwd": "/repo",
                "skill": "tdd",
                "summary": "Decision: use contract tests for billing adapters.",
            }

            first = handle_event(event, store)
            second = handle_event(event, store)

            self.assertEqual(first["stored"], 1)
            self.assertEqual(second["stored"], 0)
            self.assertEqual(len(load_records(store)), 1)

    def test_context_budget_is_respected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = Path(tmpdir) / "memory.jsonl"
            handle_event(
                {
                    "hook_event_name": "Stop",
                    "cwd": "/repo",
                    "summary": "\n".join(
                        f"Decision: use pattern {index} for checkout retries."
                        for index in range(20)
                    ),
                },
                store,
            )
            records = selected_records(
                {"hook_event_name": "UserPromptSubmit", "cwd": "/repo", "prompt": "checkout retries"},
                store,
                limit=20,
            )
            context = compile_context(records, budget=450)
            self.assertLessEqual(len(context), 450)


if __name__ == "__main__":
    unittest.main()
