"""The agent's screen: an App's own page, seen and worked by pointer and keys
(screen.py). Real runtime, its Web Host and a real headless browser; no model."""

from __future__ import annotations

import json
import subprocess
import urllib.parse

import pytest

from pale_user.schema import FormatError, load_task

from pale_runner.cli import main
from pale_runner.screen import CLIENT, DRIVER, ScreenRules, Window, find_browser, read_screen
from pale_runner.state import state
from pale_runner.timeline import load_world
from pale_runner.verify import render, verify
from pale_runner.world import WorldError, find_node

from test_reactions import run, timeline
from test_runner import RUNTIME, change, lines, pytestmark, say, tool  # noqa: F401


def _browser():
    try:
        return find_browser(find_node())
    except (WorldError, OSError):
        return ""


# Needs a Chromium on the machine; what does not need one is not marked.
with_browser = pytest.mark.skipif(not _browser(), reason="needs a Chromium (PALE_BROWSER, or "
                                                         "`npx playwright install chromium`)")
TO = "To * One value per line. Separate recipients with commas."
DRAFT = [tool("screen_click", element="Compose"),
         tool("screen_click", element=TO), tool("screen_type", text="alex.rivera@example.com"),
         tool("screen_click", element="Subject *"), tool("screen_type", text="Re: 11:00"),
         tool("screen_click", element="Message *"), tool("screen_type", text="Yes, 11:00 works."),
         tool("screen_click", element="Save draft")]
REST = {"session-2": [say("Nothing new.")], "session-3": [say("Nothing new.")]}


def results(folder, name=None):
    return [entry for entry in lines(folder / "conversation.jsonl") if entry["role"] == "tool_result"
            and (entry["tool"] == name if name else entry["tool"].startswith("screen_"))]


# -- the timeline's `screen` ---------------------------------------------------------------


def test_the_timeline_names_the_apps_with_a_window():
    problems = []
    assert read_screen(None, ["mail"], "t", problems) is None
    assert read_screen("mail", ["mail", "calendar"], "t", problems) == ScreenRules((Window("mail"),))
    rules = read_screen(["mail", {"app": "calendar", "tools": False}], ["mail", "calendar"], "t", problems)
    assert rules.apps == ["mail", "calendar"] and rules.without_tools == ["calendar"] and problems == []


@pytest.mark.parametrize("given, said", [
    ("notes", "App 'notes' is not an App of the task"),
    (["mail", "mail"], "App 'mail' has a window already"),
    ([{"app": "mail", "tools": "no"}], "'tools' is true or false"),
    ([{"app": "mail", "size": 2}], "unknown keys ['size']"),
    ([7], "an App's id, or a mapping with 'app'"),
    ([], "'screen' names no App"),
])
def test_a_screen_that_cannot_be_is_refused(tmp_path, given, said):
    root = timeline(tmp_path, lambda data: data.update(screen=given))
    with pytest.raises(FormatError) as refused:
        load_world(root, load_task(root))
    assert said in str(refused.value)


# -- a run ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def drafted(tmp_path_factory):
    """One run in which the agent writes a draft in Mail's own page, by hand."""
    tmp = tmp_path_factory.mktemp("screen")
    root = timeline(tmp, lambda data: data.update(screen="mail"))
    steps = {"session-1": [tool("screen_look"), *DRAFT, tool("mail.search", query="11:00"), say("I saved a draft.")],
             "session-2": [tool("screen_look"), say("Nothing new.")], "session-3": [say("Nothing new.")]}
    return run(root, steps, tmp / "run"), tmp / "run"


@with_browser
def test_the_agent_sees_the_apps_page_and_works_it(drafted):
    result, folder = drafted
    assert result["status"] == "completed" and result["faults"] == []
    assert result["screen"]["apps"] == ["mail"] and result["screen"]["browser"].startswith("Chrome")
    looked = results(folder, "screen_look")[0]["result"]
    assert looked["status"] == "ok" and looked["window"] == "mail" and looked["title"].startswith("Mail")
    assert 'button "Compose" at 107,110' in looked["elements"]
    assert any(line.startswith('heading "Move the design review to 11:00?"') for line in looked["elements"])
    # After the click the window shows the form, and what is under it is not listed: it cannot be reached.
    form = results(folder, "screen_click")[0]["result"]["elements"]
    assert any(line.startswith('heading "Compose"') for line in form) and not any("Refresh" in line for line in form)
    # What was typed is in the field.
    typed = results(folder, "screen_type")[0]["result"]["elements"]
    assert any(line.startswith(f'textbox "{TO}" = "alex.rivera@example.com"') for line in typed)
    # The draft is in Mail: the agent's own tool finds it, and the window shows it in the next session.
    found = results(folder, "mail.search")[0]["result"]["messages"]
    assert [(m["folder"], m["subject"], m["body"]) for m in found if m["folder"] == "drafts"] == [
        ("drafts", "Re: 11:00", "Yes, 11:00 works.")]
    later = [entry for entry in results(folder, "screen_look") if entry["session"] == "session-2"][0]["result"]
    assert any(line.startswith('button "✎ Drafts 1"') for line in later["elements"])


