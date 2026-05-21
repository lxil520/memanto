from __future__ import annotations

import tempfile
from pathlib import Path

from claudecode_skills_memanto import handle_event


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmpdir:
        store = Path(tmpdir) / "memory.jsonl"
        session_a = handle_event(
            {
                "hook_event_name": "Stop",
                "cwd": "/workspace/shop",
                "skill": "grill-with-docs",
                "summary": "\n".join(
                    [
                        "Decision: use Redis streams for billing retries.",
                        "Prefer pytest fixtures over mutable module globals.",
                        "Never commit generated SDK clients.",
                        "OPENAI_API_KEY=sk-this-secret-must-not-appear",
                    ]
                ),
            },
            store,
        )
        session_b = handle_event(
            {
                "hook_event_name": "UserPromptSubmit",
                "cwd": "/workspace/shop",
                "prompt": "Use /tdd to add billing retry tests",
                "tool_input": {"file_path": "tests/test_billing_retries.py"},
            },
            store,
        )
        context = session_b["hookSpecificOutput"]["additionalContext"]
        require(session_a["stored"] == 3, f"expected 3 records, got {session_a}")
        require("Redis streams" in context, "missing recalled Redis decision")
        require("pytest fixtures" in context, "missing recalled pytest preference")
        require("Never commit generated SDK clients" in context, "missing recalled SDK instruction")
        require("sk-this-secret" not in store.read_text(), "secret leaked into store")
    print("credential-free cross-skill memory validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
