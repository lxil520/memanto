# Claude Code Skills + Memanto

This example turns Memanto into a lightweight engineering memory layer for
Claude Code and `mattpocock/skills`-style command workflows.

It solves the context-fragmentation problem from the challenge: a decision made
while running `/grill-with-docs` can be recalled later when `/tdd` or `/handoff`
starts in a fresh terminal.

## What is included

- One hook command for Claude Code `Stop`, `UserPromptSubmit`, and
  `UserPromptExpansion` events.
- A generic `wrap` command for plain shell-based skill runners.
- Credential-free JSONL storage so reviewers can validate behavior without a
  Moorcheh API key.
- Optional live Memanto sync with `MEMANTO_SYNC=1` and `MOORCHEH_API_KEY`.
- Redaction of common API keys, GitHub tokens, and private keys before storage.
- Context-budgeted memory injection to keep prompt overhead predictable.
- Duplicate suppression through stable memory fingerprints.

## Quick validation

```bash
cd examples/claudecode-skills-memanto
python3 validate.py
python3 -m unittest test_claudecode_skills_memanto.py
python3 -m py_compile claudecode_skills_memanto.py validate.py test_claudecode_skills_memanto.py
```

Expected output includes:

```text
credential-free cross-skill memory validation passed
OK
```

## Claude Code hook setup

Add the contents of `settings.example.json` to your Claude Code settings, or
copy the three hook commands into an existing settings file.

The command reads a hook JSON payload from stdin and emits Claude-compatible
JSON. On `Stop`, it distills durable engineering memories. On prompt start, it
returns `hookSpecificOutput.additionalContext` containing the most relevant
past decisions and preferences.

## Live Memanto sync

Local JSONL mode is always enabled for deterministic review. To also mirror
records into Memanto:

```bash
export MEMANTO_SYNC=1
export MOORCHEH_API_KEY="..."
export MEMANTO_AGENT_ID="claude-code-skills"
```

Live mode creates or reuses the configured agent, activates a session, and
stores typed `decision`, `preference`, `instruction`, `context`, and `error`
records with skill and project tags.

## Shell skill wrapper

For non-Claude runners, wrap any command:

```bash
python3 claudecode_skills_memanto.py --store .memanto-skills/memory.jsonl \
  wrap --skill tdd -- pytest tests/test_billing_retries.py
```

The wrapper injects recalled context through the `MEMANTO_SKILL_CONTEXT`
environment variable, runs the command, captures stdout/stderr, and stores a
session summary on completion.

## Demo replay

```bash
python3 claudecode_skills_memanto.py --store /tmp/memanto-skills.jsonl hook \
  --event-file demo/session_a_stop.json

python3 claudecode_skills_memanto.py --store /tmp/memanto-skills.jsonl hook \
  --event-file demo/session_b_prompt.json
```

The second command prints an `additionalContext` block that includes the Redis
streams decision, pytest fixture preference, and generated SDK instruction from
the first session.

## Why this design

The hook is intentionally outside the skill implementations. It works with
`mattpocock/skills`, custom slash commands, and plain shell runners because it
observes lifecycle events instead of modifying every skill. The local backend
keeps review deterministic; Memanto sync is opt-in so no private credentials are
needed for CI or bounty review.

Built for the Memanto + mattpocock Developer Skills Challenge:
https://github.com/moorcheh-ai/memanto/issues/508
