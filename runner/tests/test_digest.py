"""The digest of a task: what a run and its grade read, and nothing else."""

import shutil
from pathlib import Path

from pale_runner.world import infra_revision, task_digest

TASK = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "shed"


def test_the_digest_changes_with_what_a_run_reads_and_not_with_the_rest(tmp_path):
    copy = tmp_path / "shed"
    shutil.copytree(TASK, copy)
    first = task_digest(copy)
    assert first == task_digest(TASK)  # where the task lies does not count
    # The README, the solutions and hidden or cached files are not read by a run.
    (copy / "README.md").write_text("another text", encoding="utf-8")
    (copy / "solution" / "reference.yaml").write_text("schema: x\n", encoding="utf-8")
    (copy / ".DS_Store").write_text("x", encoding="utf-8")
    (copy / "tests" / "__pycache__").mkdir(exist_ok=True)
    (copy / "tests" / "__pycache__" / "checks.pyc").write_bytes(b"x")
    assert task_digest(copy) == first
    # The persona, a renamed file and the hint are.
    persona = copy / "context" / "user" / "persona.json"
    persona.write_text(persona.read_text(encoding="utf-8") + " ", encoding="utf-8")
    second = task_digest(copy)
    assert second != first
    persona.rename(copy / "context" / "user" / "persona2.json")
    assert task_digest(copy) not in (first, second)


def test_the_infrastructure_names_its_commit():
    found = infra_revision()
    assert set(found) == {"version", "commit", "modified"}
    assert found["commit"] is None or len(found["commit"]) == 40


def test_check_points_out_a_task_that_starts_before_the_templates_bound_for_external_platforms():
    import dataclasses

    from pale_user.schema import load_task
    from pale_runner.lint import author_notes
    from pale_runner.timeline import load_world

    task = load_task(TASK)
    spec = load_world(TASK, task)

    def bound(notes):
        return [note for note in notes if "on or after 2026-01-01" in note]

    assert bound(author_notes(task, spec, [])) == []  # shed starts in 2027
    early = {name: dataclasses.replace(info, at="2025-06-01T09:00:00-05:00") for name, info in task.sessions.items()}
    assert bound(author_notes(dataclasses.replace(task, sessions=early), spec, []))


def test_the_infrastructure_has_one_version_number():
    # The runner, the simulated user, their packages, the changelog's newest entry and the README's badge say the same.
    import re
    from pathlib import Path

    import pale_runner
    import pale_user

    root = Path(__file__).resolve().parents[2]
    said = {
        "pale_runner": pale_runner.__version__,
        "pale_user": pale_user.__version__,
        "runner/pyproject.toml": re.search(r'^version = "(.+)"$', (root / "runner/pyproject.toml").read_text(), re.M).group(1),
        "user-sim/pyproject.toml": re.search(r'^version = "(.+)"$', (root / "user-sim/pyproject.toml").read_text(), re.M).group(1),
        "CHANGELOG.md": re.search(r"^## (\d+\.\d+\.\d+) ", (root / "CHANGELOG.md").read_text(), re.M).group(1),
        "README.md": re.search(r"badge/version-(\d+\.\d+\.\d+)-", (root / "README.md").read_text()).group(1),
    }
    assert len(set(said.values())) == 1, said
    assert infra_revision()["version"] == pale_runner.__version__
