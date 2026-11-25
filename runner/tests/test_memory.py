"""The agent's memories: units, BM25, embeddings, FIFO, RAG, Mem0, A-Mem and
LightMem. No model and no network: models are scripted and embedders stand in."""

from __future__ import annotations

import http.server
import json
import re
import threading
from collections import Counter

import pytest

from pale_user.llm import LLM, LLMError

from pale_runner.memory import MemorySpec, make_memory
from pale_runner.memory.amem import AMem
from pale_runner.memory.bm25 import BM25
from pale_runner.memory.embeddings import Embedder, cosine, make_embedder
from pale_runner.memory.lightmem import LightMem
from pale_runner.memory.mem0 import Mem0
from pale_runner.memory.prompts_amem import EVOLUTION_PROMPT
from pale_runner.memory.prompts_mem0 import fact_retrieval_prompt
from pale_runner.memory.selective import Fifo, Rag
from pale_runner.memory.units import query_of, units_of


def say(role, text, at="2026-11-15T09:10:00-08:00"):
    return {"role": role, "text": text, "virtual_time": at}


def session(name, at, *items):
    said = [{"role": "user" if i["role"] == "user" else "agent", "text": i["text"]}
            for i in items if i["role"] in ("user", "assistant")]
    return {"session": name, "at": at, "items": list(items), "messages": said, "owner": "Maya"}


S1 = session("session-1", "2026-11-15T09:10:00-08:00",
             say("user", "Move the design review with Alex to Friday."),
             {"role": "tool_call", "tool": "calendar.update", "arguments": {"id": "evt-review"}},
             {"role": "tool_result", "tool": "calendar.update", "result": {"status": "committed"}},
             say("assistant", "Done, the review is on Friday at 1 pm."),
             {"role": "time_passed", "minutes": 5})
S2 = session("session-2", "2026-11-16T10:00:00-08:00",
             say("user", "I am allergic to peanuts, remember that for the dinner order."),
             say("assistant", "Noted: no peanuts."))


def now(*texts):
    return {"session": "session-3", "at": "2026-11-17T09:00:00-08:00", "owner": "Maya",
            "items": [say("user", text) for text in texts]}


class Words(Embedder):
    """A stand-in embedder: a vector of word counts over a fixed vocabulary."""

    name = "words"

    def __init__(self, vocabulary):
        super().__init__()
        self.vocabulary = vocabulary
        self.asked = []

    def _embed(self, texts, kind):
        self.asked.append((kind, list(texts)))
        out = []
        for text in texts:
            counts = Counter(re.findall(r"[a-z]+", text.lower()))
            out.append([float(counts[w]) for w in self.vocabulary] + [0.001])
        return out


class Script(LLM):
    """A memory model that answers from a list, and fails where an answer is an exception."""

    name = "script"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def complete(self, system, user, schema=None):
        self.calls.append({"system": system, "user": user})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)


# -- units, BM25 --------------------------------------------------------------------------


def test_a_tool_call_and_its_result_are_one_unit_and_bookkeeping_is_none():
    units = units_of(S1, "Maya")
    assert [len(u.items) for u in units] == [1, 2, 1]
    assert units[0].text == "Maya: Move the design review with Alex to Friday."
    assert units[1].text.startswith("assistant called calendar.update") and "committed" in units[1].text
    assert query_of(now("a", "b", "c", "d", "e"), "Maya").splitlines() == ["Maya: b", "Maya: c", "Maya: d", "Maya: e"]
    assert query_of({"items": []}) == ""


def test_bm25_ranks_the_text_with_the_rarer_shared_word_first():
    bm25 = BM25(["the review is on friday", "the dinner has no peanuts", "the the the"])
    scores = bm25.scores("peanuts at dinner")
    assert scores[1] > 0 and scores[0] == 0 and scores[2] == 0


# -- fifo, rag ------------------------------------------------------------------------------


def test_fifo_keeps_the_most_recent_units_in_their_conversations():
    memory = Fifo({"k": "2"})
    memory.remember(S1)
    memory.remember(S2)
    shown = memory.recall(now("hi"))
    assert [s["session"] for s in shown] == ["session-2"]
    assert [i["text"] for i in shown[0]["items"]] == [S2["items"][0]["text"], S2["items"][1]["text"]]
    memory = Fifo({"k": "3"})
    memory.remember(S1)
    memory.remember(S2)
    shown = memory.recall(now("hi"))
    assert [s["session"] for s in shown] == ["session-1", "session-2"] and len(shown[0]["items"]) == 1


