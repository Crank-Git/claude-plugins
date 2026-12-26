#!/usr/bin/env python3
"""PreToolUse guard: refuse a `Bash` command that prints tracker text directly.

The PM and the worker read the body, the comments and the reviews of an issue or a
pull request through `scripts/trusted_text.py`, which drops the text of a person
without write access (skills/issue-flow/references/collaboration.md). Measured
before this guard: the PM also read that text with `gh` in 41 of 42 eval runs
(evals/BASELINE.md, #128).

The guard denies a `gh` or `tea` call that prints that text, and the reason gives
the permitted command. It allows reads of metadata, each write, and text inside a
quoted argument of a different command. It works only in a repository that has
`.issue-flow.json`. `ISSUE_FLOW_READ_GUARD` is `deny` (default) or `off`; set it
in `.claude/settings.json` and start a new session.

An internal fault allows the call. The guard stops the usual direct read. It is not
a sandbox. It does not see:

- a call inside a script file;
- a program that a variable names (`GH=gh; $GH issue view 5`);
- an endpoint whose `repos/` part is in a variable (`gh api $R/issues/5`);
- a GraphQL query from a variable or a file (`query="$Q"`, `query=@<file>`, `--input`),
  because it can be a mutation;
- an MCP tool.

Command help, checked with gh 2.88.1 and tea 0.15.1: `gh api` and `tea api` use
GET, and use POST when the call has a field or a body and no `-X`.
"""

import json
import os
import re
import sys

SHELLS = {"bash", "sh", "zsh", "dash"}
# Words that can stand in front of a program and do not change what it prints.
KEYWORDS = {"!", "{", "}", "if", "then", "elif", "else", "while", "until", "do", "time", "coproc"}
WRAPPERS = {"rtk", "env", "command", "exec", "nohup", "nice", "timeout", "gtimeout", "stdbuf",
            "sudo", "xargs", "find", "caffeinate", "watch", "parallel"}
TEXT_FIELDS = {"body", "comments", "reviews", "latestReviews"}

GH_VALUES = {"-R", "--repo", "--json", "-q", "--jq", "-t", "--template", "-X", "--method",
             "-f", "--raw-field", "-F", "--field", "--input", "-H", "--header", "--hostname",
             "-L", "--limit", "-s", "--state", "-l", "--label", "-S", "--search",
             "-a", "--assignee", "-A", "--author", "-B", "--base", "--head", "-b", "--body",
             "--body-file", "--title", "--cache", "-p", "--preview"}
TEA_VALUES = {"-r", "--repo", "-l", "--login", "-R", "--remote", "-o", "--output",
              "-f", "--fields", "--field", "-F", "--Field", "--from", "-d", "--data", "--description",
              "-X", "--method", "-H", "--header", "-k", "--keyword", "-L", "--labels",
              "-m", "--milestones", "-A", "--author", "-a", "--assignee", "-M", "--mentions",
              "--owner", "--org", "--state", "-K", "--kind", "-p", "--page", "--limit", "--lm",
              "-u", "--until"}

# The jq fields that hold no text a person can write freely, the title excepted.
SAFE_FIELDS = {"number", "index", "id", "title", "state", "labels", "name", "color", "assignees",
               "assignee", "user", "author", "login", "created_at", "updated_at", "closed_at",
               "merged_at", "due_date", "mergeable", "mergeable_state", "merged", "draft",
               "head", "base", "ref", "sha", "url", "html_url"}
JQ_WORDS = {"if", "then", "elif", "else", "end", "type", "length", "error", "select", "map", "and",
            "or", "not", "sort_by", "first", "last", "any", "all", "test", "startswith",
            "endswith", "contains", "empty", "join", "null", "true", "false"}
JQ_TOKEN = re.compile(r'\s*("(?:\\.|[^"\\])*"|\$\w+|\.\.|\.[A-Za-z_]\w*|@?[A-Za-z_]\w*|\d+|'
                      r'//|==|!=|<=|>=|[-+*/%|,;:.()\[\]{}?<>=])')


# ---------------------------------------------------------------- the shell


