# PALE-Infra

Infrastructure work for [Personal Agents' Last Exam](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam): the format a task is delivered in and the platform that runs it, from a task package to a score report.

The work is in three stages: the simulated user first, then the timeline, then the rest of the pipeline. The first stage has code; the runner is a first version of the second and of the conversation part of the third.

| Path | What it is |
| :--- | :--- |
| [STATUS.md](STATUS.md) | What exists, how it was checked, and what is waiting for a decision by the project. Start here. |
| [docs/](docs/) | How a task is written and how it is run; the agent's memory ([memory.md](docs/memory.md)) and how a harness plugs in ([agent-interface.md](docs/agent-interface.md)). [first-task.md](docs/first-task.md) walks through writing a task, from `pale-run new` to a run with models; [task-format.md](docs/task-format.md) shows a task's directory and says which document describes each part. |
| [tasks/](tasks/) | Sample tasks. `reschedule` (Mail, Calendar), `dinner` (Messages, Notes, Tasks, Contacts) and `shed` (Messages; a reply that comes while the agent waits, and a conversation from before the task) run end to end, each with a rubric, a hint, a reference solution, one other accepted approach and one control. `family-dinner` has the user's side only. |
| [user-sim/](user-sim/) | The simulated user: a model plays a person from the task author's scenario, code checks every message, and a second model reviews the run. |
| [runner/](runner/) | The runner: loads a task into the Apps of the project's public runtime, keeps their clocks on the task's timeline, connects the agent under test with the Apps and the simulated user, and records the run. It also grades a run against the task's rubric, replays reference solutions, keeps a run within a budget, compares batches of runs with the project's thresholds for a task's difficulty, and writes runs out as rollouts. |
| [baselines/](baselines/) | Agent harnesses run as the agent under test through `--agent exec:`, each with its own environment. The interface any harness uses is [docs/agent-interface.md](docs/agent-interface.md). |
| [runner/examples/runs/reschedule/](runner/examples/runs/reschedule/) | The record of one run with models in every role. |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to contribute a task, a harness or a change to the infrastructure. |
| [setup.sh](setup.sh) | Prepares a checkout: the Python environment, the public runtime at the pinned commit, a check of the sample tasks. |
| [tools/check_refs.py](tools/check_refs.py) | Checks that every link, path and section the documents point to is there. Run on every push. |

## Quick start

One script prepares everything: it needs Python 3.10 or later, Node.js 18 or later and git.

```sh
./setup.sh
(cd user-sim && ../.venv/bin/python -m pytest -q)
(cd runner && ../.venv/bin/python -m pytest -q)

user-sim/pale-user check tasks/family-dinner       # a task's user files are valid
user-sim/pale-user selftest tasks/family-dinner -v # and pass the author's own cases
runner/pale-run check tasks/dinner                 # a task loads into the real Apps
runner/pale-run validate tasks/dinner              # its rubric and its solutions agree

runner/pale-run new tasks/<name>                   # a new task from the template (docs/first-task.md)
```

To have a model play the user, choose one and give its key in the environment (see [user-sim/README.md](user-sim/README.md)):

```sh
export PALE_USER_MODEL=<provider:model>
user-sim/pale-user model-check
user-sim/pale-user chat tasks/family-dinner -s session-1 --model
```

## Progress

`[x]` is built and covered by tests; "first version" means it works within limits the READMEs state. `[ ]` is not built or not yet shown. [STATUS.md](STATUS.md) says how each part was checked.

**Runner**
- [x] Multi-session tasks on the public runtime: timeline, clocks, a whole record of the run
- [x] Conversations from before the task, which both sides start with
- [x] Events that depend on what the agent did, and scripted replies of other people (first version)
- [x] Time passing inside a session (first version; run with two Claude models on one sample task)
- [ ] Several turns with another person; another person played by a model

**Personal agent** (what is evaluated: a model and its harness)
- [x] A reference harness: native tool calling for Claude models, a step-by-step loop for any model
- [x] Memory between sessions, and a budget for a run
- [x] Memory baselines: full context, transcripts, none, FIFO, RAG (embeddings or BM25), Mem0, A-Mem, LightMem without its sensory module
- [x] Any harness plugged in as a program: tools through MCP, one JSON turn in and out (`--agent exec:`)
- [x] A first harness baseline through that interface: the Claude Agent SDK
- [x] A second, with no Claude Code program: the OpenAI API's own tool calling (first version)
- [x] Runs with GPT models (first runs, single runs per task)
- [ ] Runs with Gemini models (waits on a key)
- [ ] Advanced harness methods plugged in for comparison

**Simulated user**
- [x] A model plays the user, and code checks every message before it is sent
- [x] Memory across sessions, and what the user does when asked again
- [x] A memory that fades with simulated time, as a switch that is off by default (first version)
- [x] The user sees their own Apps
- [x] The user's messages compared with real users' messages, on the surface (a first measurement)
- [x] Reply delays: the time the user takes to answer, set for each answer, with what happens meanwhile
- [ ] The user acting in their Apps (Core knows no user identity yet)
- [ ] How human the user reads, tested with people

**Grading**
- [x] Rubrics checked by code and by a judge model
- [x] Reference solutions, accepted alternatives and controls, replayed on the real Apps
- [x] The project's difficulty thresholds applied to batches of runs
- [ ] The judge model chosen and its error rate known (waits on the project)

**Data**
- [x] A run's record checked against Core's own audit
- [x] What a run was made with: the task's digest, the infrastructure's commit, the models that answered, program versions, reasoning effort
- [x] Rollouts for analysis and training
- [ ] The model's reasoning in the record

**Overall**
- [x] Batches, resume, tests on every push
- [ ] A first accepted PALE task run from package to score

## Status

A prototype. Nothing here has been adopted by the PALE project, and the example tasks are not accepted PALE tasks. That the simulated user is human-like has been measured only on the surface of its messages, against real users' messages; it has not been tested with people. Details are in [STATUS.md](STATUS.md).
