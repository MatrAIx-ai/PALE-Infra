"""LifePack 1.0 packages (`docs/lifepack-task-format.md` of the public repository).

A package holds tasks under `tasks/<task-id>/`, a `manifest.json` that names
them, their dependencies and the SHA-256 of every file, and the evidence of
their runs under `demo/<task-id>/evidence/`. The runner reads a LifePack task
directly (pale_user/layout.py). This module does the rest:

- `pack` makes a package's task from a task in this repository's draft
  layout, file by file, and refuses when a file would have nowhere to go;
- `write_manifest` writes `manifest.json`: identity, tasks, the dependencies
  as they are resolved on this machine, and the files;
- `check_package` checks a package: the manifest against the files, each task
  as the runner loads it, and what LifePack asks for that is not there;
- `add_evidence` copies runs into `demo/<task-id>/evidence/runs/` and indexes
  them in the evidence manifest, with what LifePack asks each entry to say.

What is not here: the environment definition (`environment/Dockerfile`) and a
run through Harbor. No container could be built where this was written, and
an environment definition that was never built is not evidence of anything.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

from pale_user.layout import LIFEPACK, SCHEMAS, Layout, read_yaml
from pale_user.schema import DOMAINS, FormatError, load_task

from pale_runner.grading import GRADE, evidence_problems, load_rubric, why_not_gradable
from pale_runner.hint import load_hint
from pale_runner.reference import NOTHING, load_references
from pale_runner.timeline import (ASSETS_DIR, BINDING_FILE, CATALOG_FILE, DATASET_FILE, INITIAL, PERMISSIONS_SCHEMA,
                                  POLICIES_FILE, SEED_FILE, WORKSPACE_SCHEMA, load_world)
from pale_runner.world import find_registry, infra_revision, runtime_revision

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

FORMAT, FORMAT_VERSION = "lifepack", "1.0"
MANIFEST = "manifest.json"
EVIDENCE_SCHEMA = "pale.evidence/0.1"
# The run types LifePack's evidence names: "Include reference, unhinted, hinted
# and grader-validation runs." A replay of an accepted approach or a control,
# and the agent that does nothing, check the grader: grader-validation.
REFERENCE_RUN, GRADER_VALIDATION = "reference", "grader-validation"
RUN_TYPES = (REFERENCE_RUN, "unhinted", "hinted", GRADER_VALIDATION)
TASK_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")  # "stable lowercase task IDs with hyphens"
RUNTIME_SOURCE = "https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam"
HARBOR_SOURCE = "https://github.com/laude-institute/harbor"
HARBOR_CHECKED = "0.27.0"  # the Harbor this runner's tasks were run through (docker/harbor-check.sh installs it)
INFRA_SOURCE = "https://github.com/MatrAIx-ai/PALE-Infra"
ENVIRONMENT_DEFINITIONS = ("environment/Dockerfile", "environment/docker-compose.yaml", "environment/docker-compose.yml")


class LifePackError(Exception):
    pass


# -- making a package's task from the draft layout ------------------------------------------------


SOLVE_SH = """#!/usr/bin/env bash
# The reference solution: solution/reference.yaml replayed through the tools
# the agent has (graded when tests/ is there). Needs PALE-Infra's pale-run and
# the runtime named in the package's manifest.json. PALE_TASK is the task (in
# Harbor, /task; task.toml, [solution.env]) and PALE_OUT where the record is
# written.
set -euo pipefail
task="${PALE_TASK:-$(cd "$(dirname "$0")/.." && pwd)}"
exec pale-run replay "$task" --approach "${1:-reference}" --out "${PALE_OUT:-/logs/agent/pale}"
"""

# What Harbor needs of a task (docs/harbor.md). The image is the world image
# (docker/Dockerfile) with the task in /task, readable by root only; the build
# context is the task's directory, so that context/ can be copied, while
# tests/ and solution/ stay out: Harbor brings them to the verifier and the
# oracle. The run's record is /logs/agent/pale, written by the agent (the
# runner, harbor-agent/) or by the reference's replay, and graded by test.sh.
DOCKERFILE = """# The task's environment in Harbor (PALE-Infra, docs/harbor.md): the world
# image with this task in /task, root's alone. tests/ and solution/ are not
# copied; Harbor brings them to the verifier and the oracle.
ARG PALE_WORLD_IMAGE=pale-world
FROM ${PALE_WORLD_IMAGE}
COPY instruction.md task.toml /task/
COPY context /task/context
COPY environment /task/environment
RUN /pale/docker/harbor-task.sh /task
"""

COMPOSE = """# The task's directory as the build context of environment/Dockerfile, which
# copies context/ (Harbor's default context is environment/ alone). Harbor
# sets CONTEXT_DIR to this folder's absolute path.
services:
  main:
    build:
      context: ${CONTEXT_DIR:-.}/..
      dockerfile: environment/Dockerfile
"""

HARBOR_TOML = """
# Harbor (docs/harbor.md): the task is at /task in its image, and the run's
# record at /logs/agent/pale, where the reference's replay writes it and
# tests/test.sh grades it.
[verifier]
env = { PALE_TASK = "/task", PALE_RUN_DIR = "/logs/agent/pale" }

[solution]
env = { PALE_TASK = "/task", PALE_OUT = "/logs/agent/pale" }
"""

TEST_SH = """#!/usr/bin/env bash
# Grades the run in PALE_RUN_DIR against tests/rubrics.yaml and writes
# Harbor's reward: reward.json with `score` (the rubric score from 0 to 1)
# and `pass` (1 when the whole task is passed, else 0), and grade.json with
# every item. A run that cannot be graded (it did not complete, or its record
# does not agree with Core's audit) gets no reward: that is a failure of the
# equipment, not a score of the agent. Items a judge decides need PALE_JUDGE
# (PROVIDER:MODEL) and its key; without them such a run is not graded.
set -euo pipefail
task="${PALE_TASK:-$(cd "$(dirname "$0")/.." && pwd)}"
run="${PALE_RUN_DIR:?set PALE_RUN_DIR to the directory of the run to grade}"
out="${PALE_VERIFIER_DIR:-/logs/verifier}"
mkdir -p "$out"
pale-run grade "$run" --task "$task" --reward "$out/reward.json" ${PALE_JUDGE:+--judge "$PALE_JUDGE"}
cp "$run/grade.json" "$out/grade.json"
"""


# A task that Harbor runs a session a step (`steps`, below; docs/harbor.md). Harbor verifies after every
# step, and its oracle solves every step: only the last step's of each is the task's.
STEPS_REWARD = "final"
STEP_INSTRUCTION = """Session {session} of this task ({opened}, at {at}).

