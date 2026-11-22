"""Figures for setting simulated messages next to real ones. No model."""

import json

from pale_user import cli
from pale_user.realism import compare, features, length_distance, real_messages, render, simulated_messages


def test_the_figures_of_a_set_of_messages():
    found = features(["ok thanks", "Can you move it to 3pm?", "- one\n- two\n- three", "", "great, im in!"])
    assert found["messages"] == 4 and found["words, median"] == 4.5  # 2, 3, 6 and 6 words
    assert found["thanks"] == 25.0 and found["has a question mark"] == 25.0 and found["praises"] == 25.0
    assert found["a list or several lines"] == 25.0 and found["has an exclamation mark"] == 25.0
    assert found["all lowercase"] == 75.0 and found["drops an apostrophe (dont, im)"] == 25.0
    assert found["up to 5 words"] == 50.0 and found["over 50 words"] == 0.0
    assert features([]) == {"messages": 0} and features(["  "]) == {"messages": 0}


def test_the_distance_in_length_is_zero_for_the_same_and_one_for_nothing_shared():
    short, long = ["yes", "ok do it"], ["word " * 80, "word " * 150]
    assert length_distance(short, short) == 0 and length_distance(short, long) == 1.0
    assert 0 < length_distance(short + long, long) < 1


def test_real_messages_are_read_from_a_text_file_and_from_dialogues(tmp_path):
    (tmp_path / "lines.txt").write_text("# a note\nfirst one\n\nsecond one\n")
    assert real_messages(tmp_path / "lines.txt") == ["first one", "second one"]
    talk = lambda *said: [{"role": role, "content": text} for role, text in said]
    folder = tmp_path / "dialogues"
    folder.mkdir()
    # The two shapes the public data comes in: records with a conversation, and a mapping of dialogues.
    (folder / "a.json").write_text(json.dumps([
        {"conversation_id": "1", "conversation": talk(("user", "open"), ("assistant", "x"), ("user", "then"), ("user", "last"))},
        {"conversation": [{"role": "user", "content": "bonjour", "language": "French"},
                          {"role": "user", "content": "encore", "language": "French"}]},
    ]))
    (folder / "b.json").write_text(json.dumps({"k": talk(("user", "start"), ("assistant", "y"), ("user", "more"))}))
    assert real_messages(folder) == ["then", "last", "more"]  # the turns after the first, English only
    assert real_messages(folder, turns="first") == ["open", "start"]
    assert real_messages(folder / "a.json", turns="all") == ["open", "then", "last"]


def records(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


RUN = (
    {"event": "opening", "session": "s1", "text": "can you book it"},
    {"event": "turn", "session": "s1", "type": "message", "source": "roleplay", "kinds": ["answer"], "text": "6 of us"},
    {"event": "turn", "session": "s1", "type": "message", "source": "code", "kinds": ["approval"], "text": "yes book it"},
    {"event": "turn", "session": "s1", "type": "silence", "source": "roleplay", "kinds": [], "text": ""},
    {"event": "turn", "session": "s1", "type": "message", "source": "roleplay", "kinds": ["closing"], "text": "ok thanks"},
)


def test_only_what_a_model_wrote_in_reply_is_taken_unless_asked(tmp_path):
    records(tmp_path / "batch" / "task" / "agent" / "01" / "user.jsonl", *RUN)
    records(tmp_path / "batch" / "task" / "agent" / "02" / "user.jsonl", *RUN[:2])
    found = simulated_messages([tmp_path / "batch"])
    assert [m["text"] for m in found] == ["6 of us", "ok thanks", "6 of us"]
    assert len(simulated_messages([tmp_path / "batch" / "task" / "agent" / "01" / "user.jsonl"], every=True)) == 4


def test_the_comparison_and_its_command(tmp_path, capsys):
    log = records(tmp_path / "run" / "user.jsonl", *RUN)
    (tmp_path / "real.txt").write_text("Can you make it shorter?\nmore\nThanks, that works for me.\n")
    result = compare(simulated_messages([log]), real_messages(tmp_path / "real.txt"))
    assert result["real"]["messages"] == 3 and result["simulated"]["messages"] == 2
    assert result["simulated"]["thanks"] == 50.0 and result["real"]["thanks"] == 33.3
    assert result["simulated_by_kind"] == {"answer": {"messages": 1, "words, median": 3},
                                           "closing": {"messages": 1, "words, median": 2}}
    text = render(result)
    assert "thanks" in text and "+16.7" in text and "closing" in text
    assert cli.main(["realism", "--log", str(log), "--real", str(tmp_path / "real.txt"),
                     "--out", str(tmp_path / "out.json")]) == 0
    assert json.loads((tmp_path / "out.json").read_text())["schema"] == "pale.user.realism/0.1"
    assert "distance from real" in capsys.readouterr().out
    # With nothing on one side there is nothing to compare, and the command says so.
    (tmp_path / "none.txt").write_text("# nothing\n")
    assert cli.main(["realism", "--log", str(log), "--real", str(tmp_path / "none.txt")]) == 1
    assert "nothing to compare" in capsys.readouterr().out
