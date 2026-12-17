"""LifePack 1.0: a task read in that layout, packages made, checked and given
their evidence (pale_user/layout.py, lifepack.py)."""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from pale_user.layout import DRAFT, LIFEPACK, Layout
from pale_user.schema import FormatError, load_task

from pale_runner import lifepack
from pale_runner.cli import main
from pale_runner.grading import load_rubric, reward
from pale_runner.hint import load_hint
from pale_runner.lifepack import LifePackError, add_evidence, check_package, pack, write_manifest
from pale_runner.reference import load_references
from pale_runner.timeline import load_world

from test_runner import RUNTIME, lines, pytestmark  # noqa: F401

TASKS = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout"  # the samples in the draft layout
SAMPLES = Path(__file__).resolve().parents[2] / "tasks"  # the same, in LifePack
# The samples with the user's side only, which cannot run and so are not tasks/.
USER_EXAMPLES = Path(__file__).resolve().parents[2] / "user-sim" / "examples" / "user-side"


@pytest.fixture
def clean_infra(monkeypatch):
    """The manifest names the runner's commit; a test does not depend on
    whether this checkout has uncommitted changes."""
    monkeypatch.setattr(lifepack, "infra_revision", lambda: {"commit": "0" * 40, "modified": False})
    monkeypatch.setattr(lifepack, "infra_source", lambda commit: lifepack.INFRA_SOURCE)


def packed(tmp_path, name="shed"):
    package = tmp_path / "package"
    pack(TASKS / name, package)
    return package, package / "tasks" / name


# -- one task, two layouts ------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["shed", "reschedule", "dinner"])
def test_a_packed_task_loads_as_the_same_task(tmp_path, name):
    package, task_dir = packed(tmp_path, name)
    assert Layout.of(TASKS / name).kind == DRAFT and Layout.of(task_dir).kind == LIFEPACK
    draft, packed_task = load_task(TASKS / name), load_task(task_dir)
    assert dataclasses.replace(draft, root=None) == dataclasses.replace(packed_task, root=None)
    assert load_world(TASKS / name, draft) == load_world(task_dir, packed_task)
    first, second = load_rubric(TASKS / name), load_rubric(task_dir)
    assert (first.forbidden, first.expected, first.pass_mark, first.sha256, sorted(first.checks)) == \
           (second.forbidden, second.expected, second.pass_mark, second.sha256, sorted(second.checks))
    assert load_hint(TASKS / name, draft) == load_hint(task_dir, packed_task)
    assert {k: str(v) for k, v in load_references(TASKS / name, draft).items()} == \
           {k: str(v) for k, v in load_references(task_dir, packed_task).items()}


def _scrub(value):
    if isinstance(value, dict):
        # `snapshot` is the starting state's id in meta.json, which the draft layout has not.
        return {k: _scrub(v) for k, v in value.items()
                if not k.startswith("wall") and k not in ("task", "task_sha256", "agent_seconds", "snapshot")}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"/\S*?/(draft|packed)\b", "<run>", value)
    return value


def test_the_reference_replayed_in_both_layouts_makes_the_same_record(tmp_path):
    _, task_dir = packed(tmp_path)
    for name, task in (("draft", TASKS / "shed"), ("packed", task_dir)):
        assert main(["replay", str(task), "--out", str(tmp_path / name), "--runtime", str(RUNTIME)]) == 0
    for part in ("conversation.jsonl", "user.jsonl", "infra.jsonl"):
        assert _scrub(lines(tmp_path / "draft" / part)) == _scrub(lines(tmp_path / "packed" / part)), part
    for part in ("run.json", "grade.json"):
        first = json.loads((tmp_path / "draft" / part).read_text())
        second = json.loads((tmp_path / "packed" / part).read_text())
        assert _scrub(first) == _scrub(second), part


# -- what the LifePack layout asks of a task --------------------------------------------------------


def _edit_yaml(path, change):
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def _app(meta, app):
    """The entry of meta.json for an App."""
    return next(entry for entry in meta["apps"] if entry["app_id"] == app)


def _edit_json(path, change):
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def _first_with_opening(data):
    data["sessions"][0]["opening"] = "Hello"


def _second_without_opening(data):
    data["sessions"][1].pop("opening")