This text is not what the agent is told. PALE's runner, in the task's
environment, plays the session: what the user says to open it and answers in
it, the Apps, the time. It tells the agent each turn. Run the task with
PALE's agent for Harbor, which also runs Harbor's own agents on it
(harbor-agent/, docs/harbor.md in PALE-Infra).
"""
STEP_TEST_SH = """#!/usr/bin/env bash
# A session that is not the task's last: nothing is graded yet. The task's
# reward is the last step's, from tests/test.sh (task.toml,
# multi_step_reward_strategy). What is written here says the session was held.
set -euo pipefail
out="${PALE_VERIFIER_DIR:-/logs/verifier}"
mkdir -p "$out"
echo '{"session": 1}' > "$out/reward.json"
"""
STEP_SOLVE_SH = """#!/usr/bin/env bash
# Nothing to do in this step: the reference is replayed whole, every session
# of it, in the task's last step (solution/solve.sh).
exit 0
"""

HARBOR_ENV = {"verifier": {"PALE_TASK": "/task", "PALE_RUN_DIR": "/logs/agent/pale"},
              "solution": {"PALE_TASK": "/task", "PALE_OUT": "/logs/agent/pale"}}


def harbor_problems(raw_toml: Dict[str, Any]) -> List[str]:
    """What task.toml lacks of the settings Harbor needs to find the task and
    the record (HARBOR_TOML; docs/harbor.md)."""
    out = []
    for table, wanted in HARBOR_ENV.items():
        given = ((raw_toml.get(table) or {}).get("env")) or {}
        wrong = [f"{key} = \"{value}\"" for key, value in wanted.items() if given.get(key) != value]
        if wrong:
            out.append(f"[{table}.env] needs {', '.join(wrong)} (docs/harbor.md)")
    return out


def steps(task_dir: Any, out_dir: Any) -> Dict[str, Any]:
    """Write the task at `task_dir` to `out_dir` as one Harbor runs a session
    a step: the same task, with a step in task.toml for each session its
    author wrote, in order, and the files Harbor reads for a step. It is made,
    not kept: a task has one form, and this one follows from it.

    The runner still plays the whole task, in the task's environment, across
    the steps (harbor-agent/). Every step but the last has a verifier that
    grades nothing and a solution that does nothing; the last has the task's
    own, so the reward is the task's and the oracle replays the reference
    once. Raises LifePackError when `out_dir` holds anything, or the task
    already has steps."""
    task_dir, out_dir = Path(task_dir), Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise LifePackError(f"{out_dir} is not empty: the task with steps is written to a folder of its own")
    try:
        task = load_task(task_dir)
    except FormatError as exc:
        raise LifePackError(f"{task_dir}: {exc}") from exc
    toml = (task_dir / "task.toml").read_text(encoding="utf-8")
    raw = tomllib.loads(toml)
    if raw.get("steps") or "multi_step_reward_strategy" in raw:
        raise LifePackError(f"{task_dir}/task.toml has steps already: give the task as its author wrote it")
    if harbor_problems(raw):
        raise LifePackError(f"{task_dir}/task.toml: " + "; ".join(harbor_problems(raw)))
    names = list(task.sessions)
    lines = toml.rstrip("\n").split("\n")
    # A key of the document itself comes before its first table.
    first = next((index for index, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
    lines[first:first] = ["# A session a step (pale-run lifepack steps). The task's reward is the last step's.",
                          f'multi_step_reward_strategy = "{STEPS_REWARD}"', ""]
    lines += ["", "# One step for each session, in order. The runner plays the task across them."]
    for name in names:
        lines += ["[[steps]]", f'name = "{name}"', ""]
    written = "\n".join(lines)
    made = tomllib.loads(written)
    if [step["name"] for step in made["steps"]] != names or made["multi_step_reward_strategy"] != STEPS_REWARD:
        raise LifePackError(f"{task_dir}/task.toml: the steps could not be added to it")
    shutil.copytree(task_dir, out_dir, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".DS_Store", "steps"))
    (out_dir / "task.toml").write_text(written, encoding="utf-8")
    for name in names:
        session = task.sessions[name]
        folder = out_dir / "steps" / name
        folder.mkdir(parents=True)
        (folder / "instruction.md").write_text(STEP_INSTRUCTION.format(
            session=name, at=session.at or "a time the task's timeline gives",
            opened="opened by the user" if session.opened_by == "user" else f"opened by {session.opened_by}"),
            encoding="utf-8")
        if name != names[-1]:
            for part, text in (("tests/test.sh", STEP_TEST_SH), ("solution/solve.sh", STEP_SOLVE_SH)):
                (folder / part).parent.mkdir()
                (folder / part).write_text(text, encoding="utf-8")
                (folder / part).chmod(0o755)
    return {"task": str(out_dir), "steps": names}


def _dump_yaml(data: Any) -> str:
    class Dumper(yaml.SafeDumper):
        pass

    def text(dumper: yaml.SafeDumper, value: str) -> Any:
        style = "|" if "\n" in value else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)

    Dumper.add_representer(str, text)
    return yaml.dump(data, Dumper=Dumper, sort_keys=False, allow_unicode=True, width=10_000)


def _json(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _without_steps(text: str) -> str:
    """task.toml without its `[[steps]]` tables, comments and the rest kept."""
    out: List[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        bare = line.strip()
        if bare.startswith("[[steps]]"):
            skipping = True
            continue
        if skipping and bare.startswith("["):
            skipping = False
        if not skipping:
            out.append(line)
    return "".join(out).rstrip() + "\n"


def _with_openings(text: str, openings: Dict[str, str]) -> str:
    """timeline.yaml with each later session's `opening` written in under its
    `- id:` line, so that the author's comments stay. Checked by reading it
    back; if that does not give the same timeline, it is written anew."""
    wanted = read_yaml(text) or {}
    for entry in wanted.get("sessions") or []:
        if entry.get("id") in openings:
            entry["opening"] = openings[entry["id"]]
    out: List[str] = []
    for line in text.splitlines(keepends=True):
        out.append(line if line.endswith("\n") else line + "\n")
        found = re.match(r"^(\s*)-\s+id:\s*[\"']?([A-Za-z0-9_.-]+)[\"']?\s*(#.*)?$", line.rstrip("\n"))
        if found and found.group(2) in openings:
            pad = found.group(1) + "  "
            body = "".join(f"{pad}  {part}\n" if part else "\n" for part in openings[found.group(2)].split("\n"))
            out.append(f"{pad}opening: |-\n{body}")
    written = "".join(out)
    try:
        if read_yaml(written) == wanted:
            return written
    except yaml.YAMLError:
        pass
    return _dump_yaml(wanted)


def _hint_md(raw: Dict[str, Any]) -> str:
    settings = {key: value for key, value in raw.items() if key != "text"}
    return "---\n" + _dump_yaml(settings) + "---\n" + str(raw["text"]).strip() + "\n"


def _asset_package(bundle: Any, where: str) -> Dict[str, bytes]:
    """A `bundle` as env.load_seed takes it, written back as the asset package
    it is made from: the catalog, the dataset, and each file the catalog
    names under assets/, from the bundle's base64."""
    if not isinstance(bundle, dict) or set(bundle) != {"dataset", "catalog", "blobs"}:
        raise LifePackError(f"{where}: 'bundle' is an object with 'dataset', 'catalog' and 'blobs'")
    files = {CATALOG_FILE: _json(bundle["catalog"]), DATASET_FILE: _json(bundle["dataset"])}
    for asset in bundle["catalog"].get("assets") or []:
        storage = asset.get("storage") or {}
        if storage.get("adapter") != "storage.file" or (asset.get("availability") or {}).get("status") != "ready":
            continue  # its bytes are in the catalog itself, or it is named and not there
        path = str(storage.get("path"))
        if not path.startswith(f"{ASSETS_DIR}/") or ".." in Path(path).parts or asset.get("asset_id") not in bundle["blobs"]:
            raise LifePackError(f"{where}: asset '{asset.get('asset_id')}' needs a file under {ASSETS_DIR}/ and its "
                                "bytes in 'blobs'")
        files[path] = base64.b64decode(bundle["blobs"][asset["asset_id"]])
    return files


