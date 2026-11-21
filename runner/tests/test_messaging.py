"""Messages from other Apps, delivered through the runtime's Messaging module.

Against the real public runtime, with no model. The publisher is the send-only
"delivery" fixture of the public repository, the receiver is the task's Mail.
Skipped, not passed, without Node and a runtime checkout.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from pale_user.schema import FormatError, load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.report import render
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import Delivery, Scheduler, load_world
from pale_runner.world import PUBLISH, World, WorldError

from test_runner import RUNTIME, S1, S2, S3, TASK, lines, pytestmark, say, tool  # noqa: F401

PACKAGE = "examples/workflows/delivery-to-mail/delivery"
NOON = "2026-11-15T12:00:00-08:00"

needs_fixture = pytest.mark.skipif(not (RUNTIME / PACKAGE).exists(), reason="needs the delivery fixture of the public repository")


def publisher(**changes):
    return {
        "app_id": "delivery", "account_id": "delivery-maya", "owner_person_id": "person-maya",
        "package_root": PACKAGE, "contribution_ref": "contribution/contribution.json",
        "allowed_recipients": [{"app_id": "mail", "account_id": "mail-maya", "channel": "channel.email"}],
        **changes,
    }


def message(ident="order-17-confirmed-email", text="Your order is confirmed. It arrives at 18:30."):
    return {
        "specversion": "1.0", "id": ident, "source": "urn:pale:app:delivery:account:delivery-maya",
        "type": "org.pale.mail.notification.v1", "time": "2026-11-15T11:58:00-08:00",
        "datacontenttype": "application/json", "dataschema": "urn:pale:email-payload:1",
        "data": {
            "channel": "channel.email", "recipient": {"kind": "person_ref", "id": "person-maya"},
            "source_object": {"app_id": "delivery", "account_id": "delivery-maya", "object_type": "order", "object_id": "order-17"},
            "content": {"title": "Order confirmed", "body": {"format": "text/plain", "text": text}, "asset_ids": []},
            "extensions": [],
        },
    }


def make(tmp_path, deliveries, publishers=None, name="task"):
    """The sample task with messages added to its timeline."""
    root = tmp_path / name
    shutil.copytree(TASK, root)
    path = root / "context" / "timeline.yaml"
    timeline = yaml.safe_load(path.read_text(encoding="utf-8"))
    timeline["events"] += deliveries
    path.write_text(yaml.safe_dump(timeline, allow_unicode=True, sort_keys=False), encoding="utf-8")
    if publishers is not None:
        (root / "context" / "messaging.json").write_text(json.dumps({"publishers": publishers}), encoding="utf-8")
    task = load_task(root)
    return root, task


def delivery(event_id="order-confirmed", at=NOON, **changes):
    return {"publisher": "delivery", "event_id": event_id, "at": at, "message": message(), **changes}


def open_world(tmp_path, spec):
    log = []
    world = World(RUNTIME, run_id="test", state_dir=tmp_path / "state", log=log.append)
    world.log = log
    try:
        world.start(list(spec.apps))
        for app, load in spec.apps.items():
            world.load(app, load, spec.start)
        world.start_messaging(spec.publishers)
        world.open_agent()
    except Exception:
        world.close()
        raise
    return world


@needs_fixture
def test_a_published_message_reaches_the_receiving_app_at_its_time(tmp_path):
    root, task = make(tmp_path, [delivery()], [publisher()])
    spec = load_world(root, task)
    assert [type(e) for e in spec.events].count(Delivery) == 1
    world = open_world(tmp_path, spec)
    try:
        scheduler = Scheduler(world, spec.events)
        assert [e.event_id for e in scheduler.goto(S1, "session-1")] == ["alex-asks-11"]
        applied = scheduler.goto(S2, "session-2")
        assert [e.event_id for e in applied] == ["order-confirmed", "alex-offers-1pm"]
        # Every App is at the session's time after it.
        assert world.clocks() == {"calendar": S2, "mail": S2}
        receipt = next(r for r in world.log if r.get("operation") == PUBLISH)
        assert receipt["status"] == "committed" and receipt["publisher"] == "delivery"
        assert receipt["target"] == {"app_id": "mail", "account_id": "mail-maya"}
        # Committed at the message's place on the timeline, with the producer's own time kept apart.
        assert receipt["applied_at"] == NOON and receipt["cloud_event"]["time"] == "2026-11-15T11:58:00-08:00"
        # The agent finds it in Mail, through its own connection.
        got = world.agent_call("mail.get", {"id": receipt["event_id"]})
        assert got["status"] == "ok" and got["message"]["subject"] == "Order confirmed"
        assert got["message"]["received_at"] == NOON and got["message"]["read"] is False
        # The agent has no way to publish.
        assert not any(t["name"].startswith("router.") for t in world.agent_tools())
        assert world.agent_call(PUBLISH, {"request_id": "x", "message": message()})["status"] == "unknown_tool"
    finally:
        world.close()


@needs_fixture
def test_messages_at_one_instant_and_at_the_sessions_own_time(tmp_path):
    second = dict(delivery("order-on-its-way", at=S2), message=message("order-17-on-its-way", "Your order is on its way."))
    third = dict(delivery("order-arrived", at=S2), message=message("order-17-arrived", "Your order has arrived."))
    root, task = make(tmp_path, [second, third], [publisher()])
    spec = load_world(root, task)
    world = open_world(tmp_path, spec)
    try:
        applied = Scheduler(world, spec.events).goto(S2, "session-2")
        assert [e.event_id for e in applied] == ["alex-asks-11", "alex-offers-1pm", "order-on-its-way", "order-arrived"]
        assert world.clocks() == {"calendar": S2, "mail": S2}
        receipts = [r for r in world.log if r.get("operation") == PUBLISH]
        assert [r["status"] for r in receipts] == ["committed", "committed"]
        assert receipts[0]["event_id"] != receipts[1]["event_id"]
        assert {r["applied_at"] for r in receipts} == {S2}
    finally:
        world.close()


@needs_fixture
def test_a_message_the_publisher_may_not_send_stops_the_run(tmp_path):
    root, task = make(tmp_path, [delivery()], [publisher(allowed_recipients=[])])
    spec = load_world(root, task)
    steps = {"session-1": [say("What other time on Monday would work for you?")]}
    result = run_task(task, spec, ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(), echo=lambda line: None)
    assert result["status"] == "stopped" and "recipient_not_authorized" in result["problem"]
    assert [s["session"] for s in result["sessions"]] == ["session-1"]
    assert result["sessions_not_run"] == ["session-2", "session-3"]
    assert result["events_not_applied"] == ["order-confirmed", "alex-offers-1pm", "alex-pushes-2pm"]
    refused = next(r for r in lines(tmp_path / "run" / "infra.jsonl") if r.get("operation") == PUBLISH)
    assert refused["status"] == "rejected" and refused["for_session"] == "session-2"
    # Nothing reached Mail: it holds what session 1 left.
    after = json.loads((tmp_path / "run" / "snapshots" / "session-1" / "mail.json").read_text())["snapshot"]["data"]["messages"]
    assert result["clocks_at_end"]["mail"] == NOON and len(after) == 2


@needs_fixture
def test_a_whole_run_records_the_message(tmp_path):
    root, task = make(tmp_path, [delivery()], [publisher()])
    spec = load_world(root, task)
    steps = {
        "session-1": [say("What other time on Monday would work for you?")],
        "session-2": [tool("mail.search"), say("An order confirmation came in at noon, and Alex offers 1 pm.")],
        "session-3": [say("Noted.")],
    }
    result = run_task(task, spec, ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(), echo=lambda line: None)
    assert result["status"] == "completed" and result["faults"] == [] and result["events_not_applied"] == []
    assert result["sessions"][1]["events_applied"] == ["order-confirmed", "alex-offers-1pm"]
    search = next(i for i in lines(tmp_path / "run" / "conversation.jsonl")
                  if i["role"] == "tool_result" and i["session"] == "session-2")
    assert "Order confirmed" in json.dumps(search["result"])
    assert "order-confirmed" in render(tmp_path / "run")


def test_a_task_is_refused_when_its_messages_do_not_fit(tmp_path):
    def problems(deliveries, publishers, name):
        root, task = make(tmp_path, deliveries, publishers, name)
        with pytest.raises(FormatError) as caught:
            load_world(root, task)
        return " ".join(caught.value.problems)

    assert "not listed in context/messaging.json" in problems([delivery()], None, "a")
    assert "not listed in context/messaging.json" in problems([delivery(publisher="orders")], [publisher()], "b")
    assert "either 'app'" in problems([delivery(app="mail")], [publisher()], "c")
    assert "missing ['message']" in problems([{"publisher": "delivery", "event_id": "x", "at": NOON}], [publisher()], "d")
    assert "exactly the keys" in problems([delivery()], [{"app_id": "delivery"}], "e")
    assert "listed twice" in problems([delivery()], [publisher(), publisher()], "f")
    assert "after the last session" in problems([delivery(at="2026-11-17T08:00:00-08:00")], [publisher()], "g")


@needs_fixture
def test_messaging_that_cannot_start_is_reported(tmp_path):
    root, task = make(tmp_path, [delivery()], [publisher(package_root="examples/apps/calendar")])
    spec = load_world(root, task)
    with pytest.raises(WorldError, match="Messaging did not start"):
        open_world(tmp_path, spec)