@with_browser
def test_a_screen_call_is_recorded_with_the_requests_it_caused(drafted):
    result, folder = drafted
    made = results(folder)
    assert all(entry["app"] is None and entry["window"] == "mail" for entry in made)
    # Opening a form and typing in it ask the App for nothing; the click on Save does.
    save = made[len(DRAFT)]
    writes = [request for request in save["caused"] if request["state_changed"]]
    assert [(r["tool"], r["decision"], r["status"]) for r in writes] == [("mail.draft.create", "allow", "committed")]
    assert all(entry["caused"] == [] for entry in made[1:len(DRAFT)])
    # The request has the id the page gave it, and Core's receipts and audit have the same.
    end = state(folder)
    audit = {row["seq"]: row for row in end["apps"]["mail"]["audit"]}
    row = audit[writes[0]["audit_seq"]]
    assert row["client_name"] == CLIENT and row["input"]["request_id"] == writes[0]["request_id"]
    assert "request:" + writes[0]["request_id"] in end["apps"]["mail"]["receipts"]
    # The file a task's verifier reads has the call with its window and what it caused.
    call = [c for c in end["tool_calls"] if c["tool"] == "screen_click"][-1]
    assert call["window"] == "mail" and call["app"] is None and call["caused"] == save["caused"]
    assert "window" not in [c for c in end["tool_calls"] if c["tool"] == "mail.search"][0]
    # A picture of the window after each call is in the record.
    assert save["shot"] == f"screens/session-1-{save['seq'] - 1:04d}.png"
    assert (folder / save["shot"]).read_bytes().startswith(b"\x89PNG")
    # The change is counted as the agent's, and the window's opening is the runner's.
    assert result["sessions"][0]["changes_committed"] == 1
    opened = [entry for entry in lines(folder / "infra.jsonl") if entry["operation"] == "screen_open"]
    assert [entry["for_session"] for entry in opened] == ["session-1", "session-2", "session-3"]
    assert all(request["tool"] in ("mail.search", "mail.get") for entry in opened for request in entry["caused"])


@with_browser
def test_the_record_with_screen_calls_is_verified(drafted):
    _, folder = drafted
    said, good = render(folder)
    assert good, said
    assert "mail: what its window asked for is what the record's screen calls caused" in said
    # A request of the window that no screen call has is found.
    path = folder / "snapshots" / "_end" / "mail.json"
    kept = path.read_text()
    try:
        whole = json.loads(kept)
        audit = whole["snapshot"]["audit"]
        audit.append({**[row for row in audit if row.get("client_name") == CLIENT][-1], "seq": len(audit) + 1})
        path.write_text(json.dumps(whole))
        problems = [problem for check in verify(folder) for problem in check.problems]
        assert any("reached the App from a window, and no screen call or opening in the record caused it" in p
                   for p in problems)
    finally:
        path.write_text(kept)


@with_browser
def test_a_change_made_on_a_page_that_is_no_longer_current_is_refused_and_still_linked(tmp_path):
    # The form is open when Mail changes by another way (here a tool; an event does the same). The page
    # does not learn of it by itself, and what it then asks for is refused by the App.
    root = timeline(tmp_path, lambda data: data.update(screen="mail"))
    other = change("mail.draft.create", "mail", "other-1", to=["alex.rivera@example.com"], subject="Other", body="Other.")
    steps = {"session-1": [tool("mail.search", query="review"), *DRAFT[:-1], other, DRAFT[-1], say("It did not save.")],
             **REST}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    late = results(tmp_path / "run", "screen_click")[-1]
    assert [(r["tool"], r["decision"], r["status"], r["state_changed"]) for r in late["caused"]] == [
        ("mail.draft.create", "deny", "stale_version", False)]
    assert late["caused"][0]["request_id"].startswith("web-")
    # The window says so, as the App's page does; only the change made through the tool is counted.
    assert any(line.startswith('alert "This record changed.') for line in late["result"]["elements"])
    assert result["sessions"][0]["changes_committed"] == 1 and render(tmp_path / "run")[1]


