#!/usr/bin/env python3
"""Check that what the documents point to is there.

Run from anywhere: `python tools/check_refs.py`. It reads every Markdown file
of the repository, and the comments of its scripts and workflow, and reports:

- a Markdown link to a file or folder that does not exist, or to a heading
  that is not in the file it names;
- a path of this repository written in backticks, or given to a command in a
  code block, that does not exist;
- `see "Some heading"` where no document has that heading;
- `section 5.8` where the document meant has no section 5.8;
- a path from the layout this repository had before (`examples/tasks` and
  the like), anywhere in documents, code, scripts or the workflow.

It exits with 1 when it finds anything. It needs only the standard library.
"""

import re
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLD = ("examples/tasks", "user-sim/.venv", "user-sim/docs", "docs/format.md", "runner/setup.sh")
SKIP_DIRS = {".git", ".upstream", ".venv", "__pycache__", ".pytest_cache", "Personal-Agents-Last-Exam", "runs", "node_modules"}
# Another project installed below this one, with documents of its own (baselines/hermes-agent/install.sh).
SKIP_BELOW = ("baselines/hermes-agent/src", "baselines/hermes-agent/home")
# Paths a script of this repository makes, which the documents name in commands that come after it.
MADE = ("tasks/offer-start-date",)  # demo/offer-start-date/assemble.sh
# What a path of this repository can start with: its top-level files and folders.
TOP = tuple(sorted(p.name for p in ROOT.iterdir()
                   if p.name not in SKIP_DIRS and (not p.name.startswith(".") or p.name == ".github")))
# A log keeps the paths that were true when each entry was written. It says so
# on its first line, and its paths are not checked.
LOG_MARK = "<!-- check_refs: a log; its paths are as they were when written -->"
LOG = {p.name for p in ROOT.glob("*.md") if p.read_text(encoding="utf-8").startswith(LOG_MARK)}

LINK = re.compile(r"(?<!\!)\[[^\]]*\]\(([^)\s]+)\)")
TICK = re.compile(r"`([^`\n]+)`")
SEE = re.compile(r"\b[Ss]ee \"([^\"]+)\"")
SECTION = re.compile(r"(?:\[([\w./-]+\.md)\]\([^)]*\),? )?\bsections? (\d+(?:\.\d+|[a-z])?)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$", re.M)
PATHLIKE = re.compile(r"^(?:\.\.?/)*[\w.@-]+(?:/[\w.@-]+)*/?$")


def files(suffixes):
    """The repository's files with one of the suffixes. A folder that is left out is not entered."""
    found = []
    for folder, names, held in os.walk(ROOT):
        inside = Path(folder).relative_to(ROOT)
        names[:] = [name for name in names
                    if name not in SKIP_DIRS and (inside / name).as_posix() not in SKIP_BELOW]
        found += [Path(folder) / name for name in held if Path(name).suffix in suffixes]
    return sorted(found)


def slug(title):
    """A heading's anchor, as GitHub makes it."""
    text = re.sub(r"[`*_]", "", title).strip().lower()
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", text))


def headings(path):
    return [title for _, title in HEADING.findall(without_code(path.read_text(encoding="utf-8")))]


def without_code(text):
    return re.sub(r"(?ms)^```.*?^```", "", text)


def code_blocks(text):
    return re.findall(r"(?ms)^```[^\n]*\n(.*?)^```", text)


def exists(target, base):
    """A path as written, from the document's folder or from the top of the repository."""
    return any((start / target).exists() for start in (base, ROOT))


def in_repo(token):
    """Whether a token names a path of this repository (and not one inside a
    task or a run, which the documents also write in backticks)."""
    if not PATHLIKE.match(token) or "<" in token or "*" in token:
        return False
    if any(part in (".venv", ".upstream") for part in token.split("/")):
        return False  # made by setup.sh or a baseline's install, not in a fresh checkout
    if any(token == made or token.startswith(made + "/") for made in MADE):
        return False  # made by a script of this repository, not in a fresh checkout
    first = [part for part in token.split("/") if part not in ("..", ".")][:1]
    return bool(first) and first[0] in TOP and (token.startswith("..") or "/" in token or first[0] in ("setup.sh",))


def main():
    problems = []
    titles = {path: headings(path) for path in files({".md"})}
    every = {title for found in titles.values() for title in found}

    for path, found in titles.items():
        name = str(path.relative_to(ROOT))
        text = path.read_text(encoding="utf-8")
        prose = without_code(text)

        for target in LINK.findall(prose):
            if re.match(r"[a-z]+:", target) or target.startswith("#"):
                anchor = target[1:] if target.startswith("#") else None
                if anchor and anchor not in {slug(t) for t in found}:
                    problems.append(f"{name}: link to #{anchor}, which is not a heading of this file")
                continue
            where, _, anchor = target.partition("#")
            aim = (path.parent / where).resolve()
            if not aim.exists():
                problems.append(f"{name}: link to {target}, which does not exist")
            elif anchor and aim.suffix == ".md" and anchor not in {slug(t) for t in titles.get(aim, [])}:
                problems.append(f"{name}: link to {target}, but {where} has no such heading")

        if path.name in LOG:
            continue

        for token in TICK.findall(prose):
            token = token.strip()
            if in_repo(token) and not exists(token, path.parent):
                problems.append(f"{name}: `{token}` does not exist")

        for block in code_blocks(text):
            for line in block.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                words = line.split()
                for index, word in enumerate(words):
                    word = word.strip("\"'();")
                    made = index and words[index - 1] in ("--out", "--log", "--state", ">")  # written by the command
                    if not made and in_repo(word) and not exists(word, path.parent):
                        problems.append(f"{name}: a command names {word}, which does not exist")

        for title in SEE.findall(prose):
            if title not in every:
                problems.append(f'{name}: see "{title}", but no document has that heading')

        for doc, number in SECTION.findall(prose):
            aim = (path.parent / doc).resolve() if doc else path
            if aim not in titles:
                continue
            if not any(re.match(rf"{re.escape(number)}\.?\s", title) for title in titles[aim]):
                if doc or re.match(r"\d", titles[aim][1] if len(titles[aim]) > 1 else ""):
                    problems.append(f"{name}: section {number}, but {aim.relative_to(ROOT)} has no section {number}")

    for path in files({".md", ".py", ".sh", ".yml", ".yaml", ".toml", ""}):
        if path.name in LOG or path == Path(__file__).resolve() or path.suffix == "" and path.name not in ("pale-run", "pale-user"):
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for old in OLD:
                if old in line:
                    problems.append(f"{path.relative_to(ROOT)}:{number}: '{old}' is a path of the old layout")

    for problem in problems:
        print(problem)
    print(f"{len(titles)} documents read: " + (f"{len(problems)} problem(s)" if problems else "every reference is in place"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
