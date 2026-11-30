# Running a task through Harbor

LifePack delivers a task as a Harbor task, and a delivery demonstrates "the claimed Harbor integration, not only a custom offline replay" ([the specification](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/blob/main/docs/lifepack-task-format.md), "Final delivery checks"). This page says how a task of this repository runs in [Harbor](https://github.com/laude-institute/harbor), read at version 0.27.0 (its source, 2026-11-25).

## The design

Harbor runs one agent once against an instruction, in a container built from the task's `environment/`, and then a verifier. Its own simulated user does not take multi-step tasks, and a fixed list of steps cannot hold sessions the agent opens itself. So the runner keeps the sessions, and Harbor runs the runner:

```
Harbor: builds the task's image, runs the agent, then the verifier, and keeps the reward
 └─ the agent = PALE's runner (harbor-agent/), as root in the task's image
      ├─ the timeline, every session, the simulated user, the Apps (Core over stdio, no port)
      └─ the harness under test, started once per turn as the user pale-agent:
           it reaches the Apps only through the turn's MCP server, and cannot read the task
 └─ the verifier: tests/test.sh grades the runner's record → reward.json
```

| Part | What it is |
| :--- | :--- |
| `environment/Dockerfile` | The world image (`docker/Dockerfile`) with the task copied to `/task` and made root's alone by `docker/harbor-task.sh`. `tests/` and `solution/` are not copied: Harbor brings them to `/tests` for the verifier and to `/solution` for its oracle, and `/task/tests` and `/task/solution` point there. |
| `environment/docker-compose.yaml` | Makes the task's directory the build context, so that the Dockerfile can copy `context/` (Harbor's default context is `environment/` alone). |
| `task.toml`, `[verifier.env]` and `[solution.env]` | Where the task and the record are: `PALE_TASK=/task`, and `/logs/agent/pale` for the record, which the oracle's `solve.sh` and the agent write and `test.sh` grades. |
| `harbor-agent/pale_harbor/agent.py` | `PaleAgent`, a Harbor agent: `run()` starts `pale-run run /task` as root, with the harness as the user `pale-agent`. |

What keeps the harness from the task, its record and its grade:

- The runner writes everything with umask 077 and gives the harness only its turn's files (`PALE_TURN_OWNER`, [agent-interface.md](agent-interface.md)), so the harness's user cannot read `/task`, the record or the Apps' state. The samples, the template of `pale-run new`, the tests and the history of this repository in the image are root's alone as well.
- Harbor makes `/logs/agent` and `/logs/verifier` writable by every user when the environment starts. The run makes them root's again before anything else, so the harness cannot move the record or put a reward of its own where the verifier writes.
- After every turn, and once more when the runner has ended, every process of the harness's user is ended: a process the harness left behind cannot outlive its turn, nor reach the verifier's phase, when `/tests` is in the container. When Harbor cancels the agent (its timeout), every process in the container but the first is ended before the verifier runs.

This is LifePack's "process boundaries" ("Who can read what"). It needs no Docker socket and no second container, so it works with any environment Harbor can build from a Dockerfile. The harness is given the runner's environment, keys included: those of the simulated user's and the judge's models as well as its own.

`lifepack pack` writes these files into every task with Apps that it packs, and the `[verifier]` and `[solution]` tables when the draft has neither; a draft that has one without these settings is refused, and `lifepack check` names a task that lacks them. The samples in [tasks/](../tasks/) and the template of `pale-run new` have them. They are the same in every task; leave them as they are.

A task whose rubric has items a judge decides is graded by the verifier with `PALE_JUDGE` (`PROVIDER:MODEL`) and the judge's key, which `[verifier.env]` takes from Harbor's environment:

```toml
[verifier]
env = { PALE_TASK = "/task", PALE_RUN_DIR = "/logs/agent/pale", PALE_JUDGE = "${PALE_JUDGE:-}", OPENAI_API_KEY = "${OPENAI_API_KEY:-}" }
```

Without a judge such a run is not graded, and gets no reward.

## Running it

On a machine with Docker, with Harbor installed (Python 3.12 or later: `pip install harbor==0.27.0`), from the top of a checkout:

```sh
docker build -f docker/Dockerfile -t pale-world .                 # the world image, once per checkout
harbor run -p tasks/shed -a oracle -y                              # the reference: reward {"score": 1.0, "pass": 1}
PYTHONPATH=harbor-agent harbor run -p tasks/shed \
  -a pale_harbor.agent:PaleAgent -m gpt-4.1 -y                     # a model through the OpenAI baseline harness
```

The agent's options are given with `--ak NAME=VALUE`:

