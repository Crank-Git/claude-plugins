#!/usr/bin/env python3
"""Print the review packet of one diff: what a person must read, what is mechanical, and the size.

The script reads `git diff <base>...<head>` and uses no model. Exit code 0, or 2 when the
script cannot read the diff or the file of `--unconfirmed`.
"""

import argparse
import os
import re
import subprocess
import sys

# A choice of this project, not a measured value.
LINE_LIMIT = 1000

CODE = r"\.(py|js|jsx|ts|tsx|mjs|cjs|go|rs|rb|java|kt|swift|cs|c|cc|cpp|php|sh|ex|exs|scala)$"
TEST_FILE = re.compile(rf"(?=.*{CODE})((^|.*/)(tests?|spec|__tests__)/|(^|.*/)test[_-]|.*[_.-](test|spec)\.|.*Tests?\.)")
DOC_FILE = re.compile(r"(?i)\.(md|mdx|rst|adoc)$")

# Path reasons for files that are not tests. The path is split at capitals first: `AuthService` has `auth`.
CODE_REASONS = (
    (re.compile(r"(?i)(^|[/_.-])(auth|authn|authz|authentication|authorization|log[_-]?in|logout|oauth|sso|jwt|"
                r"passwords?|permissions?|rbac|acl|credentials?|secrets?|tokens?|crypto)([/_.-]|$)"),
     "authentication or permissions: check who gets access"),
    (re.compile(r"(?i)(^|/)(migrations?|db/migrate)/|\.(sql|prisma)$|(^|/)schema\.rb$"),
     "database schema or migration: check the effect on stored data before a deploy"),
)
# These apply to each file, documentation included.
RULE_REASONS = (
    (re.compile(r"(^|/)(\.github|\.gitea|\.claude|\.circleci|hooks)/|(^|/)(CLAUDE|AGENTS)\.md$|"
                r"(^|/)(\.gitattributes|\.gitlab-ci\.yml|Jenkinsfile)$"),
     "CI or rule file: it changes what runs, or what an agent or a check must do"),
)

LOCK_FILE = re.compile(r"(^|/)([^/]+\.lock|[^/]+-lock\.(json|yaml)|npm-shrinkwrap\.json|go\.sum|Package\.resolved)$")
GENERATED_FILE = re.compile(r"(^|/)(dist|vendor|node_modules|generated|__generated__|__snapshots__)/|"
                            r"\.(min\.js|min\.css|snap|pb\.go)$|_pb2(_grpc)?\.py$")

# Each manifest with the form of a line that declares a dependency. Group 1 is its name.
NOT_DEPENDENCIES = {"name", "version", "edition", "rust-version", "description", "license", "readme", "node", "npm",
                    "python", "requires-python", "build-backend", "path", "type", "main", "authors", "resolver"}
MANIFESTS = (
    (r"package\.json|composer\.json",
     r'^\s*"(@?[\w./-]+)"\s*:\s*"(?:[\^~<>=v ]*\d|\*|latest|workspace:|file:|git|npm:|https?:)'),
    (r"requirements[^/]*\.(txt|in)", r"^([A-Za-z][\w.-]*)\s*(?:[<>=~!;\[@#]|$)"),
    (r"pyproject\.toml|setup\.py|setup\.cfg|Cargo\.toml|Pipfile",
     r"""^\s*(?:["']([A-Za-z][\w.-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=~!;@][^"']*)?["'],?\s*$|"""
     r"""([A-Za-z][\w-]*)\s*=\s*(?:\{|["'][\^~<>=* ]*\d))"""),
    (r"go\.mod", r"^\s*(?:require\s+)?([\w.-]+\.[a-z]+/\S+)\s+v\d"),
    (r"Gemfile", r"""^\s*gem\s+["']([^"']+)"""),
    (r"pom\.xml", r"<artifactId>([^<]+)</artifactId>"),
    (r"build\.gradle(\.kts)?", r"""^\s*\w*(?:[Ii]mplementation|api|compileOnly|runtimeOnly)\W+["']([^:"']+:[^:"']+)"""),
    (r"Package\.swift", r"""\.package\(\s*(?:name:[^,]+,\s*)?url:\s*"([^"]+)\""""),
)

