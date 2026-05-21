from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?[^'\"\s]+"),
    re.compile(r"\b(?:sk|ghp|github_pat|xoxb)-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----.*?-----END [A-Z ]+ PRIVATE KEY-----", re.S),
)

MEMORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("decision", re.compile(r"(?im)^\s*(?:decision:|we decided to|decided to|choose|chose|use)\s+(.+)$")),
    ("preference", re.compile(r"(?im)^\s*((?:preference:|prefer|prefers)\s+.+)$")),
    ("instruction", re.compile(r"(?im)^\s*((?:always|never|avoid|must|do not|don't)\s+.+)$")),
    ("context", re.compile(r"(?im)^\s*(?:context:|convention:|in this repo|codebase quirk:|note:)\s+(.+)$")),
    ("error", re.compile(r"(?im)^\s*(?:pitfall:|bug:|error:|fix:)\s+(.+)$")),
)

TYPE_PRIORITY = {
    "instruction": 7,
    "decision": 6,
    "preference": 5,
    "context": 4,
    "error": 3,
    "artifact": 2,
}

STOP_EVENTS = {"Stop", "PostSkill", "post_skill", "skill_completed"}
START_EVENTS = {
    "UserPromptSubmit",
    "UserPromptExpansion",
    "SessionStart",
    "PreSkill",
    "pre_skill",
    "skill_started",
}


@dataclass(frozen=True)
class MemoryRecord:
    kind: str
    title: str
    content: str
    cwd: str
    skill: str
    files: list[str]
    tags: list[str]
    confidence: float
    created_at: str
    source: str = "claude-code-skill-hook"
    fingerprint: str = ""

    def with_fingerprint(self) -> "MemoryRecord":
        if self.fingerprint:
            return self
        payload = f"{self.kind}\n{self.cwd}\n{self.skill}\n{self.content.lower()}"
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        data = asdict(self)
        data["fingerprint"] = digest
        return MemoryRecord(**data)


@dataclass
class HookResult:
    suppressOutput: bool = False
    hookSpecificOutput: dict[str, Any] = field(default_factory=dict)
    stored: int = 0
    syncedToMemanto: int = 0


def redact_secrets(text: str) -> str:
    redacted = text
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def stable_project_id(cwd: str) -> str:
    root = Path(cwd or ".").expanduser().resolve()
    digest = hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:8]
    return f"{root.name}-{digest}"


def normalize_sentence(text: str) -> str:
    cleaned = " ".join(text.strip().split())
    if cleaned and cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def extract_file_hints(event: dict[str, Any], transcript: str) -> list[str]:
    hints: set[str] = set()
    for key in ("file", "file_path", "path"):
        value = event.get(key)
        if isinstance(value, str) and value:
            hints.add(value)

    tool_input = event.get("tool_input")
    if isinstance(tool_input, dict):
        for key in ("file_path", "path"):
            value = tool_input.get(key)
            if isinstance(value, str) and value:
                hints.add(value)

    for match in re.finditer(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|go|rs|md|json|yaml|yml)", transcript):
        hints.add(match.group(0))

    return sorted(hints)[:8]


def detect_skill(event: dict[str, Any], transcript: str) -> str:
    explicit = event.get("skill") or event.get("command") or event.get("skill_name")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lstrip("/")

    prompt = str(event.get("prompt") or event.get("user_prompt") or "")
    match = re.search(r"(?:^|\s)/([a-z][a-z0-9-]{1,50})\b", f"{prompt}\n{transcript}")
    if match:
        return match.group(1)
    return "unknown"


def build_record(
    *,
    kind: str,
    text: str,
    cwd: str,
    skill: str,
    files: list[str],
    tags: list[str],
    confidence: float,
) -> MemoryRecord:
    content = normalize_sentence(text)
    title = content[:96]
    record = MemoryRecord(
        kind=kind,
        title=title,
        content=content,
        cwd=cwd,
        skill=skill,
        files=files,
        tags=tags,
        confidence=confidence,
        created_at=utc_now(),
    )
    return record.with_fingerprint()


