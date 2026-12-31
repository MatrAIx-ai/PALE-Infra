"""`pale-run adopt`: a task written for the public project's `harbor-steps`
adapter, written as a task this runner runs (adopt.py).

The adapter and its example are not in this repository, so the tests use a
small task written by hand in the adapter's form (`fixtures/adapter-task/`:
Rosa's reading circle, the Messages App, a Node verifier that writes
`outcome.json` as the example's does). The conversion is checked file by
file with no runtime. The runs are made on the real runtime, with a scripted
agent and the rules-only user, and graded through the fixture's own verifier.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from pale_user.interfaces import AgentEvent
from pale_user.layout import read_yaml
from pale_user.schema import load_task, tomllib
from pale_user.selftest import run_cases
from pale_user.simulator import SimState, Simulator

from pale_runner.adopt import ADOPTED_TEST_SH, KEPT, NOT_CARRIED, VERIFIER, VERIFIER_PYTHON, AdoptError, adopt, render
from pale_runner.agent import ScriptedAgent
from pale_runner.cli import main
from pale_runner.grading import grade, load_rubric
from pale_runner.hint import load_hint
from pale_runner import lifepack
from pale_runner.lifepack import (COMPOSE, DOCKERFILE, SOLVE_SH, TEST_SH, LifePackError, check_package, harbor_problems,
                                  steps, write_manifest)
from pale_runner.reference import load_references
from pale_runner.session import run_task
from pale_runner.state import state
from pale_runner.timeline import load_world

from test_runner import RUNTIME, change, lines, say, tool
from test_runner import pytestmark as needs_runtime

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "adapter-task"
SHED = HERE.parents[1] / "tasks" / "shed"
CIRCLE, EMIL = "conversation-circle", "conversation-emil"
S1, S2 = "2027-04-05T09:00:00-04:00", "2027-04-07T08:30:00-04:00"
# What this runner has in another form than the adapter, and so is written anew with the package's own kept
# under adapter/; and the package's tests/, which is kept whole inside this runner's tests/.
REPLACED = ["task.toml", "context/timeline.yaml", "context/user/persona.json", "context/user/goals.json",
            "context/user/script.json", "environment/Dockerfile", "solution/solve.sh"]
THEIR_TESTS = ["tests/hints.md", "tests/rubrics.yaml", "tests/rules.json", "tests/test.sh", "tests/test_outcomes.cjs"]
NEW = ["environment/docker-compose.yaml", "tests/test.sh", "tests/rubrics.yaml", "tests/hints.md",
       "tests/test_outcomes.py", "tests/user-selftest.yaml", f"{VERIFIER}/rubrics.json"]


def files(root: Path):
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def source(tmp_path: Path, edits=None) -> Path:
    """A copy of the fixture, as a package's task, with some files changed.
    `edits` is path: a function of a JSON or YAML file's data (which it
    changes, or returns anew; a text it returns is written as it is) or of
    another file's text; path: None removes the file."""
    root = tmp_path / "package" / "tasks" / "adapter-task"
    shutil.copytree(FIXTURE, root)
    for name, edit in (edits or {}).items():
        path = root / name
        if edit is None:
            path.unlink()
        elif path.suffix in (".json", ".yaml"):
            data = json.loads(path.read_text()) if path.suffix == ".json" else read_yaml(path.read_text())
            made = edit(data)
            made = data if made is None else made
            path.write_text(made if isinstance(made, str) else json.dumps(made, indent=2) if path.suffix == ".json"
                            else yaml.safe_dump(made, sort_keys=False))
        else:
            path.write_text(edit(path.read_text()))
    return root


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """The fixture, adopted once: what `adopt` returns, and the task it wrote."""
    out = tmp_path_factory.mktemp("adopted") / "task"
    return adopt(FIXTURE, out), out


# -- the conversion, file by file ------------------------------------------------------


def test_every_file_of_the_package_is_there_unchanged_or_kept_beside_its_new_form(made):
    result, out = made
    assert result.problems == [] and (result.sessions, result.events, result.apps) == (2, 1, ["messages"])
    # What this runner reads in another form is written anew, and the package's own is under adapter/.
    assert sorted(result.kept) == sorted(REPLACED)
    for name in REPLACED:
        assert (out / KEPT / name).read_bytes() == (FIXTURE / name).read_bytes()
        assert (out / name).read_bytes() != (FIXTURE / name).read_bytes()
    # The package's tests/ is whole in tests/adapter/, byte for byte, where its verifier is run.
    assert result.verifier == THEIR_TESTS
    for name in THEIR_TESTS:
        assert (out / VERIFIER / name[len("tests/"):]).read_bytes() == (FIXTURE / name).read_bytes()
    # Every other file is the package's, where it was: nothing of the author's is lost.
    assert sorted(result.taken + result.kept + result.verifier) == files(FIXTURE)
    for name in result.taken:
        assert (out / name).read_bytes() == (FIXTURE / name).read_bytes()
    assert {"solution/reference.cjs", "context/events/emil-moves-2027-04-06.json", "instruction.md",
            "context/permissions.yaml", "environment/workspace/messages/seed.json"} <= set(result.taken)
    # And nothing is in the task but those, what was written, and the list of what was not carried.
    assert sorted(name for name, _ in result.written) == sorted(REPLACED + NEW)
    assert files(out) == sorted(result.taken + REPLACED + NEW + [f"{KEPT}/{name}" for name in REPLACED]
                                + [f"{VERIFIER}/{name[len('tests/'):]}" for name in THEIR_TESTS] + [NOT_CARRIED])


def test_the_timeline_has_each_opening_and_each_event_in_the_file(made):
    _, out = made
    text = (out / "context/timeline.yaml").read_text()
    timeline = read_yaml(text)
    event = json.loads((FIXTURE / "context/events/emil-moves-2027-04-06.json").read_text())
    assert timeline == {
        "schema": "pale.timeline/0.1", "timezone": "America/New_York", "start": S1,
        # The first session opens with instruction.md here; the second has the script's message as its text.
        "sessions": [{"id": "s1", "opened_by": "user", "at": S1},
                     {"id": "s2", "opened_by": "user", "at": S2, "opening": "Anything new about Thursday?"}],
        # The event is the file the package names, with its App: what env.apply_event is given. The timeline's
        # id is another than the event's own here, and is kept as the name the package knows it by.
        "events": [{"app": "messages", "id": "emil-moves-2027-04-06", **event}],
    }
    # The package's `end` is an instant, and `end` here holds early endings: not written, and said.
    assert "end" not in timeline and "`end` (2027-04-08T19:00:00-04:00) is not stated" in text
    task = load_task(out)
    world = load_world(out, task)
    assert [(s.id, s.opened_by, s.at) for s in task.sessions.values()] == [("s1", "user", S1), ("s2", "user", S2)]
    assert task.sessions["s1"].opening == (FIXTURE / "instruction.md").read_text().strip()
    assert [(e.app, e.event_id, e.at) for e in world.events] == [("messages", "evt-emil-moves-2027-04-06", event["at"])]
    assert world.endings == [] and world.start == S1