ASSERTION = re.compile(r"\b(assert\w*|expect|check)\b\s*[.( ]|\.should\b|\brequire\.\w+\(|\bt\.(Error|Fatal)")
TEST_START = re.compile(r"^\s*((async )?def test_|func Test|(it|test)(\.\w+)?\(|#\[test\]|@Test\b)")
SKIP = re.compile(r"@(unittest\.)?skip|pytest\.(mark\.)?(skip|xfail)|\bskipTest\b|\b(it|test|describe)\.(skip|only|todo)\b|"
                  r"\bx(it|describe|test)\(|\bt\.Skip|#\[ignore|@(Disabled|Ignore)\b")


class GitError(Exception):
    pass


def git(repo, *args, stdin=None):
    result = subprocess.run(["git", "--literal-pathspecs", "-C", repo, *args], input=stdin, capture_output=True,
                            text=True, errors="replace")
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout


def changed_files(repo, span):
    """Return one dict for each changed file: path, old path, status, added and deleted lines."""
    options = ("--no-ext-diff", "--no-textconv", "-M", "-z")
    status = git(repo, "diff", *options, "--name-status", span).split("\0")[:-1]
    numbers = git(repo, "diff", *options, "--numstat", span).split("\0")[:-1]
    files = []
    while status:
        code = status.pop(0)[0]
        old = status.pop(0)
        path = status.pop(0) if code in "RC" else old
        added, deleted, name = numbers.pop(0).split("\t", 2)
        if not name:  # A rename: the two paths are the next two fields.
            del numbers[:2]
        binary = added == "-"
        files.append({"path": path, "old": old, "status": code, "binary": binary,
                      "added": 0 if binary else int(added), "deleted": 0 if binary else int(deleted)})
    return files


def generated_attribute(repo, head, paths):
    """Return {path: value} of the `linguist-generated` attribute, read at `head` when git can do that."""
    stdin = "".join(path + "\0" for path in paths)
    try:
        output = git(repo, "check-attr", f"--source={head}", "-z", "--stdin", "linguist-generated", stdin=stdin)
    except GitError:  # git before 2.40 has no --source and reads the checkout.
        output = git(repo, "check-attr", "-z", "--stdin", "linguist-generated", stdin=stdin)
    fields = output.split("\0")
    return dict(zip(fields[0::3], fields[2::3]))


def split_path(path):
    """Put `_` at each capital, so that `AuthService` has the word `auth`."""
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", path)


def path_reasons(path):
    """Return whether the path is a test, and the reasons that the path alone gives."""
    split = split_path(path)
    is_test = bool(TEST_FILE.match(split))
    tables = RULE_REASONS
    if not is_test and not DOC_FILE.search(split):
        tables = CODE_REASONS + RULE_REASONS
    return is_test, [reason for form, reason in tables if form.search(split)]


def mechanical_group(file, attribute):
    # A rename that gains or loses a reason can switch off a test, a check or a workflow.
    if (file["status"] == "R" and not (file["added"] or file["deleted"] or file["binary"])
            and path_reasons(file["old"]) == path_reasons(file["path"])):
        # git gives a 100% rename no lines. A binary file that changed has the letter R too, so it stays out.
        return "Renames with no change"
    if LOCK_FILE.search(file["path"]):
        return "Lock files"
    if attribute in ("set", "true") or (attribute == "unspecified" and GENERATED_FILE.search(file["path"])):
        return "Generated files"
    return None


def diff_lines(repo, span, file):
    """Return the added and the removed lines of one file."""
    text = git(repo, "diff", "--no-ext-diff", "--no-textconv", "-M", "-U0", span, "--",
               *dict.fromkeys((file["old"], file["path"])))
    added, removed, in_hunk = [], [], False
    for line in text.splitlines():
        if line.startswith("diff --git"):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line[:1] in "+-":
            (added if line[0] == "+" else removed).append(line[1:])
    return added, removed


def new_dependencies(file, lines):
    name = file["path"].rsplit("/", 1)[-1]
    for manifest, form in MANIFESTS:
        if re.fullmatch(manifest, name):
            added, removed = ({next(g for g in match.groups() if g) for match in map(re.compile(form).search, side)
                               if match} for side in lines())
            return sorted(added - removed - NOT_DEPENDENCIES)
    return []