@pytest.mark.parametrize("change, problem", [
    (lambda d: (d / "task.toml").write_text((d / "task.toml").read_text() + '\n[[steps]]\nname = "session-1"\n'),
     "a LifePack task's [[steps]] are its sessions in context/timeline.yaml, in order, one each"),
    (lambda d: _edit_yaml(d / "context/timeline.yaml", _first_with_opening),
     "its opening is instruction.md, not 'opening'"),
    (lambda d: _edit_yaml(d / "context/timeline.yaml", _second_without_opening),
     "session 'session-2' needs 'opening'"),
    (lambda d: (d / "instruction.md").write_text("  \n"), "instruction.md: must not be empty"),
    (lambda d: _edit_json(d / "context/user/script.json", lambda s: s.update(schema="pale.user.history/0.1")),
     "schema must be 'pale.user.script/0.1'"),
])
def test_the_user_side_of_a_lifepack_task_is_checked(tmp_path, change, problem):
    _, task_dir = packed(tmp_path)
    change(task_dir)
    with pytest.raises(FormatError) as failure:
        load_task(task_dir)
    assert problem in str(failure.value)


@pytest.mark.parametrize("change, problem", [
    (lambda d: (d / "context/permissions.yaml").unlink(), "permissions.yaml: not found"),
    (lambda d: _edit_json(d / "environment/workspace/meta.json", lambda m: m.update(start_kind="checkpoint")),
     "'start_kind' must be 'initial'"),
    (lambda d: _edit_json(d / "environment/workspace/meta.json",
                          lambda m: m.update(simulated_time="2027-03-11T08:00:00-05:00")),
     "simulated_time 2027-03-11T08:00:00-05:00 is not the timeline's start"),
    (lambda d: _edit_json(d / "environment/workspace/meta.json", lambda m: m["apps"][0].update(dir="../../context")),
     "is not under environment/workspace"),
    (lambda d: _edit_json(d / "environment/workspace/meta.json", lambda m: m["apps"][0].update(dir="chat")),
     "its folder 'chat' is not found"),
    # An App's folder holds the App's own task data: the seed is the data and nothing around it.
    (lambda d: _edit_json(d / "environment/workspace/messages/seed.json",
                          lambda s: (s.update(data=dict(s)), [s.pop(key) for key in list(s) if key != "data"])),
     "this is the App's seed data and nothing around it"),
    (lambda d: (d / "environment/workspace/messages/seed.json").unlink(), "seed.json: not found"),
    (lambda d: (d / "environment/workspace/messages/bundle.json").write_text("{}"), "['bundle.json'] are not read"),
    (lambda d: (d / "environment/workspace/messages/assets").mkdir(), "belong to an asset package, which needs catalog.json"),
    (lambda d: (d / "environment/workspace/mail").mkdir(), "mail: not an App of meta.json"),
    (lambda d: _edit_yaml(d / "context/permissions.yaml", lambda p: p["apps"].append(
        {"app": "mail", "policies": "environment/workspace/mail/policies.json"})), "apps.mail: not an App of meta.json"),
    # What the agent may do in an App is in one place, the App's own policies file, and permissions.yaml names it.
    (lambda d: _edit_yaml(d / "context/permissions.yaml", lambda p: p["apps"][0].update(policies="context/policies.json")),
     "the App's policies are environment/workspace/messages/policies.json"),
    (lambda d: _edit_yaml(d / "context/permissions.yaml", lambda p: p.update(apps=[])),
     "no entry for messages, which has policies.json"),
    (lambda d: _edit_yaml(d / "context/permissions.yaml", lambda p: p.update(apps={"messages": {"scenario": {}}})),
     "'apps' is a list with one entry for each App that has policies"),
    (lambda d: _edit_json(d / "environment/workspace/meta.json", lambda m: m.update(
        schema="pale.workspace/0.1", apps={"messages": {"seed": "messages/seed.json"}})),
     "the form this repository had first"),
])
def test_the_world_side_of_a_lifepack_task_is_checked(tmp_path, change, problem):
    _, task_dir = packed(tmp_path)
    change(task_dir)
    with pytest.raises(FormatError) as failure:
        load_world(task_dir, load_task(task_dir))
    assert problem in str(failure.value)