class Shell:
    """Split a shell command into pipelines of word lists, substitutions included."""

    def __init__(self, text):
        self.text, self.at, self.pipelines = text, 0, []

    def peek(self, token):
        return self.text.startswith(token, self.at)

    def take(self, token):
        if not self.peek(token):
            return False
        self.at += len(token)
        return True

    def until(self, end):
        """Return the text up to `end` and step over it; a missing `end` takes the rest."""
        found = self.text.find(end, self.at)
        found = len(self.text) if found < 0 else found
        part, self.at = self.text[self.at:found], found + len(end)
        return part

    def nested(self, text):
        inner = Shell(text)
        inner.commands()
        self.pipelines += inner.pipelines

    def expansion(self):
        """Read one `$(...)` or backtick substitution. Return False when none starts here."""
        if self.take("$(("):
            self.until("))")
        elif self.take("$("):
            self.commands(")")
        elif self.take("`"):
            start = self.at
            while self.at < len(self.text) and self.text[self.at] != "`":
                self.at += 2 if self.text[self.at] == "\\" else 1
            self.nested(self.text[start:self.at])
            self.at += 1
        else:
            return False
        return True

    def double_quoted(self):
        """Return the text of a double-quoted string after its opening quote."""
        parts = []
        while self.at < len(self.text) and not self.take('"'):
            if self.expansion():
                parts.append("$()")
                continue
            if self.text[self.at] == "\\":
                self.at += 1
                if self.peek("\n"):
                    self.at += 1
                    continue
            parts.append(self.text[self.at:self.at + 1])
            self.at += 1
        return "".join(parts)

    def heredocs(self, pending):
        for delimiter, quoted, words in pending:
            lines = []
            while self.at < len(self.text):
                line = self.until("\n")
                if line.lstrip("\t") == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            # The command of the here-document, and each command that its output is piped to.
            line = next((line for line in self.pipelines if any(part is words for part in line)), [words])
            after = line[next((at for at, part in enumerate(line) if part is words), 0):]
            if any(os.path.basename(" ".join(program_words(part)[:1])) in SHELLS for part in after):
                self.nested(body)
            elif not quoted:
                inner = Shell(body)
                while inner.at < len(inner.text):
                    if not inner.expansion():
                        inner.at += 2 if inner.peek("\\") else 1
                self.pipelines += inner.pipelines
        pending.clear()

    def commands(self, end=None):
        words, pipeline, pending = [], [], []
        word, redirect = None, False

        def add(part):
            nonlocal word
            word = (word or "") + part

        def finish_word():
            nonlocal word, redirect
            if word is not None:
                if not redirect:
                    words.append(word)
                word, redirect = None, False

        def finish_command(pipe=False):
            nonlocal words, pipeline, redirect
            finish_word()
            redirect = False
            if words:
                pipeline.append(words)
                words = []
            if not pipe and pipeline:
                self.pipelines.append(pipeline)
                pipeline = []

        while self.at < len(self.text):
            char = self.text[self.at]
            if self.take("\\\n"):
                continue
            if char == "\\":
                add(self.text[self.at + 1:self.at + 2])
                self.at += 2
            elif self.take("$'"):
                start = self.at
                while self.at < len(self.text) and self.text[self.at] != "'":
                    self.at += 2 if self.text[self.at] == "\\" else 1
                add(self.text[start:self.at])
                self.at += 1
            elif self.take("'"):
                add(self.until("'"))
            elif self.take('"'):
                add(self.double_quoted())
            elif self.expansion():
                add("$()")
            elif self.take("<(") or self.take(">("):
                self.commands(")")
                add("$()")
            elif self.take("<<<"):
                finish_word()
                redirect = True
            elif self.take("<<"):
                finish_word()
                self.take("-")
                while self.take(" ") or self.take("\t"):
                    pass
                match = re.compile(r"(\\?)(['\"]?)([^\s'\";|&<>()]+)\2").match(self.text, self.at)
                if match:
                    self.at = match.end()
                    pending.append((match[3], bool(match[1] or match[2]), words))
            elif char in "<>" or self.peek("&>"):
                if word is not None and word.isdigit():
                    word = None
                finish_word()
                self.at += 1
                while self.at < len(self.text) and self.text[self.at] in ">&|":
                    self.at += 1
                redirect = True
            elif char in " \t\r":
                finish_word()
                self.at += 1
            elif char == "#" and word is None:
                self.at = len(self.text) if "\n" not in self.text[self.at:] else self.text.index("\n", self.at)
            elif char == "\n":
                finish_word()
                self.at += 1
                owners = words
                finish_command(pipe=not owners and bool(pipeline))
                self.heredocs(pending)
            elif self.take("&&") or self.take("||") or self.take(";") or self.take("&"):
                finish_command()
            elif self.take("|&") or self.take("|"):
                finish_command(pipe=True)
            elif self.take("("):
                if word is None and not words:
                    self.commands(")")
                else:
                    finish_command()
            elif self.take(")"):
                finish_command()
                if end == ")":
                    return
            else:
                add(char)
                self.at += 1
        finish_command()


