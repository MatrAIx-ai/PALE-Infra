# Runner

The runner takes one task from its first session to its last. It loads the task's data into the Apps, keeps the Apps' clocks on the task's timeline, lets the agent under test act in the Apps and talk with the simulated user, and writes down what happened.

It also holds what the task proposal template leaves to the infrastructure: the format of a replayable reference solution, the place where a task's hint is shown, and the grading of a run against the task's rubric.

It is built on two things that already exist: the project's public runtime (Core, which runs the Apps) and the user simulator in `../user-sim`.

Status: a first version. It runs the sample tasks `reschedule`, `dinner` and `shed` in `../tasks/` end to end. How a task is written and how a run goes are in `../docs/` (see "Documents" below); what it does not do yet is listed at the end.

## What it needs

- Python 3.10 or later, with the user simulator next to this directory.
- Node.js 18 or later. If `node` is not on the path, set `PALE_NODE` to the binary.
- The project's public runtime, at the commit named in `runtime.lock.json`.

```sh
../setup.sh
```

`setup.sh`, at the top of the repository, checks Python and Node, makes the Python environment in `../.venv` if it is missing, fetches the public runtime at the pinned commit into `../.upstream/runtime` (not part of this repository; an older one for one test goes into `../.upstream/older`), and loads the sample tasks into the real Apps as a check. It can be run again at any time. `./pale-run` then starts the runner from this checkout and finds that runtime by itself.

Another checkout can be given with `--runtime` or `PALE_RUNTIME`. When it is not at the pinned commit the runner says so, and `run.json` records it as `runtime.pinned: false`. To move to a newer runtime, change the commit in `runtime.lock.json`, run `./setup.sh` and the tests, and commit the three together.

Tasks with more than one session need public runtime 1.6.0 or later, because that version adds `env.advance_time`. On an older runtime the runner stops before the first session whose time differs from an App's clock and says why. It does not move an App's clock with a made-up event. On 2026-11-19 the pinned commit is the head of pull request #103 of the public repository; its main branch is at runtime 1.5.0.

## Commands

```sh
# Make a new task from the template: a whole task that runs as it stands, to
# be rewritten one part at a time (../docs/first-task.md).
./pale-run new ../tasks/<name>

# Check a task without any model: load its data into the Apps and walk its
# timeline. Shows the events each session would find and the Apps' clocks.
./pale-run check ../tasks/reschedule

# Run a task. The agent and the user are models.
./pale-run run ../tasks/reschedule \
    --agent PROVIDER:MODEL --user PROVIDER:MODEL --out runs/reschedule-1

# Write runs out as rollouts, one JSON line each: chat messages with tool
# calls, the tools, and the grade (see ../docs/records.md).
./pale-run export runs/batch-1 --out rollouts.jsonl

# Print what the record of a run says: calls, outcomes, changes in the Apps.
./pale-run report runs/reschedule-1

# Check the record against itself and against Core's own audit.
./pale-run verify runs/reschedule-1

# Show, with no model, that the task's reference solution earns a full score,
# that every other accepted approach passes and that doing nothing earns none.
./pale-run validate ../tasks/reschedule --out runs/validate-reschedule

# Replay one solution and grade it, printing the conversation.
./pale-run replay ../tasks/reschedule --out runs/replay-1 --approach replies-first

# Grade a record again (run, batch, validate and replay grade by themselves).
# With a judge, each question can be put several times; the majority decides.
./pale-run grade runs/reschedule-1 --judge PROVIDER:MODEL --judge-votes 3

# A hinted run: the same run with the task's hint shown.
./pale-run run ../tasks/reschedule --hint \
    --agent PROVIDER:MODEL --user PROVIDER:MODEL --out runs/reschedule-hinted

# Several tasks, several agents, each pair several times, four runs at a time.
./pale-run batch ../tasks/reschedule ../tasks/dinner \
    --agent PROVIDER:MODEL --agent PROVIDER:MODEL --user PROVIDER:MODEL \
    --runs 5 --jobs 4 --out runs/batch-1
./pale-run summary runs/batch-1      # count the batch again from its records

# A limit on what the agent uses in a run. May be given several times.
./pale-run batch ../tasks/reschedule --agent PROVIDER:MODEL --runs 5 \
    --budget cost_usd=2 --budget tool_calls=120 --out runs/batch-2

# Compare batches with the project's thresholds for a task's difficulty:
# unhinted runs in one batch, hinted runs in another.
# One model of the project's roster that meets them is enough; --roster MODEL names another roster.
./pale-run qualify runs/batch-1 runs/batch-1-hinted

# The user simulator's review reads the run's user record as it reads any other.
../user-sim/pale-user review ../tasks/reschedule --log runs/reschedule-1/user.jsonl --model PROVIDER:MODEL
```