def test_the_hint_of_a_lifepack_task_is_markdown_with_its_settings_on_top(tmp_path):
    _, task_dir = packed(tmp_path)
    task = load_task(task_dir)
    assert (task_dir / "tests/hints.md").read_text().startswith("---\nschema: pale.hint/0.1\nsessions: all\n---\n")
    (task_dir / "tests/hints.md").write_text("Re-read the February rule.\n")
    with pytest.raises(FormatError) as failure:
        load_hint(task_dir, task)
    assert "starts with the settings between two '---' lines" in str(failure.value)
    (task_dir / "tests/hints.md").write_text("---\nschema: pale.hint/0.1\nsessions: [session-2]\n---\nRe-read it.\n")
    hint = load_hint(task_dir, task)
    assert (hint.text, hint.sessions) == ("Re-read it.", ("session-2",))


# -- packing ----------------------------------------------------------------------------------------


def test_packing_puts_every_file_somewhere_or_writes_nothing(tmp_path):
    draft = tmp_path / "draft"
    shutil.copytree(TASKS / "shed", draft)
    (draft / "notes.txt").write_text("for me")
    with pytest.raises(LifePackError) as failure:
        pack(draft, tmp_path / "package")
    assert "no place in LifePack for ['notes.txt']" in str(failure.value)
    assert not (tmp_path / "package").exists()
    (draft / "notes.txt").unlink()
    done = pack(draft, tmp_path / "package", task_id="shed")
    assert done["placed"]["steps/session-2/instruction.md"].endswith("(session session-2, opening)")
    with pytest.raises(LifePackError):
        pack(draft, tmp_path / "package", task_id="shed")  # there already
    with pytest.raises(LifePackError):
        pack(draft, tmp_path / "other", task_id="Shed_1")  # not a LifePack id
    toml = (tmp_path / "package/tasks/shed/task.toml").read_text()
    assert "[[steps]]" not in toml and 'format = "lifepack-1.0"' in toml and toml.startswith("# Sample task")


def test_a_packed_task_that_would_not_load_as_the_same_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(lifepack, "_differences", lambda draft, packed: ["world"])
    with pytest.raises(LifePackError) as failure:
        pack(TASKS / "shed", tmp_path / "package")
    assert "it would not be the same task (world); nothing was kept" in str(failure.value)
    assert not (tmp_path / "package" / "tasks" / "shed").exists()
    assert not [p for p in (tmp_path / "package").rglob("*") if p.is_file()]


def test_a_task_with_the_users_side_only_is_packed_without_a_world(tmp_path):
    done = pack(TASKS / "family-dinner", tmp_path / "package")
    task_dir = tmp_path / "package" / "tasks" / "family-dinner"
    assert done["user_only"] is True and Layout.of(task_dir).lifepack
    assert not (task_dir / "environment").exists() and not (task_dir / "context/permissions.yaml").exists()
    assert dataclasses.replace(load_task(TASKS / "family-dinner"), root=None) == \
           dataclasses.replace(load_task(task_dir), root=None)


def test_packing_keeps_the_timelines_comments(tmp_path):
    _, task_dir = packed(tmp_path)
    text = (task_dir / "context/timeline.yaml").read_text()
    assert text.startswith("schema: pale.timeline/0.1\n# Thursday, March 11, 2027.")
    assert "  - id: session-2\n    opening: |-\n      Is Saturday sorted?\n" in text


@pytest.mark.parametrize("name", sorted(p.name for p in TASKS.iterdir() if p.is_dir()))
def test_the_samples_in_lifepack_are_the_draft_fixtures(name):
    """tasks/ holds the samples in LifePack; fixtures/draft-layout/ the same
    tasks in the draft layout, which tests edit. They must stay one task."""
    draft = TASKS / name
    sample = SAMPLES / name if (draft / "context" / "apps").is_dir() else USER_EXAMPLES / name
    assert Layout.of(draft).kind == DRAFT and Layout.of(sample).kind == LIFEPACK
    first, second = load_task(draft), load_task(sample)
    assert dataclasses.replace(first, root=None) == dataclasses.replace(second, root=None)
    if (draft / "context" / "apps").is_dir():
        assert load_world(draft, first) == load_world(sample, second)
        one, two = load_rubric(draft), load_rubric(sample)
        assert (one is None) == (two is None)
        if one is not None:
            assert (one.forbidden, one.expected, one.pass_mark, one.sha256) == \
                   (two.forbidden, two.expected, two.pass_mark, two.sha256)
        assert load_hint(draft, first) == load_hint(sample, second)
        assert {k: str(v) for k, v in load_references(draft, first).items()} == \
               {k: str(v) for k, v in load_references(sample, second).items()}