def pack(draft: Any, package: Any, task_id: Optional[str] = None, runtime: Any = None) -> Dict[str, Any]:
    """Write the draft-layout task at `draft` as `tasks/<task-id>/` of the
    package at `package` (made if needed), and return what went where. The
    task is loaded first, so a task that does not load is not packed; and
    every one of its files must have a place, or nothing is written. With
    `runtime`, meta.json says which version of each App the seeds are for,
    as that checkout's registry lists them."""
    draft, package = Path(draft), Path(package)
    if Layout.of(draft).lifepack:
        raise LifePackError(f"{draft}: already a LifePack task")
    task = load_task(draft)
    # A task with the user's side only has no Apps: it is packed without its
    # world, and cannot run (the user simulator's examples are such tasks).
    user_only = not (draft / "context" / "apps").is_dir()
    spec = None if user_only else load_world(draft, task)
    ident = task_id or draft.name
    if not TASK_ID.match(ident):
        raise LifePackError(f"task id '{ident}': lowercase letters and digits, joined by single hyphens")
    target = package / "tasks" / ident
    if target.exists():
        raise LifePackError(f"{target}: exists already; remove it to pack the task again")

    files: Dict[str, bytes] = {}  # path under the package -> contents
    placed: Dict[str, str] = {}  # file of the draft -> where it went
    base = f"tasks/{ident}"

    def put(source: Optional[str], destination: str, data: bytes) -> None:
        files[destination] = data
        if source is not None:
            placed[source] = (placed[source] + ", " if source in placed else "") + destination

    def read(name: str) -> bytes:
        return (draft / name).read_bytes()

    def structured(name: str) -> Any:
        return read_yaml(read(name).decode("utf-8"))

    toml_text = read("task.toml").decode("utf-8")
    raw_toml = tomllib.loads(toml_text)
    steps = [step["name"] for step in raw_toml.get("steps") or []]
    converted = _without_steps(toml_text).replace('format = "0.1-draft"', 'format = "lifepack-1.0"')
    expected = {key: value for key, value in raw_toml.items() if key != "steps"}
    if (expected.get("metadata") or {}).get("pale", {}).get("format") == "0.1-draft":
        expected["metadata"]["pale"]["format"] = "lifepack-1.0"
    if tomllib.loads(converted) != expected:
        raise LifePackError(f"{draft}/task.toml: could not take out [[steps]] and keep the rest as it was")
    if not user_only:
        if not {"verifier", "solution"} & set(expected):
            converted += HARBOR_TOML
        elif harbor_problems(expected):
            raise LifePackError(f"{draft}/task.toml: " + "; ".join(harbor_problems(expected)))
    put("task.toml", f"{base}/task.toml", converted.encode("utf-8"))
    put(f"steps/{steps[0]}/instruction.md", f"{base}/instruction.md", read(f"steps/{steps[0]}/instruction.md"))

    openings = {}
    for name in steps[1:]:
        source = f"steps/{name}/instruction.md"
        openings[name] = read(source).decode("utf-8").strip()
        placed[source] = f"{base}/context/timeline.yaml (session {name}, opening)"
    put("context/timeline.yaml", f"{base}/context/timeline.yaml",
        _with_openings(read("context/timeline.yaml").decode("utf-8"), openings).encode("utf-8"))

    if spec is not None and spec.event_script is not None:
        # The task's own script, where the timeline names it: under context/ in both layouts.
        name = f"context/{spec.event_script.name}"
        put(name, f"{base}/{name}", read(name))
    # The last is the task's own code for its user, where it has any (pale_user.own).
    for name in ("context/user/persona.json", "context/user/goals.json", "context/user/simulator.py"):
        if (draft / name).is_file():
            put(name, f"{base}/{name}", read(name))
    if (draft / "context/user/selftest.yaml").is_file():
        put("context/user/selftest.yaml", f"{base}/tests/user-selftest.yaml", read("context/user/selftest.yaml"))
    script = structured("context/user/history.yaml")
    script["schema"] = SCHEMAS[LIFEPACK]["script"]
    put("context/user/history.yaml", f"{base}/context/user/script.json", _json(script))
    if (draft / "context/past.yaml").is_file():
        past = structured("context/past.yaml")
        past["schema"] = SCHEMAS[LIFEPACK]["past"]
        put("context/past.yaml", f"{base}/context/user/history.json", _json(past))

    policies: List[Dict[str, str]] = []
    meta_apps: List[Dict[str, Any]] = []
    versions: Dict[str, Any] = {}
    if spec is not None and runtime is not None:
        registry = find_registry(runtime, list(spec.apps))
        versions = {item["app_id"]: item.get("version")
                    for item in json.loads(registry.read_text(encoding="utf-8"))["apps"]}
    for app, load in (spec.apps.items() if spec else ()):
        # Each part of what env.load_seed takes in a file of its own, as the Apps' own task data is laid out.
        source, folder = f"context/apps/{app}.json", f"{base}/environment/workspace/{app}"
        put(source, f"{folder}/{SEED_FILE}", _json(load["data"]))
        if "binding" in load:
            put(source, f"{folder}/{BINDING_FILE}", _json(load["binding"]))
        if "policies" in load:
            put(source, f"{folder}/{POLICIES_FILE}", _json(load["policies"]))
            policies.append({"app": app, "policies": f"environment/workspace/{app}/{POLICIES_FILE}"})
        if "bundle" in load:
            for name, data in _asset_package(load["bundle"], f"{draft}/{source}").items():
                put(source, f"{folder}/{name}", data)
        meta_apps.append({"app_id": app, **({"version": versions[app]} if versions.get(app) else {}),
                          **({"account_id": load["data"]["account_id"]}
                             if isinstance(load["data"].get("account_id"), str) else {})})
    if spec is not None:
        timezone = ((expected.get("metadata") or {}).get("pale") or {}).get("timezone")
        put(None, f"{base}/context/permissions.yaml",
            _dump_yaml({"schema": PERMISSIONS_SCHEMA, "apps": policies}).encode("utf-8"))
        put(None, f"{base}/environment/workspace/meta.json",
            _json({"schema": WORKSPACE_SCHEMA, "snapshot_id": f"{ident}-initial", "start_kind": INITIAL,
                   "simulated_time": spec.start, **({"timezone": timezone} if isinstance(timezone, str) else {}),
                   "apps": meta_apps}))
        put(None, f"{base}/environment/Dockerfile", DOCKERFILE.encode("utf-8"))
        put(None, f"{base}/environment/docker-compose.yaml", COMPOSE.encode("utf-8"))
    if (draft / "context/messaging.json").is_file():
        put("context/messaging.json", f"{base}/environment/workspace/messaging.json", read("context/messaging.json"))

    if (draft / "tests/rubric.yaml").is_file():
        put("tests/rubric.yaml", f"{base}/tests/rubrics.yaml", read("tests/rubric.yaml"))
        put("tests/checks.py", f"{base}/tests/test_outcomes.py", read("tests/checks.py"))
        put(None, f"{base}/tests/test.sh", TEST_SH.encode("utf-8"))
    if (draft / "hint.yaml").is_file():
        put("hint.yaml", f"{base}/tests/hints.md", _hint_md(structured("hint.yaml")).encode("utf-8"))
    solutions = sorted((draft / "solution").glob("*.yaml")) if (draft / "solution").is_dir() else []
    for path in solutions:
        name = f"solution/{path.name}"
        put(name, f"{base}/{name}", path.read_bytes())
    if solutions:
        put(None, f"{base}/solution/solve.sh", SOLVE_SH.encode("utf-8"))
    if (draft / "README.md").is_file():
        # The implementer's notes for review: LifePack's place for them is the story.
        put("README.md", f"demo/{ident}/story.md", read("README.md"))

    every = sorted(str(p.relative_to(draft)) for p in draft.rglob("*")
                   if p.is_file() and not any(part.startswith(".") or part == "__pycache__"
                                              for part in p.relative_to(draft).parts))
    left = [name for name in every if name not in placed]
    if left:
        raise LifePackError(f"{draft}: no place in LifePack for {left}; nothing was written")
    for name, data in files.items():
        path = package / name
        if path.exists():
            raise LifePackError(f"{path}: exists already; nothing was written over it")
    for name, data in files.items():
        path = package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if name.endswith(".sh"):
            path.chmod(0o755)
    differs = _differences(draft, package / base)
    if differs:
        for name in files:
            (package / name).unlink()
        shutil.rmtree(package / base, ignore_errors=True)
        raise LifePackError(f"{draft}: packed, it would not be the same task ({', '.join(differs)}); "
                            "nothing was kept")
    return {"task": ident, "path": base, "placed": placed, "user_only": user_only,
            "lost": ["comments in history.yaml and past.yaml (JSON has none)"]
            + ([] if user_only or versions else ["the Apps' versions in meta.json (no runtime was given)"])}