def distill_memories(event: dict[str, Any]) -> list[MemoryRecord]:
    transcript = "\n".join(
        str(event.get(key) or "")
        for key in ("summary", "transcript", "conversation", "response", "stdout", "stderr")
    )
    transcript = redact_secrets(transcript)
    cwd = str(event.get("cwd") or os.getcwd())
    skill = detect_skill(event, transcript)
    files = extract_file_hints(event, transcript)
    tags = ["claude-code", "skills", f"project:{stable_project_id(cwd)}"]
    if skill != "unknown":
        tags.append(f"skill:{skill}")

    records: list[MemoryRecord] = []
    seen: set[tuple[str, str]] = set()
    for kind, pattern in MEMORY_RULES:
        for match in pattern.finditer(transcript):
            text = match.group(1)
            key = (kind, normalize_sentence(text).lower())
            if key in seen:
                continue
            seen.add(key)
            records.append(
                build_record(
                    kind=kind,
                    text=text,
                    cwd=cwd,
                    skill=skill,
                    files=files,
                    tags=tags,
                    confidence=0.9 if kind in {"decision", "instruction"} else 0.8,
                )
            )

    if not records and transcript.strip():
        compact = normalize_sentence(transcript[:500])
        records.append(
            build_record(
                kind="context",
                text=f"Skill session summary: {compact}",
                cwd=cwd,
                skill=skill,
                files=files,
                tags=tags,
                confidence=0.55,
            )
        )

    return records


def load_records(store_path: str | Path) -> list[MemoryRecord]:
    path = Path(store_path)
    if not path.exists():
        return []

    records: list[MemoryRecord] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
            records.append(MemoryRecord(**data).with_fingerprint())
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return records


def append_records(store_path: str | Path, records: list[MemoryRecord]) -> int:
    path = Path(store_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = {record.fingerprint for record in load_records(path)}
    written = 0
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            record = record.with_fingerprint()
            if record.fingerprint in existing:
                continue
            handle.write(json.dumps(asdict(record), sort_keys=True) + "\n")
            existing.add(record.fingerprint)
            written += 1
    return written


def maybe_sync_to_memanto(records: list[MemoryRecord]) -> int:
    if os.environ.get("MEMANTO_SYNC") != "1":
        return 0
    api_key = os.environ.get("MOORCHEH_API_KEY")
    if not api_key:
        return 0

    from memanto.cli.client.sdk_client import SdkClient

    agent_id = os.environ.get("MEMANTO_AGENT_ID", "claude-code-skills")
    client = SdkClient(api_key=api_key)
    try:
        client.create_agent(
            agent_id=agent_id,
            pattern="tool",
            description="Claude Code and mattpocock skills engineering profile",
        )
    except Exception as exc:  # noqa: BLE001 - API currently reports existing agents as errors
        message = str(exc).lower()
        if "already" not in message and "exist" not in message and "409" not in message:
            raise
    client.activate_agent(agent_id, duration_hours=8)

    synced = 0
    for record in records:
        client.remember(
            agent_id=agent_id,
            memory_type=record.kind,
            title=record.title,
            content=record.content,
            confidence=record.confidence,
            tags=record.tags + record.files[:3],
            source=record.source,
            provenance=f"skill:{record.skill};cwd:{record.cwd}",
        )
        synced += 1
    return synced


def token_set(text: str) -> set[str]:
    return {
        token.lower()
        for token in re.findall(r"[A-Za-z0-9_/-]{4,}", text)
        if token.lower() not in {"this", "that", "with", "from", "have", "will"}
    }


def score_record(record: MemoryRecord, event: dict[str, Any]) -> int:
    prompt = str(event.get("prompt") or event.get("user_prompt") or "")
    cwd = str(event.get("cwd") or os.getcwd())
    skill = detect_skill(event, prompt)
    path_hint = " ".join(extract_file_hints(event, prompt))
    haystack = token_set(f"{prompt} {path_hint} {skill}")
    score = TYPE_PRIORITY.get(record.kind, 1)

    if record.cwd == cwd:
        score += 4
    if skill != "unknown" and record.skill == skill:
        score += 3
    if any(file_hint and file_hint in path_hint for file_hint in record.files):
        score += 3
    score += len(token_set(record.content) & haystack)
    return score


def selected_records(
    event: dict[str, Any],
    store_path: str | Path,
    *,
    limit: int = 8,
) -> list[MemoryRecord]:
    scored = [(score_record(record, event), record) for record in load_records(store_path)]
    scored.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)

    selected: list[MemoryRecord] = []
    seen_conflict_keys: set[tuple[str, str]] = set()
    for score, record in scored:
        if score <= TYPE_PRIORITY.get(record.kind, 1):
            continue
        conflict_key = (record.kind, " ".join(sorted(token_set(record.content)))[:80])
        if conflict_key in seen_conflict_keys:
            continue
        seen_conflict_keys.add(conflict_key)
        selected.append(record)
        if len(selected) >= limit:
            break
    return selected