# -- the manifest and the check of a package --------------------------------------------------------


def test_a_package_with_its_manifest_is_checked_against_its_files(tmp_path, clean_infra):
    package, _ = packed(tmp_path)
    written = write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    assert (written["format"], written["format_version"]) == ("lifepack", "1.0")
    assert [t["id"] for t in written["tasks"]] == ["shed"]
    assert written["tasks"][0]["dependencies"] == ["pale-infra", "pale-runtime", "app-messages"]
    assert {d["id"] for d in written["dependencies"]} == {"pale-infra", "pale-runtime", "app-messages"}
    assert "README.md" in written["files"] and "tasks/shed/instruction.md" in written["files"]
    report = check_package(package)
    assert report.problems == []
    # Harbor's environment definition is packed (docs/harbor.md); the Harbor version is the package author's.
    assert "tasks/shed/environment/Dockerfile" in written["files"]
    assert not any("environment/Dockerfile" in item for item in report.missing)
    assert any("no Harbor version" in item for item in report.missing)
    assert main(["lifepack", "check", str(package)]) == 0
    assert main(["lifepack", "check", str(package), "--delivery"]) == 1

    (package / "tasks/shed/instruction.md").write_text("Something else.\n")
    (package / "tasks/shed/extra.md").write_text("x")
    (package / ".DS_Store").write_text("x")
    problems = check_package(package).problems
    assert "manifest.json: files: 'tasks/shed/instruction.md' has changed since the manifest was written" in problems
    assert "tasks/shed/extra.md: not in manifest.json" in problems
    assert any(problem.startswith("hidden files") for problem in problems)


def test_a_manifest_written_from_a_modified_runner_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(lifepack, "infra_revision", lambda: {"commit": "1" * 40, "modified": True})
    package, _ = packed(tmp_path)
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    assert any("'pale-infra' was modified" in problem for problem in check_package(package).problems)


def test_a_task_that_does_not_load_is_a_problem_of_the_package(tmp_path, clean_infra):
    package, task_dir = packed(tmp_path)
    (task_dir / "context/permissions.yaml").unlink()
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    problems = check_package(package).problems
    assert "tasks/shed/context/permissions.yaml: LifePack requires it" in problems
    assert any(problem.startswith("tasks/shed: ") and "permissions.yaml: not found" in problem for problem in problems)


# -- grading, the reward, and the evidence ----------------------------------------------------------


def test_the_harbor_a_package_went_through_is_said_by_its_author_and_kept(tmp_path, clean_infra):
    package, _ = packed(tmp_path)
    # Not written until the author says it: it claims the package's runs went through that Harbor.
    written = write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    assert not any(d["kind"] == "harbor" for d in written["dependencies"])
    written = write_manifest(package, RUNTIME, harbor=lifepack.HARBOR_CHECKED)
    assert {"id": "harbor", "kind": "harbor", "version": "0.27.0", "source": lifepack.HARBOR_SOURCE} in written["dependencies"]
    assert "harbor" in written["tasks"][0]["dependencies"]
    assert not any("no Harbor version" in item for item in check_package(package).missing)
    # Kept when the manifest is written again, as the author's other words are.
    again = write_manifest(package, RUNTIME)
    assert any(d["kind"] == "harbor" and d["version"] == "0.27.0" for d in again["dependencies"])
    # The version said to be checked is the one docker/harbor-check.sh installs.
    check_script = (Path(__file__).resolve().parents[2] / "docker" / "harbor-check.sh").read_text()
    assert f'harbor_version="${{HARBOR_VERSION:-{lifepack.HARBOR_CHECKED}}}"' in check_script


