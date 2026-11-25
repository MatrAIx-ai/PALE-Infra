"""What one run left different from another (diff.py). Real runtime, no model."""

from __future__ import annotations

import json

import pytest

from pale_runner.cli import main
from pale_runner.diff import DiffError, compare, render

from test_runner import RUNTIME, TASK, pytestmark  # noqa: F401


@pytest.fixture(scope="module")
def replays(tmp_path_factory):
    out = tmp_path_factory.mktemp("replays")
    for approach in ("reference", "nothing", "replies-first"):
        main(["replay", str(TASK), "--approach", approach, "--out", str(out / approach), "--runtime", str(RUNTIME)])
    return out


def test_doing_nothing_against_the_reference(replays):
    result = compare(replays / "nothing", replays / "reference")
    calendar, mail = result["apps"]["calendar"], result["apps"]["mail"]
    (moved,) = calendar["only_the_other"]
    assert moved["id"] == "evt-review" and moved["fields"]["start"] == ["2026-11-16T10:00:00-08:00",
                                                                       "2026-11-16T14:00:00-08:00"]
    assert [entry["id"] for entry in mail["only_in_the_other"]] == ["draft-1"]
    assert calendar["only_this_run"] == [] and mail["only_in_this_run"] == []
    # Mail that arrived on the timeline is in both runs, under the author's ids: not a difference.
    assert not any(entry["id"] in ("move-request", "alex-1pm", "alex-2pm") for kind in mail.values() for entry in kind)


def test_another_approach_ends_differently_where_it_wrote_otherwise(replays):
    result = compare(replays / "replies-first", replays / "reference")
    (draft,) = result["apps"]["mail"]["ends_differently"]
    assert draft["id"] == "draft-1" and "body" in draft["fields"]
    assert "different at the end" in render(result)


def test_a_run_against_itself_and_against_another_task(replays, tmp_path):
    assert render(compare(replays / "reference", replays / "reference")) == "The two runs ended with the same records."
    other = tmp_path / "other"
    (other / "snapshots" / "_loaded").mkdir(parents=True)
    (other / "snapshots" / "_end").mkdir(parents=True)
    with pytest.raises(DiffError, match="did not start from the same data"):
        compare(replays / "reference", other)


def test_the_command_prints_or_writes_json(replays, capsys):
    assert main(["diff", str(replays / "nothing"), "--against", str(replays / "reference"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "pale.diff/0.1"
    assert main(["diff", str(replays / "nothing"), "--against", str(replays / "missing")]) == 2