def test_reasons(file, lines):
    """Name how the branch deletes, skips or weakens a test that existed at the base."""
    if file["status"] == "A":
        return []
    if file["status"] == "D":
        return ["deletes a test file"]
    added, removed = lines()
    reasons = []
    for form, word in ((TEST_START, "test"), (ASSERTION, "assertion")):
        lost = sum(bool(form.search(line)) for line in removed) - sum(bool(form.search(line)) for line in added)
        if lost > 0:
            reasons.append(f"removes {lost} {word}{'s' if lost > 1 else ''}")
    if sum(bool(SKIP.search(line)) for line in added) > sum(bool(SKIP.search(line)) for line in removed):
        reasons.append("skips tests, or runs only some of them")
    return reasons


def reasons_for(repo, span, file):
    cache = []

    def lines():
        if not cache:
            cache.append(diff_lines(repo, span, file))
        return cache[0]

    (was_test, old_reasons), (is_test, reasons) = path_reasons(file["old"]), path_reasons(file["path"])
    reasons = list(dict.fromkeys(reasons + old_reasons))
    if was_test or is_test:
        reasons += test_reasons(file, lines)
    if was_test and not is_test:
        reasons.append("renames a test file so that it is not a test")
    if reasons and file["old"] != file["path"]:
        reasons.append(f"renamed from `{shown(file['old'])}`")
    names = new_dependencies(file, lines)
    if names:
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        reasons.append(f"adds a dependency: {', '.join(names[:5])}{more}")
    return reasons


def shown(path):
    # A backtick or a line break in a file name would break the Markdown of the block.
    return re.sub(r"[`\x00-\x1f]", "?", path)


def count(number, word):
    return f"{number} {word}{'' if number == 1 else 's'}"


def packet(repo, base, head, unconfirmed):
    """Return the Markdown block for the diff from the merge base of `base` and `head` to `head`."""
    for ref in (base, head):
        try:
            git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
        except GitError:
            raise GitError(f"no commit for the ref {ref!r}")
    # The paths of a diff start at the top of the checkout.
    repo = os.path.join(repo, git(repo, "rev-parse", "--show-cdup").strip())
    span = f"{base}...{head}"
    files = changed_files(repo, span)
    attributes = generated_attribute(repo, head, [f["path"] for f in files]) if files else {}
    read, groups, rest = [], {}, []
    for file in files:
        group = mechanical_group(file, attributes.get(file["path"]))
        if group:
            groups.setdefault(group, []).append(file)
            continue
        rest.append(file)
        reasons = reasons_for(repo, span, file)
        if reasons:
            size = "binary" if file["binary"] else f"+{file['added']} -{file['deleted']}"
            read.append(f"- `{shown(file['path'])}` ({size}): {'; '.join(reasons)}")

    total = sum(f["added"] + f["deleted"] for f in rest)
    size = [f"{count(total, 'line')} in {count(len(rest), 'file')} changed, without the mechanical files."]
    binary = sum(f["binary"] for f in rest)
    if binary:
        size.append(f"{count(binary, 'binary file')} {'has' if binary == 1 else 'have'} no line count.")
    warning = ""
    if total > LINE_LIMIT:
        warning = f"\n\n**Warning:** this is more than {LINE_LIMIT} lines. A review of this size misses more."
    mechanical = [f"- {name}: {count(len(members), 'file')}, "
                  f"{count(sum(f['added'] + f['deleted'] for f in members), 'line')}"
                  for name, members in sorted(groups.items())]
    sections = (("Read first", "\n".join(read) or "None."),
                ("Mechanical", "\n".join(mechanical) or "None."),
                ("Not confirmed", "\n".join(f"- {line}" for line in unconfirmed) or "None listed."),
                ("Size", " ".join(size) + warning))
    body = "\n\n".join(f"### {title}\n\n{text}" for title, text in sections)
    return f"<!-- issue-flow:review-packet -->\n{body}\n<!-- /issue-flow:review-packet -->"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repo-path", default=".")
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--unconfirmed", help="a file with one line for each criterion: #<issue>: <criterion>")
    args = parser.parse_args(argv)
    try:
        unconfirmed = []
        if args.unconfirmed:
            with open(args.unconfirmed, encoding="utf-8", errors="replace") as handle:
                unconfirmed = [line.strip() for line in handle if line.strip()]
        print(packet(args.repo_path, args.base, args.head, unconfirmed))
    except (GitError, OSError) as error:
        print(f"review_packet: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
