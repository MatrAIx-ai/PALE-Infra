"""A task in Harbor (docs/harbor.md): the files Harbor reads, the agent that
runs the runner there (harbor-agent/, its standard-library part), and the
oracle and the verifier on the task laid out as in its image. Harbor itself is
not needed; the runtime is, for the last test."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from pale_runner.lifepack import (COMPOSE, DOCKERFILE, HARBOR_ENV, HARBOR_TOML, SOLVE_SH, TEST_SH, LifePackError,
                                  harbor_problems, steps, tomllib)

from test_runner import RUNTIME, _usable

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "harbor-agent"))
from pale_harbor import commands  # noqa: E402

TASKS = sorted(path for path in (REPO / "tasks").iterdir() if (path / "environment").is_dir())
TEMPLATE = REPO / "runner" / "src" / "pale_runner" / "template"


@pytest.mark.parametrize("task", [*TASKS, TEMPLATE], ids=lambda path: path.name)
def test_every_runnable_task_has_what_harbor_reads(task):
    for name, wanted in (("environment/Dockerfile", DOCKERFILE), ("environment/docker-compose.yaml", COMPOSE),
                         ("solution/solve.sh", SOLVE_SH), ("tests/test.sh", TEST_SH)):
        assert (task / name).read_text() == wanted, f"{task.name}/{name}"
    raw = tomllib.loads((task / "task.toml").read_text())
    assert harbor_problems(raw) == []  # a task may add more, such as a judge for the verifier
    # What the image copies is there, and nothing of tests/ or solution/.
    copied = [line.split()[1:-1] for line in DOCKERFILE.splitlines() if line.startswith("COPY ")]
    assert all((task / name).exists() for names in copied for name in names)
    assert not any(name.startswith(("tests", "solution")) for names in copied for name in names)


def test_harbors_settings_are_said_once_and_their_absence_is_a_problem():
    assert tomllib.loads(HARBOR_TOML) == {table: {"env": env} for table, env in HARBOR_ENV.items()}
    assert HARBOR_ENV["verifier"]["PALE_RUN_DIR"] == HARBOR_ENV["solution"]["PALE_OUT"] == commands.RECORD
    assert harbor_problems({"verifier": {"timeout_sec": 900}}) == [
        '[verifier.env] needs PALE_TASK = "/task", PALE_RUN_DIR = "/logs/agent/pale" (docs/harbor.md)',
        '[solution.env] needs PALE_TASK = "/task", PALE_OUT = "/logs/agent/pale" (docs/harbor.md)']


def test_the_harness_runs_as_a_user_of_its_own_and_unknown_choices_are_refused():
    command = commands.harness_command("openai-tools", "gpt-4.1; rm -rf /")
    assert command.startswith("setpriv --reuid=1500 --regid=1500 --clear-groups --no-new-privs -- env HOME=")
    assert command.endswith("--model 'gpt-4.1; rm -rf /'")  # the model is one word, whatever it holds
    assert commands.harness_command("x", "m", "my-harness --model {model} --fast").endswith("my-harness --model m --fast")
    with pytest.raises(ValueError, match="one of nanobot, openai-tools, or give harness_command"):
        commands.harness_command("nonesuch", "m")
    with pytest.raises(ValueError, match="needs a model"):
        commands.harness_command("openai-tools", None)


def test_a_whole_agent_is_run_from_where_the_image_installs_it():
    # docker/agents.sh installs each with its own install.sh, as the harness's user, in that user's home.
    installer = (REPO / "docker" / "agents.sh").read_text()
    assert 'user=pale-agent' in installer and 'uid=1500' in installer and '"/home/$user/agents/$name"' in installer
    assert commands.AGENTS == "/home/pale-agent/agents" and (commands.AGENT_USER, commands.AGENT_UID) == ("pale-agent", 1500)
    assert 'RUN [ -z "$AGENTS" ] || ./docker/agents.sh $AGENTS' in (REPO / "docker" / "Dockerfile").read_text()
    for name in ("nanobot",):
        script = REPO / "baselines" / name / "install.sh"
        assert script.stat().st_mode & 0o111, f"{script} is not a program"
        command = commands.harness_command(name, "some-model")
        assert f"/home/pale-agent/agents/{name}" in command and f"/pale/baselines/{name}/harness.py --model some-model" in command
    # An agent Harbor has itself is Harbor's to install and run: this repository keeps no harness for it.
    assert sorted(commands.HARNESSES) == ["nanobot", "openai-tools"]
    assert not (REPO / "baselines" / "hermes-agent").exists() and not (REPO / "baselines" / "claude-agent-sdk").exists()
    # What the scripted model of the baselines' tests does in a sample task is not for the harness to read.
    assert "/pale/baselines/tests" in (REPO / "docker" / "harbor-task.sh").read_text()


def test_an_agent_of_harbors_is_put_in_the_image_by_its_own_installer_at_a_named_version():
    script = (REPO / "docker" / "harbor-agents.sh")
    text = script.read_text()
    assert script.stat().st_mode & 0o111
    # Asked which agents it knows, it answers without doing anything.
    assert subprocess.run([str(script), "--has", "hermes"]).returncode == 0
    assert subprocess.run([str(script), "--has", "claude-code"]).returncode == 1
    assert subprocess.run([str(script)]).returncode == 0  # none asked for: nothing done
    # Installed as the user the agent runs as, in that user's home; the version is one commit, and the
    # installer is that commit's own.
    assert "user=pale-agent" in text and "uid=1500" in text and 'env HOME="/home/$user"' in text
    assert "hermes_commit=a428f5344f777ccafe389c79d5b09384abef1437" in text
    assert "hermes-agent/$hermes_commit/scripts/install.sh" in text and "--commit $hermes_commit" in text
    assert "--skip-browser --skip-computer-use" in text
    docker = (REPO / "docker" / "Dockerfile").read_text()
    assert 'RUN [ -z "$HARBOR_AGENTS" ] || ./docker/harbor-agents.sh $HARBOR_AGENTS' in docker
    # What Hermes's installer needs of the system, and a user who is not root cannot add.
    assert "curl libatomic1" in docker
    check = (REPO / "docker" / "harbor-check.sh").read_text()
    assert '--build-arg HARBOR_AGENTS="$in_image"' in check and 'kwargs["skip_install"] = True' in check


@pytest.fixture()
def image(tmp_path, monkeypatch, request):
    """The paths of a task's image, here, and stand-ins for the programs the
    scripts name: `pale-run` (what it was given is written down; PALE_STUB says
    what it does next) and the two of util-linux a Mac has not."""
    for name, path in (("TURNS", "turns"), ("KEYS", "keys"), ("AGENT_LOGS", "logs/agent")):
        monkeypatch.setattr(commands, name, str(tmp_path / path))
    short = tempfile.mkdtemp(prefix="pale-s-", dir="/tmp")  # a socket's path is limited to about a hundred characters
    request.addfinalizer(lambda: shutil.rmtree(short, ignore_errors=True))
    monkeypatch.setattr(commands, "STATE", f"{short}/state")
    for name, path in (("CONTROL", "control"), ("OUTPUT", "pale-run.txt"), ("WRITING", "record"), ("ANSWER", "a.json")):
        monkeypatch.setattr(commands, name, f"{commands.STATE}/{path}")
    monkeypatch.setattr(commands, "RECORD", str(tmp_path / "logs" / "agent" / "pale"))
    monkeypatch.setattr(commands, "LOGS", (str(tmp_path / "logs"), commands.AGENT_LOGS))
    (tmp_path / "logs" / "agent").mkdir(parents=True)
    programs = tmp_path / "bin"
    programs.mkdir()
    seen = tmp_path / "seen.json"
    (programs / "pale-run").write_text(f"""#!/usr/bin/env python3