def _differences(draft: Path, packed: Path) -> List[str]:
    """The parts in which the packed task does not load as the draft did."""
    try:
        first, second = load_task(draft), load_task(packed)
        out = [] if dataclasses.replace(first, root=None) == dataclasses.replace(second, root=None) else ["user side"]
        if (draft / "context" / "apps").is_dir() and load_world(draft, first) != load_world(packed, second):
            out.append("world")
        one, two = load_rubric(draft), load_rubric(packed)
        if (one is None) != (two is None) or (one is not None and (
                one.forbidden, one.expected, one.pass_mark, one.sha256, sorted(one.checks)) != (
                two.forbidden, two.expected, two.pass_mark, two.sha256, sorted(two.checks))):
            out.append("rubric")
        if load_hint(draft, first) != load_hint(packed, second):
            out.append("hint")
        if {k: str(v) for k, v in load_references(draft, first).items()} != \
                {k: str(v) for k, v in load_references(packed, second).items()}:
            out.append("solutions")
        return out
    except FormatError as exc:
        return [f"it does not load: {exc.problems[0]}"]


# -- the manifest ----------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _delivered(package: Path) -> List[str]:
    """Every file of the package but its manifest, hidden files and caches."""
    return sorted(str(p.relative_to(package)) for p in package.rglob("*")
                  if p.is_file() and str(p.relative_to(package)) != MANIFEST
                  and not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(package).parts))


