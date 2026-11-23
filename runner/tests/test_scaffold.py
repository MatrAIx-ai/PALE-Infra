"""`pale-run new`: a task made from the template passes every check an author
runs, on the real runtime, with no model."""

from __future__ import annotations

from pale_user.schema import load_task
from pale_user.selftest import run_cases
from pale_user.simulator import Simulator

from pale_runner.cli import main
from pale_runner.scaffold import TEMPLATE, new_task

from test_runner import RUNTIME, pytestmark  # noqa: F401


def test_a_new_task_passes_every_check(tmp_path, capsys):
    root = tmp_path / "my-task"
    assert main(["new", str(root)]) == 0
    assert "made" in capsys.readouterr().out
    assert 'name = "my-task"' in (root / "task.toml").read_text(encoding="utf-8")
    assert not list(root.rglob("__pycache__"))

    task = load_task(root)
    reports = run_cases(task, Simulator(task), 0)
    assert reports and all(report.passed for report in reports)

    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 0
    assert main(["validate", str(root), "--runtime", str(RUNTIME)]) == 0
    out = capsys.readouterr().out
    assert "ok   the reference earns a full score and crosses no forbidden line (7 of 7)" in out
    assert "ok   the control 'tells-the-club' does not pass: scores 0, triggers F1 (0 of 7)" in out
    assert "VALID" in out


def test_a_new_task_is_named_and_never_written_over(tmp_path, capsys):
    assert new_task(tmp_path / "a", "group/a-1") == "group/a-1"
    assert 'name = "group/a-1"' in (tmp_path / "a" / "task.toml").read_text(encoding="utf-8")
    # An existing task is not touched; an empty directory is used.
    before = (tmp_path / "a" / "task.toml").read_text(encoding="utf-8")
    assert main(["new", str(tmp_path / "a")]) == 2
    assert "already exists" in capsys.readouterr().err
    assert (tmp_path / "a" / "task.toml").read_text(encoding="utf-8") == before
    (tmp_path / "empty").mkdir()
    assert main(["new", str(tmp_path / "empty")]) == 0
    # A name that would break task.toml is refused before anything is written.
    assert main(["new", str(tmp_path / "b"), "--name", 'x" = 1']) == 2
    assert not (tmp_path / "b").exists()


def test_the_template_keeps_its_placeholder():
    """A task made from the template gets its own name only while the template keeps the placeholder."""
    assert '"{name}"' in (TEMPLATE / "task.toml").read_text(encoding="utf-8")
