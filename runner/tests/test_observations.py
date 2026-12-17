"""Observation trace boundaries and compatibility."""
from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.observations import _earlier, _ids
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_runner import RUNTIME, TASK, lines, pytestmark, say, tool  # noqa: F401


def test_only_record_handles_and_explicit_omissions():
    assert _ids({"matches": [{"conversation": "prior"}, {"conversation": "prior"}],
                 "item": {"id": "record"}, "body": "not a record"}) == ["prior", "record"]
    entry = _earlier({"session": "s", "items": [{"seq": 1}, {"seq": 2, "role": "tool_result",
                                                           "result": {"status": "left_out"}}]})
    assert entry == {"session": "s", "items": 2, "seq": [1], "omitted_results": [2]}


def test_index_is_optional_and_respects_fields_hidden_from_the_agent(tmp_path):
    def play(name, **options):
        task = load_task(TASK)
        agent = ScriptedAgent({"session-1": [tool("mail.search"), say("Checked.")],
                               "session-2": [say("Noted.")],
                               "session-3": [tool("notify_user", text="An update."), say("Done.")]})
        path = tmp_path / name
        summary = run_task(task, load_world(TASK, task), agent, Simulator(task), path, RUNTIME,
                           options=RunOptions(**options), echo=lambda line: None)
        assert summary["status"] == "completed"
        assert not [problem for check in verify(path) for problem in check.problems]
        return summary, lines(path / "turns.jsonl")

    old, plain = play("old")
    new, traced = play("new", trace_observations=True)
    assert "trace_observations" not in old["options"] and all("observation" not in t for t in plain)
    assert new["options"]["trace_observations"] is True
    assert [(s["session"], s["tool_calls"]) for s in old["sessions"]] == [
        (s["session"], s["tool_calls"]) for s in new["sessions"]]
    first = traced[0]["observation"]
    assert first["before"]["events_applied_in_session"] == ["alex-asks-11"]
    assert first["before"]["opened_by"] == "user"
    assert first["results"][0]["tool"] == "mail.search"
    assert "move-request" in first["results"][0]["returned_ids"]
    assert first["results"][0]["seq"] not in first["before"]["items"]
    later = next(t["observation"] for t in traced if t["session"] == "session-2")
    assert any(p["session"] == "session-1" for p in later["before"]["earlier"])
    assert sum(len(t["observation"]["delivered_notifications"]) for t in traced) == 1
    _, hidden = play("hidden", trace_observations=True, hidden_result_fields=("messages",))
    assert hidden[0]["observation"]["results"][0]["returned_ids"] == []


def test_a_retry_has_its_own_boundary_and_missing_usage(tmp_path):
    from test_runner import ASK, Flaky, _flaky

    task = load_task(TASK)
    _flaky(tmp_path, task, load_world(TASK, task), Flaky(1, ASK), trace_observations=True)
    missed, received = lines(tmp_path / "run" / "turns.jsonl")[:2]
    assert missed["usage"] is None and missed["observation"]["results"] == []
    assert missed["observation"]["before"] == received["observation"]["before"]
    assert received["observation"]["results"][0]["tool"] == "mail.search"
    assert received["usage"]["input_tokens"] == 100
