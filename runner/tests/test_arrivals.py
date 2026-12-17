"""Real App events, opt-in observation and the ordinary session loop."""

from copy import deepcopy

import pytest

from pale_user.schema import FormatError, load_task
from pale_runner.arrivals import ObservationRules, subscription_tools
from pale_runner.lifepack import pack
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_reactions import run, timeline
from test_runner import lines, pytestmark, say, tool  # noqa: F401


def observe(data, **changes):
    data["wakeups"] = {"observe": {"events": ["mail.deliver"], "max": 2, **changes}}


def play(root, out, first=(), arrival=()):
    result = run(root, {"session-1": [*first, say("OK.")], "session-2": [say("OK.")],
                        "arrival-1": [*arrival, say("Done.")], "session-3": [say("Done.")]}, out)
    assert result["status"] == "completed" and not result["faults"], result.get("problem")
    assert not [problem for check in verify(out) for problem in check.problems]
    return result


def test_coalesced_opening_and_budget_survive_packing(tmp_path):
    def edit(data):
        observe(data, max=1, coalesce_seconds=60)
        extra = deepcopy(data["events"][1])
        extra.update(event_id="another", at="2026-11-15T14:21:00-08:00")
        extra["payload"].update(id="another-message", received_at=extra["at"])
        data["events"].append(extra)

    package = tmp_path / "package"
    pack(timeline(tmp_path, edit), package)
    packed, = (package / "tasks").iterdir()
    spec = load_world(packed, load_task(packed))
    assert spec.wakeups is None and spec.observation == ObservationRules(("mail.deliver",), 1, "all", 60)
    out = tmp_path / "run"
    result = play(packed, out, arrival=[tool("mail.search")])
    assert [s["session"] for s in result["sessions"]] == ["session-1", "arrival-1", "session-2", "session-3"]
    first = result["sessions"][1]
    assert first["opened_by"] == "event" and first["at"] == "2026-11-15T14:21:00-08:00"
    assert first["events_applied"] == ["alex-offers-1pm", "another"]
    items = [i for i in lines(out / "conversation.jsonl") if i["session"] == "arrival-1"]
    assert items[0]["role"] == "event" and items[0]["text"] == "App activity: mail.deliver"
    assert "another-message" in str(items[2]["result"])
    assert result["sessions"][-1]["events_applied"] == ["alex-pushes-2pm"]


def test_subscription_is_per_run_and_stops_after_unsubscribe(tmp_path):
    root = timeline(tmp_path, lambda d: observe(d, mode="subscribe"))
    quiet = play(root, tmp_path / "quiet")
    assert len(quiet["sessions"]) == 3
    out = tmp_path / "run"
    result = play(root, out, [tool("subscribe", event="calendar.private"), tool("subscribe", event="mail.deliver"),
                             tool("list_subscriptions")], [tool("unsubscribe", event="mail.deliver")])
    assert len(result["sessions"]) == 4
    replies = [i["result"] for i in lines(out / "conversation.jsonl") if i["role"] == "tool_result"]
    assert replies[0]["status"] == "invalid_arguments"
    assert [r["subscriptions"] for r in replies[1:]] == [["mail.deliver"], ["mail.deliver"], []]
    rules = load_world(root, load_task(root)).observation
    assert not subscription_tools(rules, [{"app": "mail", "read_only": False}])


def test_withheld_and_tied_events_do_not_open_a_session(tmp_path):
    def edit(data):
        observe(data, coalesce_seconds=900)
        data["events"][1]["only_if"] = {"tool": "mail.send"}

    result = play(timeline(tmp_path, edit), tmp_path / "run")
    assert len(result["sessions"]) == 3
    assert result["events_left_out"][0]["event_id"] == "alex-offers-1pm"
    assert result["sessions"][-1]["events_applied"] == ["alex-pushes-2pm"]


def test_an_arrival_can_cancel_a_pending_timer(tmp_path):
    def edit(data):
        observe(data, max=1)
        data["wakeups"].update(max=1, manage=True)

    result = play(timeline(tmp_path, edit), tmp_path / "run",
                  [tool("schedule_wakeup", note="Check mail", at="2026-11-15T15:00:00-08:00")],
                  [tool("cancel_wakeup", id="wakeup-1")])
    assert [s["session"] for s in result["sessions"]] == ["session-1", "arrival-1", "session-2", "session-3"]
    assert result["wakeups"][0]["cancelled_at"] == "2026-11-15T14:20:00-08:00"


@pytest.mark.parametrize("bad", [{"events": []}, {"events": ["private.deliver"]}, {"events": ["mail.*"]},
                                 {"events": ["mail.deliver"] * 2}, {"max": True}, {"mode": "auto"},
                                 {"coalesce_seconds": -1}, {"payload": True}])
def test_bad_rules(tmp_path, bad):
    root = timeline(tmp_path, lambda d: observe(d, **bad))
    with pytest.raises(FormatError, match="wakeups.observe"):
        load_world(root, load_task(root))


def test_reference_steps_must_fit_the_event_limit(tmp_path):
    from pale_runner.reference import load_references

    root = timeline(tmp_path, lambda d: observe(d, max=1))
    path = root / "solution" / "reference.yaml"
    task = load_task(root)
    for number in (1, 2):
        with path.open("a") as stream:
            stream.write(f"\n  arrival-{number}: []\n")
        if number == 1:
            assert "arrival-1" in load_references(root, task)["reference"].steps
        else:
            with pytest.raises(FormatError, match="arrival-2"):
                load_references(root, task)