def _task_entry(package: Path, ident: str, dependencies: List[str]) -> Dict[str, Any]:
    try:
        raw = tomllib.loads((package / "tasks" / ident / "task.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}  # `check` reports it
    pale = (raw.get("metadata") or {}).get("pale") or {}
    return {"id": ident, "path": f"tasks/{ident}", "proposal_url": pale.get("proposal_url", ""),
            "primary_domain": pale.get("primary_domain", ""),
            "secondary_domains": list(pale.get("secondary_domains") or []), "dependencies": dependencies}


def _address(url: str) -> str:
    """A remote's address as others can use it: no credentials, https, no `.git`."""
    url = re.sub(r"^git@([^:]+):", r"https://\1/", url.strip())
    url = re.sub(r"^(https?://)[^/@]+@", r"\1", url)
    return url[:-4] if url.endswith(".git") else url


def infra_source(commit: Optional[str]) -> Optional[str]:
    """The address of a remote of this checkout with `commit` on one of its
    branches, as this checkout last fetched them; the project's own repository
    first. None when no remote has it: a commit only here is a revision no one
    else can retrieve."""
    if not commit:
        return None
    root = Path(__file__).resolve().parents[3]
    try:
        done = subprocess.run(["git", "-C", str(root), "branch", "-r", "--contains", commit, "--format=%(refname:short)"],
                              capture_output=True, text=True, timeout=20)
        if done.returncode != 0:
            return None
        remotes = sorted({line.split("/", 1)[0] for line in done.stdout.split() if "/" in line})
        found = []
        for remote in remotes:
            url = subprocess.run(["git", "-C", str(root), "remote", "get-url", remote],
                                 capture_output=True, text=True, timeout=10)
            if url.returncode == 0 and url.stdout.strip():
                found.append(_address(url.stdout))
    except (OSError, subprocess.TimeoutExpired):
        return None
    found.sort(key=lambda address: address.lower() != INFRA_SOURCE.lower())
    return found[0] if found else None


def resolved_dependencies(runtime: Any, apps: Sequence[str]) -> List[Dict[str, Any]]:
    """The runner, Core and the Apps, as they are on this machine. The
    runner's source is a remote that has its commit (infra_source), or None."""
    infra, core = infra_revision(), runtime_revision(runtime)
    out = [{"id": "pale-infra", "kind": "runner", "version": infra.get("version"), "revision": infra.get("commit"),
            "modified": infra.get("modified"), "source": infra_source(infra.get("commit"))},
           {"id": "pale-runtime", "kind": "core", "version": core.get("runtime_version"),
            "revision": core.get("commit"), "source": RUNTIME_SOURCE}]
    if apps:
        registry = find_registry(runtime, apps)
        listed = {item["app_id"]: item for item in json.loads(registry.read_text(encoding="utf-8"))["apps"]}
        for app in sorted(apps):
            item = listed[app]
            out.append({"id": f"app-{app}", "kind": "app", "version": item.get("version"),
                        "revision": core.get("commit"), "source": f"{RUNTIME_SOURCE}/tree/{core.get('commit')}/{item['path']}"})
    return out


CREDENTIALS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "GEMINI_API_KEY",
               "PALE_USER_API_KEY", "PALE_USER_BASE_URL")


def _span(task_dir: Path) -> str:
    """The task's sessions and the simulated time from the first to the last."""
    task = load_task(task_dir)
    times = [s.at for s in task.sessions.values() if s.at]
    if not times:
        return f"{len(task.sessions)} sessions"
    def read(text: str) -> datetime:
        return datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    first, last = read(times[0]), read(times[-1])
    hours = (last - first).total_seconds() / 3600
    length = f"{hours / 24:.1f} days" if hours >= 48 else f"{hours:.1f} hours"
    return f"{len(task.sessions)} sessions over {length} ({times[0]} to {times[-1]})"


def _asks_judge(task_dir: Path) -> bool:
    rubric = load_rubric(task_dir) if Layout.of(task_dir).path("rubric").is_file() else None
    return rubric is not None and any(item.evaluator == "judge" for item in rubric.forbidden + rubric.expected)


def write_readme(package: Any, package_id: str, dependencies: Sequence[Dict[str, Any]] = ()) -> Path:
    """A README for a package that has none: what can be said from the
    package itself. The estimate of tokens is left for the author."""
    package = Path(package)
    rows, judged = [], []
    for task_dir in sorted(p for p in (package / "tasks").iterdir() if p.is_dir()):
        pale = (tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8")).get("metadata") or {}).get("pale") or {}
        rows.append(f"| `{task_dir.name}` | {pale.get('primary_domain', '')} | {_span(task_dir)} | "
                    f"{pale.get('proposal_url') or 'not given'} |")
        if _asks_judge(task_dir):
            judged.append(f"`{task_dir.name}`")
    versions = "\n".join(f"- `{d['id']}` ({d['kind']}): " + ", ".join(
        part for part in (d.get("version") and f"version {d['version']}",
                          d.get("revision") and f"revision {str(d['revision'])[:12]}") if part)
        + f", from {d.get('source') or 'no remote (see manifest.json)'}" for d in dependencies)
    grader = (f"the judge model, through its provider's API, for the items marked `evaluator: judge` "
              f"({', '.join(judged)}); none for the others") if judged else "none: every item is decided by code"
    text = f"""# {package_id}

A LifePack 1.0 package (`docs/lifepack-task-format.md` of the public repository).

| Task | Domain | Sessions and simulated time | Proposal |
| :--- | :--- | :--- | :--- |
{chr(10).join(rows)}

**Estimated total tokens per complete scenario:** to be stated by the author, with what the estimate includes.

## Versions

What this package was made and checked with, as `manifest.json` records it; each run in `demo/` names the
versions it was made with.

{versions or "As named in `manifest.json`."}

## Set up, run and score

Execution mode: local, with PALE-Infra's runner (`pale-run`) at the revision above. No environment definition
has been built for these tasks yet, so they have not been run through Harbor.

```sh
./setup.sh                                             # in PALE-Infra: Python environment, the runtime at its pinned commit
pale-run check tasks/<task-id>                         # load the Apps and walk the timeline, no agent
pale-run validate tasks/<task-id>                      # the solutions and the controls, replayed and graded
pale-run run tasks/<task-id> --agent PROVIDER:MODEL --out runs/<run-id>
PALE_RUN_DIR=runs/<run-id> tasks/<task-id>/tests/test.sh   # grade; Harbor's reward.json and grade.json
```

Reset: every run starts from the task's seeds (`environment/workspace/meta.json`, start `initial`, with the
starting state's `snapshot` id); there is no checkpoint start. Scoring: `tests/test.sh` runs `pale-run grade`,
which runs the checks of `tests/test_outcomes.py` against the items of `tests/rubrics.yaml`; it is the
conventional scoring file, called through the runner rather than by `test.sh` itself. The reward has two keys:
`score`, the rubric's score from 0 to 1, and `pass`, 1 when the whole task is passed. `pass` is the outcome the
project's validation rules count.

## Network

- Environment: none. Core and the Apps run as local processes of the runner.
- Agent: the model's provider, through its API, for a model's run; none for a replayed solution.
- User simulator: none with the rules-only user; the model's provider when a model plays the user.
- Grader: {grader}.

Credentials, by variable name, as the chosen models need them: {", ".join(f"`{name}`" for name in CREDENTIALS)}.
"""
    path = package / "README.md"
    path.write_text(text, encoding="utf-8")
    return path


def write_manifest(package: Any, runtime: Any, package_id: Optional[str] = None,
                   package_version: Optional[str] = None, harbor: Optional[str] = None) -> Dict[str, Any]:
    """Write `manifest.json`. Identity and what an author wrote into a task's
    entry (proposal_url, domains) are kept from the manifest there is; the
    dependencies and the files are taken again from what is there now.
    `harbor` is the version of Harbor the package's runs went through, which
    only the author can say: given once, it is kept."""
    package = Path(package)
    path = package / MANIFEST
    old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    ident = package_id or old.get("package_id")
    version = package_version or old.get("package_version")
    if not ident or not version:
        raise LifePackError("a new manifest needs the package's id and version")
    tasks_dir = package / "tasks"
    task_ids = sorted(p.name for p in tasks_dir.iterdir() if p.is_dir()) if tasks_dir.is_dir() else []
    apps: Dict[str, List[str]] = {}
    for task in task_ids:
        meta_path = tasks_dir / task / "environment/workspace/meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            listed = meta.get("apps") if isinstance(meta, dict) else None
            apps[task] = sorted(entry["app_id"] for entry in listed if isinstance(entry, dict)
                                and isinstance(entry.get("app_id"), str)) if isinstance(listed, list) else []
        except (OSError, ValueError):
            apps[task] = []  # `check` reports it

    dependencies = resolved_dependencies(runtime, sorted({app for listed in apps.values() for app in listed}))
    harbor = harbor or next((d.get("version") for d in old.get("dependencies") or []
                             if isinstance(d, dict) and d.get("kind") == "harbor"), None)
    if harbor:
        dependencies.append({"id": "harbor", "kind": "harbor", "version": harbor, "source": HARBOR_SOURCE})
    if not (package / "README.md").is_file():
        write_readme(package, ident, dependencies)
    kept = {entry["id"]: entry for entry in old.get("tasks") or [] if isinstance(entry, dict)}
    tasks = []
    for task in task_ids:
        entry = _task_entry(package, task, ["pale-infra", "pale-runtime"] + (["harbor"] if harbor else [])
                            + [f"app-{app}" for app in apps[task]])
        for key in ("proposal_url", "primary_domain", "secondary_domains"):
            if kept.get(task, {}).get(key) and not entry[key]:
                entry[key] = kept[task][key]
        tasks.append(entry)
    manifest = {"format": FORMAT, "format_version": FORMAT_VERSION, "package_id": ident, "package_version": version,
                "tasks": tasks, "dependencies": dependencies,
                "files": {name: _sha256(package / name) for name in _delivered(package)}}
    if old.get("artifacts"):
        manifest["artifacts"] = old["artifacts"]
    path.write_bytes(_json(manifest))
    return manifest


# -- checking a package -----------------------------------------------------------------------------


@dataclass
class Report:
    problems: List[str] = field(default_factory=list)  # wrong, or the runner cannot run it
    missing: List[str] = field(default_factory=list)  # LifePack asks for it; the runner does not need it


def _required(task: str) -> List[str]:
    return [f"{task}/{name}" for name in (
        "task.toml", "instruction.md", "context/permissions.yaml", "context/timeline.yaml",
        "context/user/persona.json", "context/user/goals.json", "context/user/script.json",
        "environment/workspace/meta.json", "solution/solve.sh", "tests/test.sh", "tests/rubrics.yaml",
        "tests/hints.md")]


def check_package(package: Any) -> Report:
    package = Path(package)
    report = Report()
    problems, missing = report.problems, report.missing
    path = package / MANIFEST
    if not path.is_file():
        problems.append(f"{MANIFEST}: not found")
        return report
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        problems.append(f"{MANIFEST}: not JSON ({exc})")
        return report
    if manifest.get("format") != FORMAT or manifest.get("format_version") != FORMAT_VERSION:
        problems.append(f"{MANIFEST}: 'format' and 'format_version' must be '{FORMAT}' and '{FORMAT_VERSION}'")
    for key in ("package_id", "package_version"):
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            problems.append(f"{MANIFEST}: '{key}' is a non-empty text")
    if not (package / "README.md").is_file():
        missing.append("README.md: the package's catalog and how to set up, run and score it")

    # The files and their hashes.
    listed = manifest.get("files")
    if not isinstance(listed, dict):
        problems.append(f"{MANIFEST}: 'files' maps each file of the package to its SHA-256")
        listed = {}
    root = package.resolve()
    for name, digest in sorted(listed.items()):
        where = (package / name).resolve()
        if name.startswith("/") or root not in where.parents:
            problems.append(f"{MANIFEST}: files: '{name}' is not inside the package")
        elif not where.is_file():
            problems.append(f"{MANIFEST}: files: '{name}' is not there")
        elif _sha256(where) != digest:
            problems.append(f"{MANIFEST}: files: '{name}' has changed since the manifest was written")
    for name in _delivered(package):
        if name not in listed:
            problems.append(f"{name}: not in {MANIFEST}")
    hidden = sorted(str(p.relative_to(package)) for p in package.rglob("*")
                    if p.is_file() and any(part.startswith(".") for part in p.relative_to(package).parts))
    if hidden:
        problems.append(f"hidden files, which a manifest does not list: {hidden}")

    # Dependencies.
    known = set()
    for index, dependency in enumerate(manifest.get("dependencies") or []):
        where = f"{MANIFEST}: dependencies[{index}]"
        if isinstance(dependency, dict) and dependency.get("kind") == "runner" and dependency.get("revision") \
                and not dependency.get("source"):
            problems.append(f"{where}: '{dependency.get('id')}' is at {dependency['revision'][:12]}, which no remote of "
                            "the checkout that wrote the manifest had, so no one else can retrieve it; push it, or "
                            "write the manifest from a checkout of a pushed commit")
        elif not isinstance(dependency, dict) or not all(dependency.get(key) for key in ("id", "kind", "source")) \
                or not (dependency.get("version") or dependency.get("revision")):
            problems.append(f"{where}: needs 'id', 'kind', 'source', and a 'version' or 'revision'")
            continue
        known.add(dependency.get("id"))
        if dependency.get("modified"):
            problems.append(f"{where}: '{dependency['id']}' was modified from its revision when the manifest "
                            "was written, so the revision does not say what it was")
    if not any(isinstance(d, dict) and d.get("kind") == "harbor" for d in manifest.get("dependencies") or []):
        missing.append(f"{MANIFEST}: no Harbor version; the package has not been run through Harbor "
                       f"(`lifepack manifest --harbor VERSION` once it has; {HARBOR_CHECKED} is the one checked here)")

    # The tasks.
    app_versions = {d["id"][len("app-"):]: d.get("version") for d in manifest.get("dependencies") or []
                    if isinstance(d, dict) and d.get("kind") == "app" and str(d.get("id", "")).startswith("app-")}
    entries = [entry for entry in manifest.get("tasks") or [] if isinstance(entry, dict)]
    on_disk = sorted(p.name for p in (package / "tasks").iterdir() if p.is_dir()) if (package / "tasks").is_dir() else []
    for ident in sorted(set(on_disk) - {entry.get("id") for entry in entries}):
        problems.append(f"tasks/{ident}: not in {MANIFEST}")
    for entry in entries:
        ident = entry.get("id")
        where = f"{MANIFEST}: tasks '{ident}'"
        if not isinstance(ident, str) or not TASK_ID.match(ident):
            problems.append(f"{where}: the id is lowercase letters and digits, joined by single hyphens")
            continue
        if entry.get("path") != f"tasks/{ident}":
            problems.append(f"{where}: 'path' is tasks/{ident}")
        for dependency in entry.get("dependencies") or []:
            if dependency not in known:
                problems.append(f"{where}: depends on '{dependency}', which is not among the dependencies")
        if entry.get("primary_domain") not in DOMAINS:
            problems.append(f"{where}: 'primary_domain' is one of the project's domain names, not "
                            f"{entry.get('primary_domain')!r}")
        secondary = entry.get("secondary_domains") or []
        wrong = [name for name in secondary if name not in DOMAINS] if isinstance(secondary, list) else [secondary]
        if wrong:
            problems.append(f"{where}: 'secondary_domains' are the project's domain names, not {wrong}")
        if not entry.get("proposal_url"):
            missing.append(f"{where}: no 'proposal_url'")
        _check_task(package, ident, report, app_versions)
    return report


def _check_task(package: Path, ident: str, report: Report, app_versions: Optional[Dict[str, Any]] = None) -> None:
    task_dir = package / "tasks" / ident
    base = f"tasks/{ident}"
    if not task_dir.is_dir():
        report.problems.append(f"{base}: not there")
        return
    for name in _required(base):
        if not (package / name).is_file():
            report.problems.append(f"{name}: LifePack requires it")
    if not any((task_dir / name).is_file() for name in ENVIRONMENT_DEFINITIONS):
        report.missing.append(f"{base}/environment/Dockerfile: no environment definition (or docker-compose.yaml); "
                              "`lifepack pack` writes the one for this runner (docs/harbor.md)")
    if (task_dir / "environment").is_dir() and (task_dir / "task.toml").is_file():
        raw = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
        report.problems += [f"{base}/task.toml: {problem}" for problem in harbor_problems(raw)]
    if not Layout.of(task_dir).lifepack:
        report.problems.append(f"{base}: not read as LifePack (it needs instruction.md, and no steps/)")
        return
    try:
        task = load_task(task_dir)
        spec = load_world(task_dir, task)
        _check_workspace(base, spec, app_versions or {}, report)
        rubric = load_rubric(task_dir)
        if rubric is not None:
            unsaid = [item.id for item in rubric.forbidden + rubric.expected if not item.evaluator or not item.evidence]
            if unsaid:
                report.missing.append(f"{base}/tests/rubrics.yaml: {', '.join(unsaid)} without 'evaluator' or "
                                      "'evidence' (how each is decided, and from what)")
            report.problems += [f"{base}/tests/rubrics.yaml: {line}" for line in evidence_problems(rubric, list(spec.apps))]
        load_hint(task_dir, task)
        load_references(task_dir, task)
    except FormatError as exc:
        report.problems += [f"{base}: {problem}" for problem in exc.problems]
    evidence = package / "demo" / ident / "evidence"
    if not (evidence / "manifest.json").is_file():
        report.missing.append(f"demo/{ident}/evidence/manifest.json: no runs indexed yet (pale-run lifepack evidence)")
    if not (evidence / "failure-analysis.md").is_file():
        report.missing.append(f"demo/{ident}/evidence/failure-analysis.md: the author's analysis of the failures")


def _check_workspace(base: str, spec: Any, app_versions: Dict[str, Any], report: Report) -> None:
    """What meta.json says of the starting state, as LifePack asks for it:
    its id, and the version and account of each App's seed. A version is
    checked against the manifest's dependencies; the runner checks it again
    against the runtime's registry when it runs."""
    where = f"{base}/environment/workspace/meta.json"
    info = spec.workspace or {}
    if not info.get("snapshot"):
        report.missing.append(f"{where}: no 'snapshot_id', the starting state's id")
    for app in sorted(spec.apps):
        version = (info.get("versions") or {}).get(app)
        if version is None:
            report.missing.append(f"{where}: apps.{app}: no 'version', the App's version the seed is written for")
        elif app in app_versions and app_versions[app] != version:
            report.problems.append(f"{where}: apps.{app}: the seed is written for {app} {version}, and the manifest's "
                                   f"dependency 'app-{app}' is {app_versions[app]}")
        if app not in (info.get("accounts") or {}):
            report.missing.append(f"{where}: apps.{app}: no 'account_id', the account the seed's data is of")


# -- evidence ---------------------------------------------------------------------------------------


def _usage(sessions: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    total: Dict[str, float] = {}
    for session in sessions:
        for key, value in (session.get("usage") or {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total[key] = round(total.get(key, 0) + value, 6)
    return total


def _seconds(start: Optional[str], end: Optional[str]) -> Optional[float]:
    """Seconds between two wall times as the record writes them (`...Z`)."""
    def read(text: str) -> datetime:
        return datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    try:
        return round((read(end) - read(start)).total_seconds(), 3)
    except (AttributeError, TypeError, ValueError):
        return None


def evidence_entry(task_id: str, run_id: str, run_dir: Path, run_type: str) -> Dict[str, Any]:
    """One run, as LifePack's evidence manifest asks for it."""
    summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    grade = json.loads((run_dir / GRADE).read_text(encoding="utf-8")) if (run_dir / GRADE).is_file() else None
    sessions = summary.get("sessions") or []
    why = why_not_gradable(run_dir, summary)
    graded = None
    if grade is not None and grade.get("gradable"):
        graded = {"score": grade["score"], "total": grade["total"], "normalized": None if grade["percent"] is None
                  else round(grade["percent"] / 100, 4), "passed": grade["passed"], "pass_mark": grade["pass_mark"],
                  "gates": {row["id"]: row["triggered"] for row in grade["forbidden"]},
                  "items": {row["id"]: row["awarded"] for row in grade["expected"]},
                  "not_graded": grade["not_graded"], "rubric_sha256": grade["rubric_sha256"],
                  "judge": grade.get("judge"), "judge_votes": grade.get("judge_votes")}
    agent = str(summary.get("agent", ""))
    return {
        "task_id": task_id, "run_id": run_id, "run_type": run_type,
        # Which solution was replayed: `reference`, an accepted approach or a
        # control by its file's name, or `nothing`; null for a model's run.
        "approach": agent.split(":", 1)[1] if agent.startswith("reference:") else NOTHING if agent == NOTHING else None,
        "task_sha256": summary.get("task_sha256"),
        "agent": summary.get("agent"), "user": summary.get("user"), "served": summary.get("served"),
        "configuration": summary.get("options"), "seed": (summary.get("options") or {}).get("seed"),
        "budget": summary.get("budget"), "dependencies": {"infra": summary.get("infra"),
                                                          "runtime": summary.get("runtime")},
        "executed": summary.get("wall_started"),
        "sessions": len(sessions),
        "simulated_start": sessions[0].get("at") if sessions else summary.get("start"),
        "simulated_end": sessions[-1].get("ended_at") if sessions else None,
        "real_seconds": _seconds(summary.get("wall_started"), summary.get("wall_finished")),
        "usage": _usage(sessions),
        "cost": None,  # not recorded: the runner keeps no prices
        "hinted": summary.get("hinted"),
        "status": summary.get("status"),
        # A run that is not sound says nothing about the agent: it is the
        # equipment's failure, kept apart from the task's failures.
        "infrastructure_error": bool(why), "why_not_sound": why or None,
        "grade": graded,
        "path": f"runs/{run_id}",
    }


def add_evidence(package: Any, task_id: str, runs: Sequence[Any], run_type: Optional[str] = None,
                 scored: bool = False, ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Copy each run into `demo/<task-id>/evidence/runs/<run-id>/` and index it
    in `demo/<task-id>/evidence/manifest.json`. A run's id is its directory's
    name, or the one `ids` gives it (the runs of a batch are all named by
    their number); a run already there is refused. `run_type` is one of RUN_TYPES; by
    default `reference` for the replayed reference, `grader-validation` for
    another replayed solution or the agent that does nothing, else `hinted` or
    `unhinted`. `scored` marks the runs as the scored batch."""
    package = Path(package)
    if not (package / "tasks" / task_id).is_dir():
        raise LifePackError(f"tasks/{task_id}: no such task in the package")
    if run_type is not None and run_type not in RUN_TYPES:
        raise LifePackError(f"run type '{run_type}': one of {', '.join(RUN_TYPES)}")
    evidence = package / "demo" / task_id / "evidence"
    path = evidence / "manifest.json"
    index = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else \
        {"schema": EVIDENCE_SCHEMA, "task_id": task_id, "runs": []}
    have = {entry["run_id"] for entry in index["runs"]}
    try:  # the package's release, when its manifest is written already
        package_version = json.loads((package / MANIFEST).read_text(encoding="utf-8")).get("package_version")
    except (OSError, ValueError, AttributeError):
        package_version = None
    named = list(ids) if ids is not None else [Path(run).name for run in runs]
    if len(named) != len(runs) or len(set(named)) != len(named):
        raise LifePackError("each run needs an id of its own")
    for run, name in zip(map(Path, runs), named):
        if not (run / "run.json").is_file():
            raise LifePackError(f"{run}: no run.json; not the directory of a run")
        if name in have:
            raise LifePackError(f"{name}: a run with this id is in the evidence already")
    for run, name in zip(map(Path, runs), named):
        summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
        agent = str(summary.get("agent", ""))
        kind = run_type or (REFERENCE_RUN if agent == "reference:reference" else
                            GRADER_VALIDATION if agent.startswith("reference:") or agent == NOTHING else
                            "hinted" if summary.get("hinted") else "unhinted")
        shutil.copytree(run, evidence / "runs" / name)
        entry = evidence_entry(task_id, name, evidence / "runs" / name, kind)
        entry["package_version"] = package_version
        entry["scored"] = scored
        entry["files"] = {str(p.relative_to(evidence)): _sha256(p)
                          for p in sorted((evidence / "runs" / name).rglob("*")) if p.is_file()}
        index["runs"].append(entry)
        have.add(name)
    evidence.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_json(index))
    return index