| Option | What it does |
| :--- | :--- |
| `harness` | A harness of this repository by name: `openai-tools` (the default), or a whole agent the image was built with, `nanobot` or `hermes-agent` (below). `-m` is the model's name as its API takes it (`gpt-4.1`, not `openai/gpt-4.1`) |
| `harness_command` | Another harness, as a command run in the task's image; `{model}` is replaced by `-m` |
| `user` | The simulated user's model, `PROVIDER:MODEL`; without it the user is the rules-only user |
| `hint` | `true` for a hinted run: the hint is brought from the task's `tests/hints.md`, root's alone |
| `seed` | The runner's seed |
| `runner_options` | More of `pale-run run`'s options, as written (`--memory fifo`, `--tool-failures 0.1`) |

Keys come from Harbor's environment: `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `VOYAGE_API_KEY` and the simulated user's `PALE_USER_*`, when they are set. They are brought into the task's environment as a file only root can read, by Harbor's upload, and the run reads and removes it before anything else runs: passed as `exec` environment, they would be on the host's command line. Give them in the shell's environment, not with `--ae`: Harbor adds `--ae` values to every `exec` of the agent's phase, and so to the command line. The run's record is in the trial's `agent/pale/`, the runner's output in `agent/pale-run.txt`, and the grade in `verifier/`. Harbor's `AgentContext` gets the tokens of the agent's turns and how the run ended (`metadata.pale`). A run whose record cannot be graded (stopped, or not agreeing with Core's audit) gets no reward: a fault of the equipment, not a score.

`docker/harbor-check.sh` does all of this with one command and writes a report: it installs Harbor, builds the world image and the task's image, checks what the harness's user can do in it (read no file of the task, become no other user, change nothing of the runner, the task or the system, list no other turn, and still start a harness), runs the oracle, and, when `OPENAI_API_KEY` and `OPENAI_BASE_URL` are set, a run with `MODEL` (default `gpt-4.1`) whose record it verifies. Harbor's telemetry is off there (`HARBOR_TELEMETRY=0`).

## A whole agent as the harness

The whole agents of [baselines/](../baselines/README.md) (nanobot, Hermes Agent) are not in the world image unless it is built with them:

```sh
docker build -f docker/Dockerfile --build-arg AGENTS="nanobot hermes-agent" -t pale-world .
PYTHONPATH=harbor-agent harbor run -p tasks/shed -a pale_harbor.agent:PaleAgent -m gpt-4.1 \
  --ak harness=nanobot --ak "runner_options=--memory own" -y
```

`docker/agents.sh` installs each with its own `install.sh`, as the user the harness runs as (`pale-agent`) and in that user's home (`/home/pale-agent/agents/<name>`). An agent is that user's own program, and Hermes must be able to write where it is installed (it keeps its locks there); nothing of the runner, the task or the system becomes that user's, and the check of the task's image still holds it to that. With `--memory own` the agent's memory is in the run's folder, the harness user's for the run, and the runner puts it in the record ([agent-interface.md](agent-interface.md)). `AGENTS="nanobot hermes-agent" docker/harbor-check.sh` builds the image so and runs the task with each agent, with its own memory. It passed on a Linux server on 2026-11-30 (7 of 7): both agents installed in the image, each run graded and verified, its memory its own and its folder in the record.

## What has been checked, and what has not

Checked here, without Docker: Harbor 0.27.0 loads the samples (`Task`, `TaskConfig`) and constructs `PaleAgent` through its factory with its options; `run()` against a stand-in environment makes the calls described above; the oracle's `solve.sh` and the verifier's `test.sh`, on a copy of a task laid out as in its image (no `tests/` until the verifier), give the reward 1 and 1 (`runner/tests/test_harbor.py`); a harness given its turn's files with `PALE_TURN_OWNER` reaches the tools. An independent review read the design against Harbor's source. That the harness's user is really kept out is checked only where it can be: with root and a second user, in the image (`harbor-check.sh`, `task-image-isolation`).

On 2026-11-26 `docker/harbor-check.sh` ran it on a Linux server with Docker and Harbor 0.27.0 (task `shed`): the harness's user could read no file of the task; Harbor's oracle and `PaleAgent` with claude-haiku-4-5 each got the reward 1 and 1, the agent's record verified; the keys file was gone from the image while the runner ran, and 210 samples of the processes' arguments taken meanwhile held no key. Harbor's other agents (Claude Code, Codex and the rest) are not used: an agent under test is a harness of this repository's interface, so that every agent gets the same tools, user and record. Whether the project takes this as its way through Harbor is [STATUS.md](../STATUS.md), decision 17.
