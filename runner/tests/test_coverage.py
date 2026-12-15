"""`pale-run lifepack coverage`: the distinct dates of a task's history before
its first session, by source, with every record left out said and why."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from pale_runner.cli import main
from pale_runner.coverage import CoverageError, coverage

SHED = Path(__file__).resolve().parents[2] / "tasks" / "shed"  # first session 2027-03-11T10:00:00-05:00


@pytest.fixture()
def shed(tmp_path):
    root = tmp_path / "shed"
    shutil.copytree(SHED, root)
    return root


def _messages(root, times):
    """The task's messages, one for each time given (sent_at), the rest of each record as the first one."""
    path = root / "environment" / "workspace" / "messages" / "seed.json"
    seed = json.loads(path.read_text())
    first = seed["messages"][0]
    seed["messages"] = [{**copy.deepcopy(first), "id": f"m{index}", "sent_at": when}
                                for index, when in enumerate(times)]
    path.write_text(json.dumps(seed))
    return path


def test_dates_are_counted_once_in_the_declared_zone_and_only_before_the_first_session(shed):
    path = _messages(shed, [
        "2027-03-09T09:00:00-05:00", "2027-03-09T18:00:00-05:00",  # one date, two records
        "2027-03-11T03:30:00Z",          # 22:30 on March 10 in New York
        "2027-03-11T09:59:00-05:00",     # a minute before the first session
        "2027-03-11T10:00:00-05:00",     # the first session's time: not history
        "2027-03-20",                    # a date-only record after it
        "2027-03-11",                    # date-only, on the first session's date: cannot be ordered
        "soon",                          # not a date
    ])
    found = coverage(shed)
    assert (found["timezone"], found["timezone_from"]) == ("America/New_York", "task.toml")
    messages = next(s for s in found["sources"] if s["source"] == "messages.messages")
    assert messages["counted_records"] == {"m0": ["2027-03-09"], "m1": ["2027-03-09"], "m2": ["2027-03-10"],
                                           "m3": ["2027-03-11"]}
    assert (messages["records"], messages["counted"], messages["dates"]) == (8, 4, 3)
    reasons = {item["id"]: item["reason"] for item in messages["excluded"]}
    assert "not before the first session" in reasons["m4"] and "not before the first session" in reasons["m5"]
    assert "first session's date, with no time" in reasons["m6"] and "not a date" in reasons["m7"]
    assert len(found["problems"]) == 2  # the date-only record on the first session's date, and "soon"
    # The source file is named with its hash, for a reviewer to compare.
    assert messages["file"] == "environment/workspace/messages/seed.json"
    assert messages["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    # The conversation from before the task is a source of its own; conversations themselves are not dated.
    past = next(s for s in found["sources"] if s["source"] == "conversations before the task")
    assert past["dates"] == 1 and past["first"] == "2027-02-20"
    assert any(s["source"] == "messages.conversations" and s["field"] == "" for s in found["sources"])
    # Across sources each date counts once.
    assert found["distinct_dates"] == len(found["dates"]) == 4
    assert (found["first"], found["last"]) == ("2027-02-20", "2027-03-11")


def test_the_task_names_its_zone_and_may_choose_its_date_fields(shed):
    _messages(shed, ["2027-03-11T03:30:00Z"])
    assert coverage(shed, timezone="UTC")["dates"] == {"2027-02-20": ["conversations before the task:february-rule"],
                                                      "2027-03-11": ["messages.messages:m0"]}
    toml = shed / "task.toml"
    text = toml.read_text()
    toml.write_text(text.replace('timezone = "America/New_York"', 'timezone = "America/New_York"\n'
                                 'history = { "messages.messages" = "" }'))
    left_out = next(s for s in coverage(shed)["sources"] if s["source"] == "messages.messages")
    assert left_out["counted"] == 0 and left_out["excluded"][0]["reason"] == "left out by task.toml"
    # With no zone in task.toml, the starting state's own is taken; with none anywhere, the command says so.
    toml.write_text(text.replace("timezone = ", "# timezone = "))
    assert coverage(shed)["timezone_from"] == "environment/workspace/meta.json"
    meta = shed / "environment" / "workspace" / "meta.json"
    meta.write_text(json.dumps({key: value for key, value in json.loads(meta.read_text()).items() if key != "timezone"}))
    with pytest.raises(CoverageError, match="no time zone"):
        coverage(shed)
    with pytest.raises(CoverageError, match="not an IANA name"):
        coverage(shed, timezone="Mars/Olympus")


def test_the_command_prints_the_report_writes_it_and_fails_on_a_problem(shed, tmp_path, capsys):
    out = tmp_path / "evidence" / "coverage.json"
    assert main(["lifepack", "coverage", str(shed), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "All sources: 3 distinct dates, from 2027-02-20 to 2027-03-10." in printed
    assert json.loads(out.read_text())["distinct_dates"] == 3
    _messages(shed, ["soon"])
    assert main(["lifepack", "coverage", str(shed)]) == 1
    assert "'soon' is not a date" in capsys.readouterr().out


def _change(root, edit):
    path = root / "environment" / "workspace" / "messages" / "seed.json"
    seed = json.loads(path.read_text())
    edit(seed["messages"])
    path.write_text(json.dumps(seed))


def test_records_without_an_id_are_counted_one_by_one(shed):
    """An App may know its records by another name (a commit by its hash): each is a record all the same."""
    from pale_runner.coverage import Source, _date_records
    from datetime import datetime
    from zoneinfo import ZoneInfo
    zone, problems = ZoneInfo("America/New_York"), []
    rows = [{"sha": "a1", "at": "2027-03-01T09:00:00-05:00"}, {"sha": "b2", "at": "2027-03-02T09:00:00-05:00"},
            {"id": "c", "at": "2027-03-03T09:00:00-05:00"}, {"id": "c", "at": "2027-03-04T09:00:00-05:00"},
            {"sha": "d4"}]
    source = Source("forge.commits", "x.json", "0", "at")
    _date_records(source, rows, zone, datetime(2027, 3, 11, 10, tzinfo=zone), problems)
    assert source.counted == {"#1": ["2027-03-01"], "#2": ["2027-03-02"], "c": ["2027-03-03"], "#4": ["2027-03-04"]}
    assert source.records == 5 and source.excluded == [{"id": "#5", "reason": "no at"}]
    assert problems == ["forge.commits #5: has no at"]


def test_a_record_may_be_dated_by_several_of_its_fields(shed):
    _messages(shed, ["2027-03-01T09:00:00-05:00", "2027-03-02T09:00:00-05:00"])
    _change(shed, lambda rows: rows[0].update(edited_at="2027-03-05T09:00:00-05:00"))
    toml = shed / "task.toml"
    toml.write_text(toml.read_text().replace('timezone = "America/New_York"', 'timezone = "America/New_York"\n'
                                             'history = { "messages.messages" = "sent_at, edited_at" }'))
    found = next(s for s in coverage(shed)["sources"] if s["source"] == "messages.messages")
    # Each field the record has is a day of its history; one it lacks is no problem while another dates it.
    assert found["counted_records"] == {"m0": ["2027-03-01", "2027-03-05"], "m1": ["2027-03-02"]}
    assert coverage(shed)["problems"] == []