import json, os, socket, sys, time
mask = os.umask(0); os.umask(mask)
json.dump({{"args": sys.argv[1:], "umask": oct(mask), "owner": os.environ.get("PALE_TURN_OWNER"), "shell": os.environ.get("PALE_SHELL"),
           "turns": os.environ.get("PALE_TURN_DIR"), "key": os.environ.get("OPENAI_API_KEY"),
           "session": os.getsid(0) == os.getpid()}}, open({str(seen)!r}, "w"))
control = sys.argv[sys.argv.index("--control") + 1]
os.makedirs(control)
if os.environ.get("PALE_STUB") == "answers":
    held = socket.socket(socket.AF_UNIX); held.bind(control + "/control"); time.sleep(3)
elif os.environ.get("PALE_STUB") == "over":
    open(control + "/done.json", "w").write("{{}}")
else:
    print("pale-run: error: the task has no timeline"); sys.exit(2)
""")
    (programs / "setsid").write_text("#!/usr/bin/env python3\nimport os, sys\nos.setsid()\nos.execvp(sys.argv[1], sys.argv[1:])\n")
    # setpriv is only named, never obeyed: what follows it in these scripts ends every process of
    # the user it names, and here that user would be whoever runs the tests.
    (programs / "setpriv").write_text(f'#!/bin/sh\necho "$@" >> {str(tmp_path / "setpriv.log")!r}\nexit 0\n')
    monkeypatch.setattr(commands, "KILL_ALL", "true")
    (programs / "chown").write_text("#!/bin/sh\nexit 0\n")  # no root here
    for program in programs.iterdir():
        program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")

    def run(script, stub="", shell="bash"):
        done = subprocess.run([shell, "-c", script], env={**os.environ, "PALE_STUB": stub}, capture_output=True,
                              text=True, timeout=60)
        run.seen = json.loads(seen.read_text()) if seen.exists() else None
        seen.unlink(missing_ok=True)
        return done.returncode

    run.folder = tmp_path
    return run


def test_the_runner_writes_down_the_shell_it_is_told_it_runs_inside(monkeypatch):
    from pale_runner.world import shell_named
    monkeypatch.delenv("PALE_SHELL", raising=False)
    assert shell_named() is None  # a run on its own
    monkeypatch.setenv("PALE_SHELL", "  Harbor   0.27.0\n")
    assert shell_named() == "Harbor 0.27.0"


def test_a_task_is_known_by_the_name_its_file_gives_not_by_its_folder(tmp_path):
    from pale_runner.world import task_named
    assert task_named(Path(__file__).resolve().parents[2] / "tasks" / "flight") == "pale-dev/flight"
    (tmp_path / "task.toml").write_text('[task]\ndescription = "no name"\n', encoding="utf-8")
    assert task_named(tmp_path) is None and task_named(tmp_path / "absent") is None


def test_the_runner_is_started_as_roots_alone_and_left_running_until_it_answers(image):
    script = commands.start_script("exec:H", user="openai:m", hint=True, seed=7, options="--memory fifo", shell="Harbor 0.27.0")
    assert image(script, "answers") == 0  # it answers: the script returns, and the runner goes on
    found = image.seen
    assert found["shell"] == "Harbor 0.27.0"  # the runner is told what started it, for the record
    assert found["umask"] == "0o77" and found["owner"] == "1500:1500" and found["turns"] == commands.TURNS
    assert found["session"]  # in a session of its own: it outlives the command that started it
    assert found["args"] == ["run", commands.TASK, "--agent", "exec:H", "--out", commands.WRITING,
                             "--control", commands.CONTROL, "--user", "openai:m", "--hint", "--seed", "7",
                             "--memory", "fifo"]
    assert os.stat(commands.STATE).st_mode & 0o777 == 0o700 and os.stat(commands.TURNS).st_mode & 0o777 == 0o711
    # The record is not written where Harbor collects logs: Harbor moves an agent's folder away after
    # every step of a task, and the agent's user may write there.
    assert commands.WRITING.startswith(commands.STATE + "/") and not commands.WRITING.startswith(commands.AGENT_LOGS)
    # A run that was over before it could be asked is a start as well; one that ended without is not,
    # and what it printed is kept for whoever started it.
    assert image(script, "over") == 0
    assert image(script, "") == 1
    assert "the task has no timeline" in Path(commands.OUTPUT).read_text()
    lines = script.splitlines()
    # Harbor's world-writable log folders are root's again before anything runs.
    assert lines[1].startswith(f"for dir in {commands.LOGS[0]} {commands.AGENT_LOGS}; do") and "chmod 0755" in lines[1]
    assert not any("chmod 1777" in line for line in lines)


def test_an_agent_of_harbors_writes_its_logs_beside_a_record_it_cannot_move(image):
    # Harbor's agents write their own logs in /logs/agent as the agent's user. That folder stays writable
    # by everyone, with the sticky bit: only a file's owner can move or remove it there.
    script = commands.start_script("outside:harbor:hermes", shared_logs=True)
    assert image(script, "answers") == 0
    assert os.stat(commands.AGENT_LOGS).st_mode & 0o7777 == 0o1777
    assert image.seen["args"][2:4] == ["--agent", "outside:harbor:hermes"]
    assert commands.agent_spec("harbor:hermes", "openai/gpt-4.1") == "outside:harbor:hermes"
    assert commands.agent_spec("openai-tools", "gpt-4.1").startswith("exec:setpriv --reuid=1500")
    assert commands.is_harbor("harbor:claude-code") and not commands.is_harbor("nanobot")
    assert commands.harbor_name("harbor:mini-swe-agent") == "mini-swe-agent"
    for wrong in ("harbor:", "harbor:a b", "harbor:x;rm", "harbor:../x"):
        with pytest.raises(ValueError, match="after harbor: comes Harbor's name"):
            commands.harbor_name(wrong)


def test_when_the_run_is_over_the_record_is_put_where_harbor_and_the_verifier_read_it(image):
    written = Path(commands.WRITING)
    written.mkdir(parents=True)
    os.chmod(commands.STATE, 0o700)
    (written / "run.json").write_text("{}")
    os.chmod(written / "run.json", 0o600)
    # Whatever the agent's user left at the record's place is removed first, a link as the link it is.
    elsewhere = image.folder / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("not the agent's to have removed")
    os.symlink(elsewhere, commands.RECORD)
    assert image(commands.finish()) == 0
    record = Path(commands.RECORD)
    assert record.is_dir() and not record.is_symlink() and (record / "run.json").read_text() == "{}"
    assert os.stat(record / "run.json").st_mode & 0o044 == 0o044 and (elsewhere / "keep").exists()
    # In the image the agent's processes are ended first, as the agent's user and no other.
    assert (image.folder / "setpriv.log").read_text().startswith("--reuid=1500 --regid=1500 --clear-groups -- true")
    assert commands.finish().index("setpriv --reuid=1500") < commands.finish().index("cp -R")
    # What the agent's user wrote beside it is made readable for Harbor; the record is not touched by that.
    assert "! -name pale " in commands.readable() and commands.readable().endswith("true")


def test_keys_come_as_a_file_read_and_removed_before_anything_runs(image):
    # Not as `exec` env: that would put them on the host's command line.
    keys = Path(commands.KEYS)
    keys.write_text(commands.keys_file({"OPENAI_API_KEY": "sk-a'b c", "OPENAI_BASE_URL": "https://x.example/v1"}))
    script = commands.start_script("exec:H", keys=True)
    assert script.splitlines()[1].startswith(f'keys="$(cat {keys})"; got=$?; rm -f {keys};')
    assert image(script, "over") == 0
    assert image.seen["key"] == "sk-a'b c" and not keys.exists()
    assert "set -a" not in commands.start_script("exec:H")  # no keys, nothing read
    # A file that cannot be read as the shell reads it is removed all the same, and nothing runs.
    for shell in ("bash", "sh"):
        keys.write_text("OPENAI_API_KEY='unfinished\n")
        assert image(script, "over", shell) != 0 and not keys.exists() and image.seen is None, shell
    # Nothing runs without the keys that were to come, in either shell. The file is taken away, not made
    # unreadable: the image's tests run as root, which reads a file whatever its mode.
    for shell in ("bash", "sh"):
        assert image(script, "over", shell) == 1 and image.seen is None, shell


def test_the_runner_is_asked_and_its_reply_read():
    assert commands.control_command("open") == "pale-run control /run/pale/control open"
    assert commands.control_command("next", answer=True) == \
        "pale-run control /run/pale/control next --answer /run/pale/answer.json"
    assert commands.reply('noise\n{"state": "turn", "turn": 2}\n') == {"state": "turn", "turn": 2}
    # Without a reply the runner is not there, whatever else was printed.
    assert commands.reply("Traceback ...\n{\"other\": 1}") == {"state": "gone"} == commands.reply(None)


def test_what_harbors_agent_is_told_at_the_start_of_a_session_and_within_it():
    turn = {"memory": "full", "first": True, "fresh": "the earlier sessions and this one", "continued": "what is new"}
    # At the start of a session every agent is told what the run's memory gives of the earlier ones.
    assert commands.instruction(turn, resumes=True) == ("the earlier sessions and this one", False)
    assert commands.instruction(turn, resumes=False) == ("the earlier sessions and this one", False)
    # Within it, one Harbor can resume goes on and is told what is new; another is told the conversation again.
    later = {**turn, "first": False}
    assert commands.instruction(later, resumes=True) == ("what is new", True)
    assert commands.instruction(later, resumes=False) == ("the earlier sessions and this one", False)
    # Where remembering is the agent's own, a session begins with the turn alone.
    own = {**turn, "memory": "own"}
    assert commands.instruction(own, resumes=True) == ("what is new", False)
    assert commands.instruction({**own, "first": False}, resumes=True) == ("what is new", True)
    assert commands.instruction(own, resumes=False) == ("the earlier sessions and this one", False)


def test_the_text_that_ends_a_turn_is_read_from_harbors_trajectory():
    said = {"source": "agent", "message": " Booked for Friday. "}
    tool = {"source": "agent", "message": "Let me look.", "tool_calls": [{"function_name": "calendar__list"}]}
    user = {"source": "user", "message": "Move it to Friday."}
    assert commands.last_words({"steps": [user, tool, said]}) == "Booked for Friday."
    assert commands.last_words({"steps": [user, {"source": "agent", "message": [
        {"type": "text", "text": "Booked"}, {"type": "image", "source": {"path": "x.png"}},
        {"type": "text", "text": "for Friday."}]}]}) == "Booked\nfor Friday."
    # An agent that stopped on a tool call, or wrote nothing, ended its turn without a text: what it
    # said on the way ("Let me look.") was not its closing word, and is not given to the user as one.
    assert commands.last_words({"steps": [user, said, tool]}) == ""
    assert commands.last_words({"steps": [user]}) == "" == commands.last_words({}) == commands.last_words({"steps": None})
    # What a resumed agent's trajectory repeats of an earlier turn is not this turn's.
    assert commands.last_words({"steps": [user, tool, {**said, "is_copied_context": True}]}) == ""
    # Two turns do not leave the same trajectory.
    first, second = {"steps": [user, said]}, {"steps": [user, said, user, said]}
    assert commands.digest(first) == commands.digest({"steps": [user, said], "session_id": "another"})
    assert commands.digest(first) != commands.digest(second)


def test_an_agent_that_ends_by_handing_something_in_has_said_that():
    # mini-swe-agent ends a run by a command; what the command printed is its answer.
    assert commands.SUBMITS == {"mini-swe-agent": "mini-swe-agent.trajectory.json"}
    assert commands.submitted({"info": {"exit_status": "Submitted", "submission": " Inés opens at nine.\n"}}) == "Inés opens at nine."
    assert commands.submitted({"messages": [{"role": "user", "content": "x"},
                                            {"role": "exit", "content": "Inés opens at nine."}]}) == "Inés opens at nine."
    assert commands.submitted({"messages": [{"role": "assistant", "content": "x"}]}) == "" == commands.submitted({})
    # Its own instructions have the model end with the bare command, which hands in nothing (seen on the
    # server): it is told, beside each turn, that what the command prints after that line is its text.
    turn = commands.told("Tomás: Is Saturday sorted?", "mini-swe-agent")
    assert turn.startswith("Tomás: Is Saturday sorted?\n\nHow to end your turn here:")
    assert "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; cat <<'END_OF_TEXT'" in turn
    assert sorted(commands.ENDINGS) == sorted(commands.SUBMITS)
    # An agent that ends a turn by writing its text is told nothing more.
    assert commands.told("x", "hermes") == "x" == commands.told("x", "claude-code")
    # The example does what it says: mini-swe-agent takes what follows the first line of the output.
    example = commands.ENDINGS["mini-swe-agent"].split("\n\n", 1)[1]
    printed = subprocess.run(["bash", "-c", example], capture_output=True, text=True).stdout.splitlines()
    assert printed == ["COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", "the text that ends your turn"]


def test_an_agent_of_harbors_is_kept_to_the_tasks_tools_where_a_setting_of_it_does_that():
    assert commands.SETTINGS["hermes"] == {"toolsets": "mcp-pale"} and commands.MCP_SERVER == "pale"
    gone = commands.SETTINGS["claude-code"]["disallowed_tools"].split(",")
    assert {"Bash", "Read", "Write", "Edit", "WebFetch", "WebSearch", "Task"} <= set(gone)
    assert not any(name.startswith("mcp") for name in gone) and sorted(commands.SETTINGS) == ["claude-code", "hermes"]
    # The task's tools are among Claude Code's tools, not behind its search of them.
    assert commands.ENVIRONMENT == {"claude-code": {"ENABLE_TOOL_SEARCH": "false"}}


def test_a_turns_use_is_counted_as_the_runner_counts_it():
    # Harbor's input tokens include the cached ones.
    assert commands.usage(100, 40, 7, 0.01) == {"input_tokens": 60, "cache_read_input_tokens": 40,
                                                "output_tokens": 7, "cost_usd": 0.01}
    assert commands.usage(None, None, None, None) == {} and commands.usage(5, None, 0, None) == {
        "input_tokens": 5, "output_tokens": 0}


def test_a_tasks_steps_are_counted_from_its_task_toml():
    assert commands.steps('[task]\nname = "x"\n') == 0
    assert commands.steps('[[steps]]\nname = "a"\n\n  [[steps]]  # the second\nname = "b"\n# [[steps]]\n') == 2


def test_the_setup_check_takes_a_task_only_root_reads_and_owns():
    # The mode alone would also pass a /task that is the harness user's own.
    assert '[ "$(stat -c %u:%a /task)" = 0:700 ]' in commands.SETUP_CHECK


def test_harbor_is_told_the_runs_tokens_and_how_it_ended():
    run = {"status": "completed", "faults": [], "agent": "exec:h", "sessions": [
        {"usage": {"input_tokens": 90, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 20,
                   "output_tokens": 7, "cost_usd": 0.5}},
        {"usage": {"input_tokens": 50, "output_tokens": 3}}, {"usage": None}]}
    told = commands.summary(run, 0)
    # Harbor counts all input: the cached and the cache-written parts with the rest.
    assert (told["n_input_tokens"], told["n_cache_tokens"], told["n_output_tokens"], told["cost_usd"]) == (170, 20, 10, 0.5)
    assert told["metadata"]["pale"]["status"] == "completed" and told["metadata"]["pale"]["sessions"] == 3
    assert commands.summary(None, 2) == {"metadata": {"pale": {"record": None, "exit": 2}}}
    assert commands.forwarded({"OPENAI_API_KEY": "a"}, {"OPENAI_API_KEY": "b", "OPENAI_BASE_URL": "u", "HOME": "h"}) \
        == {"OPENAI_API_KEY": "a", "OPENAI_BASE_URL": "u"}
    assert commands.flag("true") and commands.flag(True) and not commands.flag("false") and not commands.flag(None)


@pytest.mark.skipif(not _usable(), reason="needs Node and a runtime checkout (run ./setup.sh)")
def test_the_oracle_and_the_verifier_on_the_task_as_its_image_holds_it(tmp_path):
    # As in the image: the task without tests/ and solution/, which point to
    # where Harbor brings them; the oracle replays before tests/ is there.
    source = REPO / "tasks" / "shed"
    task, tests, solution = tmp_path / "task", tmp_path / "tests", tmp_path / "solution"
    shutil.copytree(source, task, ignore=shutil.ignore_patterns("tests", "solution"))
    (task / "tests").symlink_to(tests)
    (task / "solution").symlink_to(solution)
    env = {**os.environ, "PATH": f"{REPO / 'runner'}:{os.environ['PATH']}", "PALE_RUNTIME": str(RUNTIME)}

    shutil.copytree(source / "solution", solution)  # the oracle's turn
    record = tmp_path / "logs" / "agent" / "pale"
    oracle = subprocess.run(["bash", str(solution / "solve.sh")], capture_output=True, text=True,
                            env={**env, "PALE_TASK": str(task), "PALE_OUT": str(record)})
    assert oracle.returncode == 0, oracle.stdout + oracle.stderr
    assert (record / "run.json").is_file() and not (record / "grade.json").exists()

    shutil.copytree(source / "tests", tests)  # the verifier's turn
    verifier = tmp_path / "logs" / "verifier"
    graded = subprocess.run(["bash", str(tests / "test.sh")], capture_output=True, text=True,
                            env={**env, "PALE_TASK": str(task), "PALE_RUN_DIR": str(record),
                                 "PALE_VERIFIER_DIR": str(verifier)})
    assert graded.returncode == 0, graded.stdout + graded.stderr
    assert json.loads((verifier / "reward.json").read_text()) == {"score": 1.0, "pass": 1}


def test_more_options_are_words_of_the_runners_command_and_nothing_else():
    # The line is read by root's shell in the task's environment.
    script = commands.start_script("exec:H", options="--memory own; cp /task/tests/rubrics.yaml /logs/artifacts/ #")
    line = next(line for line in script.splitlines() if "pale-run run" in line)
    line = line[len("setsid "):line.index(" >")]
    assert line.endswith("--memory 'own;' cp /task/tests/rubrics.yaml /logs/artifacts/ '#'")
    assert shlex.split(line)[-5:] == ["own;", "cp", "/task/tests/rubrics.yaml", "/logs/artifacts/", "#"]


# -- a session a step -------------------------------------------------------------


def test_a_task_is_written_with_a_step_for_each_session_and_stays_the_same_task(tmp_path):
    from pale_user.schema import load_task

    source, out = REPO / "tasks" / "shed", tmp_path / "shed-steps"
    before = {path.relative_to(source): path.read_bytes() for path in source.rglob("*") if path.is_file()}
    done = steps(source, out)
    assert done == {"task": str(out), "steps": ["session-1", "session-2"]}
    # The task its author wrote is not touched, and all of it is in the one made from it.
    assert {path.relative_to(source): path.read_bytes() for path in source.rglob("*") if path.is_file()} == before
    assert all((out / path).read_bytes() == data for path, data in before.items() if path.name != "task.toml")
    raw = tomllib.loads((out / "task.toml").read_text())
    assert raw["multi_step_reward_strategy"] == "final" and raw["steps"] == [{"name": "session-1"}, {"name": "session-2"}]
    assert {key: value for key, value in raw.items() if key not in ("steps", "multi_step_reward_strategy")} == \
        tomllib.loads((source / "task.toml").read_text())
    assert harbor_problems(raw) == [] and commands.steps((out / "task.toml").read_text()) == 2
    # Harbor verifies after every step, and its oracle solves every step: a step that is not the last has a
    # verifier that grades nothing and a solution that does nothing, so the task's own are the last step's.
    made = sorted(path.relative_to(out / "steps").as_posix() for path in (out / "steps").rglob("*") if path.is_file())
    assert made == ["session-1/instruction.md", "session-1/solution/solve.sh", "session-1/tests/test.sh",
                    "session-2/instruction.md"]
    assert "opened by the user, at 2027-03-11T10:00:00-05:00" in (out / "steps/session-1/instruction.md").read_text()
    graded = subprocess.run(["bash", str(out / "steps/session-1/tests/test.sh")], capture_output=True, text=True,
                            env={**os.environ, "PALE_VERIFIER_DIR": str(tmp_path / "verifier")})
    assert graded.returncode == 0 and json.loads((tmp_path / "verifier/reward.json").read_text()) == {"session": 1}
    assert subprocess.run(["bash", str(out / "steps/session-1/solution/solve.sh")]).returncode == 0
    # It is the same task to the runner, which plays its sessions as the timeline has them.
    assert list(load_task(out).sessions) == list(load_task(source).sessions) == ["session-1", "session-2"]
    # Made, not kept: it is written to a folder of its own, from the task as its author wrote it.
    with pytest.raises(LifePackError, match="is not empty"):
        steps(source, out)
    with pytest.raises(LifePackError, match="has steps already"):
        steps(out, tmp_path / "again")
    assert not any((task / "steps").exists() for task in TASKS)


def test_steps_that_are_not_the_tasks_sessions_are_a_problem_of_the_task(tmp_path):
    from pale_user.schema import FormatError, load_task

    out = tmp_path / "shed-steps"
    steps(REPO / "tasks" / "shed", out)
    toml = (out / "task.toml").read_text()
    for wrong in (toml.replace('name = "session-2"', 'name = "session-9"'),
                  toml[:toml.rindex("[[steps]]")],
                  toml + '[[steps]]\nname = "session-3"\n'):
        (out / "task.toml").write_text(wrong)
        with pytest.raises(FormatError, match="are its sessions in context/timeline.yaml, in order, one each"):
            load_task(out)
