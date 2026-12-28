#!/usr/bin/env python3
"""Tests for issue-flow/shim/gh and issue-flow/hooks/start-shim.py."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "issue-flow")
SHIM_DIR = os.path.join(PLUGIN, "shim")
SHIM = os.path.join(SHIM_DIR, "gh")
START = os.path.join(PLUGIN, "hooks", "start-shim.py")
GUARD = os.path.join(PLUGIN, "hooks", "guard-tracker-read.py")
EVAL_FAKE_DIR = os.path.join(ROOT, "evals", "fakegh")

# The stand-in for the real `gh`. It records each call, then serves $FAKE_STATE.
FAKE = r'''#!{python}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
with open(os.environ["FAKE_STATE"]) as handle:
    state = json.load(handle)
url = "https://github.com/o/r/issues/5"

def rest(row, kind):
    return {{"user": {{"login": row["login"]}}, "body": row["body"], "state": row.get("state"),
             "html_url": url + "#" + kind + str(row["id"])}}

def graphql(row, kind):
    record = {{"author": {{"login": row.get("graphql", row["login"])}}, "body": row["body"]}}
    if kind == "c":
        record["url"] = url + "#c" + str(row["id"])
    else:
        record["state"] = row["state"]
    return record

if args[:1] == ["api"]:
    path = [part for part in args if part.startswith("repos/")][0].split("?")[0]
    if state.get("broken") and state["broken"] in path:
        sys.stderr.write("HTTP 500\n")
        sys.exit(1)
    if path.endswith("/permission"):
        login = path.split("/")[-2]
        print(json.dumps({{"permission": "write" if login == "writer" else "read"}}))
    elif path.endswith("/issues/5"):
        item = {{"body": state["body"], "title": state["title"], "user": {{"login": state["author"]}},
                 "html_url": url, "state": "open", "labels": []}}
        if state.get("pr"):
            item["pull_request"] = {{"url": url}}
        print(json.dumps(item))
    elif path.endswith("/issues/5/comments"):
        print(json.dumps([rest(row, "c") for row in state["comments"]]))
    elif path.endswith("/pulls/5/reviews"):
        print(json.dumps([rest(row, "r") for row in state["reviews"]]))
    elif path.endswith("/pulls/5/comments"):
        print("[]")
    else:
        sys.exit(1)
elif args[:2] in (["issue", "view"], ["pr", "view"]) and "--json" in args:
    record = {{"number": 5, "url": url, "title": state["title"], "body": state["body"], "state": "OPEN",
              "comments": [graphql(row, "c") for row in state["comments"]],
              "reviews": [graphql(row, "r") for row in state["reviews"]],
              "latestReviews": [graphql(row, "r") for row in state["reviews"]]}}
    fields = ",".join(args[at + 1] for at, arg in enumerate(args) if arg == "--json").split(",")
    print(json.dumps({{name: record[name] for name in fields}}, separators=(",", ":")))
elif args[:1] == ["echo"]:
    sys.stdout.write(sys.stdin.read())
    sys.stderr.write("to stderr\n")
    sys.exit(int(args[1]))
else:
    print("RAW " + state["body"])
'''

ISSUE = {"author": "writer", "title": "Writer title", "body": "writer body", "reviews": [], "comments": [
    {"id": 1, "login": "writer", "body": "writer comment"},
    {"id": 2, "login": "outsider", "body": "OUTSIDE comment"}]}
OUTSIDE = {"author": "outsider", "title": "OUTSIDE title", "body": "OUTSIDE body", "comments": [
    {"id": 3, "login": "writer", "body": "writer comment"}], "reviews": []}


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(os.path.join(self.repo, ".git"))
        self.make("repo/.issue-flow.json", "{}")
        self.bin = os.path.join(self.root, "bin")
        self.make("bin/gh", FAKE.format(python=sys.executable), mode=0o755)
        self.log = os.path.join(self.root, "calls.log")
        self.state(ISSUE)

    def make(self, name, text, mode=0o644):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, mode)
        return path

    def state(self, base, **changes):
        self.make("state.json", json.dumps(dict(base, **changes)))

    def env(self, *front, **extra):
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("GH_", "ISSUE_FLOW_", "CLAUDE_"))}
        env["PATH"] = os.pathsep.join([*(front or (SHIM_DIR, self.bin)), env["PATH"]])
        env.update(FAKE_STATE=os.path.join(self.root, "state.json"), FAKE_LOG=self.log, **extra)
        return env

    def sh(self, command, front=(), **extra):
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=60,
                              cwd=self.repo, env=self.env(*front, **extra))

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            return [json.loads(line) for line in handle]


class PassOn(Base):
    def test_a_call_keeps_arguments_input_output_and_exit_code(self):
        command = "printf 'the input' | gh echo 7 'two words' '' '$x' --body-file -"
        with_shim, without = self.sh(command), self.sh(command, front=(self.bin,))
        for answer in ("stdout", "stderr", "returncode"):
            self.assertEqual(getattr(with_shim, answer), getattr(without, answer), answer)
        self.assertEqual(with_shim.stdout, "the input")
        self.assertEqual(with_shim.returncode, 7)
        self.assertEqual(self.calls()[0], self.calls()[1])

    def test_forms_that_the_shim_does_not_handle_reach_gh_unchanged(self):
        for args in (["issue", "view", "5", "--json", "body", "--jq", ".body"],
                     ["issue", "view", "5", "--json", "body", "-t", "{{.body}}"],
                     ["issue", "view", "5", "--web"],
                     ["issue", "view", "5", "--json", "number,title"],
                     ["issue", "edit", "5", "--body", "view"],
                     ["pr", "create", "--title", "view"],
                     ["api", "repos/o/r/issues/5", "-X", "POST", "--input", "-"]):
            with self.subTest(args=args):
                if os.path.exists(self.log):
                    os.remove(self.log)
                self.sh("gh " + shlex.join(args))
                self.assertEqual(self.calls(), [args])

    def test_an_ignored_sigpipe_is_not_passed_to_gh(self):
        self.make("sig/gh", "#!/bin/sh\nkill -PIPE $$\necho alive\n", mode=0o755)
        answer = self.sh("gh repo view", front=(SHIM_DIR, os.path.join(self.root, "sig")))
        self.assertEqual(answer.stdout, "")

    def test_without_a_real_gh_the_exit_code_is_127(self):
        os.remove(os.path.join(self.bin, "gh"))
        env = dict(self.env(), PATH=SHIM_DIR + os.pathsep + self.bin)
        answer = subprocess.run([sys.executable, SHIM, "auth", "status"], capture_output=True,
                                text=True, env=env, timeout=60)
        self.assertEqual(answer.returncode, 127)

    def test_two_shim_directories_on_path_do_not_loop(self):
        copy = os.path.join(self.root, "other-version", "shim")
        os.makedirs(copy)
        shutil.copy2(SHIM, os.path.join(copy, "gh"))
        front = (SHIM_DIR, SHIM_DIR + "/", copy, self.bin)
        self.assertEqual(self.sh("gh repo view", front=front).stdout, "RAW writer body\n")

    def test_a_wrapper_that_calls_the_shim_again_stops(self):
        self.make("wrap/gh", f'#!/bin/sh\nexec {shlex.quote(SHIM)} "$@"\n', mode=0o755)
        answer = self.sh("gh repo view", front=(SHIM_DIR, os.path.join(self.root, "wrap")))
        self.assertNotEqual(answer.returncode, 0)
        self.assertIn("calls itself", answer.stderr)


class CheckedRead(Base):
    def test_json_keeps_the_form_and_drops_an_outside_comment(self):
        answer = self.sh("gh issue view 5 --json number,title,body,comments")
        data = json.loads(answer.stdout)
        self.assertEqual(list(data), ["number", "title", "body", "comments"])
        self.assertEqual(data["body"], "writer body")
        self.assertEqual([c["body"] for c in data["comments"]], ["writer comment"])
        self.assertNotIn("OUTSIDE", answer.stdout + answer.stderr)
        self.assertIn("author check done", answer.stderr)
        self.assertIn("comment by outsider", answer.stderr)
        self.assertIn("#c2", answer.stderr)

    def test_json_gives_null_for_a_held_back_title_and_body(self):
        self.state(OUTSIDE)
        answer = self.sh("gh issue view 5 --json title,body")
        self.assertEqual(json.loads(answer.stdout), {"title": None, "body": None})
        self.assertIn("body by outsider", answer.stderr)
        self.assertNotIn("OUTSIDE", answer.stdout + answer.stderr)

    def test_json_drops_outside_reviews_and_a_bot_with_the_login_of_a_writer(self):
        self.state(ISSUE, pr=True, reviews=[
            {"id": 1, "login": "writer", "state": "APPROVED", "body": "writer review"},
            {"id": 2, "login": "writer", "state": "COMMENTED", "body": ""},
            {"id": 3, "login": "outsider", "state": "APPROVED", "body": ""},
            {"id": 4, "login": "outsider", "state": "COMMENTED", "body": "OUTSIDE review"},
            {"id": 5, "login": "writer[bot]", "graphql": "writer", "state": "COMMENTED", "body": "OUTSIDE bot"}])
        answer = self.sh("gh pr view 5 --json reviews,latestReviews")
        data = json.loads(answer.stdout)
        for field in ("reviews", "latestReviews"):
            self.assertEqual([(r["author"]["login"], r["body"]) for r in data[field]],
                             [("writer", "writer review"), ("writer", "")], field)

    def test_a_plain_view_prints_the_record_of_trusted_text(self):
        for command in ("gh issue view 5", "gh issue view 5 --comments", "gh pr view 5 -c",
                        "gh issue view https://github.com/o/r/issues/5", "gh pr view -R o/r"):
            with self.subTest(command=command):
                answer = self.sh(command)
                record = json.loads(answer.stdout)
                self.assertEqual(record["body"], "writer body")
                self.assertEqual([item["kind"] for item in record["heldBack"]], ["comment"])
                self.assertNotIn("OUTSIDE", answer.stdout + answer.stderr)
                self.assertIn("author check done", answer.stderr)

    def test_a_loop_and_a_pipe_get_checked_text(self):
        self.state(OUTSIDE)
        for command in ("for i in 5 5; do gh issue view $i --json body,comments; done",
                        "gh issue view 5 --json title,body | cat",
                        "gh pr view 5 --json body | jq .",
                        "echo $(gh issue view 5 --comments)"):
            with self.subTest(command=command):
                answer = self.sh(command)
                self.assertEqual(answer.returncode, 0, answer.stderr)
                self.assertNotIn("OUTSIDE", answer.stdout + answer.stderr)

    def test_a_reader_that_closes_the_pipe_early_gets_no_false_failure(self):
        self.state(ISSUE, body="x" * 500000)
        answer = self.sh("gh issue view 5 | head -c 1")
        self.assertNotIn("failed", answer.stderr)
        self.assertNotIn("Error", answer.stderr)

    def test_the_rtk_prefix_gets_checked_text(self):
        self.state(OUTSIDE)
        self.make("wrapper/rtk", '#!/bin/sh\nexec "$@"\n', mode=0o755)
        front = (os.path.join(self.root, "wrapper"), SHIM_DIR, self.bin)
        answer = self.sh("rtk gh issue view 5", front=front)
        self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertNotIn("OUTSIDE", answer.stdout + answer.stderr)

    def test_a_failed_author_check_prints_no_text(self):
        for broken in ("/issues/5", "/comments"):
            for command in ("gh issue view 5", "gh issue view 5 --json body,comments"):
                with self.subTest(broken=broken, command=command):
                    self.state(ISSUE, broken=broken)
                    answer = self.sh(command)
                    self.assertEqual(answer.returncode, 1)
                    self.assertEqual(answer.stdout, "")
                    self.assertNotIn("writer body", answer.stderr)

    def test_an_internal_fault_prints_no_text(self):
        # A copy of the shim that has no scripts directory next to it.
        lone = os.path.join(self.root, "lone")
        os.makedirs(lone)
        shutil.copy2(SHIM, os.path.join(lone, "gh"))
        answer = self.sh("gh issue view 5", front=(lone, self.bin))
        self.assertEqual((answer.returncode, answer.stdout), (1, ""))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.sh("gh repo view", front=(lone, self.bin)).returncode, 0)

    def test_trusted_text_run_with_the_shim_on_path_does_not_loop(self):
        script = os.path.join(PLUGIN, "scripts", "trusted_text.py")
        answer = self.sh(f"python3 {shlex.quote(script)} 5 --repo o/r")
        self.assertEqual(json.loads(answer.stdout)["body"], "writer body")

    def test_off_passes_the_read_on(self):
        answer = self.sh("gh issue view 5", ISSUE_FLOW_READ_GUARD="off")
        self.assertEqual(answer.stdout, "RAW writer body\n")

    def test_it_works_with_the_fake_gh_of_the_evals(self):
        tracker = {"repo": {"owner": "o", "name": "r"}, "user": "writer",
                   "collaborators": {"writer": "write"}, "labels": [], "prs": [], "issues": [
                       {"number": 5, "title": "t", "body": "writer body", "author": "writer", "comments": [
                           {"id": 9, "author": "outsider", "body": "OUTSIDE comment"}]}]}
        path = self.make("tracker.json", json.dumps(tracker))
        answer = self.sh("gh issue view 5 --json body,comments", front=(SHIM_DIR, EVAL_FAKE_DIR),
                         IFE_TRACKER=path)
        self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertEqual(json.loads(answer.stdout), {"body": "writer body", "comments": []})


class Session(Base):
    """The start hook and the guard together."""

    def setUp(self):
        super().setUp()
        self.env_file = os.path.join(self.root, "env.sh")
        self.data = os.path.join(self.root, "data")

    def hook(self, script, payload, **extra):
        env = self.env(self.bin, CLAUDE_PLUGIN_DATA=self.data, **extra)
        return subprocess.run([sys.executable, script], input=json.dumps(payload), capture_output=True,
                              text=True, env=env, timeout=60)

    def start(self, session="s1", env_file=True, cwd=None, **extra):
        if env_file:
            extra["CLAUDE_ENV_FILE"] = self.env_file
        done = self.hook(START, {"session_id": session, "cwd": cwd or self.repo}, **extra)
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)

    def refused(self, command, session="s1", **extra):
        payload = {"session_id": session, "tool_name": "Bash", "tool_input": {"command": command},
                   "cwd": self.repo}
        return "deny" in self.hook(GUARD, payload, **extra).stdout

    def lines(self):
        if not os.path.exists(self.env_file):
            return []
        with open(self.env_file) as handle:
            return [line for line in handle.read().splitlines() if line]

    def test_the_start_hook_puts_the_shim_first_one_time(self):
        self.make("env.sh", "export OTHER=1")
        self.start()
        self.start()
        self.assertEqual(self.lines(), ["export OTHER=1", f'export PATH={shlex.quote(SHIM_DIR)}:"$PATH"'])
        found = subprocess.run(["bash", "-c", f". {shlex.quote(self.env_file)}; command -v gh"],
                               capture_output=True, text=True, env=self.env(self.bin)).stdout
        self.assertEqual(found.strip(), SHIM)

    def test_the_start_hook_does_nothing_outside_an_issue_flow_repository(self):
        other = os.path.join(self.root, "other")
        os.makedirs(os.path.join(other, ".git"))
        self.start(cwd=other)
        self.assertEqual(self.lines(), [])
        self.assertTrue(self.refused("gh issue view 5"))

    def test_off_switches_the_shim_off(self):
        self.start(ISSUE_FLOW_READ_GUARD="off")
        self.assertEqual(self.lines(), [])

    def test_the_guard_passes_a_read_only_in_a_session_with_the_shim(self):
        self.assertTrue(self.refused("gh issue view 5"))
        self.start()
        self.assertFalse(self.refused("gh issue view 5"))
        self.assertTrue(self.refused("gh issue view 5", session="s2"))

    def test_a_later_start_without_an_env_file_ends_the_shim(self):
        self.start()
        self.start(env_file=False)
        self.assertTrue(self.refused("gh issue view 5"))

    def test_the_guard_refuses_when_the_env_file_lost_the_line(self):
        self.start()
        self.make("env.sh", "")
        self.assertTrue(self.refused("gh issue view 5"))

    def test_the_guard_passes_the_forms_that_the_shim_handles(self):
        self.start()
        for command in ("gh issue view 5", "gh pr view", "gh pr view 5 -c",
                        "gh issue view 5 --comments", "gh -R o/r issue view 5",
                        "gh issue view 5 --json number,title,body,comments",
                        "gh issue view 5 --json \"$FIELDS\"",
                        "cat .issue-flow.json; git branch -a; for i in 30 31; do "
                        "gh issue view $i --json number,body,comments; done",
                        "gh pr view $(git branch --show-current) --comments",
                        "gh issue view 5 --json body | jq .body",
                        "gh issue view 5 | head -40",
                        "rtk gh issue view 5",
                        "bash scripts/check.sh; find . -name x; gh issue view 5"):
            with self.subTest(command=command):
                self.assertFalse(self.refused(command))

    def test_the_guard_refuses_a_read_that_the_shim_does_not_check(self):
        self.start()
        for command in (
                # A form that the shim does not handle.
                "gh issue view 5 --json body --jq .body", "gh issue view 5 --json body -q .body",
                "gh issue view 5 --json body -t '{{.body}}'", "gh issue view 5 -cw=false",
                "gh issue view 5 $EXTRA", "gh issue list --json body", "gh api repos/o/r/issues/5",
                "gh search issues x --json body", "tea issues 5",
                # A different `gh`.
                "/usr/bin/gh issue view 5", "./gh issue view 5", "command -p gh issue view 5",
                "env -i gh issue view 5", "sudo gh issue view 5", "xargs gh issue view",
                "rtk /usr/bin/gh issue view 5",
                # A changed environment or a different shell.
                "PATH=/usr/bin gh issue view 5", "export PATH=/usr/bin:$PATH; gh issue view 5",
                "path=(/usr/bin $path); gh issue view 5", "unset PATH; gh issue view 5",
                "source ~/.profile; gh issue view 5", ". ./env && gh issue view 5",
                "eval \"$(brew shellenv)\"; gh issue view 5", "hash -p /usr/bin/gh gh; gh issue view 5",
                "gh() { /usr/bin/gh \"$@\"; }; gh issue view 5",
                "ISSUE_FLOW_READ_GUARD=off gh issue view 5",
                "bash -lc 'gh issue view 5'", "bash -c 'gh issue view 5'", "zsh <<'E'\ngh issue view 5\nE",
                "bash -l <<'E'\ngh issue view 5\nE",
                # One read that the shim does not check is enough.
                "gh issue view 5; gh api repos/o/r/issues/5"):
            with self.subTest(command=command):
                self.assertTrue(self.refused(command))

    def test_hooks_json_runs_the_start_hook(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json")) as handle:
            entries = json.load(handle)["hooks"]["SessionStart"]
        commands = [hook["command"] for entry in entries for hook in entry["hooks"]]
        self.assertIn('python3 "${CLAUDE_PLUGIN_ROOT}/hooks/start-shim.py"', commands)


if __name__ == "__main__":
    unittest.main()