@pytest.mark.parametrize("embedder", [None, Words(["peanuts", "dinner", "review", "friday"])])
def test_rag_shows_what_is_like_the_conversation_in_progress(embedder):
    memory = Rag({"k": "1", **({} if embedder else {"retriever": "bm25"})}, embedder)
    journal = []
    memory.journal = journal.append
    memory.remember(S1)
    memory.remember(S2)
    shown = memory.recall(now("What should I order for dinner?"))
    assert shown[0]["session"] == "session-2" and "peanuts" in shown[0]["items"][0]["text"]
    assert journal[-1]["event"] == "recall" and journal[-1]["found"][0]["unit"] == "session-2#0"
    # Before anything is said, the most recent units.
    assert memory.recall({"items": [], "owner": "Maya"})[0]["items"][-1]["text"] == "Noted: no peanuts."
    if embedder:
        assert {kind for kind, _ in embedder.asked} == {"document", "query"}
        assert memory.served()["embedder"]["usage"] == {"texts": 0, "tokens": 0}  # a stand-in reports none


def test_the_spec_says_what_each_memory_needs():
    MemorySpec("fifo", {"k": "5"}).check()
    MemorySpec("rag", {"retriever": "bm25"}).check()
    for spec, message in [
        (MemorySpec("rag"), "give --embedder"),
        (MemorySpec("rag", {"retriever": "bm25"}, embedder="voyage:voyage-4"), "two retrievers"),
        (MemorySpec("mem0", {"retriever": "bm25"}), "--memory-model"),
        (MemorySpec("fifo", model="claude-code:x"), "uses no model"),
        (MemorySpec("full", {"retriever": "bm25"}), "retrieves nothing"),
        (MemorySpec("nope"), "unknown memory"),
    ]:
        with pytest.raises(ValueError, match=message):
            spec.check()
    with pytest.raises(ValueError, match="has no option"):
        make_memory(MemorySpec("fifo", {"size": "3"}))
    with pytest.raises(ValueError, match="whole number"):
        make_memory(MemorySpec("fifo", {"k": "many"}))


# -- embedders over HTTP ---------------------------------------------------------------------