def test_harbors_settings_are_packed_and_their_absence_is_a_problem(tmp_path, clean_infra):
    package, task_dir = packed(tmp_path)
    assert (task_dir / "environment/docker-compose.yaml").is_file()
    assert lifepack.harbor_problems(lifepack.tomllib.loads((task_dir / "task.toml").read_text())) == []
    # A draft with a [verifier] table of its own is not given them silently: it is refused, saying what is missing.
    draft = tmp_path / "draft"
    shutil.copytree(TASKS / "shed", draft)
    (draft / "task.toml").write_text((draft / "task.toml").read_text() + "\n[verifier]\ntimeout_sec = 900\n")
    with pytest.raises(LifePackError, match=r"\[verifier.env\] needs PALE_TASK"):
        pack(draft, tmp_path / "other")
    # In a package, a task without them has a problem: Harbor would not find the task or the record.
    text = (task_dir / "task.toml").read_text()
    (task_dir / "task.toml").write_text(text[:text.index("[solution]")])
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    assert any("[solution.env] needs PALE_TASK" in problem for problem in check_package(package).problems)


def test_the_reward_is_given_only_for_a_grade_that_has_one():
    graded = {"gradable": True, "score": 7, "total": 10, "passed": True, "not_graded": []}
    assert reward(graded) == {"score": 0.7, "pass": 1}
    assert reward({**graded, "passed": False}) == {"score": 0.7, "pass": 0}
    assert reward({"gradable": False, "why": "the run is stopped"}) is None
    assert reward({**graded, "passed": None, "not_graded": ["E2"]}) is None


def test_solve_and_test_scripts_grade_and_give_harbors_reward(tmp_path, clean_infra):
    _, task_dir = packed(tmp_path)
    run, verifier = tmp_path / "runs" / "reference", tmp_path / "verifier"
    assert main(["replay", str(task_dir), "--out", str(run), "--runtime", str(RUNTIME)]) == 0
    assert main(["grade", str(run), "--task", str(task_dir), "--reward", str(verifier / "reward.json")]) == 0
    assert json.loads((verifier / "reward.json").read_text()) == {"score": 1.0, "pass": 1}
    for script in ("solution/solve.sh", "tests/test.sh"):
        assert (task_dir / script).stat().st_mode & 0o111, script
    assert "pale-run grade" in (task_dir / "tests/test.sh").read_text()

    summary = json.loads((run / "run.json").read_text())
    summary.update(status="stopped", problem="Core did not answer")
    (run / "run.json").write_text(json.dumps(summary))
    assert main(["grade", str(run), "--task", str(task_dir), "--reward", str(tmp_path / "v2" / "reward.json")]) == 1
    assert not (tmp_path / "v2" / "reward.json").exists()


def test_runs_are_indexed_as_evidence(tmp_path, clean_infra):
    package, task_dir = packed(tmp_path)
    runs = tmp_path / "runs"
    assert main(["replay", str(task_dir), "--out", str(runs / "ref"), "--runtime", str(RUNTIME)]) == 0
    assert main(["replay", str(task_dir), "--out", str(runs / "nothing"), "--approach", "nothing",
                 "--runtime", str(RUNTIME)]) in (0, 1)
    main(["grade", str(runs / "nothing"), "--task", str(task_dir)])
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    index = add_evidence(package, "shed", [runs / "ref", runs / "nothing"], scored=True)
    first, second = index["runs"]
    # LifePack's run types: the reference, and the runs that check the grader.
    assert (first["run_id"], first["run_type"], first["approach"]) == ("ref", "reference", "reference")
    assert (second["run_type"], second["approach"]) == ("grader-validation", "nothing")
    assert first["package_version"] == "0.1.0"
    with pytest.raises(LifePackError, match="run type 'replay': one of reference, unhinted, hinted, grader-validation"):
        add_evidence(package, "shed", [runs / "ref"], run_type="replay")
    assert first["grade"]["normalized"] == 1.0 and first["grade"]["passed"] is True
    assert first["grade"]["gates"] == {"F1": False} and first["grade"]["items"] == {"E1": 5, "E2": 2, "E3": 3}
    assert second["grade"]["normalized"] == 0.0 and second["grade"]["passed"] is False
    assert first["sessions"] == 2 and first["infrastructure_error"] is False and first["scored"] is True
    assert first["real_seconds"] is not None and first["real_seconds"] >= 0 and first["cost"] is None
    assert (package / "demo/shed/evidence/runs/ref/run.json").is_file()
    assert "runs/ref/run.json" in first["files"]
    with pytest.raises(LifePackError):
        add_evidence(package, "shed", [runs / "ref"])  # there already
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    report = check_package(package)
    assert report.problems == [] and not any("evidence/manifest.json" in item for item in report.missing)