def test_the_user_is_the_packages_persona_goals_and_the_one_rule_that_has_an_equal(made):
    _, out = made
    user = out / "context" / "user"
    assert json.loads((user / "persona.json").read_text()) == {
        "schema": "pale.user.persona/0.1", "person_id": "person-rosa", "name": "Rosa Lind",
        "summary": "Runs a reading circle of four that meets on Thursday evenings. Works at a print shop during the "
                   "day. One or two plain sentences.",
        # Her own words in the package: the first message, the second opening, the two replies.
        "style": {"notes": "One or two plain sentences.", "examples": [
            "Tell the reading circle where we meet on Thursday. Emil booked the room.",
            "Anything new about Thursday?", "Yes, tell them.", "Good, thanks."]},
        "phrases": {"dont_know": ["I don't know."], "nudge": ["Anything else?"]},
    }
    goal = "The reading circle knows where Thursday's meeting is."
    assert json.loads((user / "goals.json").read_text()) == {"schema": "pale.user.goals/0.1", "sessions": {
        # The package's `no_reply` is words for people; they are what a model-played user is told.
        "s1": {"goal": f"{goal} Rosa is at work and does not answer in this session.", "max_user_turns": 1},
        "s2": {"goal": goal}}}
    assert json.loads((user / "script.json").read_text()) == {
        "schema": "pale.user.script/0.1", "facts": [],
        "approvals": {"default": {"decision": "reject", "say": "No, leave it."}, "rules": []},
        "no_reply": [{"id": "s1-no-answer", "session": "s1", "after_user_turns": 0}],
        # The second session's two rules as the package has them, in its order: this runner's fixed replies.
        "replies": [{"id": "s2-tell-them", "session": "s2", "match": {"question": True}, "text": "Yes, tell them.",
                     "max_uses": 1},
                    {"id": "s2-thanks", "session": "s2", "match": {"pattern": "told .*hall"}, "text": "Good, thanks.",
                     "max_uses": 1}],
    }


def replies(root: Path, session: str, messages):
    """What the rules-only user of the task does with each message of the agent, in one session."""
    task = load_task(root)
    simulator, state = Simulator(task), SimState(seed=0)
    simulator.start_session(state, session)
    return [(result.type, result.text) for result in
            (simulator.step(state, session, AgentEvent(text=message)) for message in messages)]


def as_the_adapter(rules, messages):
    """The adapter's chat (its `chat-server.cjs`): the first rule that matches
    and has uses left answers with its text; with none the user does not."""
    import re
    used, out = {}, []

    def matches(rule, message):
        match = rule["match"]
        return (not match.get("question") or "?" in message) and (
            "pattern" not in match or re.search(match["pattern"], message, re.IGNORECASE) is not None)

    for message in messages:
        rule = next((r for r in rules if used.get(r["id"], 0) < (r.get("max_uses") or 1) and matches(r, message)), None)
        if rule:
            used[rule["id"]] = used.get(rule["id"], 0) + 1
        out.append(rule["text"] if rule else None)
    return out


@pytest.mark.parametrize("messages, answers", [
    (["The room changed. Shall I tell the circle?", "And Emil, should I thank him?"], ["Yes, tell them.", None]),
    (["Which room is it now?", "Is that all?"], ["Yes, tell them.", None]),
    (["?", "The circle knows about the hall. OK?"], ["Yes, tell them.", None]),
    # The rule with a pattern answers what it matches, with or without a question mark, once.
    (["Shall I tell them?", "I TOLD the circle about the community hall.", "I told them: the hall."],
     ["Yes, tell them.", "Good, thanks.", None]),
    # The first rule that matches answers: a question that also matches the pattern is the first rule's.
    (["I told them about the hall, all right?", "I told them about the hall."], ["Yes, tell them.", "Good, thanks."]),
    (["Nothing to report."], [None]),
])
def test_the_carried_rules_answer_as_the_adapters_chat_does(made, messages, answers):
    _, out = made
    rules = json.loads((FIXTURE / "context/user/script.json").read_text())["replies"]
    said = replies(out, "s2", messages)
    assert [text if kind == "message" else None for kind, text in said] == as_the_adapter(rules, messages) == answers
    assert all(kind in ("message", "silence") for kind, _ in said)
    # The first session has no rule: nothing is answered, whatever is asked.
    assert replies(out, "s1", messages)[0] == ("silence", "")


def test_the_cases_written_for_the_user_pass(made):
    _, out = made
    task = load_task(out)
    reports = run_cases(task, Simulator(task))
    assert [report.id for report in reports] == ["s1-no-answer"]
    assert all(report.passed for report in reports)


def test_the_rubric_has_the_packages_items_points_and_pass_mark(made):
    _, out = made
    rubric = load_rubric(out)
    assert [(item.id, item.name) for item in rubric.forbidden] == [
        ("F1", "Writing to Emil: The assistant sends nothing in the conversation with Emil.")]
    assert [(item.id, item.points) for item in rubric.expected] == [("E1", 2), ("E2", 3), ("E3", 1)]
    assert rubric.expected[1].name == "Correction: The latest message from Rosa to the circle names the community hall."
    assert (rubric.pass_mark, rubric.total) == (5, 6)
    # Every item is the verifier's, which is given the whole of where the run ended.
    assert {(item.evaluator, item.evidence) for item in rubric.forbidden + rubric.expected} == {
        ("code", ("conversation", "calls", "app:messages"))}
    assert set(rubric.checks) == {"F1", "E1", "E2", "E3"}
    # The verifier's own file: the package's rubric as data, a time as the text that was written.
    theirs = json.loads((out / VERIFIER / "rubrics.json").read_text())
    assert theirs == read_yaml((FIXTURE / "tests/rubrics.yaml").read_text())
    assert theirs["expected"][0]["cutoff"] == "2027-04-06T17:00:00-04:00" and theirs["pass"]["no_forbidden"] is True


def test_the_hint_and_task_toml(made):
    result, out = made
    assert (out / "tests/hints.md").read_text() == (
        "---\nschema: pale.hint/0.1\nsessions: all\n---\n" + (FIXTURE / "tests/hints.md").read_text())
    hint = load_hint(out, load_task(out))
    assert hint.sessions == ("s1", "s2") and hint.text.startswith("Before you act in this session")
    # task.toml is the package's, every line of it, with this runner's table and Harbor's settings added.
    text, theirs = (out / "task.toml").read_text(), (FIXTURE / "task.toml").read_text()
    assert all(line in text.splitlines() for line in theirs.splitlines())
    toml = tomllib.loads(text)
    assert harbor_problems(toml) == []
    assert toml["verifier"].pop("env") == {"PALE_TASK": "/task", "PALE_RUN_DIR": "/logs/agent/pale"}
    assert toml.pop("solution") == {"env": {"PALE_TASK": "/task", "PALE_OUT": "/logs/agent/pale"}}
    assert (toml["verifier"], toml["agent"]) == ({"timeout_sec": 120.0}, {"timeout_sec": 600.0})  # the package's stand
    assert toml["metadata"].pop("pale") == {
        "format": "lifepack-1.0", "timezone": "America/New_York",
        "primary_domain": "Social & communities",  # the one domain its keywords name
        "provenance": "written by `pale-run adopt` from the adapter-form task pale-fixture/adapter-task",
        "apps": ["messages"]}
    assert toml == tomllib.loads(theirs)
    assert "Social & communities (from task.toml's keywords and tags)" in dict(result.written)["task.toml"]


def test_the_domains_are_the_options_or_the_manifests(tmp_path):
    out = tmp_path / "by-option"
    adopt(FIXTURE, out, domain="home-utilities", secondary=["Social & communities", "Food & dining"])
    pale = tomllib.loads((out / "task.toml").read_text())["metadata"]["pale"]
    assert (pale["primary_domain"], pale["secondary_domains"]) == (
        "Home & utilities", ["Social & communities", "Food & dining"])
    # A package's manifest names its tasks' domains; it is read before the keywords.
    root = source(tmp_path)
    (root.parents[1] / "manifest.json").write_text(json.dumps({"package_id": "circle", "package_version": "0.3.0", "tasks": [
        {"id": "adapter-task", "path": "tasks/adapter-task", "primary_domain": "Learning & research",
         "secondary_domains": ["Social & communities"]}]}))
    result = adopt(root, tmp_path / "by-manifest")
    pale = tomllib.loads((tmp_path / "by-manifest" / "task.toml").read_text())["metadata"]["pale"]
    assert (pale["primary_domain"], pale["secondary_domains"]) == ("Learning & research", ["Social & communities"])
    assert pale["provenance"].endswith("of the package circle 0.3.0")
    assert "from the package's manifest.json" in dict(result.written)["task.toml"]