def program_words(words):
    """Return the words from the program on, without assignments, keywords and wrappers."""
    index = 0
    while index < len(words):
        word = words[index]
        if word == "function":
            index += 2
            continue
        if re.match(r"\w+(\[[^\]]*\])?\+?=", word) or word in KEYWORDS:
            index += 1
            continue
        if os.path.basename(word) not in WRAPPERS:
            break
        # A wrapper takes options of many forms, so find the program that it starts.
        for later in range(index + 1, len(words)):
            if os.path.basename(words[later]) in {"gh", "tea", "eval", *SHELLS}:
                return words[later:]
        return []
    return words[index:]


# ---------------------------------------------------------------- the calls


def split_flags(args, value_flags):
    """Return (positionals, {flag: [values]}); a switch has the value True."""
    positionals, flags, index = [], {}, 0
    while index < len(args):
        arg = args[index]
        index += 1
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        name, equals, value = arg.partition("=")
        if not arg.startswith("--") and len(arg) > 2 and arg[:2] in value_flags:
            name, equals, value = arg[:2], "=", arg[2:].removeprefix("=")
        if name not in value_flags:
            value = True
        elif not equals:
            value = args[index] if index < len(args) else True
            index += 1
        flags.setdefault(name, []).append(value)
    return positionals, flags


def values(flags, *names):
    return [value for name in names for value in flags.get(name, []) if value is not True]


def asks_for_text(flags, *names):
    """True when a field list names a text field, or a variable hides the list."""
    fields = {field.strip() for value in values(flags, *names) for field in value.split(",")}
    return bool(fields & TEXT_FIELDS) or any("$" in field for field in fields)


def metadata_filter(expression):
    """True when a jq filter can print metadata only, never a whole record."""
    tokens, at = [], 0
    while expression[at:].strip():
        match = JQ_TOKEN.match(expression, at)
        if not match:
            return False
        tokens.append(match[1])
        at = match.end()
    openers, stack = {}, []
    for index, token in enumerate(tokens):
        if token in ("(", "[", "{"):
            stack.append(index)
        elif token in (")", "]", "}"):
            if not stack:
                return False
            openers[index] = stack.pop()

    def whole_record(index):
        """True when the value that ends at `index` can be a whole record."""
        if index < 0:
            return False
        token = tokens[index]
        if token == "?":
            return whole_record(index - 1)
        if token == ".":
            return True
        if token == ")":
            return openers[index] > 0 and tokens[openers[index] - 1] in ("select", "sort_by", "first", "last")
        if token == "]":
            before = openers[index] - 1
            # `[...]` after a value indexes it. In a different place it builds an array.
            indexes = before >= 0 and (tokens[before][0] == "." or tokens[before] in ("]", "?"))
            return indexes and whole_record(before)
        if re.match(r"[A-Za-z_]", token):
            return token in ("sort_by", "first", "last", "map", "select")
        return False

    # `[...] | length` prints a count, so the array can hold whole records.
    counted = {close for close in openers if tokens[close] == "]" and tokens[close + 1:close + 3] == ["|", "length"]}

    for index, token in enumerate(tokens):
        previous = tokens[index - 1] if index else None
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        if token == ".." or (token.startswith("@") and token not in ("@tsv", "@csv")) or token == "$ENV":
            return False
        if token.startswith('"'):
            # A quoted name is a field name too: `."body"` and `{"body"}`.
            key = previous in ("{", ",") and following in (",", "}")
            if previous == "." or (key and token[1:-1] not in SAFE_FIELDS):
                return False
            if not all(metadata_filter(part) for part in interpolations(token)):
                return False
        if re.match(r"\.[A-Za-z_]", token) and token[1:] not in SAFE_FIELDS:
            tested = following in ("==", "!=") or tokens[index + 1:index + 3] == ["|", "not"]
            # The title of a milestone, and whether an issue is a pull request.
            if not (token == ".milestone" and following == ".title" or token == ".pull_request" and tested):
                return False
        if token == "error" and following != "(":  # A bare `error` prints its input.
            return False
        if re.match(r"[A-Za-z_]", token) and token not in JQ_WORDS | SAFE_FIELDS and following != ":":
            return False
        if token in (",", ")", "]", "}", "end", "else", "+", "-", "*", "//") and index not in counted \
                and whole_record(index - 1):
            return False
    return not stack and bool(tokens) and not whole_record(len(tokens) - 1)