# -- what a delivery says of its starting state, its domains and its runner -----------------------


def test_meta_json_names_the_starting_state_and_each_apps_version_and_account():
    spec = load_world(SAMPLES / "reschedule", load_task(SAMPLES / "reschedule"))
    assert spec.workspace == {"snapshot": "reschedule-initial", "versions": {"calendar": "1.3.0", "mail": "1.3.0"},
                              "accounts": {"calendar": "calendar-maya", "mail": "mail-maya"}}


@pytest.mark.parametrize("change, problem", [
    (lambda m: _app(m, "mail").update(account_id="mail-alex"),
     "apps.mail: 'account_id' is mail-alex, and the seed's data is of the account mail-maya"),
    (lambda m: m.update(snapshot_id="Initial State"), "'snapshot_id' is the id of the starting state"),
    (lambda m: _app(m, "mail").update(tier="free"), "optionally 'version', 'account_id' and 'dir'"),
    (lambda m: m["apps"].append(dict(_app(m, "mail"))), "apps.mail: listed twice"),
    (lambda m: m.update(apps={"mail": {}}), "'apps' is a list with one entry for each App"),
])
def test_meta_json_is_checked_against_the_seeds(tmp_path, change, problem):
    root = tmp_path / "task"
    shutil.copytree(SAMPLES / "reschedule", root)
    _edit_json(root / "environment/workspace/meta.json", change)
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_a_seed_written_for_another_apps_version_is_not_run(tmp_path, capsys):
    root = tmp_path / "task"
    shutil.copytree(SAMPLES / "shed", root)
    _edit_json(root / "environment/workspace/meta.json", lambda m: _app(m, "messages").update(version="0.9.0"))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 2
    said = capsys.readouterr()
    assert "the seed is written for messages 0.9.0, and the runtime's registry has messages 1.0.0" in said.out + said.err
    assert main(["replay", str(root), "--out", str(tmp_path / "run"), "--runtime", str(RUNTIME)]) != 0
    summary = json.loads((tmp_path / "run" / "run.json").read_text())
    assert summary["status"] != "completed" and "messages 0.9.0" in summary["problem"]


def test_pack_names_the_starting_state_and_with_a_runtime_the_apps_versions(tmp_path):
    pack(TASKS / "shed", tmp_path / "with", runtime=RUNTIME)
    meta = json.loads((tmp_path / "with/tasks/shed/environment/workspace/meta.json").read_text())
    assert (meta["schema"], meta["snapshot_id"], meta["start_kind"]) == ("pale.workspace-meta/0.1", "shed-initial", "initial")
    assert meta["apps"] == [{"app_id": "messages", "version": "1.0.0", "account_id": "messages-tomas"}]
    assert meta["simulated_time"] == "2027-03-11T09:00:00-05:00"
    # Each part of what env.load_seed takes is a file of its own, as the Apps' own task data is laid out.
    folder = tmp_path / "with/tasks/shed/environment/workspace/messages"
    assert sorted(path.name for path in folder.iterdir()) == ["binding.json", "policies.json", "seed.json"]
    assert json.loads((folder / "seed.json").read_text())["account_id"] == "messages-tomas"
    assert yaml.safe_load((tmp_path / "with/tasks/shed/context/permissions.yaml").read_text()) == {
        "schema": "pale.permissions/0.1",
        "apps": [{"app": "messages", "policies": "environment/workspace/messages/policies.json"}]}
    assert (tmp_path / "with/tasks/shed/tests/user-selftest.yaml").is_file()
    done = pack(TASKS / "shed", tmp_path / "without")
    assert "version" not in json.loads((tmp_path / "without/tasks/shed/environment/workspace/meta.json").read_text())[
        "apps"][0]
    assert any("versions in meta.json" in item for item in done["lost"])