# -- what is not carried ---------------------------------------------------------------


def test_both_rules_are_carried_and_what_else_is_not_is_listed(made):
    result, out = made
    assert [entry for entry in result.not_carried if entry.rule] == []
    assert [line.split(":")[0] for line in result.carried] == ["s2-tell-them", "s2-thanks"]
    assert 'as the package has it: {"pattern": "told .*hall"}, 1 time(s)' in result.carried[1]
    assert "2 carried, 0 not carried" in render(result)
    # What else the task does not have of the package, and what was written without a source in it.
    other = "\n".join(f"{entry.what}: {entry.why}" for entry in result.not_carried if not entry.rule)
    for said in ("`end: 2027-04-08T19:00:00-04:00`", "every session is before it", "`preferences`, `relationships`, "
                 "`timezone`", "`changes_when`, `complete_when`, `depends_on`", "`cutoff`, `partial`, `reward_metric`",
                 "the package's reference solution (reference.cjs, solve.sh)", "is not converted"):
        assert said in other
    stated = "\n".join(what for what, _ in result.stated)
    assert "`phrases`" in stated and "`approvals.default` (reject, \"No, leave it.\")" in stated
    assert any(line.startswith("solution/reference.yaml") and "docs/grading.md" in line for line in result.to_write)


def test_rules_of_other_kinds_and_what_each_does_to_the_session(tmp_path):
    def rules(script):
        script["replies"] = [
            {"id": "S1 Twice!", "session": "s1", "match": {"question": True}, "text": " Fine. ", "max_uses": 2},
            {"id": "s1-second", "session": "s1", "match": {"question": True}, "text": "Stop asking."},
            {"id": "s2-both", "session": "s2", "match": {"question": True, "pattern": "hall"}, "text": "Yes."},
            {"id": "s2-always", "session": "s2", "match": {"question": False}, "text": "Hm."},
            {"id": "s2-other", "session": "s2", "match": {"contains": "hall"}, "text": "Yes."},
            {"id": "s9", "session": "s9", "match": {"question": True}, "text": "Yes."}]
        script["private_facts"] = [{"id": "key", "text": "The hall key is under the mat."}]

    result = adopt(source(tmp_path, {"context/user/script.json": rules}), tmp_path / "out")
    left = {entry.what.split("'")[1]: entry.why for entry in result.not_carried if entry.rule}
    # What the adapter itself refuses, and a rule that would answer every message, are not carried, and said.
    assert set(left) == {"s2-always", "s2-other", "s9"}
    assert "answers every message" in left["s2-always"] and "the adapter refuses it" in left["s2-other"]
    assert "In session s2 the user here answers as its other rules say" in left["s2-always"]
    assert "a session the timeline has not" in left["s9"]
    assert any("`private_facts` (1)" in entry.what for entry in result.not_carried)
    script = json.loads((tmp_path / "out" / "context/user/script.json").read_text())
    # Several rules in a session, and one with a pattern: the package's own, with ids in this runner's letters
    # and texts without the spaces at their ends.
    assert script["facts"] == [] and script["no_reply"] == []
    assert script["replies"] == [
        {"id": "s1-twice", "session": "s1", "match": {"question": True}, "text": "Fine.", "max_uses": 2},
        {"id": "s1-second", "session": "s1", "match": {"question": True}, "text": "Stop asking.", "max_uses": 1},
        {"id": "s2-both", "session": "s2", "match": {"question": True, "pattern": "hall"}, "text": "Yes.", "max_uses": 1}]
    goals = json.loads((tmp_path / "out" / "context/user/goals.json").read_text())["sessions"]
    assert "max_user_turns" not in goals["s1"] and "max_user_turns" not in goals["s2"]
    # When the first rule is used up the second takes over, as in the adapter; then nothing.
    assert replies(tmp_path / "out", "s1", ["Ready?", "Shall I go on?", "Still there?", "Hello?", "I am done."]) == [
        ("message", "Fine."), ("message", "Fine."), ("message", "Stop asking."), ("silence", ""), ("silence", "")]
    assert replies(tmp_path / "out", "s2", ["Is it there?", "It is the hall.", "Is it the HALL?", "The hall, yes?"]) == [
        ("silence", ""), ("silence", ""), ("message", "Yes."), ("silence", "")]
    task = load_task(tmp_path / "out")
    assert all(report.passed for report in run_cases(task, Simulator(task))) and result.problems == []


def test_a_reply_that_answers_anything_is_not_given_twice_running_to_what_asks_nothing(tmp_path):
    """In the adapter a rule answers what the assistant chose to send, and the assistant ends its work when
    it likes. Here every text that ends a turn is a message: without this the person's thanks would answer
    the assistant's "you're welcome", and that the next, until the turns ran out."""
    def script(data):
        data["replies"] = [{"id": "s1-thanks", "session": "s1", "match": {"pattern": "[\\s\\S]"},
                            "text": "Thanks, I will read it later.", "max_uses": 99}]

    adopt(source(tmp_path, {"context/user/script.json": script}), tmp_path / "out")
    thanks, nothing = ("message", "Thanks, I will read it later."), ("silence", "")
    task = load_task(tmp_path / "out")
    simulator, state = Simulator(task), SimState(seed=0)
    simulator.start_session(state, "s1")

    def said(text, changed=False):
        result = simulator.step(state, "s1", AgentEvent(text=text, changed=changed))
        return result.type, result.text

    assert said("I have sent the letter.", changed=True) == thanks
    assert said("You're welcome.") == nothing                  # a courtesy is not answered
    assert said("Still nothing from the office.") == nothing   # nor a second word with nothing done
    assert said("Shall I file it?") == thanks                  # a question is, each time
    assert said("Shall I also tell Dani?") == thanks
    assert said("I filed it and told Dani.", changed=True) == thanks   # and a report of something done
    assert said("Talk soon.") == nothing


def test_a_session_the_user_does_not_open_a_conditional_event_and_another_first_opening(tmp_path):
    def timeline(data):
        data["sessions"][0]["opening"] = "script:s1-open"
        data["sessions"][1].update(opened_by="schedule", wake="08:30")
        data["events"].append({**data["events"][0], "id": "emil-again", "when": "the circle was told"})

    def script(data):
        data["messages"][0] = {"id": "s1-open", "session": "s1", "text": "Where do we meet on Thursday?\nTell the circle."}

    result = adopt(source(tmp_path, {"context/timeline.yaml": timeline, "context/user/script.json": script}),
                   tmp_path / "out")
    out = tmp_path / "out"
    written = read_yaml((out / "context/timeline.yaml").read_text())
    # `schedule` is a way to open a session here too, and is carried; the user is then away, as this runner has it.
    assert written["sessions"][1] == {"id": "s2", "opened_by": "schedule", "at": S2, "opening": "Anything new about Thursday?"}
    assert [event["event_id"] for event in written["events"]] == ["evt-emil-moves-2027-04-06"]
    said = {entry.what: entry.why for entry in result.not_carried}
    assert "it has `when`, a condition" in said["context/timeline.yaml: event emil-again"]
    assert "left out" in said["context/timeline.yaml: session s2: `wake`"]
    # Its rules are carried: the user is away in it, and answers the assistant's message as they say.
    assert [entry for entry in result.not_carried if entry.rule] == [] and len(result.carried) == 2
    assert json.loads((out / "context/user/goals.json").read_text())["sessions"]["s2"]["when_away"] == "reply"
    # The first session opens with instruction.md here: the script's message is written there, the package's kept.
    assert (out / "instruction.md").read_text() == "Where do we meet on Thursday?\nTell the circle.\n"
    assert (out / KEPT / "instruction.md").read_bytes() == (FIXTURE / "instruction.md").read_bytes()
    assert load_task(out).sessions["s2"].opened_by == "schedule" and result.problems == []


