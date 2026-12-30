"""An App that is a service: reached over HTTP at an address the task names
(served.py), and held to what every App is held to. The service of these tests
is the runtime's own Mail behind an HTTP front (http_bridge.py), so what differs
from any other run is the way to the App and nothing else."""

import json
import socket
import sys
from pathlib import Path

import pytest

from pale_runner.cli import main
from pale_runner.served import read_served
from pale_runner.timeline import load_world
from pale_user.schema import FormatError, load_task
from pale_runner.verify import render
from pale_runner.world import find_node, find_registry

from test_reactions import run, send, timeline
from test_runner import RUNTIME, lines, pytestmark, say, tool  # noqa: F401

BRIDGE = Path(__file__).with_name("http_bridge.py")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def served(tmp_path, *more, tokens=False, start=True, port=None):
    """The sample task with Mail as a service the runner starts."""
    port = port or free_port()
    command = [sys.executable, str(BRIDGE), "--port", str(port), "--app", "mail", "--runtime", str(RUNTIME),
               "--registry", str(find_registry(RUNTIME, ["mail", "calendar"])), "--node", find_node(), *more]

    def edit(data):
        at = f"http://127.0.0.1:{port}"
        data["served"] = {"mail": {
            "infra": {"url": at + "/infra", "token": "BRIDGE_INFRA_TOKEN"} if tokens else at + "/infra",
            "agent": {"url": at + "/agent", "token": "BRIDGE_AGENT_TOKEN"} if tokens else at + "/agent",
            **({"start": command} if start else {})}}
    return timeline(tmp_path, edit), port


STEPS = {"session-1": [tool("mail.search", query="design review"), *send(), say("Sent.")],
         "session-2": [say("Nothing new.")], "session-3": [say("Nothing new.")]}


@pytest.mark.parametrize("more", [(), ("--stream",)], ids=["json", "stream"])
def test_a_run_with_an_app_served_over_http_is_a_run_like_any_other(tmp_path, more):
    root, port = served(tmp_path, *more)
    result = run(root, STEPS, tmp_path / "out")
    assert result["status"] == "completed" and result["faults"] == []
    assert result["apps_served"] == {"mail": {"infra": f"http://127.0.0.1:{port}/infra",
                                              "agent": f"http://127.0.0.1:{port}/agent", "started_by_runner": True}}
    made = [entry for entry in lines(tmp_path / "out" / "conversation.jsonl") if entry["role"] == "tool_result"]
    assert [(entry["tool"], entry["result"]["status"]) for entry in made if entry["tool"].startswith("mail.")] == [
        ("mail.search", "ok"), ("mail.draft.create", "committed"), ("mail.send", "committed")]
    # The task's events reached the service, its clock is the run's, and its state is in the record.
    end = json.loads((tmp_path / "out" / "snapshots" / "_end" / "mail.json").read_text())["snapshot"]
    assert end["virtual_now"] == json.loads((tmp_path / "out" / "snapshots" / "_end" / "calendar.json").read_text())[
        "snapshot"]["virtual_now"]
    assert any(row.get("tool") == "mail.send" for row in end["audit"])
    said, good = render(tmp_path / "out")
    assert good, said
    # The service the run started is ended with the run.
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_a_token_is_named_by_its_variable_and_sent_with_every_request(tmp_path, monkeypatch):
    root, _ = served(tmp_path, "--tokens", tokens=True)
    monkeypatch.setenv("BRIDGE_INFRA_TOKEN", "infra-secret")
    monkeypatch.setenv("BRIDGE_AGENT_TOKEN", "agent-secret")
    result = run(root, STEPS, tmp_path / "out")
    assert result["status"] == "completed" and result["faults"] == []
    # No token is in the record.
    for path in (tmp_path / "out").rglob("*"):
        if path.is_file() and path.suffix in (".json", ".jsonl", ".txt", ".md"):
            assert "infra-secret" not in path.read_text() and "agent-secret" not in path.read_text(), path
    # Without the variable nothing is asked; with a wrong token the service's refusal is what is said.
    monkeypatch.delenv("BRIDGE_AGENT_TOKEN")
    stopped = run(root, STEPS, tmp_path / "out2")
    assert stopped["status"] == "stopped" and "the variable BRIDGE_AGENT_TOKEN is not set" in stopped["problem"]
    monkeypatch.setenv("BRIDGE_AGENT_TOKEN", "another")
    stopped = run(root, STEPS, tmp_path / "out3")
    assert stopped["status"] == "stopped" and "HTTP 401" in stopped["problem"] \
        and "this path needs its token" in stopped["problem"]


