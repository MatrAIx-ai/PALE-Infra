"""Whose failure it was: the side each failure of a run or a grade is given."""

from pale_user.llm import LLMError

from pale_runner import failures
from pale_runner.failures import AGENT, ENVIRONMENT, GATEWAY, RUNNER, USER


def test_an_agent_failure_is_the_servers_when_it_says_so_and_the_agents_when_not():
    assert failures.of_fault("s1:agent_error", "status 503: model API returned status 503: busy")["source"] == GATEWAY
    assert failures.of_fault("s1:agent_error", "could not reach the model API: timed out")["source"] == GATEWAY
    assert failures.of_fault("s1:agent_error", "API Error: 529 Overloaded")["source"] == GATEWAY
    # As Claude Code, run by Harbor, says it of a server that is not there.
    assert failures.of_fault("s1:agent_error", "the agent's turn failed outside the runner: API Error: Connection "
                             "refused (ECONNREFUSED)")["source"] == GATEWAY
    # As Hermes Agent says it.
    assert failures.of_fault("s1:agent_error", "looks temporarily unavailable. Provider said: Connection error.")[
        "source"] == GATEWAY
    mine = failures.of_fault("s1:agent_error", "the harness exited with status 1: KeyError 'x'")
    assert mine["source"] == AGENT and mine["session"] == "s1" and mine["see"] == "turns.jsonl"
    assert failures.of_fault("s1:agent_format")["source"] == AGENT
    assert failures.of_fault("s1:agent_account", "401 invalid api key")["source"] == GATEWAY
    # A number in the error is not a status unless the error calls it one.
    assert failures.of_fault("s1:agent_error", "the turn's text has 500 characters too many")["source"] == AGENT


def test_a_status_the_server_gave_decides_whatever_the_words_are():
    assert failures.from_server(LLMError("no answer", status=502)) and not failures.from_server(LLMError("no answer"))


def test_every_other_fault_has_its_side():
    lost = failures.of_fault("s2:app_connection:mail")
    assert lost["source"] == ENVIRONMENT and "mail" in lost["what"] and lost["code"] == "app_connection:mail"
    assert failures.of_fault("s2:world_error", "the barrier failed")["source"] == ENVIRONMENT
    assert failures.of_fault("s1:user:roleplay_fallback")["source"] == USER
    assert "pin" in failures.of_fault("s1:user:leak:pin")["what"]
    assert failures.of_fault("memory:memory_model_error: 1 of 3 calls failed")["source"] == GATEWAY
    assert failures.of_fault("memory:after_session_error: 1 of 2 starts failed")["source"] == AGENT
    assert failures.of_fault("agent_state_not_kept: OSError")["source"] == AGENT
    assert failures.of_fault("runner_error", "KeyError: 'x'")["source"] == RUNNER


def test_a_record_made_before_failures_were_written_is_read_from_its_faults():
    old = {"status": "stopped", "faults": ["s1:agent_error"], "problem": "in s1, the agent failed: model API "
           "returned status 500: down"}
    assert [one["source"] for one in failures.of_run(old)] == [GATEWAY]
    assert failures.of_run({"status": "stopped", "faults": [], "problem": "mail did not load"})[0]["source"] == ENVIRONMENT
    assert failures.of_run({"status": "completed", "faults": []}) == []
    assert failures.of_run({"status": "completed", "faults": [], "failures": [{"source": AGENT}]}) == [{"source": AGENT}]


def test_the_lines_name_the_side_first():
    found = [failures.of_fault("s2:app_connection:mail"), failures.of_fault("s2:agent_error", "status 503: busy")]
    assert failures.sources(found) == [ENVIRONMENT, GATEWAY]
    first, second = failures.lines(found)
    assert first.startswith("  [environment] in s2, the connection to the App mail was lost")
    assert second.startswith("  [gateway] in s2, the agent's model was not served") and "status 503" in second