def interpolations(string):
    """Return the expression of each `\\(...)` in a jq string."""
    parts, at = [], string.find("\\(")
    while at >= 0:
        depth, end = 1, at + 2
        while end < len(string) and depth:
            depth += {"(": 1, ")": -1}.get(string[end], 0)
            end += 1
        parts.append(string[at + 2:end - 1])
        at = string.find("\\(", end)
    return parts


def api_read(forge, endpoint, flags, piped):
    """True when one `gh api` or `tea api` call prints tracker text."""
    body_flags = ("--input",) if forge == "gh" else ("-d", "--data")
    fields = ("-f", "--raw-field", "-F", "--field", "--Field")
    methods = values(flags, "-X", "--method")
    if endpoint == "graphql":
        queries = [value[6:] for value in values(flags, *fields) if value.startswith("query=")]
        return any(not query.lstrip().startswith("mutation") and re.search(r"\bbody(Text|HTML)?\b", query)
                   for query in queries)
    if methods:
        method = methods[-1].upper()
    else:
        method = "POST" if any(name in flags for name in body_flags + fields) else "GET"
    if method != "GET" or "--silent" in flags:
        return False
    path = re.sub(r"^https?://[^/]+", "", endpoint.split("?")[0]).strip("/")
    path = re.sub(r"^api/v\d+/", "", path)
    # The event feeds of a repository hold whole issues and comments.
    feed = re.search(r"(?:^|/)repos/(?:[^/]+/){1,2}(?:issues/)?events(?:/\d+)?$", path)
    if not feed and path != "search/issues" and not path.endswith("/issues/search"):
        match = re.search(r"(?:^|/)(?:repos/.+?|repositories/[^/]+)/(?:issues|pulls)(/.*)?$", path)
        if not match:
            return False
        # A different last part, for example `labels` or `files`, holds no text.
        parts = (match[1] or "").split("/")[1:]
        if not all(re.fullmatch(r"\d+|.*[$<{].*|comments|reviews|timeline", part) for part in parts):
            return False
    filters = values(flags, "-q", "--jq") if forge == "gh" else []
    if not filters and piped and os.path.basename(piped[0]) == "jq":
        positionals, jq_flags = split_flags(piped[1:], {"--indent", "-f", "--from-file", "-L"})
        for name in ("--arg", "--argjson"):
            # Each takes a name and a value, so both are positionals here.
            del positionals[:2 * len(jq_flags.get(name, []))]
        filters = [] if "-f" in jq_flags or "--from-file" in jq_flags else positionals[:1]
    return not (filters and metadata_filter(filters[-1]))


def gh_read(args, piped=()):
    """True when `gh <args>` prints tracker text."""
    positionals, flags = split_flags(args, GH_VALUES)
    if "--help" in flags or len(positionals) < 2:
        return False
    group, action = positionals[0], positionals[1]
    if group == "api":
        return api_read("gh", action, flags, list(piped))
    if group in ("issue", "pr") and action == "view":
        if "--web" in flags or "-w" in flags:
            return False
        return "--json" not in flags or asks_for_text(flags, "--json")
    if (group in ("issue", "pr") and action in ("list", "ls", "status")) or \
            (group == "search" and action in ("issues", "prs")):
        return asks_for_text(flags, "--json")
    return False


