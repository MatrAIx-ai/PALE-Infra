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
from pathlib import Path

import pytest

from pale_runner.lifepack import COMPOSE, DOCKERFILE, HARBOR_ENV, HARBOR_TOML, SOLVE_SH, TEST_SH, harbor_problems, tomllib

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
    with pytest.raises(ValueError, match="one of hermes-agent, nanobot, openai-tools"):
        commands.harness_command("nonesuch", "m")
    with pytest.raises(ValueError, match="needs a model"):
        commands.harness_command("openai-tools", None)


def test_a_whole_agent_is_run_from_where_the_image_installs_it():
    # docker/agents.sh installs each with its own install.sh, as the harness's user, in that user's home.
    installer = (REPO / "docker" / "agents.sh").read_text()
    assert 'user=pale-agent' in installer and 'uid=1500' in installer and '"/home/$user/agents/$name"' in installer
    assert commands.AGENTS == "/home/pale-agent/agents" and (commands.AGENT_USER, commands.AGENT_UID) == ("pale-agent", 1500)
    assert 'RUN [ -z "$AGENTS" ] || ./docker/agents.sh $AGENTS' in (REPO / "docker" / "Dockerfile").read_text()
    for name in ("nanobot", "hermes-agent"):
        script = REPO / "baselines" / name / "install.sh"
        assert script.stat().st_mode & 0o111, f"{script} is not a program"
        command = commands.harness_command(name, "some-model")
        assert f"/home/pale-agent/agents/{name}" in command and f"/pale/baselines/{name}/harness.py --model some-model" in command
    # Hermes is found where it was installed, since that is not beside its harness there.
    assert "env PALE_HERMES=/home/pale-agent/agents/hermes-agent python3 " in commands.harness_command("hermes-agent", "m")
    # What the scripted model of the baselines' tests does in a sample task is not for the harness to read.
    assert "/pale/baselines/tests" in (REPO / "docker" / "harbor-task.sh").read_text()


def test_the_run_script_keeps_the_record_from_the_harness_and_gives_back_the_runners_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(commands, "TURNS", str(tmp_path / "turns"))
    stub = tmp_path / "bin" / "pale-run"
    stub.parent.mkdir()
    seen = tmp_path / "seen.json"
    stub.write_text(f"""#!/usr/bin/env python3
import json, os, sys
mask = os.umask(0); os.umask(mask)
json.dump({{"args": sys.argv[1:], "umask": oct(mask), "owner": os.environ.get("PALE_TURN_OWNER"),
           "turns": os.environ.get("PALE_TURN_DIR")}}, open({str(seen)!r}, "w"))
sys.exit(3)
""")
    stub.chmod(0o755)
    script = commands.run_script("H", user="openai:m", hint=True, seed=7, options="--memory fifo")
    done = subprocess.run(["bash", "-c", script], env={**os.environ, "PATH": f"{stub.parent}:{os.environ['PATH']}"})
    assert done.returncode == 3  # the runner's own exit, after the record was made readable
    found = json.loads(seen.read_text())
    assert found["umask"] == "0o77" and found["owner"] == "1500:1500" and found["turns"] == commands.TURNS
    lines = script.splitlines()
    # Harbor's world-writable log folders are root's again before anything runs; the harness's
    # user's processes are ended before the record is made readable.
    assert lines[1].startswith("for dir in /logs /logs/agent /logs/verifier /logs/artifacts; do")
    ran = next(i for i, line in enumerate(lines) if line.startswith("pale-run run"))
    ended = next(i for i, line in enumerate(lines) if "os.kill(-1" in line)
    readable = next(i for i, line in enumerate(lines) if line.startswith("chmod -R a+rX"))
    assert ran < ended < readable and lines[ended].startswith("setpriv --reuid=1500")
    assert found["args"] == ["run", commands.TASK, "--agent", "exec:H", "--out", commands.RECORD,
                             "--user", "openai:m", "--hint", "--seed", "7", "--memory", "fifo"]


def test_keys_come_as_a_file_read_and_removed_before_anything_runs(tmp_path, monkeypatch):
    # Not as `exec` env: that would put them on the host's command line.
    text = commands.keys_file({"OPENAI_API_KEY": "sk-a'b c", "OPENAI_BASE_URL": "https://x.example/v1"})
    keys = tmp_path / "keys"
    keys.write_text(text)
    monkeypatch.setattr(commands, "KEYS", str(keys))
    monkeypatch.setattr(commands, "TURNS", str(tmp_path / "turns"))
    script = commands.run_script("H", keys=True)
    first = script.splitlines()[1]
    assert first.startswith(f'keys="$(cat {keys})"; got=$?; rm -f {keys};')
    probe = script.replace("pale-run run", "printenv OPENAI_API_KEY > " + str(tmp_path / "seen") + "; true", 1)
    subprocess.run(["bash", "-c", probe], check=False)
    assert (tmp_path / "seen").read_text() == "sk-a'b c\n" and not keys.exists()
    assert "set -a" not in commands.run_script("H")  # no keys, nothing read
    # A file that cannot be read as the shell reads it is removed all the same, and nothing runs.
    (tmp_path / "seen").unlink()
    for shell in ("bash", "sh"):
        keys.write_text("OPENAI_API_KEY='unfinished\n")
        done = subprocess.run([shell, "-c", probe], check=False, capture_output=True)
        assert done.returncode != 0 and not keys.exists() and not (tmp_path / "seen").exists(), shell
    # Nothing runs without the keys that were to come, in either shell. The file is taken away, not made
    # unreadable: the image's tests run as root, which reads a file whatever its mode.
    for shell in ("bash", "sh"):
        assert not keys.exists()
        done = subprocess.run([shell, "-c", probe], check=False, capture_output=True)
        assert done.returncode == 1 and not (tmp_path / "seen").exists(), shell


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
    script = commands.run_script("H", options="--memory own; cp /task/tests/rubrics.yaml /logs/artifacts/ #")
    line = next(line for line in script.splitlines() if line.startswith("pale-run run"))
    assert line.endswith("--memory 'own;' cp /task/tests/rubrics.yaml /logs/artifacts/ '#'")
    assert shlex.split(line)[-5:] == ["own;", "cp", "/task/tests/rubrics.yaml", "/logs/artifacts/", "#"]
