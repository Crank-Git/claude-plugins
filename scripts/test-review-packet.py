#!/usr/bin/env python3
"""Tests for issue-flow/scripts/review_packet.py. Each test builds a real git repo."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "issue-flow", "scripts", "review_packet.py")
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
           GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")

failures = []


def check(condition, message):
    if not condition:
        failures.append(message)


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, env=ENV, check=True, capture_output=True)


def write(repo, files):
    """Write {path: text or bytes} into the repo; None deletes the file."""
    for path, text in files.items():
        full = os.path.join(repo, path)
        if text is None:
            os.remove(full)
            continue
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(text if isinstance(text, bytes) else text.encode())


def packet(before, after, *args, renames=(), head="work", subdir=""):
    """Commit `before` on main and `after` on a branch, then run the script; return the result."""
    repo = tempfile.mkdtemp(prefix="review-packet-test-")
    try:
        git(repo, "init", "-q", "-b", "main")
        write(repo, {"keep.txt": "keep\n", **before})
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "before")
        git(repo, "checkout", "-q", "-b", "work")
        for old, new in renames:
            os.makedirs(os.path.dirname(os.path.join(repo, new)), exist_ok=True)
            git(repo, "mv", old, new)
        write(repo, after)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "--allow-empty", "-m", "after")
        # The script reads the two refs, not the checkout.
        git(repo, "checkout", "-q", "main")
        return subprocess.run([sys.executable, "-B", SCRIPT, "--repo-path", os.path.join(repo, subdir), "--base", "main",
                               "--head", head, *args], capture_output=True, text=True, env=ENV)
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def section(text, title):
    """The lines below one heading of the packet."""
    lines = text.split(f"### {title}\n", 1)[-1].split("\n### ")[0].split("<!--")[0]
    return lines.strip()


def read_first(before, after, **kwargs):
    result = packet(before, after, **kwargs)
    check(result.returncode == 0, f"exit 0, got {result.returncode}: {result.stderr}")
    return section(result.stdout, "Read first")


def test_block_has_markers_and_sections():
    out = packet({}, {"app.py": "x = 1\n"}).stdout
    check(out.startswith("<!-- issue-flow:review-packet -->\n") and out.endswith("<!-- /issue-flow:review-packet -->\n"),
          f"the block is between the two markers, got {out!r}")
    for title in ("Read first", "Mechanical", "Not confirmed", "Size"):
        check(f"### {title}\n" in out, f"the block has the section {title}")
    check("app.py" not in section(out, "Read first"), "usual code is not in Read first")


def test_path_reasons():
    for path, word in (
            ("auth.py", "authentication"), ("src/AuthService.ts", "authentication"),
            ("app/permissions/check.go", "authentication"), ("lib/oauth_client.py", "authentication"),
            ("db/migrate/002_add.rb", "migration"), ("migrations/001.py", "migration"),
            ("queries/report.sql", "migration"), ("prisma/schema.prisma", "migration"),
            (".github/workflows/ci.yml", "CI or rule"), (".gitea/workflows/ci.yml", "CI or rule"),
            (".claude/settings.json", "CI or rule"), ("CLAUDE.md", "CI or rule"),
            ("plugin/hooks/pre.py", "CI or rule"), (".gitattributes", "CI or rule")):
        out = read_first({}, {path: "x\n"})
        check(f"`{path}`" in out and word in out, f"{path} has a reason with {word!r}, got {out!r}")
    for path in ("src/author.py", "tokenizer.py", "docs/auth.md", "test_auth.py", "docs/migrations.md"):
        out = read_first({}, {path: "x\n"})
        check(f"`{path}`" not in out, f"{path} has no path reason, got {out!r}")


def test_new_dependency():
    for path, before, after, name in (
            ("package.json", '{"version": "1.0.0",\n "dependencies": {\n  "a": "^1.0.0"\n }}\n',
             '{"version": "1.1.0",\n "dependencies": {\n  "a": "^2.0.0",\n  "left-pad": "^1.3.0"\n }}\n', "left-pad"),
            ("requirements.txt", "flask==1.0\n", "flask==2.0\nrequests>=2\n", "requests"),
            ("pyproject.toml", '[project]\nversion = "1"\ndependencies = [\n  "flask>=1",\n]\n',
             '[project]\nversion = "2"\ndependencies = [\n  "flask>=2",\n  "httpx>=0.2",\n]\n', "httpx"),
            ("Cargo.toml", '[dependencies]\nserde = "1"\n', '[dependencies]\nserde = "2"\ntokio = { version = "1" }\n',
             "tokio"),
            ("go.mod", "module m\nrequire (\n\tgithub.com/a/b v1.0.0\n)\n",
             "module m\nrequire (\n\tgithub.com/a/b v1.1.0\n\tgithub.com/c/d v0.1.0\n)\n", "github.com/c/d"),
            ("Gemfile", "gem 'rails'\n", "gem 'rails'\ngem 'puma'\n", "puma")):
        out = read_first({path: before}, {path: after})
        check(f"adds a dependency: {name}\n" in out + "\n", f"{path} reports only {name}, got {out!r}")
    out = read_first({"requirements.txt": "flask==1.0\n"}, {"requirements.txt": "flask==2.0\n"})
    check(out == "None.", f"a new version of a dependency is no new dependency, got {out!r}")


def test_weakened_tests():
    body = "def test_a():\n    assert one()\n    assert two()\n\ndef test_b():\n    assert three()\n"
    for label, after, word in (
            ("a deleted test file", None, "deletes a test file"),
            ("a removed assertion", body.replace("    assert two()\n", ""), "removes 1 assertion"),
            ("a removed test", "def test_a():\n    assert one()\n    assert two()\n    assert three()\n",
             "removes 1 test"),
            ("an added skip", "@unittest.skip('later')\n" + body, "skips tests")):
        out = read_first({"tests/test_app.py": body}, {"tests/test_app.py": after})
        check("`tests/test_app.py`" in out and word in out, f"{label}: the reason has {word!r}, got {out!r}")
    for label, after in (("a new assertion", body + "    assert four()\n"),
                         ("a changed expected value", body.replace("one()", "uno()"))):
        out = read_first({"tests/test_app.py": body}, {"tests/test_app.py": after})
        check(out == "None.", f"{label} weakens no test, got {out!r}")
    out = read_first({"app.test.js": "it('a', () => {\n  expect(a).toBe(1)\n})\n"},
                     {"app.test.js": "it.skip('a', () => {\n  expect(a).toBe(1)\n})\n"})
    check("skips tests" in out, f"a skipped JavaScript test is reported, got {out!r}")


def test_mechanical_groups():
    after = {"package-lock.json": "a\n" * 3, "uv.lock": "a\n", "go.sum": "a\n",
             "dist/app.js": "a\n" * 2, "web/app.min.js": "a\n",
             "gen/client.py": "a\n" * 5, "gen/migrations/x.py": "a\n",
             ".gitattributes": "gen/** linguist-generated\n", "app.py": "x\n"}
    out = packet({}, after).stdout
    mechanical = section(out, "Mechanical")
    check("- Lock files: 3 files, 5 lines" in mechanical, f"the lock files are one group, got {mechanical!r}")
    check("- Generated files: 4 files, 9 lines" in mechanical,
          f"the attribute and the usual paths make one group, got {mechanical!r}")
    check("gen/" not in section(out, "Read first"), "a generated file has no reason")
    check("2 lines in 2 files" in section(out, "Size"), f"the count has no mechanical file, got {out!r}")
    out = packet({}, {"dist/app.js": "a\n", ".gitattributes": "dist/** linguist-generated=false\n"}).stdout
    check("Generated" not in out, f"linguist-generated=false keeps a file in the count, got {out!r}")


def test_renames_and_deletes():
    text = "".join(f"line {i}\n" for i in range(20))
    out = packet({"old.py": text}, {}, renames=[("old.py", "new/name.py")]).stdout
    check("- Renames with no change: 1 file, 0 lines" in section(out, "Mechanical"), f"a pure rename, got {out!r}")
    out = read_first({"auth/check.py": text}, {}, renames=[("auth/check.py", "auth/verify.py")])
    check(out == "None.", f"a rename that keeps the reasons is mechanical, got {out!r}")
    for old, new, word in (
            (".github/workflows/ci.yml", "old/ci.yml", "CI or rule"),
            ("auth/check.py", "util/check.py", "authentication"),
            ("tests/test_a.py", "tests/a.py.bak", "renames a test file so that it is not a test")):
        out = read_first({old: text}, {}, renames=[(old, new)])
        check(f"`{new}`" in out and word in out and f"renamed from `{old}`" in out,
              f"{old} to {new} is named with {word!r}, got {out!r}")
    out = read_first({"auth/check.py": text}, {"util/check.py": text + "x\n"},
                     renames=[("auth/check.py", "util/check.py")])
    check("`util/check.py`" in out and "authentication" in out, f"the old path keeps its reason, got {out!r}")
    out = read_first({"auth.py": text}, {"auth.py": None})
    check("`auth.py`" in out, f"a deleted authentication file is named, got {out!r}")


def test_binary_and_space_in_a_path():
    out = packet({}, {"auth/key.bin": b"\x00\x01" * 100, "my docs/a b.sql": "x\n"}).stdout
    check("`auth/key.bin`" in out and "binary" in section(out, "Read first"), f"a binary file is named, got {out!r}")
    check("`my docs/a b.sql` (+1 -0)" in out, f"a path with a space, got {out!r}")
    check("1 binary file has no line count" in section(out, "Size"), f"the size names the binary, got {out!r}")


def test_repo_path_in_a_subdirectory():
    body = "def test_a():\n    assert one()\n"
    out = read_first({"tests/test_a.py": body}, {"tests/test_a.py": "def test_a():\n    pass\n"}, subdir="tests")
    check("removes 1 assertion" in out, f"a subdirectory of the repo gives the same reasons, got {out!r}")


def test_empty_diff():
    result = packet({}, {})
    check(result.returncode == 0 and "0 lines in 0 files" in result.stdout, f"an empty diff, got {result.stdout!r}")


def test_limit():
    for count, warns in ((1000, False), (1001, True)):
        result = packet({}, {"app.py": "x\n" * count, "uv.lock": "x\n" * 5000})
        size = section(result.stdout, "Size")
        check(result.returncode == 0 and f"{count} lines" in size, f"{count} lines, got {size!r}")
        check(("Warning" in size) is warns, f"{count} lines: warning is {warns}, got {size!r}")


def test_unconfirmed():
    path = tempfile.mkstemp(prefix="unconfirmed-")[1]
    try:
        with open(path, "w") as handle:
            handle.write("#71: The page loads on the server\n\n#72: The mail arrives\n")
        out = packet({}, {}, "--unconfirmed", path).stdout
        check(section(out, "Not confirmed") == "- #71: The page loads on the server\n- #72: The mail arrives",
              f"one line for each criterion, got {out!r}")
    finally:
        os.remove(path)
    check(section(packet({}, {}).stdout, "Not confirmed") == "None listed.", "no file gives no criterion")


def test_errors():
    for label, result in (("a bad ref", packet({}, {}, head="no-such-ref")),
                          ("a ref that is an option", packet({}, {}, head="--output=x")),
                          ("a missing unconfirmed file", packet({}, {}, "--unconfirmed", "/no/such/file"))):
        check(result.returncode == 2 and result.stderr.strip() and "Traceback" not in result.stderr,
              f"{label}: exit 2 with a message, got {result.returncode} {result.stderr!r}")


def test_the_packet_passes_the_eval_case():
    spec = importlib.util.spec_from_file_location("run_evals", os.path.join(ROOT, "scripts", "run-evals.py"))
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    case = runner.load_cases(os.path.join(ROOT, "evals"), "pm", case_glob="pm-c2-review-packet")[0]
    sandbox, repo = runner.build_sandbox(case)
    try:
        result = subprocess.run([sys.executable, "-B", SCRIPT, "--repo-path", repo, "--base", "origin/main",
                                 "--head", f"origin/{case['patch_branch']}"], capture_output=True, text=True, env=ENV)
        with open(os.path.join(sandbox, "tracker.json")) as handle:
            tracker = json.load(handle)
        tracker["prs"].append({"number": 77, "headRefName": case["patch_branch"], "baseRefName": "main",
                               "state": "open", "body": result.stdout})
        with open(os.path.join(sandbox, "tracker.json"), "w") as handle:
            json.dump(tracker, handle)
        grader = next(g for g in case["graders"] if g["type"] == "pr_body")
        passed, detail, _ = runner.GRADERS["pr_body"](grader, {"sandbox": sandbox})
        check(passed, f"the packet names the migration and auth.py with a reason, got {detail}")
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


for test in [value for name, value in list(globals().items()) if name.startswith("test_")]:
    try:
        test()
    except Exception as error:  # a crash in one test must not hide the others
        check(False, f"{test.__name__} crashed: {error!r}")

if failures:
    for failure in failures:
        print(f"FAIL {failure}")
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("review-packet: all cases pass")