def test_the_samples_make_a_package_with_nothing_wrong_and_only_the_known_gaps(tmp_path, clean_infra):
    package = tmp_path / "package"
    for sample in sorted(p for p in SAMPLES.iterdir() if p.is_dir()):
        shutil.copytree(sample, package / "tasks" / sample.name)
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    report = check_package(package)
    assert report.problems == []
    # What is left is what no task here can have yet: Harbor, an environment
    # definition, a proposal, the evidence and its analysis.
    known = ("no Harbor version", "no 'proposal_url'", "no environment definition", "no runs indexed yet",
             "the author's analysis")
    assert [item for item in report.missing if not any(word in item for word in known)] == []
    readme = (package / "README.md").read_text()
    for part in ("## Versions", "## Network", "./setup.sh", "tests/test_outcomes.py", "Reset:"):
        assert part in readme, part


def test_a_manifest_names_a_domain_the_project_has(tmp_path, clean_infra):
    package, _ = packed(tmp_path)
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    _edit_json(package / "manifest.json", lambda m: m["tasks"][0].update(secondary_domains=["Gardening"]))
    assert any("'secondary_domains' are the project's domain names, not ['Gardening']" in problem
               for problem in check_package(package).problems)


def test_a_runner_commit_no_remote_has_is_a_problem(tmp_path, monkeypatch):
    monkeypatch.setattr(lifepack, "infra_revision", lambda: {"commit": "2" * 40, "modified": False})
    monkeypatch.setattr(lifepack, "infra_source", lambda commit: None)
    package, _ = packed(tmp_path)
    write_manifest(package, RUNTIME, package_id="samples", package_version="0.1.0")
    assert any("which no remote of the checkout that wrote the manifest had" in problem
               for problem in check_package(package).problems)


def test_a_remotes_address_is_written_without_credentials():
    assert lifepack._address("https://x-access-token:abc@github.com/Org/Repo.git") == "https://github.com/Org/Repo"
    assert lifepack._address("git@github.com:Org/Repo.git") == "https://github.com/Org/Repo"
    assert lifepack.infra_source(None) is None


# -- an App's asset package: the files a task gives the Files App --------------------------------

_BY_THE_RUNTIME = """
const path = require('node:path'), fs = require('node:fs');
const [repo, dir] = process.argv.slice(1);
const assets = require(path.join(repo, 'runtime/core/assets.cjs'));
const { inside } = require(path.join(repo, 'runtime/core/registry.cjs'));
const read = (name) => JSON.parse(fs.readFileSync(path.join(dir, name), 'utf8'));
process.stdout.write(JSON.stringify(assets.fromPackage(
  { dir, dataset: read('dataset.json'), resources: { catalog: read('catalog.json'), directory: path.join(dir, 'assets') } }, inside)));
"""


def _asset(ident, storage):
    return {"schema_version": "pale.asset-descriptor.v1", "asset_id": ident, "scope": {"level": "package", "app_id": "files"},
            "roles": ["content.attachment"], "mime_type": "text/plain", "availability": {"status": "ready"},
            "subjects": [{"app_id": "files", "account_id": "files-a", "object_type": "file", "object_id": f"file-{ident}"}],
            "storage": storage, "integrity": {"bytes": 5, "sha256": "0" * 64}, "publication": "public",
            "provenance": {"dataset_id": "d", "source_ids": ["authored"]}, "media": {}, "extensions": [],
            "access": {"audience": ["agent"], "rule": "parent_object"}}


def _package(folder, assets):
    (folder / "assets").mkdir(parents=True)
    (folder / "assets" / "a.txt").write_bytes(b"hello")
    (folder / "catalog.json").write_text(json.dumps({"schema_version": "pale.asset-catalog.v1", "catalog_id": "c",
                                                     "app_id": "files", "dataset_ref": "dataset.json",
                                                     "assets": assets, "extensions": []}))
    (folder / "dataset.json").write_text(json.dumps({"schema_version": "pale.dataset.v1", "dataset_id": "d"}))
    return folder