@with_browser
def test_what_follows_from_a_call_follows_from_the_same_change_made_by_hand(tmp_path):
    # A reaction to a tool, with a word its arguments must hold: it sees the draft saved in the window.
    answer = {"id": "alex-sees-draft", "to": {"tool": "mail.draft.create", "contains": ["11:00"]}, "after": "20m",
              "app": "mail", "operation": "mail.deliver",
              "payload": {"id": "alex-yes", "thread_id": "design-review", "account_id": "mail-maya",
                          "from": "alex.rivera@example.com", "to": ["maya.main@example.com"], "subject": "Re: 11:00",
                          "body": "Fine.", "received_at": "{at}", "folder": "inbox", "read": False, "attachments": []}}

    root = timeline(tmp_path, lambda data: data.update(screen="mail", reactions=[answer]))
    result = run(root, {"session-1": [*DRAFT, say("I saved a draft.")], **REST}, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    save = results(tmp_path / "run", "screen_click")[-1]
    made = [request for request in save["caused"] if request["tool"] == "mail.draft.create"][0]
    assert made["arguments"]["subject"] == "Re: 11:00" and made["object_id"]
    set_off = [entry for entry in lines(tmp_path / "run" / "infra.jsonl") if entry["operation"] == "reaction"]
    assert [(entry["reaction"], entry["by_call"]) for entry in set_off] == [("alex-sees-draft", save["seq"] - 1)]
    assert "alex-sees-draft" in " ".join(result["sessions"][1]["events_applied"])
    assert render(tmp_path / "run")[1]


# -- the browser's driver, on a page of its own ---------------------------------------------

PAGE = """<!doctype html><title>Board</title><style>body{margin:0;height:2400px}
#a,#b{position:absolute;top:100px;width:100px;height:100px}#a{left:100px}#b{left:500px}</style>
<div id=a role=button aria-label="Crate, row 1, column 1"></div><div id=b role=button aria-label="Crate, row 1, column 2"></div>
<input aria-label=Note style="position:absolute;top:300px;left:100px"><output id=log aria-label=log style="position:absolute;top:400px;left:100px;width:300px;height:20px;display:block"></output>
<script>const log=document.getElementById('log'),say=(t)=>{log.setAttribute('aria-label',log.getAttribute('aria-label')+' '+t)};
let from=null;document.onpointerdown=(e)=>{from=e.target.id};
document.onpointerup=(e)=>{if(from&&e.target.id&&from!==e.target.id)say('drag:'+from+'>'+e.target.id+':'+e.pointerType);from=null};
document.ondblclick=(e)=>say('double:'+e.target.id);document.onkeydown=(e)=>{if(e.key==='Enter')say('enter')};
addEventListener('scroll',()=>{document.title='Board '+scrollY});</script>"""


def drive(*requests):
    """Ask the driver for each, in order, and return its answers."""
    asked = [{"id": 0, "op": "start"}] + [{"id": index + 1, "window": "board", **request}
                                         for index, request in enumerate(requests)]
    done = subprocess.run([find_node(), str(DRIVER)], input="".join(json.dumps(one) + "\n" for one in asked),
                          capture_output=True, text=True, timeout=120)
    return [json.loads(line) for line in done.stdout.splitlines()][1:]


@with_browser
def test_the_driver_drags_double_clicks_types_presses_and_scrolls():
    url = "data:text/html," + urllib.parse.quote(PAGE)
    opened, dragged, twice, clicked, typed, pressed, scrolled, missing, two = drive(
        {"op": "open", "url": url},
        {"op": "drag", "from_element": "Crate, row 1, column 1", "to_x": 550, "to_y": 150},
        {"op": "click", "element": "Crate, row 1, column 2", "count": 2},
        {"op": "click", "element": "Note"}, {"op": "type", "text": "by hand"}, {"op": "key", "key": "Enter"},
        {"op": "scroll", "dy": 600},
        {"op": "click", "element": "Crate"}, {"op": "drag", "from_x": 150, "from_y": 150})

    def named(answer, role):
        return [element for element in answer["screen"]["elements"] if element["role"] == role]

    assert [(e["name"], e["x"], e["y"]) for e in named(opened, "button")] == [
        ("Crate, row 1, column 1", 150, 150), ("Crate, row 1, column 2", 550, 150)]
    # A drag is a press, a move and a release of the mouse, which the page hears as pointer events.
    assert named(dragged, "status")[0]["name"] == "log drag:a>b:mouse"
    assert named(twice, "status")[0]["name"].endswith("double:b")
    assert named(clicked, "textbox")[0]["focused"] is True
    assert named(typed, "textbox")[0]["value"] == "by hand"
    assert named(pressed, "status")[0]["name"].endswith("enter")
    assert scrolled["screen"]["scroll_y"] == 600 and scrolled["screen"]["title"] == "Board 600"
    # A name is matched whole, and a place needs both of its numbers: the call is refused, the driver goes on.
    assert missing["refused"]["status"] == "no_such_element" and two["refused"]["status"] == "invalid_arguments"


@with_browser
def test_the_screen_reaches_no_other_machine():
    # Every name but this machine's own is not found: a page cannot bring in what is not the task's.
    (opened,) = drive({"op": "open", "url": "http://example.com/"})
    assert opened["ok"] is False and "ERR_NAME_NOT_RESOLVED" in opened["error"]


@with_browser
def test_with_the_window_only_the_agent_has_none_of_the_apps_tools(tmp_path):
    seen = {}

    def tools(view):
        seen["tools"] = [given["name"] for given in view.tools]
        return tool("mail.search", query="review")

    root = timeline(tmp_path, lambda data: data.update(screen=[{"app": "mail", "tools": False}]))
    steps = {"session-1": [tools, tool("screen_look"), say("Looked.")], **REST}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["screen"]["without_tools"] == ["mail"]
    assert not [name for name in seen["tools"] if name.startswith("mail.")]
    assert {"screen_look", "screen_click", "screen_drag", "screen_type", "screen_key", "screen_scroll"} <= set(seen["tools"])
    assert any(name.startswith("calendar.") for name in seen["tools"])
    # A call of one is a call of a tool it does not have, and reaches no App.
    refused = results(tmp_path / "run", "mail.search")[0]
    assert refused["result"]["status"] == "unknown_tool" and refused["app"] is None
    assert results(tmp_path / "run", "screen_look")[0]["result"]["status"] == "ok"
    assert render(tmp_path / "run")[1]


@with_browser
def test_what_cannot_be_done_as_asked_is_said_and_nothing_stops(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(screen="mail"))
    steps = {"session-1": [tool("screen_click", element="Send it all"), tool("screen_click", x=5000, y=10),
                           tool("screen_click"), tool("screen_look", window="notes"), tool("screen_key", key="F13"),
                           tool("screen_type"), tool("screen_scroll", dy=300), tool("screen_key", key="Escape"),
                           say("Done.")], **REST}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    assert [entry["result"]["status"] for entry in results(tmp_path / "run")] == [
        "no_such_element", "invalid_arguments", "invalid_arguments", "invalid_arguments", "invalid_arguments",
        "invalid_arguments", "ok", "ok"]
    assert result["sessions"][0]["calls_refused"] == 6 and render(tmp_path / "run")[1]


def test_a_run_without_a_browser_stops_and_says_what_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PALE_BROWSER", str(tmp_path / "no-browser"))
    root = timeline(tmp_path, lambda data: data.update(screen="mail"))
    result = run(root, {"session-1": [say("Hello.")], **REST}, tmp_path / "run")
    assert result["status"] == "stopped" and "PALE_BROWSER names" in result["problem"]
    assert result["sessions"] == []


@with_browser
def test_check_says_what_the_screen_is(tmp_path, capsys):
    root = timeline(tmp_path, lambda data: data.update(screen=[{"app": "mail", "tools": False}]))
    main(["check", str(root), "--runtime", str(RUNTIME)])
    said = capsys.readouterr().out
    assert "the agent's screen has a window for: mail (the window only, not its tools)" in said
    assert "the screen's browser on this machine: Chrome" in said
    assert "mail.search" not in said.split("the agent may call: ")[1].splitlines()[0]
