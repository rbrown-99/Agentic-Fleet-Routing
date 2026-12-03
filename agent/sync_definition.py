#!/usr/bin/env python3
"""Sync the standalone Foundry definition with the shared system prompt."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DEFINITION = ROOT / "agent_definition.json"
SYSTEM_PROMPT = ROOT / "prompts" / "system_prompt.md"
INSTRUCTIONS_PREFIX = '    "instructions": '


def expected_definition() -> str:
    current = DEFINITION.read_text(encoding="utf-8")
    json.loads(current)
    prompt = SYSTEM_PROMPT.read_text(encoding="utf-8").strip()
    lines = current.splitlines()
    matches = [i for i, line in enumerate(lines) if line.startswith(INSTRUCTIONS_PREFIX)]
    if len(matches) != 1:
        raise RuntimeError(f"expected one embedded instructions field, found {len(matches)}")
    lines[matches[0]] = f"{INSTRUCTIONS_PREFIX}{json.dumps(prompt)},"
    updated = "\n".join(lines) + "\n"
    json.loads(updated)
    return updated


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail when the definition is stale")
    args = parser.parse_args()

    current = DEFINITION.read_text(encoding="utf-8")
    expected = expected_definition()
    if args.check:
        if current != expected:
            print("agent_definition.json is stale; run agent/sync_definition.py")
            return 1
        print("agent_definition.json is in sync")
        return 0

    if current != expected:
        DEFINITION.write_text(expected, encoding="utf-8")
        print("updated agent_definition.json")
    else:
        print("agent_definition.json already in sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())