Models are named as in `../user-sim/README.md`, and keys come from the environment of whoever runs the command. Without `--user` the user is the rules-only simulator, which needs no model.

Tests: `../.venv/bin/python -m pytest -q`. They run against the real runtime with a scripted agent and the rules-only user. They are skipped, not passed, when Node or the runtime is missing; with `PALE_REQUIRE_RUNTIME=1`, as in CI, that is an error instead.

Sample tasks: `../tasks/reschedule` (Mail, Calendar), `../tasks/dinner` (Messages, Notes, Tasks, Contacts) and `../tasks/shed` (Messages; another person's answer, `wait`, and a conversation from before the task). Each has a rubric, a hint, a reference solution, one other accepted approach and one control. None is an accepted PALE task: their rubrics are there to exercise the grading, not to be hard.

## Documents

| Document | What it covers |
| :--- | :--- |
| [../docs/first-task.md](../docs/first-task.md) | Writing a task step by step, from `pale-run new` to a run with models, and what a task can and cannot have today |
| [../docs/task-format.md](../docs/task-format.md) | What is in a task's directory, and which document describes each part |
| [../docs/task-world.md](../docs/task-world.md) | App data, the timeline, events that depend on what the agent did, reactions |
| [../docs/task-user.md](../docs/task-user.md) | The user's side: persona, goals, what the user knows, allows and sees |
| [../docs/grading.md](../docs/grading.md) | The rubric, the hint, reference solutions and controls, the difficulty thresholds |
| [../docs/running.md](../docs/running.md) | How a run goes, the agents, the agent's memory, batches, settings |
| [../docs/records.md](../docs/records.md) | What a run leaves, checking a record, the model's input, rollouts |

## Not done in this version

- **Time inside a session.** Time moves inside a session only when the agent calls `wait`, which a task has when its timeline has reactions, and when the user takes time to answer (`reply_after_minutes`). Otherwise a session takes place at one instant. Events that arrive while the agent is in the middle of a turn, without waiting, are not modelled; the one exception is a line of the user's own, set off by a call of the agent and given with that call's result (`interjections`).
- **Reminders and alerts.** The Apps have none; the public repository leaves them to the host. A session opened by an event or a schedule is written in the timeline by the task's author, or set by the agent itself with `schedule_wakeup` in a task that allows it. Nothing here looks into App data for something that is due.
- **Delivery of what the agent sends.** A mail or chat message the agent sends is recorded in the sending App and goes no further. Messaging can carry it to another account, but two things are missing. The run has one instance of each App, the user's, so there is no second mailbox to deliver into. And the Apps give the host no common way to get the outgoing message: Messages has a tool for it (`messages.outbound`), Mail has only a module of its own (`src/publisher.cjs`).
- **Other people.** Others act through scripted events, scripted messages through Messaging, and reactions to the agent's calls, written by the author: one answer to one call, or an exchange of several turns as a chain of reactions (`follows`). Nobody plays them: there is no person played by a model, who could answer what the author did not foresee.
- **Structured approval requests.** The user simulator accepts them; the agent has no tool that makes one. Permission is asked in the conversation.
- **Apps with a web page.** The agent reaches the Apps through their tools only.
- **Files.** The sample tasks do not use the Files App or attachments. The runner passes a task's `bundle` to `env.load_seed` as it is; no run with a model has exercised it.
- **A budget inside a turn.** The budget is checked between turns. One long turn can pass the limit before it is stopped; `--max-steps` bounds its tool calls. Agents that report no usage can only be limited in tool calls.
- **Checks of a hint's wording.** That a hint does not quote a record or prescribe an action is for a reviewer to read; the runner checks only its form and where it is shown.
- **The judge.** There is one, with wording of this runner's own. It was tried once: 69 questions on eleven records with `claude-sonnet-5-5`, each answer read against the record, 68 right; the wrong one came from the real date the Claude Code program gives the model, and the judge is now told to disregard it. A smaller model answered one repeated question both ways. With three votes on 21 questions (three records), `claude-sonnet-5-5` was unanimous on all 21 and gave the answers it had given with one vote; `claude-haiku-5-5` was divided on 6, and its majority differed from the other judge on 3 more, one of them with three equal votes (it read "2:00-3:00 pm" as not stating the time because the date and time zone were missing). Votes therefore show an unsteady judge and do not repair a weak one. No comparison with human grades at any scale, and the choice of model and wording is the benchmark's.
- **Packaging in containers, runs on more than one machine, remote Apps.** `batch` runs side by side on one machine.
- **A released package format.** The files described in `../docs/` are what the runner reads today. They follow the task proposal template; they have not been reviewed by the task group.