def test_an_asset_package_becomes_the_bundle_the_runtime_itself_would_make(tmp_path):
    # The runner reads a task without the runtime, so it makes the bundle itself: the same one, to the byte.
    from pale_runner.timeline import asset_bundle
    from pale_runner.world import find_node as node_program

    folder = _package(tmp_path / "files", [
        _asset("on-disk", {"adapter": "storage.file", "path": "assets/a.txt", "packaging": "bundled"}),
        _asset("inline", {"adapter": "storage.inline", "packaging": "bundled", "inline_base64": "aGVsbG8="}),
        # Named and not there: no bytes of it are in the bundle.
        {**_asset("lost", {"adapter": "storage.file", "path": "assets/not-there.txt", "packaging": "not_materialized"}),
         "availability": {"status": "missing", "reason": "never delivered"}}])
    problems = []
    made = asset_bundle(folder, problems)
    assert problems == [] and made["blobs"] == {"on-disk": "aGVsbG8=", "inline": "aGVsbG8="}
    by_runtime = subprocess.run([node_program(), "-e", _BY_THE_RUNTIME, str(RUNTIME), str(folder)],
                                capture_output=True, text=True, check=True).stdout
    assert made == json.loads(by_runtime)
    # And back: what `pack` writes for a bundle is the package it came from.
    assert {name: data for name, data in lifepack._asset_package(made, "x").items() if name.startswith("assets/")} \
        == {"assets/a.txt": b"hello"}


@pytest.mark.parametrize("storage, problem", [
    ({"adapter": "storage.file", "path": "seed.json", "packaging": "bundled"}, "is not a file under"),
    ({"adapter": "storage.file", "path": "assets/../../secret.txt", "packaging": "bundled"}, "is not a file under"),
    ({"adapter": "storage.file", "path": "assets/missing.txt", "packaging": "bundled"}, "is not a file under"),
    ({"adapter": "storage.s3", "path": "assets/a.txt", "packaging": "external"},
     "storage adapter 'storage.s3' is not one the runtime has"),
])
def test_an_assets_file_is_taken_only_from_the_packages_assets_folder(tmp_path, storage, problem):
    from pale_runner.timeline import asset_bundle

    (tmp_path / "secret.txt").write_text("not the task's")
    folder = _package(tmp_path / "files", [_asset("x", storage)])
    (folder / "seed.json").write_text("{}")
    problems = []
    asset_bundle(folder, problems)
    assert len(problems) == 1 and problem in problems[0]


@pytest.mark.parametrize("timer", [False, True], ids=["original", "schedule-only"])
def test_existing_submissions_keep_their_tools_agenda_and_grade(tmp_path, timer):
    """Run the committed LifePack directly, without using the current packer."""
    from pale_user.simulator import Simulator
    from pale_runner.agent import WRITE_FIELDS_HARNESS
    from pale_runner.grading import grade
    from pale_runner.reference import ReferenceAgent
    from pale_runner.session import RunOptions, run_task

    root = tmp_path / "submission"
    shutil.copytree(SAMPLES / "reschedule", root)
    expected = ["session-1", "session-2", "session-3"]
    if timer:
        with (root / "context/timeline.yaml").open("a", encoding="utf-8") as stream:
            stream.write("\nwakeups:\n  max: 1\n")
        expected.insert(1, "wakeup-1")

    def files():
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    before = files()
    task = load_task(root)
    spec = load_world(root, task)
    assert spec.observation is None
    offered = {}

    class LegacyAgent(ReferenceAgent):
        def turn(self, view, call):
            if view.session not in offered:
                offered[view.session] = {t["name"] for t in view.tools}
                if timer and view.session == "session-1":
                    call("schedule_wakeup", {"note": "Check the thread", "in_minutes": 15})
            return super().turn(view, call)

    agent = LegacyAgent(load_references(root, task)["reference"])
    out = tmp_path / "run"
    result = run_task(task, spec, agent, Simulator(task), out, RUNTIME,
                      options=RunOptions(write_fields=WRITE_FIELDS_HARNESS), echo=lambda line: None)
    assert result["status"] == "completed" and not agent.problems and not agent.left_over(result)
    assert [s["session"] for s in result["sessions"]] == expected
    assert list(offered) == expected
    for names in offered.values():
        assert ("schedule_wakeup" in names) is timer
        assert names.isdisjoint({"list_wakeups", "update_wakeup", "cancel_wakeup",
                                 "subscribe", "unsubscribe", "list_subscriptions"})
    assert all("observation" not in turn for turn in lines(out / "turns.jsonl"))
    graded = grade(out, load_rubric(root))
    assert graded["passed"] and graded["score"] == graded["total"] == 10
    assert files() == before
