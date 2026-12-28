#!/usr/bin/env python3
"""SessionStart hook: put the issue-flow `gh` first on `PATH` of the Bash tool.

It works only in a repository that has `.issue-flow.json`, and not when
`ISSUE_FLOW_READ_GUARD` is `off`. It adds one line to the file in `CLAUDE_ENV_FILE`,
and it records for this session where that file is. The tracker-read guard lets a
read pass only while that record and that line are there.

Each run removes the record first, so a run that stops early leaves the guard as
strict as without the shim. An internal fault does the same, and exits 0.

https://code.claude.com/docs/en/hooks.md (Persist environment variables)
"""

import importlib.util
import json
import os
import sys

sys.dont_write_bytecode = True

spec = importlib.util.spec_from_file_location(
    "guard", os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard-tracker-read.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def main():
    payload = json.load(sys.stdin)
    record = guard.shim_record(payload.get("session_id"))
    if not record:
        return
    if os.path.exists(record):
        os.remove(record)
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if (guard.switched_off() or not env_file or not os.access(guard.SHIM, os.X_OK)
            or not guard.uses_issue_flow(payload.get("cwd") or os.getcwd())):
        return
    text = ""
    if os.path.exists(env_file):
        with open(env_file) as handle:
            text = handle.read()
    # The hook also runs on resume and on compaction.
    if guard.SHIM_LINE not in text.splitlines():
        with open(env_file, "a") as handle:
            handle.write(("\n" if text and not text.endswith("\n") else "") + guard.SHIM_LINE + "\n")
    os.makedirs(os.path.dirname(record), exist_ok=True)
    with open(record, "w") as handle:
        handle.write(env_file)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # A session must start also when the shim cannot.
        print(f"issue-flow start-shim: {error}", file=sys.stderr)