def tea_read(args, piped=()):
    """True when `tea <args>` prints tracker text."""
    positionals, flags = split_flags(args, TEA_VALUES)
    if "--help" in flags or "-h" in flags or not positionals:
        return False
    group, rest = positionals[0], positionals[1:]
    action = rest[0] if rest else "list"
    if group == "api":
        return bool(rest) and api_read("tea", rest[0], flags, list(piped))
    if group in ("comments", "comment", "c"):
        if not rest or action in ("add", "a", "edit", "e", "delete", "rm"):
            return False
        # `tea comments <n> <text>` adds a comment; without the text it lists them.
        return action in ("list", "ls") or (len(rest) < 2 and not values(flags, "-d", "--description"))
    if group in ("issues", "issue", "i"):
        writes = {"create", "c", "edit", "e", "reopen", "open", "close"}
    elif group in ("pulls", "pull", "pr"):
        writes = {"checkout", "co", "clean", "create", "c", "close", "reopen", "open", "edit", "e",
                  "review", "approve", "lgtm", "a", "reject", "merge", "m", "reply", "resolve",
                  "unresolve"}
    else:
        return False
    if action in ("list", "ls"):
        return asks_for_text(flags, "-f", "--fields")
    return action not in writes  # An index, or `review-comments`, prints the text.


def find_read(command):
    """Return the first call in `command` that prints tracker text, or None."""
    shell = Shell(command)
    shell.commands()
    for pipeline in shell.pipelines:
        for index, words in enumerate(pipeline):
            words = program_words(words)
            if not words:
                continue
            name = os.path.basename(words[0])
            following = program_words(pipeline[index + 1]) if index + 1 < len(pipeline) else []
            if name == "gh" and gh_read(words[1:], following):
                return " ".join(words)
            if name == "tea" and tea_read(words[1:], following):
                return " ".join(words)
            inner = None
            if name == "eval":
                inner = " ".join(words[1:])
            elif name in SHELLS:
                for at, word in enumerate(words[1:-1], 1):
                    if re.fullmatch(r"-[a-z]*c[a-z]*", word):
                        inner = words[at + 1]
                        break
            found = inner and find_read(inner)
            if found:
                return found
    return None


# ---------------------------------------------------------------- the hook


def uses_issue_flow(start):
    """True when the repository of `start` has `.issue-flow.json`.

    A worker runs in a linked worktree, and the file can be untracked. The main
    checkout of that worktree then has the only copy.
    """
    path = os.path.abspath(start)
    while True:
        if os.path.isfile(os.path.join(path, ".issue-flow.json")):
            return True
        git = os.path.join(path, ".git")
        if os.path.exists(git):
            break
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent
    if not os.path.isfile(git):
        return False
    with open(git) as handle:
        admin = os.path.join(path, handle.read().removeprefix("gitdir:").strip())
    with open(os.path.join(admin, "commondir")) as handle:
        common = os.path.normpath(os.path.join(admin, handle.read().strip()))
    return os.path.isfile(os.path.join(os.path.dirname(common), ".issue-flow.json"))


def reason(call):
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "scripts", "trusted_text.py")
    return (
        f"issue-flow tracker-read guard: `{call[:200]}` prints issue or pull request text "
        "with no author check.\n\n"
        "**Read the text with the script:**\n"
        f'    python3 "{script}" <n> --repo <owner/name> --forge <github|gitea>\n\n'
        "For state and labels only, ask for those fields, for example "
        "`gh issue view <n> --json number,title,state,labels`. To list, ask for no `body`, "
        "`comments` or `reviews`, then read each number with the script. On Gitea, pipe "
        "`tea api` into a `jq` filter that names metadata fields only.\n\n"
        "To edit a body that the loop maintains, read it with the same script and `--raw`, "
        "change the file, and write it back with `--body-file` (references/forge.md).\n\n"
        "To turn this check off, put this in the project's .claude/settings.json and start a "
        'new session:\n    "env": { "ISSUE_FLOW_READ_GUARD": "off" }'
    )


def main():
    try:
        if os.environ.get("ISSUE_FLOW_READ_GUARD", "").strip().lower() in {"off", "0", "false", "no"}:
            return
        payload = json.load(sys.stdin)
        if payload.get("tool_name") != "Bash":
            return
        command = payload["tool_input"]["command"]
        if not re.search(r"\b(gh|tea)\b", command) or not uses_issue_flow(payload.get("cwd") or os.getcwd()):
            return
        call = find_read(command)
    except Exception:  # fail open: a broken guard must not stop the work
        return
    if call:
        json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                          "permissionDecision": "deny",
                                          "permissionDecisionReason": reason(call)}}, sys.stdout)


if __name__ == "__main__":
    main()
