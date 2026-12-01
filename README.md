# PALE-Infra 🧭

[![LifePack 1.0](https://img.shields.io/badge/tasks-LifePack%201.0-blue)](docs/lifepack.md)

The infrastructure of [Personal Agents' Last Exam](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam) (PALE). It runs a personal-agent task over days of simulated time, plays the user, keeps the Apps on the task's clock, grades the run, and packs the task in LifePack, the project's delivery format.

## ✨ What it does

- 🗓️ **Tasks over days of simulated time.** Several sessions share one timeline. A session is opened by the user, by a schedule, by an event, or by the agent itself through a wake-up it set. The Apps of the project's public runtime (Mail, Calendar, Messages, Notes, Tasks, Contacts, Files) keep the task's clock.
- 🙋 **A simulated user.** A model plays the person in the author's scenario, and code holds every message to the script:
  - what they know, and tell only when asked;
  - what they allow, and what they object to;
  - how they write;
  - what they remember of earlier sessions.
- 🌍 **A world that answers.**
  - Other people reply to the agent, over several turns.
  - Events happen only if, or unless, the agent did something.
  - The user can interrupt the agent at work.
  - What the agent did can change a later session, or end the task early.
- 🤖 **Any agent under test.**
  - A model with the runner's own loop, or any harness run as a program: it reaches the task's tools through MCP, and nothing else of the task.
  - Whole personal agents as their projects ship them: nanobot and Hermes Agent are plugged in, each with its own memory.
  - What an agent keeps between sessions is chosen for the run: everything, nothing, retrieval, a memory system from the literature, or the agent's own.
- 🧪 **Grading you can check.**
  - Forbidden and expected items are checked in code or by a judge model.
  - Reference solutions and controls are replayed on the real Apps.
  - Every record is checked against the Apps' own audit.
- 📦 **Delivery in LifePack, runs in Harbor.**
  - Tasks are packed and checked in LifePack 1.0, with the evidence of their runs.
  - In [Harbor](docs/harbor.md), the runner is the agent, and the harness under test cannot read the task.

## 🚀 Quick start

You need Python 3.10 or later, Node.js 18 or later, and git.

```sh
./setup.sh    # the Python environment, the pinned public runtime, and a check of the sample tasks
```

**👀 See it work, with no model and no key.**

```sh
runner/pale-run validate tasks/shed               # replay the task's solutions on the real Apps and grade them
user-sim/pale-user chat tasks/shed -s session-1   # play the agent yourself, against the simulated user
```

**✍️ Write a task.** Start from a template that already runs, then make it yours one part at a time, and check after each part.

```sh
runner/pale-run new tasks/<name>
user-sim/pale-user check tasks/<name> && user-sim/pale-user selftest tasks/<name>   # the user's side
runner/pale-run check tasks/<name>      # the Apps and the timeline
runner/pale-run validate tasks/<name>   # the rubric against the solutions
runner/pale-run check tasks/<name> --all   # all four at once, and which files to fix
```

[docs/first-task.md](docs/first-task.md) goes from there to runs with models and a LifePack package. Tasks are proposed and handed in at the [project's repository](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam).

**🤖 Run models, or plug in your own agent.** Keys are read from the environment.

```sh
runner/pale-run run tasks/shed --agent PROVIDER:MODEL --user PROVIDER:MODEL --out runs/shed-1
runner/pale-run report runs/shed-1 --markdown --brief   # the whole run, written to be read
```

Any harness can be the agent under test. It runs as a program, once per turn: it reads one JSON turn, reaches the task's tools through MCP, and answers with one JSON line (`--agent exec:<command>`). See [docs/agent-interface.md](docs/agent-interface.md) and the working harnesses in [baselines/](baselines/README.md):
- two loops around a model's API (the Claude Agent SDK, and the OpenAI API's tool calling);
- two whole personal agents, nanobot and Hermes Agent, each with its own memory (`--memory own`).

`--memory` chooses what an agent is shown of earlier sessions ([docs/memory.md](docs/memory.md)).

**🧩 Build an App.** Apps are built and verified in the [project's repository](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/blob/main/docs/app-contribution.md). The runner starts whatever Apps a runtime lists in its registry. To try your App in a task, point `--runtime` at a runtime checkout that holds it ([runner/README.md](runner/README.md)).

**🐳 Containers and Harbor.** Each of these checks a checkout with one command, on a machine with Docker ([docker/README.md](docker/README.md), [docs/harbor.md](docs/harbor.md)):
- `docker/check.sh` covers the test suites, offline validation and isolated runs;
- `docker/harbor-check.sh` runs a task through Harbor; with `AGENTS="nanobot hermes-agent"`, also with these agents installed in the image.

## 📚 Documentation

| Page | What it covers |
| :--- | :--- |
| [concepts.md](docs/concepts.md) | The parts and the words, on one page |
| [task-format.md](docs/task-format.md) | Every file of a task, and where each is described |
| [running.md](docs/running.md), [grading.md](docs/grading.md) | Runs, batches and pass^k; rubrics, judges, solutions and thresholds |
| [agent-interface.md](docs/agent-interface.md), [memory.md](docs/memory.md) | Plugging in an agent harness; what an agent keeps between sessions |
| [records.md](docs/records.md) | What a run leaves behind, and how it is checked |
| [lifepack.md](docs/lifepack.md), [harbor.md](docs/harbor.md) | Packages for delivery, and runs in Harbor |
| [faq.md](docs/faq.md) | What goes wrong most often |
| [STATUS.md](STATUS.md) | What exists, how each part was checked, and what waits for a decision |

All pages are listed in the [documentation index](docs/README.md).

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

The agent is given neither the user's private facts nor the rubric. In a task's image, the harness also runs as a user who cannot read the task's files ([docs/harbor.md](docs/harbor.md)). More in [docs/concepts.md](docs/concepts.md).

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
| `report`, `verify`, `export`, `state` | read a run (`--markdown`: as a document), check it against the Apps' audit, write rollouts, write where it ended for a verifier of the task's own |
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
| [tasks/](tasks/) | Sample tasks in LifePack, each with a rubric, a hint, a reference solution, an accepted other approach and a control. None of them is an accepted PALE task. <ul><li>`reschedule`: Mail and Calendar</li><li>`dinner`: Messages, Notes, Tasks and Contacts</li><li>`shed`: Messages, with a reply that comes while the agent waits and a conversation from before the task</li></ul> |
| [user-sim/examples/user-side/](user-sim/examples/user-side/) | `family-dinner`: a sample with the user's side only, which the simulated user plays and the runner cannot run. |
| [runner/](runner/) | The runner: the timeline, the Apps, the agent, the record, grading, batches and packages. |
| [user-sim/](user-sim/) | The simulated user. |
| [baselines/](baselines/) | Agent harnesses that run as the agent under test through `--agent exec:`: two loops around a model's API, and two whole personal agents (nanobot, Hermes Agent). |
| [harbor-agent/](harbor-agent/) | The runner as an agent of Harbor. |
| [docker/](docker/) | The world image, a harness in a container of its own, and the two container checks. |
| [docs/](docs/) | How tasks are written and runs are made. |
| [fixtures/](fixtures/) | The sample tasks in the draft layout, for the tests. |
| [runner/examples/runs/reschedule/](runner/examples/runs/reschedule/) | The record of one run with models in every role. |
| [setup.sh](setup.sh), [tools/check_refs.py](tools/check_refs.py) | Prepare a checkout; check that every reference in the documents exists. |

## 📈 Progress

`[x]` means built and covered by tests; "first version" means it works within the limits its documents state. `[ ]` means not built, or not yet shown. [STATUS.md](STATUS.md) says how each was checked.

**Runner**
- [x] Multi-session tasks on the public runtime: the timeline, the clocks, and a whole record of the run
- [x] Conversations from before the task, which both sides start with
- [x] Events that depend on what the agent did, and scripted replies of other people over several turns (first version)
- [x] Time passing inside a session; wake-ups the agent sets itself; a line the user writes while the agent works (first version)
- [x] A later session's opening or the user's goal, and an early end, decided by what the agent did (first version)
- [x] Calls to the Apps that fail on purpose, chosen by the seed, to test robustness to an unreliable service
- [ ] Another person played by a model
- [ ] A start from a saved state (needs a restore in Core)

**Agent under test**
- [x] A reference harness: native tool calling for Claude models, and a step-by-step loop for any model
- [x] Any harness plugged in as a program: tools through MCP, one JSON turn in and one out (`--agent exec:`); baselines with the Claude Agent SDK and with the OpenAI API's tool calling
- [x] Memory between sessions, and a budget for a run. Memory baselines: full context, transcripts, none, FIFO, RAG, Mem0, A-Mem, LightMem without its sensory module, and the agent's own
- [x] Runs with Claude, GPT, Gemini and DeepSeek models: twelve models, a few runs per task (first runs)
- [x] Whole personal agents plugged in as they ship, with their own memory (`--memory own`): nanobot and Hermes Agent, also through Harbor in a task's image (first runs)
- [ ] Advanced harness methods plugged in for comparison

**Simulated user**
- [x] A model plays the user, and code checks every message before it is sent
- [x] Memory across sessions; a memory that fades with simulated time (off by default); what the user does when asked again
- [x] The user sees their own Apps; reply delays; approvals given for some sessions and withdrawn in later ones
- [x] How much the agent asks of the user, asks again what it was already told, and contacts them on its own, counted in every run; a user who runs out of patience with it
- [x] The user's messages compared with real users' messages, on the surface (a first measurement)
- [ ] The user acting in their Apps (Core has no identity for the user yet)
- [ ] How human the user reads, tested with people

**Grading**
- [x] Rubrics checked by code and by a judge model; several votes, or a panel of judge models
- [x] Reference solutions, accepted alternatives and controls, replayed on the real Apps
- [x] The project's difficulty thresholds; how steady an agent is (pass^k); what a run changed beyond the reference
- [ ] The judge model chosen, and its error rate known (a blind sheet for people is ready)

**Packages and runs**
- [x] Tasks in LifePack 1.0: read, packed, checked, given their evidence, and rewarded as Harbor reads it (first version)
- [x] A run's record checked against Core's own audit; rollouts for analysis and training; a run written as a document to read
- [x] Batches, resume, and tests on every push
- [x] Runs through Harbor that keep the answers from the agent: the runner as Harbor's agent, and each task's environment definition, run with Harbor 0.27.0 and Docker
- [ ] The model's reasoning in the record
- [ ] A first accepted PALE task run from package to score

## 💬 Issues and pull requests

Use the [issue templates](.github/ISSUE_TEMPLATE/) to report a bug, or a part of a task the format cannot express. A pull request says what it changes, how it was checked, and which documents it changed with it; the [template](.github/pull_request_template.md) lists these.