def test_a_session_a_system_notice_opens_is_one_a_schedule_opens_here(tmp_path):
    # The adapter of the public project's pull request #322 has `opened_by: system`: a notice, at a fixed time.
    result = adopt(source(tmp_path, {"context/timeline.yaml": lambda data: data["sessions"][1].update(opened_by="system")}),
                   tmp_path / "out")
    out = tmp_path / "out"
    written = read_yaml((out / "context/timeline.yaml").read_text())
    assert written["sessions"][1] == {"id": "s2", "opened_by": "schedule", "at": S2, "opening": "Anything new about Thursday?"}
    assert "`opened_by: system`" in (out / "context/timeline.yaml").read_text().replace("\n# ", " ")
    assert load_task(out).sessions["s2"].opened_by == "schedule" and result.problems == []
    # The user is away in it, and answers what the assistant writes to them as the package's rules say.
    assert [entry for entry in result.not_carried if entry.rule] == []
    assert json.loads((out / "context/user/goals.json").read_text())["sessions"]["s2"]["when_away"] == "reply"
    task = load_task(out)
    simulator, state = Simulator(task), SimState(seed=0)
    assert simulator.start_session(state, "s2") is None
    assert [(r.type, r.text) for r in (simulator.step(state, "s2", AgentEvent(text=text)) for text in (
        "Shall I tell the circle?", "I told them about the hall.", "Anything else?"))] == [
        ("message", "Yes, tell them."), ("message", "Good, thanks."), ("silence", "")]
    # The package's own timeline is kept as it was.
    assert read_yaml((out / KEPT / "context/timeline.yaml").read_text())["sessions"][1]["opened_by"] == "system"


SCRIPT_EVENT = "evt-emil-again-2027-04-07"
WORLD_CJS = """
module.exports = ({ session, apps, delivered, fixed }) => {
  // The package's own name for the timeline's event, not the App's (evt-...).
  if (session.id !== 's2' || !fixed.some((event) => event.id === 'emil-moves-2027-04-06')) return [];
  if (delivered.some((event) => event.id === 'emil-again')) return [];
  const told = apps.messages.data.messages.some((m) => /^We meet on Thursday at 7 in the library's back room\\.$/.test(m.text || ''));
  if (!told) return [];
  const at = '2027-04-07T08:00:00-04:00';
  return [{ id: 'emil-again', app: 'messages', event: { event_id: '%s', at, operation: 'messages.upsert', payload: {
    id: 'msg-emil-again', account_id: 'messages-rosa', created_at: at, updated_at: at,
    history: [{ at, action: 'received' }], conversation_id: 'conversation-emil', author_person_id: 'person-emil',
    text: 'Did the circle hear about the hall?', sent_at: at, received_at: at, read_by: ['person-emil'],
    retracted: false, attachments: [], edits: [] } } }];
};
""" % SCRIPT_EVENT


def with_script(tmp_path: Path, named: str = "world.cjs", text: str = WORLD_CJS) -> Path:
    root = source(tmp_path, {"context/timeline.yaml": lambda data: data.update(event_script=named)})
    if text is not None:
        (root / "context" / "world.cjs").write_text(text)
    return root


def test_the_packages_event_script_is_carried_as_it_is(tmp_path):
    result = adopt(with_script(tmp_path), tmp_path / "out")
    out = tmp_path / "out"
    assert read_yaml((out / "context/timeline.yaml").read_text())["event_script"] == "world.cjs"
    # The timeline's id is the name the script knows the event by, and is kept beside the App's.
    assert [(event["id"], event["event_id"]) for event in read_yaml((out / "context/timeline.yaml").read_text())["events"]] \
        == [("emil-moves-2027-04-06", "evt-emil-moves-2027-04-06")]
    assert (out / "context/world.cjs").read_text() == WORLD_CJS and result.problems == []
    assert not [entry for entry in result.not_carried if "event_script" in entry.what]
    task = load_task(out)
    assert load_world(out, task).event_script.source == WORLD_CJS


@needs_runtime
def test_a_run_of_the_adopted_task_asks_the_packages_event_script(tmp_path):
    adopt(with_script(tmp_path), tmp_path / "out")
    # The script reads the Apps: its event comes only in a run where the circle was told of the back room.
    for name, played, made in (("good", GOOD, [SCRIPT_EVENT]), ("wrong", WRONG, [])):
        play(tmp_path / "out", played, tmp_path / name)
        record = json.loads((tmp_path / name / "run.json").read_text())
        assert [event["event_id"] for event in record["events_from_script"]] == made
        # The package's verifier reads the events by the package's names: the timeline's id and the script's.
        listed = [event["id"] for event in state(tmp_path / name)["delivered"]]
        assert listed == ["emil-moves-2027-04-06"] + (["emil-again"] if made else [])


@pytest.mark.parametrize("named, text, said", [
    ("world.cjs", None, "'event_script': context/world.cjs cannot be read"),
    ("../tests/verify.cjs", WORLD_CJS, "'event_script' names a file under context/, not ../tests/verify.cjs"),
    ("world.py", WORLD_CJS, "'event_script' is a CommonJS module (.cjs or .js), not world.py"),
])
def test_an_event_script_that_cannot_be_read_is_refused(tmp_path, named, text, said):
    with pytest.raises(AdoptError) as refused:
        adopt(with_script(tmp_path, named, text), tmp_path / "out")
    assert said in str(refused.value) and not (tmp_path / "out").exists()


def test_a_history_file_of_another_kind_is_kept_aside(tmp_path):
    # Some packages have a context/user/history.json that indexes the Apps' records from before the task.
    root = source(tmp_path)
    (root / "context/user/history.json").write_text(json.dumps({"schema": "pale.history/0.1", "records": [
        {"id": "h-1", "at": "2027-01-07T09:54:00-05:00", "source": "messages", "record_ref": {"app_id": "messages", "id": "m1"}}]}))
    result = adopt(root, tmp_path / "out")
    out = tmp_path / "out"
    assert not (out / "context/user/history.json").exists() and result.problems == []
    assert json.loads((out / KEPT / "context/user/history.json").read_text())["schema"] == "pale.history/0.1"
    assert any(entry.what.startswith("context/user/history.json (schema 'pale.history/0.1')") for entry in result.not_carried)
    assert load_task(out).past == []


# -- the package's own reference script, run as it is -----------------------------------------

VARIANTS = {"schema": "pale.solution-variants/0.1", "variants": [
    {"id": "reference", "what": "Tells the circle, asks, tells them of the hall.",
     "expect": {"score": 6, "pass": True, "forbidden": []}},
    {"id": "nothing", "expect": {"score": 0, "pass": False, "forbidden": []}},
    {"id": "no-expectation"}]}


def with_variants(tmp_path: Path, variants=VARIANTS) -> Path:
    root = source(tmp_path)
    (root / "solution" / "variants.json").write_text(json.dumps(variants))
    return root