def test_a_service_that_is_not_there_is_said_with_what_it_printed(tmp_path):
    root, _ = served(tmp_path, "--fail")
    stopped = run(root, STEPS, tmp_path / "out")
    assert stopped["status"] == "stopped" and stopped["problem"].endswith(
        "the service of App 'mail' ended before it answered. It printed: the ledger's database is not there")
    # One the task does not start, and nothing at the address.
    root, port = served(tmp_path / "b", start=False)
    stopped = run(root, STEPS, tmp_path / "out2")
    assert f"mail/infra: no answer to initialize from http://127.0.0.1:{port}/infra" in stopped["problem"]


@pytest.mark.parametrize("given, said", [
    ("here", "'served' is a mapping from an App's id to where it is served"),
    ({"ledger": {}}, "'ledger' is not an App of the task"),
    ({"mail": {"infra": "http://127.0.0.1:1/i"}}, "served.mail.agent: an address"),
    ({"mail": {"infra": "http://127.0.0.1:1/x", "agent": "http://127.0.0.1:1/x"}}, "are one connection"),
    ({"mail": {"infra": "https://apps.example.com/i", "agent": "http://127.0.0.1:1/a"}},
     "'apps.example.com' is a machine elsewhere"),
    ({"mail": {"infra": "http://8.8.8.8/i", "agent": "http://127.0.0.1:1/a"}}, "'8.8.8.8' is a machine elsewhere"),
    ({"mail": {"infra": "http://u:p@127.0.0.1:1/i", "agent": "http://127.0.0.1:1/a"}}, "no name or password"),
    ({"mail": {"infra": {"url": "http://127.0.0.1:1/i", "token": "sk-abc.def"}, "agent": "http://127.0.0.1:1/a"}},
     "'token' is the name of the variable"),
    ({"mail": {"infra": "http://127.0.0.1:1/i", "agent": "http://127.0.0.1:1/a", "start": "node s.js"}},
     "served.mail.start: a command as a list of words"),
    ({"mail": {"infra": "http://127.0.0.1:1/i", "agent": "http://127.0.0.1:1/a", "port": 1}}, "unknown keys \\['port'\\]"),
])
def test_a_served_app_that_cannot_be_is_refused(tmp_path, given, said):
    root = timeline(tmp_path, lambda data: data.update(served=given))
    with pytest.raises(FormatError, match=said):
        load_world(root, load_task(root))


def test_where_an_app_may_be_served():
    def read(host):
        problems = []
        out = read_served({"mail": {"infra": f"http://{host}:8931/infra", "agent": f"http://{host}:8931/agent"}},
                          ["mail"], ".", "timeline.yaml", problems)
        return bool(out) and not problems
    assert all(read(host) for host in ("127.0.0.1", "localhost", "[::1]", "10.0.0.7", "172.18.0.3", "ledger"))
    assert not any(read(host) for host in ("example.com", "93.184.216.34", "ledger.internal.example"))


def test_a_served_app_has_no_window_yet(tmp_path):
    def edit(data):
        data["served"] = {"mail": {"infra": "http://127.0.0.1:1/i", "agent": "http://127.0.0.1:1/a"}}
        data["screen"] = "mail"
    root = timeline(tmp_path, edit)
    with pytest.raises(FormatError, match="App 'mail' is served at an address, and a served App has no window"):
        load_world(root, load_task(root))


def test_check_says_where_an_app_is_served(tmp_path, capsys):
    root, port = served(tmp_path)
    main(["check", str(root), "--runtime", str(RUNTIME)])
    assert f"mail is served at http://127.0.0.1:{port}/infra (infra) and http://127.0.0.1:{port}/agent (agent), " \
           "started by the runner" in capsys.readouterr().out
