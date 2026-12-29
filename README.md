# PALE-Infra 🧭

[![version 0.3.5](https://img.shields.io/badge/version-0.3.5-brightgreen)](CHANGELOG.md) [![LifePack 1.0](https://img.shields.io/badge/tasks-LifePack%201.0-blue)](docs/lifepack.md)

The infrastructure of [Personal Agents' Last Exam](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam) (PALE). It runs a personal-agent task over days of simulated time, plays the user, keeps the Apps on the task's clock, grades the run, and packs the task in LifePack, the project's delivery format.

One runner, two ways to run a task:

- **On your machine**, with no Docker: the runner by itself. This is how a task is written and an agent tried.
- **Through [Harbor](docs/harbor.md)**, for the record: Harbor is the shell and the runner is the engine inside it. Harbor builds the task's image, starts the agent and runs the verifier; the runner plays the sessions, the simulated user and the Apps, and writes the record. The agent under test can be one of Harbor's own.

## 🚀 Five minutes to a first run

You need Python 3.10 or later, Node.js 18 or later, and git.

```sh
./setup.sh                               # the Python environment, the pinned public runtime, a check of the sample tasks
runner/pale-run validate tasks/shed      # no model, no key: the task's solutions replayed on the real Apps and graded
```

Now with a model as the agent. Keys are read from the environment, and from nowhere else.

```sh
export OPENAI_API_KEY=...
export OPENAI_BASE_URL=https://your-server/v1    # a relay or a server of your own; leave it out for OpenAI itself
runner/pale-run run tasks/shed --agent openai-tools:<model> --out runs/shed-1
runner/pale-run report runs/shed-1 --markdown --brief      # the whole run, written to be read
runner/pale-run report runs/shed-1 --html > shed-1.html     # the same run as a page that plays it, step by step
```

A key goes with its server: a relay's key needs the relay's address beside it, and the run says which address it uses. That is a whole run: two sessions a day apart, another person who answers the agent after a while, a user who answers by the task's rules, and a grade. `runner/pale-run verify runs/shed-1` checks the record against the Apps' own audit. A turn the model's server did not answer is a fault of the run, said as such and never scored as the agent's.

| To have | Write |
| :--- | :--- |
| Any model behind the OpenAI API, a relay, or a server of your own | `--agent openai-tools:<model>` |
| Claude through a signed-in Claude Code program, with no key | `--agent claude-code:<model>` |
| A model as the user too, in place of the task's rules | add `--user PROVIDER:<model>` |
| A whole personal agent with its own memory | `--agent nanobot:<model> --memory own` ([baselines/](baselines/README.md)) |
| An agent Harbor has: Hermes Agent, Claude Code, OpenClaw, mini-swe-agent, ... | through Harbor, on a machine with Docker: `--ak harness=harbor:<name>` ([docs/harbor.md](docs/harbor.md)) |
| Your own agent | `--agent exec:<command>` ([docs/agent-interface.md](docs/agent-interface.md)) |

`runner/pale-run run --help` lists every name and the variable its key is read from; `user-sim/pale-user model-check --model PROVIDER:<model>` tries a key with one small request.

## 🧭 Find your way

### ✍️ You write tasks

A task is a folder: who the person is, what happens over the days, what each App holds at the start, and how a run is scored. You start from one that already runs and change one part at a time; every check takes seconds and needs no model.

The whole way, from nothing to what the project asks you to hand in:

```sh
./setup.sh                                                   # once: Python, the pinned public runtime

# 1. A task to start from. Either a new one that runs as it stands ...
runner/pale-run new tasks/<name>
#    ... or the one you wrote for the project's harbor-steps adapter, written out for this runner
runner/pale-run adopt <package>/tasks/<task-id> --out tasks/<name>

# 2. After each part you change: every check, and which file to fix. No model, seconds.
runner/pale-run check tasks/<name> --all

# 3. A run with a model, and the run as a page to read. The key and its server come from the environment.
export OPENAI_API_KEY=...   OPENAI_BASE_URL=https://your-server/v1
runner/pale-run run tasks/<name> --agent openai-tools:<model> --out runs/<name>-1
runner/pale-run report runs/<name>-1 --html > <name>-1.html

# 4. What the project's rules ask for, with one model of its roster: the unhinted rollouts, the hinted
#    run of the same model, the comparison with the thresholds, and the runs as the package's evidence.
runner/pale-run handin <package>/tasks/<name> --agent openai-tools:<model> --runs 5 --out runs/<name>-handin

# 5. The run through Harbor, on a machine with Docker.
TASK=tasks/<name> MODEL=<model> docker/harbor-check.sh
```

Each step says what it found and what to do next. A server that refuses the key or has no credit left stops step 3 or 4 at the first turn, and says so. Checked with models of three families (Claude, GPT, Gemini), locally and, for step 5, with one of them through Harbor ([STATUS.md](STATUS.md)).

| In your proposal | In the task's folder |
| :--- | :--- |
| The persona, and what the user knows, allows and objects to | `context/user/` |
| The story over time: sessions, what arrives between them, who answers the agent | `instruction.md`, `context/timeline.yaml` |
| The records each App starts with | `environment/workspace/<app>/`: the App's own `seed.json`, `binding.json`, `policies.json` |
| The rubric: forbidden and expected items | `tests/rubrics.yaml`, with a check for each item in `tests/test_outcomes.py` |
| The hint; the reference solution, accepted alternatives and controls | `tests/hints.md`, `solution/` |

[docs/first-task.md](docs/first-task.md) takes you through each part.

The user answers by the rules you wrote, the same way every time, unless you name a model for them (`--user`). A model as the user speaks as a person would within those rules: what must never be said, and when the user stays silent, is yours to write down ([docs/task-user.md](docs/task-user.md)).

**You already have a package in the form of the project's LifePack example.** One command writes it out as a task this runner runs, and says what it could not carry over ([docs/adopt.md](docs/adopt.md)):

```sh
runner/pale-run adopt <package>/tasks/<task-id> --out tasks/<name>
```

Most of the package is read here as it is, and [demo/offer-start-date](demo/offer-start-date/README.md) is that example itself, put together by hand and run here from start to end by one script:

- `environment/workspace/` and `context/permissions.yaml` load unchanged: an App's folder is the App's own task data, the same files the environment's Apps ship.
- Your verifier grades runs made here, in whatever language it is written: `pale-run state <run> --out state.json` writes where a run ended (every App's last state and what was said) as one file for it to read ([docs/records.md](docs/records.md)).
- To add: the user's files for a simulated user, the timeline in this runner's form, and the reference as a list of calls ([docs/task-format.md](docs/task-format.md)).

**What the project asks you to hand in, and the command that makes it.**

One command makes most of it, for one model: `pale-run handin <task> --agent NAME:MODEL --runs 5 --out <dir>` runs the task's own checks, the unhinted rollouts, the hinted run of the same model, compares them with the project's thresholds, and, for a task in a package, adds every run to the package's evidence. Each step is one of the commands below and can be run by itself.

| The project asks for | Command |
| :--- | :--- |
| The reference passes, doing nothing fails, wrong and partial ways are scored as you say | `pale-run validate` |
| Runs of one model of the project's roster without the hint, five recommended | `pale-run batch <task> --agent ... --runs 5` |
| A hinted run with every point | `pale-run run <task> --hint ...` |
| No pass and a mean score under the threshold, and the hinted run at 100%, for that same model | `pale-run qualify <batch>` |
| The history's distinct dates | `pale-run lifepack coverage <task>` |
| The package, its file hashes and its run evidence | `pale-run lifepack pack`, `manifest`, `evidence`, `check` |
| The run through Harbor, with the answers kept from the agent | `TASK=tasks/<name> docker/harbor-check.sh` ([docs/harbor.md](docs/harbor.md)) |

Tasks are proposed and handed in at the [project's repository](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam).

### 🤖 You bring an agent

Any harness can be the agent under test. It runs as a program, once per turn: it reads one JSON turn, reaches the task's tools through MCP, and answers with one JSON line ([docs/agent-interface.md](docs/agent-interface.md)). It sees the task's tools and nothing else of the task. The working harnesses in [baselines/](baselines/README.md) are there to copy from:

- a loop around a model's API, the OpenAI API's own tool calling: the bare baseline;
- a whole personal agent as its project ships it, nanobot, with its own memory.

An agent that Harbor already has needs no harness: through Harbor it is named (`--ak harness=harbor:<name>`), and Harbor's own class installs and starts it, beside the harnesses of this repository ([docs/harbor.md](docs/harbor.md)). Hermes Agent, Claude Code and mini-swe-agent have each run a whole task this way; Harbor's other agents that take MCP servers, OpenClaw among them, are named the same way and have not been run yet. The user, the Apps, the record and the way an agent speaks to the user are the same for all of them: the text that ends a turn is the agent's reply to the user.

`--memory` chooses what an agent is shown of earlier sessions: everything (the default, for every agent), nothing, retrieval, a memory system from the literature, or its own ([docs/memory.md](docs/memory.md)).

### 🧩 You build an App

Apps are built and verified in the [project's repository](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/blob/main/docs/app-contribution.md). The runner starts whatever Apps a runtime lists in its registry, and gives each App its own task data, untouched. To try your App in a task, point `--runtime` at a runtime checkout that holds it ([runner/README.md](runner/README.md)).

How a task meets its Apps:

- **The Apps come from a checkout of the project's repository**, not from this one. `setup.sh` fetches it at the commit named in `runner/runtime.lock.json`; today that is the seven personal Apps (Mail, Calendar, Messages, Notes, Tasks, Contacts, Files), the same versions as on the project's `main`.
- **A task names its Apps** in `environment/workspace/meta.json`, and gives each a folder with the App's own task data. The runner looks the Apps up in the checkout's registries (`examples/registry.json`, then `apps.registry.json`: the first that lists every App of the task), starts each through Core, loads the data, and offers the agent the tools the task's policies allow. It knows no App by name.
- **An App that is newer than the pinned commit, or still in a pull request there:** point the runner at a checkout that has it, with `--runtime <checkout>` (or `PALE_RUNTIME`), and at its registry with `--registry <file>` when the App is listed in a registry of its own. The run's record names the commit it ran on, and says when it is not the pinned one. The runner as it is has been run on the project's `main` of 2026-12-06 this way; no App beyond the seven has been run here yet.
- **An App worked through its screen:** `screen` in the timeline gives the agent a window on an App's own page, with a pointer and keys ([docs/screen.md](docs/screen.md)). It needs a Chromium on the machine.
- **Not here:** an App the task ships itself, and several accounts of one App in a task. These wait for a decision of the environment and infrastructure leads ([docs/capabilities.md](docs/capabilities.md)).

### 🐳 You run it for the record

A run for the record goes through Harbor, on a machine with Docker and Harbor 0.27.0 ([docs/harbor.md](docs/harbor.md)):

```sh
docker build -f docker/Dockerfile -t pale-world .                 # the world image, once per checkout
harbor run -p tasks/shed -a oracle -y                              # the reference solution: reward 1
PYTHONPATH=harbor-agent harbor run -p tasks/shed -m <model> \
  -a pale_harbor.agent:PaleAgent --ak harness=<agent> -y           # an agent under test
```

| In the last command | What it says |
| :--- | :--- |
| `-a pale_harbor.agent:PaleAgent` | The same in every run: PALE's layer for Harbor, which starts the runner in the task's image and has the agent take its turns |
| `--ak harness=<agent>` | The agent under test: `harbor:<name>` for one of Harbor's own (`harbor:hermes`, `harbor:claude-code`, `harbor:mini-swe-agent`), or a harness of this repository (`openai-tools`, the default; `nanobot`) |
| `-m <model>` | The model as that agent takes it: `openai/<model>` or `anthropic/<model>` for an agent of Harbor's, the bare name for a harness of this repository |

- **The agent cannot read the task.** It runs as a user of its own, and reaches the Apps only through the runner.
- **An agent can be in the image.** Hermes Agent is put there when the world image is built (`--build-arg HARBOR_AGENTS=hermes`), at a version named by its commit; Harbor installs the others itself.
- **In one go, or a session a step.** `pale-run lifepack steps <task> <folder>` writes the same task with a Harbor step for each of its sessions; the runner plays the whole task either way.
- **One command checks a checkout** ([docker/README.md](docker/README.md)): `docker/check.sh` covers the test suites, offline validation and isolated runs; `docker/harbor-check.sh` runs a task through Harbor and, with `HARBOR_AGENTS="hermes claude-code"`, with these agents of Harbor's own, both ways.

## ✨ What it does

- 🗓️ **Tasks over days of simulated time.** Several sessions share one timeline. A session is opened by the user, by a schedule, by an event, or by the agent itself through a wake-up it set. Tasks can also let agents [manage timers or subscribe to App activity](docs/task-world.md). The Apps of the project's public runtime (Mail, Calendar, Messages, Notes, Tasks, Contacts, Files) keep the task's clock.
- 🙋 **A simulated user.** A model plays the person in the author's scenario, and code holds every message to the script:
  - what they know, and tell only when asked;
  - what they allow, and what they object to;
  - how they write;
  - what they remember of earlier sessions.
- 🌍 **A world that answers.**
  - Other people reply to the agent, over several turns.
  - Events happen only if, or unless, the agent did something, or follow from what an App holds by then.
  - The user can interrupt the agent at work.
  - What the agent did can change a later session, or end the task early.
- 🤖 **Any agent under test.**
  - A model with the runner's own loop, or any harness run as a program: it reaches the task's tools through MCP, and nothing else of the task.
  - A whole personal agent as its project ships it, nanobot, with its own memory; and, through Harbor, the agents Harbor has itself (Hermes Agent, Claude Code, mini-swe-agent, ...).
  - What an agent keeps between sessions is chosen for the run: everything, nothing, retrieval, a memory system from the literature, or the agent's own.
- 🧪 **Grading you can check.**
  - Forbidden and expected items are checked in code or by a judge model.
  - Reference solutions and controls are replayed on the real Apps.
  - Every record is checked against the Apps' own audit.
- 📦 **Delivery in LifePack, runs in Harbor.**
  - Tasks are packed and checked in LifePack 1.0, with the evidence of their runs.
  - In [Harbor](docs/harbor.md), Harbor is the shell and the runner the engine inside it: the agent under test, one of Harbor's own or a harness of this repository, cannot read the task, and a task runs in one go or a session a step.

## 📚 Documentation

| Page | What it covers |
| :--- | :--- |
| [concepts.md](docs/concepts.md) | The parts and the words, on one page |
| [capabilities.md](docs/capabilities.md) | What a task can ask of the platform, need by need, and what is not here |
| [task-format.md](docs/task-format.md) | Every file of a task, and where each is described |
| [running.md](docs/running.md), [grading.md](docs/grading.md) | Runs, batches and pass^k; rubrics, judges, solutions and thresholds |
| [agent-interface.md](docs/agent-interface.md), [memory.md](docs/memory.md) | Plugging in an agent harness; what an agent keeps between sessions |
| [records.md](docs/records.md) | What a run leaves behind, and how it is checked |
| [lifepack.md](docs/lifepack.md), [harbor.md](docs/harbor.md) | Packages for delivery, and runs in Harbor |
| [faq.md](docs/faq.md) | What goes wrong most often |
| [STATUS.md](STATUS.md) | What exists, how each part was checked, and what waits for a decision |

All pages are listed in the [documentation index](docs/README.md). What changed from one version to the next is in the [changelog](CHANGELOG.md); `pale-run --version` says which one you have.

## 🗺️ How it fits together

```mermaid
flowchart LR
    task["📦 Task (LifePack)<br/>timeline · user · Apps · rubric"]
    runner["🏃 Runner<br/>sessions · clock · record"]
    user["🙋 Simulated user<br/>model + code checks"]
    apps[("🗂️ Core + Apps<br/>the public runtime")]
    agent["🤖 Agent under test<br/>model + harness + memory"]
    grade["🧪 Grading<br/>checks · judge"]
    task --> runner
    runner <-->|turns| agent
    agent -->|tool calls, through the runner| apps
    runner <-->|messages| user
    user -.->|sees its own Apps| apps
    runner -->|record| grade
    grade -->|grade.json · reward.json| out["score"]
```

The runner holds the timeline:
- it opens each session;
- it moves every App's clock, and applies what is due;
- it passes the agent's tool calls to the Apps, and records each one.

The agent is given neither the user's private facts nor the rubric. More in [docs/concepts.md](docs/concepts.md).

Through Harbor the same parts are inside Harbor's environment, and Harbor does what it does for any task ([docs/harbor.md](docs/harbor.md)):

```mermaid
flowchart LR
    subgraph harbor["⚓ Harbor: the task's image · the steps · the reward"]
        layer["🧩 PALE's layer<br/>harbor-agent/"]
        runner["🏃 Runner<br/>sessions · user · Apps · record"]
        agent["🤖 Agent under test<br/>Harbor's own, or a harness here"]
        verifier["🧪 Verifier<br/>tests/test.sh"]
        layer -->|starts once, asks session by session| runner
        layer -->|one call a turn, for an agent of Harbor's| agent
        agent <-->|tools through MCP · the text that ends a turn| runner
        runner -->|record| verifier
    end
    verifier --> reward["reward.json"]
```

There the agent also runs as a user who cannot read the task's files.

## 🧰 Commands

| `runner/pale-run` | What it does |
| :--- | :--- |
| `new` | a new task from the template, in LifePack |
| `check` | load a task into the Apps and walk its timeline, with no agent (`--all`: every check of the task) |
| `validate` | replay the solutions and controls, and grade them |
| `replay` | replay one solution |
| `run` | run a task with a model or a harness as the agent (`--memory`: what it keeps between sessions) |
| `batch`, `summary` | many tasks × agents × runs, and their summary (pass rate, score, pass^k) |
| `qualify` | compare batches with the project's difficulty thresholds |
| `grade` | grade a run (`--judge` for a judge model, `--reward` for Harbor) |
| `diff` | what a run changed beyond another run of the task |
| `judge sheet`, `judge agreement` | measure the judge against people |
| `report`, `verify`, `export`, `state` | read a run (`--markdown`: as a document; `--html`: as a page that plays it), check it against the Apps' audit, write rollouts, write where it ended for a verifier of the task's own |
| `lifepack pack`, `manifest`, `evidence`, `check` | make and check task packages |
| `lifepack coverage` | count a task's history: its distinct dates before the first session, by source |

| `user-sim/pale-user` | What it does |
| :--- | :--- |
| `check`, `selftest` | the user's files are valid, and pass the author's own cases |
| `chat`, `turn`, `scenario` | talk to the user; one turn; what the model playing the user is told |
| `trial`, `replay`, `review` | a model plays the assistant; a fixed agent side; a review of the user's turns |
| `asked`, `realism`, `sheet` | how the agent's messages are read for questions; the user against real users' messages; a blind sheet for people |
| `model-check` | one small request to the chosen model |

Add `--help` after any command to see its options.

## 📁 What is where

| Path | What it is |
| :--- | :--- |
| [tasks/](tasks/) | Sample tasks in LifePack, each with a rubric, a hint, a reference solution, an accepted other approach and a control. None of them is an accepted PALE task. <ul><li>`reschedule`: Mail and Calendar</li><li>`dinner`: Messages, Notes, Tasks and Contacts</li><li>`shed`: Messages, with a reply that comes while the agent waits and a conversation from before the task</li><li>`boiler`: Mail and Calendar, a task about proactivity: something nobody mentions, mail that arrives while the user is away of which one warrants a message and one does not, and a timer the agent sets itself and cancels ([docs/proactive.md](docs/proactive.md))</li><li>`flight`: the infrastructure in one run with only the user and the agent talking. Mail and Calendar, a conversation from before the task, an airline's notices that arrive between three sessions, and a last session that a notice opens while the user is away</li></ul> |
| [user-sim/examples/user-side/](user-sim/examples/user-side/) | `family-dinner`: a sample with the user's side only, which the simulated user plays and the runner cannot run. |
| [runner/](runner/) | The runner: the timeline, the Apps, the agent, the record, grading, batches and packages. |
| [user-sim/](user-sim/) | The simulated user. |
| [baselines/](baselines/) | Agent harnesses that run as the agent under test through `--agent exec:`, for the agents Harbor has none of: a loop around a model's API, and a whole personal agent (nanobot). |
| [harbor-agent/](harbor-agent/) | The runner in Harbor: it plays the task in Harbor's environment, with an agent of Harbor's own or a harness of this repository under test. |
| [docker/](docker/) | The world image, a harness in a container of its own, and the two container checks. |
| [docs/](docs/) | How tasks are written and runs are made. |
| [demo/offer-start-date/](demo/offer-start-date/README.md) | The project's own LifePack example run here: its data and its verifier as they are, and the files this runner needs beside them. |
| [fixtures/](fixtures/) | The sample tasks in the draft layout, for the tests. |
| [runner/examples/runs/reschedule/](runner/examples/runs/reschedule/) | The record of one run with models in every role. |
| [setup.sh](setup.sh), [tools/check_refs.py](tools/check_refs.py) | Prepare a checkout; check that every reference in the documents exists. |

## 📈 Progress

Everything above is built and covered by tests; [STATUS.md](STATUS.md) says how each part was checked, and what waits for a decision by the project. Not built, or not yet shown:

- another person played by a model; a start from a saved state (needs a restore in Core); the user acting in their Apps (Core has no identity for the user yet);
- the judge model chosen, and its error rate known; how human the user reads, tested with people;
- the model's reasoning in the record;
- Harbor's agents beyond Hermes Agent, Claude Code and mini-swe-agent, run in a container;
- a first accepted PALE task run from package to score.

## 💬 Issues and pull requests

Use the [issue templates](.github/ISSUE_TEMPLATE/) to report a bug, or a part of a task the format cannot express. A pull request says what it changes, how it was checked, and which documents it changed with it; the [template](.github/pull_request_template.md) lists these.