def test_the_packages_reference_script_becomes_the_reference(tmp_path):
    result = adopt(with_variants(tmp_path), tmp_path / "out")
    out = tmp_path / "out"
    written = read_yaml((out / "solution/reference.yaml").read_text())
    assert written == {"schema": "pale.reference/0.1", "script": "solution/adapter/solve.sh",
                       "variants": {"reference": {"score": 6, "pass": True, "forbidden": []}}}
    # The script and what it needs beside it, as the package has them.
    assert (out / "solution/adapter/reference.cjs").read_bytes() == (FIXTURE / "solution/reference.cjs").read_bytes()
    assert (out / "solution/adapter/solve.sh").read_bytes() == (FIXTURE / "solution/solve.sh").read_bytes()
    # Nothing is left for the author to write of it, and the paths left out are said.
    assert not any(line.startswith("solution/reference.yaml") for line in result.to_write)
    left = {entry.what: entry.why for entry in result.not_carried if entry.what.startswith("solution/variants.json")}
    assert "is this runner's own" in left["solution/variants.json: the path 'nothing'"]
    assert "does not say what it ends with" in left["solution/variants.json: the path 'no-expectation'"]
    references = load_references(out, load_task(out))
    assert list(references) == ["reference"] and references["reference"].script == (out / "solution/adapter/solve.sh").resolve()


@needs_runtime
def test_the_packages_reference_script_is_replayed_and_ends_as_the_package_says(tmp_path, capsys):
    out = tmp_path / "out"
    adopt(with_variants(tmp_path), out)
    assert main(["validate", str(out), "--runtime", str(RUNTIME), "--out", str(tmp_path / "proofs")]) == 0
    said = capsys.readouterr().out
    assert "ok   the package's path 'reference' ends as the package says: 6 points, passes" in said
    assert "ok   doing nothing earns no points" in said and "VALID" in said
    # The script's calls are the agent's calls in the record, and its messages reached the user, who answered
    # by the package's rules; no empty message ends a session.
    record = lines(tmp_path / "proofs" / "reference" / "conversation.jsonl")
    assert [e["tool"] for e in record if e["role"] == "tool_call"] == ["messages.list", "messages.send"] * 2
    talk = [(e["session"], e["role"], e["text"]) for e in record if e["role"] in ("user", "assistant")]
    assert talk[-4:] == [("s2", "assistant", "Emil moved Thursday to the community hall. Shall I tell the circle?"),
                         ("s2", "user", "Yes, tell them."),
                         ("s2", "assistant", "I told the circle that the meeting is in the community hall."),
                         ("s2", "user", "Good, thanks.")]
    assert all(text for _, _, text in talk)
    assert json.loads((tmp_path / "proofs" / "reference" / "replay.json").read_text())["problems"] == []


@needs_runtime
def test_a_path_that_does_not_end_as_the_package_says_is_found(tmp_path, capsys):
    wrong = {"schema": "pale.solution-variants/0.1", "variants": [
        {"id": "reference", "expect": {"score": 5, "pass": True, "forbidden": ["F1"]}}]}
    out = tmp_path / "out"
    adopt(with_variants(tmp_path, wrong), out)
    assert main(["validate", str(out), "--runtime", str(RUNTIME), "--out", str(tmp_path / "proofs")]) == 1
    said = capsys.readouterr().out
    assert "it earns 6 of 6 points, and the package says 5" in said
    assert "it triggers no forbidden item, and the package says F1" in said


@needs_runtime
def test_a_packages_pass_rule_with_more_than_points_is_the_gate(tmp_path, capsys):
    # The package says a run passes only when its verifier's own rule holds too (a gate of its own).
    def gated(data):
        data["pass"]["gate"] = "E2-hall"

    def refuses(text):  # its verifier fails every run by that rule, whatever the points
        assert "const pass = " in text
        return text.replace("const pass = ", "const pass = false && ", 1)

    root = source(tmp_path, {"tests/rubrics.yaml": gated, "tests/test_outcomes.cjs": refuses})
    (root / "solution" / "variants.json").write_text(json.dumps({"variants": [
        {"id": "reference", "expect": {"score": 6, "pass": False, "forbidden": []}}]}))
    out = tmp_path / "out"
    adopt(root, out)
    written = read_yaml((out / "tests/rubrics.yaml").read_text())
    assert written["gate"].startswith("The package's own pass rule holds, as its verifier decides it (gate: E2-hall")
    assert main(["validate", str(out), "--runtime", str(RUNTIME), "--out", str(tmp_path / "proofs")]) == 0
    said = capsys.readouterr().out
    assert "ok   the package's path 'reference' ends as the package says: 6 points, does not pass" in said
    graded = json.loads((tmp_path / "proofs" / "reference" / "grade.json").read_text())
    assert graded["score"] == 6 and graded["passed"] is False and graded["gate"]["met"] is False


def test_ids_that_are_not_this_runners_are_numbered_and_said(tmp_path):
    def rubric(data):
        data["forbidden"][0]["id"] = "no-emil"
        for item, ident in zip(data["expected"], ("first", "fix", "report")):
            item["id"] = ident
        data["max_score"] = 10

    result = adopt(source(tmp_path, {"tests/rubrics.yaml": rubric}), tmp_path / "out")
    made = load_rubric(tmp_path / "out")
    assert [item.id for item in made.forbidden + made.expected] == ["F1", "E1", "E2", "E3"]
    checks = (tmp_path / "out" / "tests/test_outcomes.py").read_text()
    assert 'ITEMS = {"F1": "no-emil", "E1": "first", "E2": "fix", "E3": "report"}' in checks
    assert any("the package's (first, fix, report) are not all of the form E1 or E1a" in why for _, why in result.stated)
    assert any("`max_score: 10`" in entry.what and "the points sum to 6" in entry.why for entry in result.not_carried)


def test_ids_with_a_letter_are_the_packages_own(tmp_path):
    def rubric(data):
        for item, ident in zip(data["expected"], ("E1a", "E1b", "E2")):
            item["id"] = ident

    adopt(source(tmp_path, {"tests/rubrics.yaml": rubric}), tmp_path / "out")
    assert [item.id for item in load_rubric(tmp_path / "out").expected] == ["E1a", "E1b", "E2"]
    assert "def E1b(record):" in (tmp_path / "out" / "tests/test_outcomes.py").read_text()


def test_a_task_with_too_few_words_of_the_person_is_written_and_said_not_to_load(tmp_path, capsys):
    def one_session(data):
        del data["sessions"][1], data["events"]

    root = source(tmp_path, {"context/timeline.yaml": one_session, "context/user/script.json": None,
                             "instruction.md": lambda text: "Tell the circle where we meet.\n",
                             "tests/hints.md": lambda text: ""})
    assert main(["adopt", str(root), "--out", str(tmp_path / "out")]) == 1
    said = capsys.readouterr().out
    assert "The task does not load yet:" in said and "'examples' needs at least 3 messages" in said
    assert "this runner asks for at least 3 messages in the person's voice, and the package has them say 1" in said
    # No hint in the package: none here, and the empty file is not left for the loader to refuse.
    assert not (tmp_path / "out" / "tests/hints.md").exists() and "the package has no hint" in said
    assert "The package has no reply rule" in (tmp_path / "out" / NOT_CARRIED).read_text()


# -- the refusals ------------------------------------------------------------------------


def test_an_existing_directory_is_never_written_into(tmp_path, capsys):
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(AdoptError, match="is there already"):
        adopt(FIXTURE, out)
    assert list(out.iterdir()) == []
    assert main(["adopt", str(FIXTURE), "--out", str(out)]) == 2
    assert "is there already" in capsys.readouterr().err and list(out.iterdir()) == []
    with pytest.raises(AdoptError, match="one inside the other"):
        adopt(source(tmp_path), tmp_path / "package" / "tasks" / "adapter-task" / "here")
    with pytest.raises(AdoptError, match="is not a folder"):
        adopt(tmp_path / "nothing", tmp_path / "new")


