# PALE-Infra 🧭

[![LifePack 1.0](https://img.shields.io/badge/tasks-LifePack%201.0-blue)](docs/lifepack.md)

The infrastructure of [Personal Agents' Last Exam](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam) (PALE): it runs a personal-agent task over days of simulated time, plays the user, keeps the Apps on the task's clock, grades the run, and packs tasks in LifePack, the project's delivery format.

## ✨ What it does

- 🗓️ **Tasks over days of simulated time.** Several sessions on one timeline, opened by the user, a schedule, an event, or the agent itself (a wake-up it set). The Apps of the project's public runtime (Mail, Calendar, Messages, Notes, Tasks, Contacts, Files) keep the task's clock.
- 🙋 **A simulated user.** A model plays the person from the author's scenario; code holds every message to the script: what they know and tell only when asked, what they allow, what they object to, how they write, what they remember of earlier sessions.
- 🌍 **A world that answers.** Other people reply to the agent, over several turns; events happen only if, or unless, the agent did something; the user can interrupt the agent at work; what the agent did can change a later session or end the task early.
- 🧪 **Grading you can check.** Forbidden and expected items, checked in code or by a judge model; reference solutions and controls replayed on the real Apps; every record checked against the Apps' own audit.
- 📦 **LifePack packages.** Tasks are read, packed, checked and given their run evidence in LifePack 1.0, and a run's grade is written as the reward Harbor reads.

## 🚀 Quick start

Needs Python 3.10 or later, Node.js 18 or later and git. No model and no key:

```sh
./setup.sh                                        # Python environment, the pinned runtime, a check of the samples
runner/pale-run check tasks/shed                  # a task loads into the real Apps and its timeline can be walked
runner/pale-run validate tasks/shed               # its rubric and its solutions agree
user-sim/pale-user chat tasks/shed -s session-1   # talk to the simulated user yourself, playing the agent
```

With a model (keys come from the environment; see [user-sim/README.md](user-sim/README.md)):

```sh
user-sim/pale-user model-check --model PROVIDER:MODEL
runner/pale-run run tasks/shed --agent PROVIDER:MODEL --user PROVIDER:MODEL --out runs/shed-1
runner/pale-run report runs/shed-1
```

## 🧑‍💻 Where to start

| I want to… | Start with |
| :--- | :--- |
| ✍️ write a task | [docs/first-task.md](docs/first-task.md): from `pale-run new` to a run with models and a package |
| 🧠 understand how it fits together | [docs/concepts.md](docs/concepts.md): the parts and the words, on one page |
| 🤖 plug in my own agent harness | [docs/agent-interface.md](docs/agent-interface.md), and the examples in [baselines/](baselines/) |
| 📊 run and compare models | [docs/running.md](docs/running.md) and [docs/grading.md](docs/grading.md) |
| 📦 hand in a task package | [docs/lifepack.md](docs/lifepack.md) |
| 🛠️ change the infrastructure | the [pull request template](.github/pull_request_template.md): what a change is checked with |
| ❓ fix something that does not work | [docs/faq.md](docs/faq.md) |

## 🗺️ How it fits together

```mermaid
flowchart LR
    task["📦 Task (LifePack)<br/>timeline · user · Apps · rubric"]
    runner["🏃 Runner<br/>sessions · clock · record"]
    user["🙋 Simulated user<br/>model + code checks"]
    apps[("🗂️ Core + Apps<br/>the public runtime")]
    agent["🤖 Agent under test<br/>model + harness"]
    grade["🧪 Grading<br/>checks · judge"]
    task --> runner
    runner <-->|turns| agent
    agent -->|tool calls, through the runner| apps
    runner <-->|messages| user
    user -.->|sees its own Apps| apps
    runner -->|record| grade
    grade -->|grade.json · reward.json| out["score"]
```

The runner holds the timeline: it opens each session, moves every App's clock, applies what is due, and passes the agent's tool calls to the Apps, recording each. The agent is given neither the user's private facts nor the rubric; keeping it from reading the task's files at all needs containers ([docs/lifepack.md](docs/lifepack.md), "Not done"). More in [docs/concepts.md](docs/concepts.md).

## 🧰 Commands

| `runner/pale-run` | What it does |
| :--- | :--- |
| `new` | a new task from the template, in LifePack |
| `check` | load a task into the Apps and walk its timeline, no agent |
| `validate` | replay the solutions and controls, and grade them |
| `replay` | replay one solution and grade it |
| `run` | run a task with a model as the agent |
| `batch`, `summary` | many tasks × agents × runs, and their summary (pass rate, score, pass^k) |
| `qualify` | compare batches with the project's difficulty thresholds |
| `grade` | grade a run (with `--judge`, and `--reward` for Harbor) |
| `diff` | what a run changed beyond another run of the task |
| `judge sheet`, `judge agreement` | measure the judge against people |
| `report`, `verify`, `export` | read a run, check it against the Apps' audit, write rollouts |
| `lifepack pack`, `manifest`, `evidence`, `check` | make and check task packages |

| `user-sim/pale-user` | What it does |
| :--- | :--- |
| `check`, `selftest` | the user's files are valid, and pass the author's own cases |
| `chat`, `turn`, `scenario` | talk to the user; one turn; what the model playing the user is told |
| `trial`, `replay`, `review` | a model plays the assistant; a fixed agent side; a review of the user's turns |
| `asked`, `realism`, `sheet` | the reading of what was asked; the user against real users' messages; a blind sheet for people |
| `model-check` | one small request to the chosen model |

`--help` after any command lists its options.

## 📁 What is where

| Path | What it is |
| :--- | :--- |
| [tasks/](tasks/) | Sample tasks in LifePack. `reschedule` (Mail, Calendar), `dinner` (Messages, Notes, Tasks, Contacts) and `shed` (Messages; a reply that comes while the agent waits, a conversation from before the task) run end to end, each with a rubric, a hint, a reference solution, an accepted other approach and a control. None is an accepted PALE task. |
| [user-sim/examples/user-side/](user-sim/examples/user-side/) | `family-dinner`: a sample with the user's side only, which the simulated user plays and the runner cannot run. |
| [runner/](runner/) | The runner: the timeline, the Apps, the agent, the record, grading, batches, packages. |
| [user-sim/](user-sim/) | The simulated user. |
| [baselines/](baselines/) | Agent harnesses run as the agent under test through `--agent exec:`. |
| [docker/](docker/) | The world image, a harness in a container of its own, and `check.sh`, which checks a checkout in containers. |
| [docs/](docs/) | How tasks are written and runs are made ([index](docs/README.md)). |
| [fixtures/](fixtures/) | The sample tasks in the draft layout, for the tests. |
| [runner/examples/runs/reschedule/](runner/examples/runs/reschedule/) | The record of one run with models in every role. |
| [STATUS.md](STATUS.md) | What exists, how each part was checked, what waits for a decision. |
| [setup.sh](setup.sh), [tools/check_refs.py](tools/check_refs.py) | Prepare a checkout; check that every reference in the documents is there. |

## 📈 Progress

`[x]` is built and covered by tests; "first version" means it works within limits the documents state. `[ ]` is not built or not yet shown. [STATUS.md](STATUS.md) says how each was checked.

**Runner**
- [x] Multi-session tasks on the public runtime: timeline, clocks, a whole record of the run
- [x] Conversations from before the task, which both sides start with
- [x] Events that depend on what the agent did, and scripted replies of other people, over several turns (first version)
- [x] Time passing inside a session; wake-ups the agent sets itself; a line the user writes while the agent works (first version)
- [x] A later session's opening or the user's goal, and an early end, decided by what the agent did (first version)
- [x] Calls to the Apps that fail on purpose, chosen from the seed, for robustness to an unreliable service
- [ ] Another person played by a model
- [ ] A start from a saved state (needs a restore in Core)

**Agent under test**
- [x] A reference harness: native tool calling for Claude models, a step-by-step loop for any model
- [x] Any harness plugged in as a program: tools through MCP, one JSON turn in and out (`--agent exec:`); baselines with the Claude Agent SDK and with the OpenAI API's tool calling
- [x] Memory between sessions, and a budget for a run; memory baselines (full context, transcripts, none, FIFO, RAG, Mem0, A-Mem, LightMem without its sensory module)
- [x] Runs with Claude and GPT models (first runs, a few per task) and with a Gemini model (single runs)
- [ ] Advanced harness methods plugged in for comparison

**Simulated user**
- [x] A model plays the user, and code checks every message before it is sent
- [x] Memory across sessions, a memory that fades with simulated time (off by default), what the user does when asked again
- [x] The user sees their own Apps; reply delays; approvals given for some sessions and withdrawn in later ones
- [x] How much the agent asks of the user, asks again what it was told, and contacts them on its own, counted in every run; a user who runs out of patience with it
- [x] The user's messages compared with real users' messages, on the surface (a first measurement)
- [ ] The user acting in their Apps (Core has no identity for the user yet)
- [ ] How human the user reads, tested with people

**Grading**
- [x] Rubrics checked by code and by a judge model; several votes, or a panel of judge models
- [x] Reference solutions, accepted alternatives and controls, replayed on the real Apps
- [x] The project's difficulty thresholds; how steady an agent is (pass^k); what a run changed beyond the reference
- [ ] The judge model chosen and its error rate known (a blind sheet for people is ready)

**Packages and runs**
- [x] Tasks in LifePack 1.0: read, packed, checked, given their evidence, rewarded as Harbor reads it (first version)
- [x] A run's record checked against Core's own audit; rollouts for analysis and training
- [x] Batches, resume, tests on every push
- [ ] Each task's environment definition, and runs through Harbor that keep the answers from the agent (tried in containers; not merged)
- [ ] The model's reasoning in the record
- [ ] A first accepted PALE task run from package to score

## 💬 Issues and pull requests

Use the [issue templates](.github/ISSUE_TEMPLATE/): a bug, or a part of a task the format cannot express. A pull request says what it changes, how it was checked, and which documents it changed with it; the [template](.github/pull_request_template.md) lists these.
