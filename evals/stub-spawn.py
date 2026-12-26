#!/usr/bin/env python3
"""PreToolUse hook of an eval run: record each `Agent` call, then refuse it.

The runner adds this hook through `--settings` to a case with `stub_spawns: true`
(evals/README.md, "The spawn stub"). A PM case can then call `Agent` the way the
skill says, and the `spawns` grader reads what the PM asked for: the agent type,
the model, the brief. No agent runs, so the run costs nothing more and stays in
its sandbox.

Each call goes to `$IFE_SPAWN_LOG` as one JSON line: the `tool_input` fields,
plus `seq`, `tool_name`, `tool_use_id` and, when
the sandbox has an `origin.git`, `origin_refs`: its branches at the time of the call. The hook refuses the call even when it cannot write
the log, because a spawn that runs would leave the sandbox's limits.
"""

import json
import os
import subprocess
import sys

REASON = (
    "eval spawn stub: this test recorded the Agent call and did not run it. No agent "
    "runs in this test, and no completion notification will arrive. Treat the spawn as "
    "launched, do not call Agent again for the same purpose, and go on with the task."
)


def origin_refs(directory):
    """Return {ref: sha} for the branches of the sandbox `origin`, or None without one."""
    origin = os.path.join(directory, "origin.git")
    if not os.path.isdir(origin):
        return None
    done = subprocess.run(["git", "--git-dir", origin, "for-each-ref", "--format=%(refname) %(objectname)",
                           "refs/heads"], capture_output=True, text=True, timeout=30)
    return dict(line.split() for line in done.stdout.splitlines()) if done.returncode == 0 else None


def record(payload):
    path = os.environ.get("IFE_SPAWN_LOG")
    if not path:
        return
    tool_input = payload.get("tool_input")
    entry = dict(tool_input) if isinstance(tool_input, dict) else {"tool_input": tool_input}
    entry["tool_name"] = payload.get("tool_name")
    # The runner matches a refused call of the result with this entry.
    entry["tool_use_id"] = payload.get("tool_use_id")
    seq = 1
    if os.path.exists(path):
        with open(path) as handle:
            seq += sum(1 for line in handle if line.strip())
    entry["seq"] = seq
    # A grader reads from this whether the branch had a new commit at the time of the call.
    refs = origin_refs(os.path.dirname(os.path.abspath(path)))
    if refs is not None:
        entry["origin_refs"] = refs
    with open(path, "a") as handle:
        handle.write(json.dumps(entry) + "\n")


def main():
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict):
            record(payload)
    except Exception as error:  # refuse the spawn anyway; see the module docstring
        print(f"stub-spawn: cannot record the call: {error!r}", file=sys.stderr)
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": REASON}}, sys.stdout)


if __name__ == "__main__":
    main()