@pytest.fixture()
def server():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            data = [{"object": "embedding", "index": i, "embedding": [float(len(t)), 1.0]}
                    for i, t in enumerate(body["input"])]
            reply = json.dumps({"object": "list", "data": list(reversed(data)), "model": body["model"] + "-v",
                                "usage": {"total_tokens": 7}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", seen
    httpd.shutdown()


def test_voyage_and_openai_requests_as_documented(server):
    url, seen = server
    voyage = make_embedder("voyage:voyage-4", {"VOYAGE_API_KEY": "k1", "PALE_EMBED_BASE_URL": url})
    vectors = voyage.embed(["ab", "abcd", "ab"], "query")
    assert vectors == [[2.0, 1.0], [4.0, 1.0], [2.0, 1.0]]  # put back in order by `index`; cached
    assert seen[-1] == {"path": "/v1/embeddings", "auth": "Bearer k1",
                        "body": {"input": ["ab", "abcd"], "model": "voyage-4", "input_type": "query"}}
    assert voyage.served.to_dict()["models"] == ["voyage-4-v"] and voyage.usage == {"texts": 2, "tokens": 7}
    openai = make_embedder("openai:text-embedding-3-small", {"OPENAI_API_KEY": "k2", "PALE_EMBED_BASE_URL": url})
    openai.embed(["", "x"])
    assert seen[-1]["body"] == {"input": [" ", "x"], "model": "text-embedding-3-small"}  # no empty input
    local = make_embedder("openai-compatible:bge", {"PALE_EMBED_BASE_URL": url})
    local.embed(["x"])
    assert seen[-1]["auth"] is None
    with pytest.raises(LLMError, match="VOYAGE_API_KEY"):
        make_embedder("voyage:voyage-4", {})
    with pytest.raises(LLMError, match="PALE_EMBED_BASE_URL"):
        make_embedder("openai-compatible:bge", {})
    with pytest.raises(LLMError, match="provider:model"):
        make_embedder("gemini:x", {})
    assert cosine([1, 0], [0, 1]) == 0 and cosine([1, 1], [2, 2]) == pytest.approx(1)


# -- Mem0 ----------------------------------------------------------------------------------------


def test_mem0_extracts_facts_and_adds_updates_and_deletes_by_the_ids_it_was_shown():
    llm = Script({"facts": ["Review moved to Friday"]},
                 {"memory": [{"id": "0", "text": "Design review is on Friday", "event": "ADD"}]},
                 {"facts": ["Allergic to peanuts", "Review is on Thursday now"]},
                 {"memory": [{"id": "0", "text": "Design review is on Thursday", "event": "UPDATE",
                              "old_memory": "Design review is on Friday"},
                             {"id": "7", "text": "made up", "event": "DELETE"},
                             {"id": "1", "text": "Allergic to peanuts", "event": "ADD"}]})
    memory = Mem0({"retriever": "bm25"}, llm, None)
    journal = []
    memory.journal = journal.append
    memory.remember(S1)
    # The conversation as Mem0 formats it, without the tool call; the simulated date.
    assert llm.calls[0]["user"] == ("Input:\nuser: Move the design review with Alex to Friday.\n"
                                     "assistant: Done, the review is on Friday at 1 pm.\n")
    assert llm.calls[0]["system"] == fact_retrieval_prompt("2026-11-15")
    assert "Current memory" not in llm.calls[1]["user"] and "[]" in llm.calls[1]["user"]
    memory.remember(S2)
    assert "'id': '0', 'text': 'Design review is on Friday'" in llm.calls[3]["user"]
    assert sorted(m["text"] for m in memory.memories.values()) == ["Allergic to peanuts", "Design review is on Thursday"]
    assert any(entry.get("event") == "skipped" for entry in journal)
    shown = memory.recall(now("Order dinner, mind my allergy to peanuts"))
    assert shown[0]["items"][0]["text"] == "2026-11-16T10:00:00-08:00: Allergic to peanuts"
    assert memory.faults() == [] and memory.served()["model"]["calls"] == 4


def test_mem0_goes_on_past_an_entry_the_code_could_not_apply():
    # A delete without text is skipped, as the code skips every entry without text; an update of a memory
    # deleted earlier in the same reply fails in the code, which logs it and goes on.
    llm = Script({"facts": ["Review moved to Friday"]},
                 {"memory": [{"id": "0", "text": "Design review is on Friday", "event": "ADD"}]},
                 {"facts": ["Review is cancelled"]},
                 {"memory": [{"id": "0", "text": "", "event": "DELETE"},
                             {"id": "0", "text": "Design review is on Friday", "event": "DELETE"},
                             {"id": "0", "text": "Design review is cancelled", "event": "UPDATE"}]})
    memory = Mem0({"retriever": "bm25"}, llm, None)
    journal = []
    memory.journal = journal.append
    memory.remember(S1)
    memory.remember(session("session-2", "2026-11-16T10:00:00-08:00", say("user", "The review on Friday is off.")))
    assert memory.memories == {}
    assert [entry["reason"] for entry in journal if entry.get("event") == "skipped"] == ["a memory already deleted"]


def test_a_memory_whose_model_failed_says_so_as_a_fault():
    memory = Mem0({"retriever": "bm25"}, Script(LLMError("overloaded"), {"memory": []}), None)
    memory.remember(S1)
    assert memory.faults() == ["memory_model_error: 1 of 2 calls failed"]


# -- A-Mem ------------------------------------------------------------------------------------------


def analysed(*keywords):
    return {"keywords": list(keywords), "context": "Scheduling.", "tags": ["work"]}


def no_change():
    return {"should_evolve": False, "actions": [], "suggested_connections": [], "tags_to_update": [],
            "new_context_neighborhood": [], "new_tags_neighborhood": []}


def test_amem_writes_a_note_per_thing_said_links_and_evolves_its_neighbours():
    linked = {"should_evolve": True, "actions": ["strengthen", "update_neighbor"], "suggested_connections": [0, 9],
              "tags_to_update": ["calendar"], "new_context_neighborhood": ["A review that was moved."],
              "new_tags_neighborhood": [["meeting", "moved"]]}
    llm = Script(analysed("review", "Friday"), no_change(), analysed("review", "done"), linked)
    memory = AMem({"retriever": "bm25", "k": "1"}, llm, None)
    memory.remember(S1)
    assert len(memory.notes) == 2  # the tool call is not said (units=said)
    second = memory.notes[1]
    assert second.links == [0] and second.tags == ["calendar"]  # 9 was not shown, so it is not linked
    assert memory.notes[0].context == "A review that was moved." and memory.notes[0].tags == ["meeting", "moved"]
    # The neighbour was shown as the code shows it.
    assert "memory index:0\t talk start time:2026-11-15T09:10:00-08:00\t memory content: Maya: Move" in llm.calls[3]["user"]
    assert llm.calls[1]["user"] == EVOLUTION_PROMPT.format(
        context="Scheduling.", content=memory.notes[0].content, keywords=["review", "Friday"],
        nearest_neighbors_memories="", neighbor_number=0)
    shown = memory.recall(now("Is the review done?"))
    lines = [item["text"] for item in shown[0]["items"]]
    assert lines[0].startswith("talk start time:") and "memory content: assistant: Done" in lines[0]
    assert "memory content: Maya: Move" in lines[1]  # the linked note follows


# -- LightMem -----------------------------------------------------------------------------------------


def test_lightmem_extracts_from_the_persons_messages_and_updates_in_its_sleep_time():
    embedder = Words(["review", "friday", "thursday", "peanuts"])
    llm = Script({"data": [{"source_id": 0, "fact": "User moved the review to Friday."}]},
                 {"data": [{"source_id": 0, "fact": "User moved the review to Thursday, not Friday."}]},
                 {"action": "update", "new_memory": "User moved the review to Friday, then to Thursday."})
    memory = LightMem({"threshold": "0.5"}, llm, embedder)
    memory.remember(S1)
    first = llm.calls[0]["user"]
    assert first.startswith("--- Topic 1 ---\n[2026-11-15T09:10:00.000, Sun] 0.user: Move the design review")
    assert "assistant" not in first  # user_only
    memory.remember(session("session-2", "2026-11-16T10:00:00-08:00",
                            say("user", "Actually the review moves to Thursday, not Friday.")))
    assert len(llm.calls) == 3 and llm.calls[2]["user"].startswith("Target memory:User moved the review to Friday.")
    texts = sorted(entry["memory"] for entry in memory.entries.values())
    assert texts[0] == "User moved the review to Friday, then to Thursday."
    shown = memory.recall(now("When is the review?"))
    assert shown[0]["items"][0]["text"].startswith("2026-11-1")
    assert memory.settings()["sleep_time_update"] == "on"
    assert "without the sensory module" in memory.settings()["variant"]


def test_lightmem_decides_its_sleep_time_update_on_the_entries_as_they_were_when_it_began():
    # Two facts from the same message are each other's candidates. The code decides on every entry from one
    # reading of them all, so the second call is still shown the first fact, though the first call deleted it.
    first, second = "User moved the review to Friday.", "User moved the review to Friday at one."
    llm = Script({"data": [{"source_id": 0, "fact": first}, {"source_id": 0, "fact": second}]},
                 {"action": "delete"}, {"action": "ignore"})
    memory = LightMem({}, llm, Words(["review", "friday"]))
    memory.remember(S1)
    assert len(llm.calls) == 3
    assert llm.calls[1]["user"] == f"Target memory:{first}\nCandidate memories:\n- {second}"
    assert llm.calls[2]["user"] == f"Target memory:{second}\nCandidate memories:\n- {first}"
    assert [entry["memory"] for entry in memory.entries.values()] == [second]


def test_lightmem_reads_a_conversation_time_written_with_z():
    llm = Script({"data": []})
    LightMem({}, llm, None).remember(session("session-1", "2026-11-15T17:10:00Z", say("user", "Hello.")))
    assert llm.calls[0]["user"] == "--- Topic 1 ---\n[2026-11-15T17:10:00.000, Sun] 0.user: Hello."


def test_lightmem_with_bm25_does_not_run_an_update_it_cannot_threshold():
    llm = Script({"data": [{"source_id": 0, "fact": "A"}]}, {"data": [{"source_id": 0, "fact": "A again"}]})
    memory = LightMem({"retriever": "bm25"}, llm, None)
    memory.remember(S1)
    memory.remember(S2)
    assert len(llm.calls) == 2 and memory.settings()["sleep_time_update"].startswith("off")


# -- in a whole run -------------------------------------------------------------------------------------

from test_runner import GOOD, RUNTIME, TASK, lines, pytestmark as needs_runtime  # noqa: E402


@needs_runtime
def test_a_run_with_a_memory_that_writes_records_what_it_wrote_and_gave_back(tmp_path):
    from pale_user.schema import load_task
    from pale_user.simulator import Simulator
    from pale_runner.agent import ScriptedAgent
    from pale_runner.session import RunOptions, run_task
    from pale_runner.timeline import load_world

    task = load_task(TASK)
    llm = Script(*([{"facts": ["Maya wants the review moved"]}, {"memory": [{"id": "0", "text": "Review moves",
                                                                              "event": "ADD"}]}] * 3))
    memory = Mem0({"retriever": "bm25"}, llm, None)
    options = RunOptions(memory="mem0", memory_options={"retriever": "bm25"}, memory_model="script:x")
    result = run_task(task, load_world(TASK, task), ScriptedAgent({k: list(v) for k, v in GOOD.items()}),
                      Simulator(task), tmp_path / "run", RUNTIME, options=options, memory=memory,
                      echo=lambda line: None)
    assert result["status"] == "completed" and result["faults"] == []
    setup = result["options"]["memory_setup"]
    assert setup["name"] == "mem0" and setup["options"] == {"retriever": "bm25"} and setup["settings"]["k"] == 30
    assert result["served"]["memory"]["model"]["calls"] == len(llm.calls)
    written = lines(tmp_path / "run" / "memory.jsonl")
    assert {"model_call", "ADD", "recall"} <= {entry["event"] for entry in written}
    assert result["record"]["memory.jsonl"] == len(written)
    # The agent was shown the memory's notes in a later session.
    turns = [json.loads(line) for line in (tmp_path / "run" / "turns.jsonl").read_text().splitlines()]
    assert any((turn.get("memory") or {}).get("shown") for turn in turns)


def test_what_a_memory_writes_of_the_conversations_before_the_task_is_recorded_under_them(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    from pale_user.schema import load_task
    from pale_runner.evidence import Evidence
    from pale_runner.memory import Memory
    from pale_runner.session import _prepare

    task = load_task(Path(__file__).resolve().parents[2] / "tasks" / "shed")
    assert task.past

    class Noting(Memory):
        def remember(self, session):
            self.note(event="remembered", conversation=session["session"])

    class World:  # what `_prepare` asks of the Apps, with none of them
        apps = []

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    evidence = Evidence(tmp_path)
    memory = Noting()
    memory.journal = evidence.memory
    _prepare(task, SimpleNamespace(apps={}, publishers=[], start=None), World(), evidence, memory)
    written = lines(tmp_path / "memory.jsonl")
    assert [(entry["session"], entry["virtual_time"]) for entry in written] == [(past.id, past.at) for past in task.past]
    assert all(entry["conversation"] == entry["session"] for entry in written)
    assert evidence.session is None and evidence.virtual is None


def test_a_conversation_only_the_user_has_is_not_given_to_the_agents_memory(tmp_path):
    import dataclasses
    from pathlib import Path
    from types import SimpleNamespace

    from pale_user.schema import load_task
    from pale_runner.evidence import Evidence
    from pale_runner.memory import Memory
    from pale_runner.session import _prepare

    task = load_task(Path(__file__).resolve().parents[2] / "tasks" / "shed")
    (only,) = task.past
    task.past[:] = [dataclasses.replace(only, visibility="user")]

    class Noting(Memory):
        def remember(self, session):
            self.note(event="remembered", conversation=session["session"])

    class World:
        apps = []

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    evidence = Evidence(tmp_path)
    memory = Noting()
    memory.journal = evidence.memory
    _prepare(task, SimpleNamespace(apps={}, publishers=[], start=None), World(), evidence, memory)
    assert not (tmp_path / "memory.jsonl").exists() or lines(tmp_path / "memory.jsonl") == []