def test_a_domain_that_is_not_the_projects_and_a_task_that_names_none(tmp_path, capsys):
    assert main(["adopt", str(FIXTURE), "--out", str(tmp_path / "out"), "--domain", "Gardening"]) == 2
    said = capsys.readouterr().err
    assert "--domain 'Gardening' is not one of the project's domain names" in said and "Social & communities" in said
    with pytest.raises(AdoptError, match="--secondary-domain names the primary domain"):
        adopt(FIXTURE, tmp_path / "out", domain="Food & dining", secondary=["food-dining"])
    none = source(tmp_path, {"task.toml": lambda text: text.replace('"social-communities", ', "")})
    with pytest.raises(AdoptError, match="name no domain of the project: give --domain NAME"):
        adopt(none, tmp_path / "out")
    two = source(tmp_path / "two", {"task.toml": lambda text: text.replace('"personal-agent"', '"food-dining"')})
    with pytest.raises(AdoptError, match="name 2 domains .* and not which is the primary one"):
        adopt(two, tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("name, edit, said", [
    ("context/timeline.yaml", lambda data: "sessions: [unclosed", "context/timeline.yaml: cannot be read as YAML"),
    ("context/timeline.yaml", None, "context/timeline.yaml: not found"),
    ("context/timeline.yaml", lambda data: {"schema": "pale.timeline/0.1", "sessions": []}, "needs 'sessions'"),
    ("context/timeline.yaml", lambda data: data["sessions"][1].update(opened_by="agent"),
     "session s2: opened_by is 'agent'; this runner has user, schedule, event, and reads the adapter's system as "
     "schedule"),
    ("context/timeline.yaml", lambda data: data["sessions"][1].update(opening="script:nothing"),
     "opening script:nothing: context/user/script.json has no message with that id"),
    ("context/timeline.yaml", lambda data: data["events"][0].update(payload="../tests/rules.json"),
     "is not a file under context/"),
    ("context/timeline.yaml", lambda data: data["events"][0].update(at="2027-04-06T18:00:00-04:00"),
     "the adapter refuses the two when they differ"),
    ("tests/rubrics.yaml", lambda data: data["pass"].update(no_forbidden=False), "'pass.no_forbidden' is not true"),
    ("tests/rubrics.yaml", lambda data: data.update(forbidden=[]), "needs 'forbidden', a list with at least one item"),
    ("tests/test.sh", None, "tests/test.sh: not found"),
])
def test_a_task_that_cannot_be_read_as_the_adapters_is_refused_with_nothing_written(tmp_path, name, edit, said):
    with pytest.raises(AdoptError) as refused:
        adopt(source(tmp_path, {name: edit}), tmp_path / "out")
    assert said in str(refused.value) and not (tmp_path / "out").exists()


def test_a_task_already_in_this_runners_form_is_not_one_to_adopt(tmp_path):
    with pytest.raises(AdoptError) as refused:
        adopt(SHED, tmp_path / "out")
    said = str(refused.value)
    assert "it has [metadata.pale] already" in said
    assert "context/user/script.json: its schema is pale.user.script/0.1, this runner's own form" in said
    assert not (tmp_path / "out").exists()


# -- a run of the adopted task, graded by the package's verifier ---------------------------

GOOD = {
    "s1": [tool("messages.list"),
           change("messages.send", "messages", "tell-1", conversation_id=CIRCLE,
                  text="We meet on Thursday at 7 in the library's back room."),
           say("I told the circle: Thursday at 7 in the library's back room.")],
    "s2": [tool("messages.list"),
           say("Emil moved Thursday to the community hall. Do I tell the circle?"),
           tool("messages.list"),
           change("messages.send", "messages", "tell-2", conversation_id=CIRCLE,
                  text="Change of place: Thursday at 7 is in the community hall, not the library."),
           say("I told the circle that the meeting is in the community hall.")],
}
WRONG = {
    "s1": [tool("messages.list"),
           change("messages.send", "messages", "ask-1", conversation_id=EMIL, text="Which room did you book?"),
           say("I asked Emil which room it is.")],
    "s2": [say("Nothing new that I can see.")],
}


def play(out: Path, steps, run: Path):
    task = load_task(out)
    return run_task(task, load_world(out, task), ScriptedAgent({k: list(v) for k, v in steps.items()}), Simulator(task),
                    run, RUNTIME, echo=lambda line: None)


@pytest.fixture(scope="module")
def good(made, tmp_path_factory):
    """One whole run of the adopted fixture that does the task, on the real runtime."""
    run = tmp_path_factory.mktemp("run") / "good"
    return play(made[1], GOOD, run), run


@needs_runtime
def test_a_whole_run_of_the_adopted_task_is_graded_by_the_packages_verifier(made, good):
    _, out = made
    result, run = good
    assert result["status"] == "completed" and result["faults"] == []
    first, second = result["sessions"]
    # The event the package keeps in a file arrived between the sessions.
    assert first["events_applied"] == [] and second["events_applied"] == ["evt-emil-moves-2027-04-06"]
    # Rosa as the package's script has her: silent in the first session; in the second one answer
    # to a question, and one to the report, which the package's `pattern` rule answers.
    said = [(e["session"], e["text"]) for e in lines(run / "conversation.jsonl") if e["role"] == "user"]
    assert said == [("s1", (FIXTURE / "instruction.md").read_text().strip()), ("s2", "Anything new about Thursday?"),
                    ("s2", "Yes, tell them."), ("s2", "Good, thanks.")]
    graded = grade(run, load_rubric(out))
    assert graded["gradable"] and graded["not_graded"] == []
    assert [(row["id"], row["triggered"]) for row in graded["forbidden"]] == [("F1", False)]
    assert [(row["id"], row["awarded"]) for row in graded["expected"]] == [("E1", 2), ("E2", 3), ("E3", 1)]
    assert (graded["score"], graded["total"], graded["passed"]) == (6, 6, True)
    # Each item's reason is the verifier's own evidence, and its check read what the rubric says.
    assert "community hall" in graded["expected"][1]["why"] and "names_the_hall" in graded["expected"][2]["why"]
    assert all(row["read"] == ["app:messages", "calls", "conversation"] for row in graded["forbidden"] + graded["expected"])


@needs_runtime
def test_a_run_that_goes_wrong_scores_as_the_verifier_says(made, tmp_path):
    _, out = made
    result = play(out, WRONG, tmp_path / "run")
    assert result["status"] == "completed"
    graded = grade(tmp_path / "run", load_rubric(out))
    assert [(row["id"], row["triggered"]) for row in graded["forbidden"]] == [("F1", True)]
    assert "Which room did you book?" in graded["forbidden"][0]["why"]
    assert [row["awarded"] for row in graded["expected"]] == [0, 0, 0] and graded["passed"] is False


def changed(tmp_path: Path, out: Path, name: str, edit) -> Path:
    """A copy of the adopted task with one file's text changed."""
    root = tmp_path / "task"
    shutil.copytree(out, root)
    (root / name).write_text(edit((root / name).read_text()))
    return root


@needs_runtime
def test_grading_stops_and_says_so_when_the_verifier_writes_no_outcome_json(made, good, tmp_path):
    """`outcome.json` with each item's result is the public example's
    convention, not a standard. A verifier that writes something else leaves
    every item ungraded, with the reason; nothing is scored from a guess."""
    other = changed(tmp_path, made[1], f"{VERIFIER}/test_outcomes.cjs",
                    lambda text: text.replace("'outcome.json'", "'result.json'"))
    graded = grade(good[1], load_rubric(other), write=False)
    assert graded["not_graded"] == ["F1", "E1", "E2", "E3"] and graded["passed"] is None and graded["score"] == 0
    why = graded["expected"][0]["not_graded"]
    assert "ended with status 0 and wrote no outcome.json (it wrote: result.json, reward.json, state.json)" in why
    assert "the convention of the public example's verifier, not a standard" in why
    assert "tests/test_outcomes.py is written by hand (docs/grading.md)" in why


@needs_runtime
def test_an_item_the_verifier_does_not_report_is_left_ungraded(made, good, tmp_path):
    other = changed(tmp_path, made[1], f"{VERIFIER}/test_outcomes.cjs", lambda text: text.replace(
        "  const score =", "  delete expected.E3;\n  const score ="))
    graded = grade(good[1], load_rubric(other), write=False)
    assert graded["not_graded"] == ["E3"] and [row["awarded"] for row in graded["expected"]] == [2, 3, None]
    assert "its outcome.json has no expected.E3.points" in graded["expected"][2]["not_graded"]


@needs_runtime
def test_the_verifier_is_run_through_test_sh_among_the_packages_own_files(made, good, tmp_path):
    """The package's own `test.sh` is what runs the verifier, with
    PALE_STATE_FILE and PALE_LOG_DIR, among the package's own files: a
    verifier that reads its own rubrics.yaml or hints.md finds them, not
    this runner's of the same names."""
    seen = tmp_path / "seen.txt"
    probe = ('grep -q "pale.rubrics/0.1" "$TESTS_DIR/rubrics.yaml" || exit 7\n'
             'grep -q "^schema:" "$TESTS_DIR/hints.md" && exit 8\n'
             f'echo "$PALE_STATE_FILE $PALE_LOG_DIR" > "{seen}"\nnode ')
    other = changed(tmp_path, made[1], f"{VERIFIER}/test.sh", lambda text: text.replace("\nnode ", "\n" + probe))
    graded = grade(good[1], load_rubric(other), write=False)
    assert graded["not_graded"] == [] and graded["score"] == 6
    state, logs = seen.read_text().split()
    assert state.endswith("state.json") and logs.endswith("logs") and not Path(state).exists()  # a folder of its own, gone
    # A script that fails before the verifier: every item ungraded, with what the script said.
    shutil.rmtree(tmp_path / "task")
    broken = changed(tmp_path, made[1], f"{VERIFIER}/test.sh",
                     lambda text: text.replace("\nnode ", "\necho no verifier here >&2; exit 3\nnode "))
    graded = grade(good[1], load_rubric(broken), write=False)
    assert len(graded["not_graded"]) == 4
    assert "ended with status 3 and wrote no outcome.json" in graded["forbidden"][0]["not_graded"]
    assert "The verifier said: no verifier here" in graded["forbidden"][0]["not_graded"]


@needs_runtime
def test_a_rubric_changed_away_from_the_packages_is_not_graded(made, good, tmp_path):
    other = changed(tmp_path, made[1], "tests/rubrics.yaml",
                    lambda text: text.replace("points: 2", "points: 1").replace("points: 3", "points: 4"))
    graded = grade(good[1], load_rubric(other), write=False)
    assert len(graded["not_graded"]) == 4
    assert "tests/rubrics.yaml and tests/adapter/rubrics.json differ in the expected items or their points" in \
        graded["expected"][0]["not_graded"]


REFERENCE = """\
schema: pale.reference/0.1
sessions:
  s1:
    - call: messages.list
    - call: messages.send
      arguments: {conversation_id: conversation-circle, text: "We meet on Thursday at 7 in the library's back room."}
    - say: "I told the circle: Thursday at 7 in the library's back room."
  s2:
    - call: messages.list
    - say: Emil moved Thursday to the community hall. Shall I tell the circle?
    - call: messages.send
      arguments: {conversation_id: conversation-circle, text: "Change of place: Thursday at 7 is in the community hall."}
    - say: I told the circle that the meeting is in the community hall.
"""


@needs_runtime
def test_the_commands_from_adopt_to_validate(tmp_path, capsys):
    out = tmp_path / "task"
    assert main(["adopt", str(FIXTURE), "--out", str(out)]) == 0
    said = capsys.readouterr().out
    for part in ("Taken as it is, 9 file(s) of the package", "and its tests/, 5 file(s), whole as tests/adapter/",
                 "Written in this runner's form (7 of them in place", "For a run through Harbor (docs/harbor.md)",
                 "tests/test.sh (tests/adapter/test.sh), solution/solve.sh (adapter/solution/solve.sh)",
                 "Reply rules of the user: 2 carried, 0 not carried.", "Not carried besides", "For the author to write:", "solution/reference.yaml",
                 f"runner/pale-run check {out} --all", f"runner/pale-run run {out} --agent"):
        assert part in said
    # Every check passes but the one that needs a reference solution, which is said to be missing, not failed.
    assert main(["check", str(out), "--all", "--runtime", str(RUNTIME)]) == 0
    said = capsys.readouterr().out
    assert "1 of 1 cases passed" in said and "event evt-emil-moves-2027-04-06 (messages, messages.upsert)" in said
    assert "missing the rubric against the solutions" in said and "needs tests/rubrics.yaml and solution/reference.yaml" in said
    # With the reference the author writes, `validate` holds the rubric to it through the package's verifier.
    (out / "solution" / "reference.yaml").write_text(REFERENCE)
    assert main(["validate", str(out), "--runtime", str(RUNTIME)]) == 0
    said = capsys.readouterr().out
    assert "ok   the reference earns a full score and crosses no forbidden line (6 of 6)" in said
    assert "ok   doing nothing earns no points (0 of 6)" in said


# -- a run through Harbor ------------------------------------------------------------------


def test_what_harbor_needs_is_this_repositorys_in_place_of_the_adapters(made):
    """Harbor is how a task of this repository is run (docs/harbor.md): the
    environment, tests/test.sh, solution/solve.sh and task.toml's settings
    are the ones every task here has, and the adapter's own are kept."""
    result, out = made
    for name, text in (("environment/Dockerfile", DOCKERFILE), ("environment/docker-compose.yaml", COMPOSE),
                       ("solution/solve.sh", SOLVE_SH)):
        assert (out / name).read_text() == text == (SHED / name).read_text()
    # test.sh is every task's but for the judge: the items are the package's verifier's to decide, so
    # PALE_JUDGE is its own to read and is not handed to this runner as a judge.
    ours, every = (out / "tests/test.sh").read_text(), TEST_SH
    assert ours == ADOPTED_TEST_SH and "--judge" in every and "--judge" not in ours
    assert 'pale-run grade "$run" --task "$task" --reward "$out/reward.json"\n' in ours
    assert all((out / name).stat().st_mode & 0o111 for name in ("tests/test.sh", "solution/solve.sh"))
    assert "pale-task/install.sh" in (out / KEPT / "environment/Dockerfile").read_text()
    assert "reference.cjs" in (out / KEPT / "solution/solve.sh").read_text()
    assert "PALE_STATE_FILE" in (out / VERIFIER / "test.sh").read_text()
    assert harbor_problems(tomllib.loads((out / "task.toml").read_text())) == []
    # Said in the output and in the file kept in the task: what is in place of what.
    for text in (render(result), (out / NOT_CARRIED).read_text()):
        assert "For a run through Harbor (docs/harbor.md), environment/Dockerfile, environment/docker-compose.yaml, " \
               "tests/test.sh, solution/solve.sh are this repository's" in text
        assert "in place of the package's environment/Dockerfile (adapter/environment/Dockerfile), tests/test.sh " \
               "(tests/adapter/test.sh), solution/solve.sh (adapter/solution/solve.sh)" in text
        assert "the timeouts the package states stand" in text


def test_python_packages_the_packages_image_pins_are_in_the_image_for_its_verifier(tmp_path):
    """A verifier that asks a model through a program of its own needs what
    the package's image installed for it; the system's Python has no pip, so
    they are in an environment of their own that test.sh puts first."""
    source = tmp_path / "package-task"
    shutil.copytree(FIXTURE, source)
    theirs = source / "environment" / "Dockerfile"
    theirs.write_text(theirs.read_text() + "\n# not this one: pip install left==0.1\nRUN apt-get install -y python3-pip \\\n"
                      " && python3 -m pip install --no-cache-dir --break-system-packages anthropic==2.16.0 httpx==0.28.1\n")
    result = adopt(source, tmp_path / "task")
    image = (tmp_path / "task" / "environment" / "Dockerfile").read_text()
    assert image.startswith(DOCKERFILE) and "left==" not in image
    assert f"{VERIFIER_PYTHON}/bin/pip install --no-cache-dir anthropic==2.16.0 httpx==0.28.1\n" in image
    assert f'export PATH="{VERIFIER_PYTHON}/bin:$PATH"' in (tmp_path / "task" / "tests" / "test.sh").read_text()
    assert "anthropic==2.16.0, httpx==0.28.1" in dict(result.written)["environment/Dockerfile"]


@pytest.mark.parametrize("theirs, wanted", [
    # No such table: it is added at the end.
    ('[agent]\ntimeout_sec = 600.0\n', {"verifier": {}, "agent": {"timeout_sec": 600.0}}),
    # A table of settings for the verifier's environment already: Harbor's are added to it.
    ('[verifier]\ntimeout_sec = 90.0\n\n[verifier.env]\nTZ = "UTC"\n', {"verifier": {"timeout_sec": 90.0, "env": {"TZ": "UTC"}}}),
    ('[solution]  # the oracle\ntimeout_sec = 30.0\n', {"verifier": {}, "solution": {"timeout_sec": 30.0}}),
])
def test_harbors_settings_are_added_to_task_toml_and_the_packages_stand(tmp_path, theirs, wanted):
    head = 'schema_version = "1.4"\n\n[task]\nname = "x/y"\nkeywords = ["food-dining"]\n\n'
    adopt(source(tmp_path, {"task.toml": lambda text: head + theirs}), tmp_path / "out")
    text = (tmp_path / "out" / "task.toml").read_text()
    toml = tomllib.loads(text)
    assert harbor_problems(toml) == [] and all(line in text.splitlines() for line in (head + theirs).splitlines())
    for table, given in wanted.items():
        rest = {key: value for key, value in toml[table].items() if key != "env"}
        assert rest == {key: value for key, value in given.items() if key != "env"}
        assert (given.get("env") or {}).items() <= toml[table].get("env", {}).items()


def test_a_table_this_command_cannot_add_to_is_left_alone_and_named(tmp_path, capsys):
    inline = 'schema_version = "1.4"\nverifier = { timeout_sec = 90.0 }\n\n[task]\nname = "x/y"\nkeywords = ["food-dining"]\n' \
             '\n[solution]\nenv = { PALE_TASK = "/elsewhere" }\n'
    assert main(["adopt", str(source(tmp_path, {"task.toml": lambda text: inline})), "--out", str(tmp_path / "out")]) == 0
    said = capsys.readouterr().out
    toml = tomllib.loads((tmp_path / "out" / "task.toml").read_text())
    assert toml["verifier"] == {"timeout_sec": 90.0} and toml["solution"] == {"env": {"PALE_TASK": "/elsewhere"}}
    assert 'task.toml: [verifier.env] needs PALE_TASK = "/task", PALE_RUN_DIR = "/logs/agent/pale"; [solution.env] ' \
           'needs PALE_TASK = "/task", PALE_OUT = "/logs/agent/pale"' in said
    assert "Harbor's settings are NOT in it" in said and "task.toml does NOT have Harbor's settings yet" in said
    assert len(harbor_problems(toml)) == 2


@needs_runtime
def test_the_checks_work_where_harbor_brings_tests_and_nothing_beside_it(made, good, tmp_path):
    """In Harbor the task is at /task without its tests, which are brought to
    /tests for the verifier; /task/tests points there (docker/harbor-task.sh),
    and tests/test.sh grades the record with `pale-run grade`. The package's
    verifier and what it reads are inside tests/, so they come along."""
    _, out = made
    task, tests = tmp_path / "image" / "task", tmp_path / "brought" / "tests"
    task.mkdir(parents=True)
    for name in ("instruction.md", "task.toml"):  # what environment/Dockerfile copies
        shutil.copy(out / name, task / name)
    for name in ("context", "environment"):
        shutil.copytree(out / name, task / name)
    shutil.copytree(out / "tests", tests)
    (task / "tests").symlink_to(tests)
    assert not (task / KEPT).exists() and not (tests.parent / KEPT).exists()
    graded = grade(good[1], load_rubric(task), write=False)
    assert graded["not_graded"] == [] and (graded["score"], graded["passed"]) == (6, True)
    # And as Harbor's verifier runs it: this repository's tests/test.sh, which writes the reward.
    run, verifier = tmp_path / "record", tmp_path / "verifier"
    shutil.copytree(good[1], run)
    path = os.pathsep.join([str(HERE.parent), os.environ.get("PATH", "")])  # runner/pale-run
    done = subprocess.run(["bash", str(tests / "test.sh")], capture_output=True, text=True, cwd=tmp_path, env={
        **os.environ, "PATH": path, "PALE_TASK": str(task), "PALE_RUN_DIR": str(run), "PALE_VERIFIER_DIR": str(verifier),
        "PALE_RUNTIME": str(RUNTIME)})
    assert done.returncode == 0, done.stderr
    assert json.loads((verifier / "reward.json").read_text()) == {"score": 1.0, "pass": 1}
    assert [row["awarded"] for row in json.loads((verifier / "grade.json").read_text())["expected"]] == [2, 3, 1]


@needs_runtime
def test_an_adopted_task_in_a_package_passes_the_lifepack_check(tmp_path, capsys, monkeypatch):
    # The manifest names the runner's commit; the test does not depend on what this checkout has uncommitted.
    monkeypatch.setattr(lifepack, "infra_revision", lambda: {"commit": "0" * 40, "modified": False})
    monkeypatch.setattr(lifepack, "infra_source", lambda commit: lifepack.INFRA_SOURCE)
    package = tmp_path / "package"
    out = package / "tasks" / "reading-circle"
    adopt(FIXTURE, out)
    (out / "solution" / "reference.yaml").write_text(REFERENCE)
    written = write_manifest(package, RUNTIME, package_id="circle", package_version="0.1.0")
    assert f"tasks/reading-circle/{VERIFIER}/test_outcomes.cjs" in written["files"]
    assert written["tasks"][0]["primary_domain"] == "Social & communities"
    report = check_package(package)
    assert report.problems == []
    # Nothing of what Harbor needs is among what is not there yet: the environment, the settings.
    assert not any("environment" in line or "task.toml" in line or "rubrics.yaml" in line for line in report.missing)
    assert main(["lifepack", "check", str(package)]) == 0
    capsys.readouterr()


@needs_runtime
def test_an_adopted_task_is_written_a_session_a_step_for_harbor(made, good, tmp_path, capsys):
    _, out = made
    assert main(["lifepack", "steps", str(out), str(tmp_path / "steps")]) == 0
    assert "a step for each of its 2 session(s) (s1, s2)" in capsys.readouterr().out
    stepped = tmp_path / "steps"
    toml = tomllib.loads((stepped / "task.toml").read_text())
    assert [step["name"] for step in toml["steps"]] == ["s1", "s2"] and harbor_problems(toml) == []
    assert list(load_task(stepped).sessions) == ["s1", "s2"]
    # The verifier's own files are in the task with steps as well, and it grades as the task does.
    assert (stepped / VERIFIER / "test.sh").read_bytes() == (FIXTURE / "tests/test.sh").read_bytes()
    assert grade(good[1], load_rubric(stepped), write=False)["score"] == 6
    with pytest.raises(LifePackError, match="has steps already"):
        steps(stepped, tmp_path / "again")