def compile_context(records: list[MemoryRecord], *, budget: int = 1800) -> str:
    if not records:
        return ""

    header = (
        "Memanto engineering profile for this skill run:\n"
        "Use these as durable developer/team constraints when they apply.\n"
    )
    lines = [header]
    used = len(header)
    for record in records:
        file_hint = f" files={','.join(record.files[:2])}" if record.files else ""
        line = f"- [{record.kind}] {record.content} (skill={record.skill}{file_hint})\n"
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
    return "".join(lines).rstrip()


def handle_event(event: dict[str, Any], store_path: str | Path) -> dict[str, Any]:
    name = str(event.get("hook_event_name") or event.get("event") or "")

    if name in STOP_EVENTS:
        records = distill_memories(event)
        stored = append_records(store_path, records)
        synced = maybe_sync_to_memanto(records)
        return asdict(HookResult(stored=stored, syncedToMemanto=synced))

    if name in START_EVENTS:
        limit = int(os.environ.get("MEMANTO_RECALL_LIMIT", "8"))
        budget = int(os.environ.get("MEMANTO_CONTEXT_BUDGET", "1800"))
        context = compile_context(selected_records(event, store_path, limit=limit), budget=budget)
        return asdict(
            HookResult(
                hookSpecificOutput={
                    "hookEventName": name,
                    "additionalContext": context,
                }
            )
        )

    return asdict(HookResult())


def read_event(args: argparse.Namespace) -> dict[str, Any]:
    if args.event_file:
        return json.loads(Path(args.event_file).read_text(encoding="utf-8"))
    stdin = sys.stdin.read()
    if stdin.strip():
        return json.loads(stdin)
    return {}


def run_wrapped_skill(args: argparse.Namespace) -> int:
    prompt_event = {
        "hook_event_name": "PreSkill",
        "cwd": os.getcwd(),
        "skill": args.skill,
        "prompt": " ".join(args.command),
    }
    context = handle_event(prompt_event, args.store)["hookSpecificOutput"]["additionalContext"]
    env = os.environ.copy()
    if context:
        env["MEMANTO_SKILL_CONTEXT"] = context

    started = datetime.now(timezone.utc)
    completed = subprocess.run(args.command, text=True, capture_output=True, env=env, check=False)
    transcript = "\n".join(
        part
        for part in (
            f"Command: {' '.join(args.command)}",
            f"Exit code: {completed.returncode}",
            "Stdout:",
            completed.stdout,
            "Stderr:",
            completed.stderr,
        )
        if part
    )
    handle_event(
        {
            "hook_event_name": "PostSkill",
            "cwd": os.getcwd(),
            "skill": args.skill,
            "summary": transcript,
            "started_at": started.isoformat(),
        },
        args.store,
    )
    sys.stdout.write(completed.stdout)
    sys.stderr.write(completed.stderr)
    return completed.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Memanto bridge for Claude Code skills")
    parser.add_argument("--store", default=".memanto-skills/memory.jsonl")
    subparsers = parser.add_subparsers(dest="command_name")

    hook_parser = subparsers.add_parser("hook", help="Handle a JSON hook event")
    hook_parser.add_argument("--event-file")

    wrap_parser = subparsers.add_parser("wrap", help="Run a skill command with memory capture")
    wrap_parser.add_argument("--skill", required=True)
    wrap_parser.add_argument("command", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    if args.command_name == "wrap":
        if not args.command:
            parser.error("wrap requires a command to execute")
        return run_wrapped_skill(args)

    event = read_event(args)
    sys.stdout.write(json.dumps(handle_event(event, args.store), indent=2, sort_keys=True))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
