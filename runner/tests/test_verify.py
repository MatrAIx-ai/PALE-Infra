"""`pale-run verify`: the record against itself and against Core's audit.

Each test makes a real run with a scripted agent, then either leaves the
record alone or damages it the way a faulty runner would, and checks that
`verify` tells the two apart.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.cli import main
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import END, verify

from test_messaging import delivery, make, needs_fixture, publisher
from test_runner import GOOD, RUNTIME, TASK, _run, change, lines, pytestmark, say, spec, task, tool  # noqa: F401


def problems(run):
    return [problem for check in verify(run) for problem in check.problems]


def rewrite(path, edit):
    """Rewrite a .jsonl file of the record through `edit(list of entries)`."""
    path = Path(path)
    entries = edit(lines(path))
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")


@pytest.fixture()
def run(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD)
    assert result["status"] == "completed"
    return tmp_path / "run"


def test_a_run_as_it_was_written_verifies(run, capsys):
    assert problems(run) == []
    names = [check.name for check in verify(run)]
    assert any("mail: the agent's calls" in name for name in names)
    assert any("calendar: the Infra operations" in name for name in names)
    # The closing snapshot holds the whole audit, so nothing is left unchecked.
    assert (run / "snapshots" / END / "mail.json").exists()
    assert not any("unchecked" in check.detail for check in verify(run))
    assert main(["verify", str(run)]) == 0 and "VERIFIED" in capsys.readouterr().out


def test_a_call_that_reached_an_app_and_is_missing_from_the_record_is_found(run, capsys):
    def drop(entries):
        at = next(i for i, e in enumerate(entries) if e["role"] == "tool_call" and e["tool"] == "calendar.update")
        kept = entries[:at] + entries[at + 2:]
        for seq, entry in enumerate(kept, 1):
            entry["seq"] = seq
        return kept

    rewrite(run / "conversation.jsonl", drop)
    found = problems(run)
    assert any("calendar.update reached the App on the agent's connection and is not in the record" in p for p in found)
    assert main(["verify", str(run)]) == 1 and "NOT VERIFIED" in capsys.readouterr().out


def test_a_recorded_call_that_never_reached_an_app_is_found(run):
    def add(entries):
        seq = len(entries)
        last = entries[-1]
        base = {"session": last["session"], "virtual_time": last["virtual_time"], "wall_time": last["wall_time"]}
        return entries + [
            {**base, "seq": seq + 1, "role": "tool_call", "tool": "mail.send", "arguments": {"id": "draft-9"}},
            {**base, "seq": seq + 2, "role": "tool_result", "tool": "mail.send", "app": "mail",
             "result": {"status": "committed", "id": "draft-9"}},
        ]

    rewrite(run / "conversation.jsonl", add)
    found = problems(run)
    assert any("mail.send -> committed) is not in the audit" in p for p in found)
    # The session's counts no longer are the record's either.
    assert any("tool_calls" in p for p in found)


def test_a_changed_outcome_time_or_version_is_found(run):
    def edit(entries):
        results = [e for e in entries if e["role"] == "tool_result" and e["app"] == "calendar"]
        update = next(e for e in results if e["tool"] == "calendar.update")
        update["result"]["status"] = "permission_denied"
        update["result"]["version"] = {"epoch": 9, "revision": 9}
        calls = [e for e in entries if e["role"] == "tool_call" and e["tool"] == "mail.search"]
        calls[0]["virtual_time"] = "2026-11-15T09:11:00-08:00"
        return entries

    rewrite(run / "conversation.jsonl", edit)
    found = " | ".join(problems(run))
    assert "the record has status permission_denied, the audit has committed" in found
    assert "the result gave version {'epoch': 9, 'revision': 9}" in found
    assert "the record's time is 2026-11-15T09:11:00-08:00" in found


def test_a_missing_or_changed_infra_operation_is_found(run):
    rewrite(run / "infra.jsonl", lambda entries: [e for e in entries if e.get("event_id") != "alex-offers-1pm"])
    assert any("env.apply_event" in p for p in problems(run))


def test_counts_and_clocks_in_run_json_are_checked(run):
    summary = json.loads((run / "run.json").read_text())
    summary["sessions"][1]["changes_committed"] += 1
    summary["clocks_at_end"]["mail"] = "2026-11-16T09:00:00-08:00"
    (run / "run.json").write_text(json.dumps(summary))
    found = " | ".join(problems(run))
    assert "session-2: changes_committed" in found and "run.json says it ended at" in found


def test_refused_calls_and_calls_that_reach_no_app_verify(tmp_path, task, spec):
    steps = {"session-1": [
        tool("mail.search"),
        tool("calendar.cancel", id="evt-dentist"),  # not one of the agent's tools: answered by the runner
        tool("calendar.update", id="evt-review", request_id="r1", expected_version={"epoch": 2, "revision": 0},
             patch={"title": "Review"}),  # a stale version: refused by Core
        say("What other time on Monday would work for you?"),
    ]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"])
    assert result["sessions"][0]["calls_refused"] == 2
    assert problems(tmp_path / "run") == []


@needs_fixture
def test_messages_through_messaging_are_checked_both_ways(tmp_path):
    root, task = make(tmp_path, [delivery()], [publisher()])
    world = load_world(root, task)
    steps = {name: [say("What other time on Monday would work for you?")] for name in task.sessions}
    result = run_task(task, world, ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(), echo=lambda line: None)
    assert result["status"] == "completed"
    assert problems(tmp_path / "run") == []
    rewrite(tmp_path / "run" / "infra.jsonl",
            lambda entries: [e for e in entries if e.get("operation") != "router.publish"])
    assert any("Messaging delivered" in p and "the record does not have" in p for p in problems(tmp_path / "run"))


@needs_fixture
def test_a_stopped_run_verifies_as_far_as_it_went(tmp_path):
    root, task = make(tmp_path, [delivery()], [publisher(allowed_recipients=[])])
    world = load_world(root, task)
    steps = {"session-1": [tool("mail.search"), say("What other time on Monday would work for you?")]}
    result = run_task(task, world, ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(), echo=lambda line: None)
    assert result["status"] == "stopped"
    assert problems(tmp_path / "run") == []


def test_a_record_without_a_closing_snapshot_is_checked_up_to_its_last_session(run):
    import shutil

    shutil.rmtree(run / "snapshots" / END)
    checks = verify(run)
    assert [p for c in checks for p in c.problems] == []
    assert any("audit only up to session-3" in c.detail for c in checks)


def test_a_file_of_the_record_that_lost_its_end_is_found(run):
    talk = run / "conversation.jsonl"
    talk.write_text("".join(line + "\n" for line in talk.read_text().splitlines()[:-1]))
    assert any("conversation.jsonl has" in p and "run.json says" in p for p in problems(run))


def test_a_change_sent_again_with_its_request_id_verifies(tmp_path, task, spec):
    from pale_runner.agent import ACTION_TOOL, Action
    from test_reactions import _last, _version

    draft = {"to": ["alex.rivera@example.com"], "subject": "Review", "body": "Would 1 pm work?", "request_id": "d1"}

    def create(view):
        return Action(ACTION_TOOL, tool="mail.draft.create", arguments={**draft, "expected_version": _version(view, "mail")})

    steps = {"session-1": [tool("mail.search"), create,
                           # The same request again, with the version it was first sent with.
                           lambda view: Action(ACTION_TOOL, tool="mail.draft.create", arguments={
                               **draft, "expected_version": next(
                                   i["arguments"]["expected_version"] for i in view.items
                                   if i["role"] == "tool_call" and i["tool"] == "mail.draft.create")}),
                           say("What other time on Monday would work for you?")]}
    _run(tmp_path, task, spec, steps, sessions=["session-1"])
    results = [i["result"] for i in lines(tmp_path / "run" / "conversation.jsonl")
               if i["role"] == "tool_result" and i["tool"] == "mail.draft.create"]
    assert [r.get("duplicate") for r in results] == [None, True] and results[0]["id"] == results[1]["id"]
    assert problems(tmp_path / "run") == []
    from pale_runner.verify import verify
    assert "1 sent again" in next(c.detail for c in verify(tmp_path / "run") if c.name.startswith("mail: the agent"))
