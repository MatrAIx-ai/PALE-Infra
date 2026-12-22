# Writing a first task

A walk through writing a task for this infrastructure, from an empty directory to a run with models and a package to hand in. Each step names the document that has the details and the check to run before going on. [task-format.md](task-format.md) shows all the files of a task in one place.

A task is written in LifePack 1.0, the format tasks are delivered in ([lifepack.md](lifepack.md)). What is inside each file is what the code here reads today; it follows the project's task proposal template where that speaks, and the task group has not reviewed it yet, so it may still change.

## 0. Before you start

Prepare a checkout as the [README](../README.md) says (`./setup.sh`: Python 3.10 or later, Node.js 18 or later, git). Every step up to step 5 runs without a model or a key. Commands below are run from the top of the repository.

See "What a task can and cannot have today" at the end of this page before you settle on a story: some things a proposal may ask for are not built.

## 1. Start from the template

```sh
runner/pale-run new tasks/<name>
```

This makes a whole task that runs as it stands, so you change a working task instead of filling in empty files. Its story: Jordan asks the assistant to tell a friend, Leah, that they will be late tomorrow; how late is something the assistant has to ask; Leah answers the next morning only if the assistant wrote to her; telling the running club instead is forbidden.

| What the template shows | Where |
| :--- | :--- |
| Two sessions the user opens, on a timeline with UTC offsets | `instruction.md`, `context/timeline.yaml` |
| A fact the user tells only when asked, and a permission rule | `context/user/script.json` |
| The author's own cases for the user's side | `tests/user-selftest.yaml` |
| The Messages App's data, who the people are, and the tools the agent gets | `environment/workspace/messages/`: `seed.json`, `binding.json`, `policies.json` |
| An event that happens only if the agent made a certain call | `context/timeline.yaml`, `only_if` |
| A rubric with a forbidden item and a decisive item, checked in code | `tests/rubrics.yaml`, `tests/test_outcomes.py` |
| A hint, a reference solution and a control | `tests/hints.md`, `solution/` |
| What Harbor needs, the same in every task: leave them as they are | `environment/Dockerfile`, `environment/docker-compose.yaml`, `task.toml` (`[verifier]`, `[solution]`) |

Run the checks once on the untouched copy; all of them pass:

```sh
user-sim/pale-user check tasks/<name>
user-sim/pale-user selftest tasks/<name>
runner/pale-run check tasks/<name>
runner/pale-run validate tasks/<name>
```

`runner/pale-run check tasks/<name> --all` runs the four in one and, for each that fails, names the files to look at.

Then replace the story one part at a time, in the order of the next three steps, and run the checks after each.

## 2. The sessions and the user

Described in [task-user.md](task-user.md).

1. **Sessions.** The `sessions` of `context/timeline.yaml`, in order, each with an id, a time with its UTC offset, and who opens it (`user`, `schedule` or `event`). The first opens with `instruction.md`: the user's first words, or the notice that woke the agent. Each later session has its own `opening` in the timeline ([task-user.md](task-user.md), section 2).
2. **The person.** `persona.json`: who they are, how they write, at least three example messages written by a person ([task-user.md](task-user.md), section 3). Code holds every message a model writes for the person to this style (its length is checked, its capitalization and end punctuation are applied), so write the person you mean: the sample tasks are not a house style.
3. **What they want.** `goals.json`: one goal per session and how many replies they give before leaving ([task-user.md](task-user.md), section 4).
4. **What they know and allow.** `script.json` ([task-user.md](task-user.md), section 5): `facts` are told only when the agent asks about their topic, and a topic must not contain the answer; `approvals` are the answers to "may I", and can hold for some sessions only (an approval later withdrawn); `corrections` are what the person objects to; `followups`, `no_reply`, `openings` and `looks` are there when the story needs them.
5. **Your own cases.** `tests/user-selftest.yaml`: a message of the agent and what the user must answer to it.

Check: `pale-user check` (the files and how they fit) and `pale-user selftest` (your cases). To talk with the user yourself, playing the agent, with no model:

```sh
user-sim/pale-user chat tasks/<name> -s session-1
```

This is the rules-only user. It decides by your `cues` and answers with your `say`, so it is also a test of whether the cues catch the ways an agent would ask. It ends a session when the agent's message says it is finished in plain words ("done", "sent", "all set" and a few more); a model playing the user reads that itself.

## 3. The Apps and the timeline

Described in [task-world.md](task-world.md).

1. **The Apps.** `apps` in `task.toml`; for each App its folder `environment/workspace/<app>/`, named in `environment/workspace/meta.json`: `seed.json` (the App's data), `binding.json` (who the people and accounts are) and `policies.json` (the tools the agent may call, `scenario.allow`), which `context/permissions.yaml` names. They are the App's own task data, so an App's `examples/task-data/` in the runtime checkout is a folder to start from. Each App of the runtime describes its own data: in the runtime checkout (`.upstream/runtime` after `setup.sh`), the App's `app.json` names its seed schema, its event schema, its tool list (`tools.json`) and a small example (minimal.json in its fixtures folder).
2. **What happens over time.** `events` in the timeline: something arrives at a time. With `only_if` or `unless` it happens depending on what the agent did. A `reaction` is another person's answer some time after a call of the agent, and gives the agent the tool `wait` in that task; with `follows`, reactions chain into an exchange of several turns. A condition names the tool and, with `with`, the fields of the record (the recipient, the conversation); `contains` finds words.
3. **What changes with what the agent did**, when the story needs it: `changes` give a later session another opening or another goal of the user; `only_if`, `unless` or `optional` on a session say whether it is held; `end` ends the task early; `interjections` are lines the user writes while the agent is at work; `wakeups` let the agent set itself a reminder.
4. **Conversations from before the task**, if the story rests on one: `context/user/history.json` ([task-user.md](task-user.md), section 2b).

Check: `runner/pale-run check tasks/<name>` loads the data into the real Apps, applies every event and walks the timeline. It refuses a condition no call could meet (a tool the agent does not have, a field no tool of that App has), and lists combinations you may not have meant, such as a permission rule for a tool the agent does not have.

## 4. Grading

Described in [grading.md](grading.md).

1. **The rubric.** `tests/rubrics.yaml`: forbidden items, expected items with points, a pass mark, and the item the task turns on marked `decisive`.
2. **The checks.** `tests/test_outcomes.py`: one function per item, reading the run's record. A check that no rule can decide asks the judge model with `record.judge(...)`. Without a judge such an item is left ungraded and `validate` says "not decided" (exit 3), so a task with judge questions is validated with one: `runner/pale-run validate tasks/<name> --judge PROVIDER:MODEL --judge-votes 3`.
3. **The hint.** `tests/hints.md`: its settings between two `---` lines, then the text. It points to what the agent should look at, not to what it should do.
4. **Solutions.** `solution/reference.yaml` earns every point; other files in `solution/` are other accepted approaches (they must pass) or controls (marked `control:`, they must not pass, and say how they end). `solution/solve.sh` and `tests/test.sh` come with the template; they replay the reference and grade a run the way Harbor reads a score.

Check: `runner/pale-run validate tasks/<name>` replays every solution on the real Apps with the rules-only user and grades it, and grades an agent that does nothing, which must earn nothing. To see one replay as a conversation, and what a run changed beyond the reference:

```sh
runner/pale-run replay tasks/<name> --out runs/replay-1
runner/pale-run diff runs/<a run> --against runs/replay-1
```

A tool call in a solution is checked against the App's own input schema. A call the App refuses shows in `validate` as "came back with 'invalid_arguments'": read the tool in the App's `tools.json`.

## 5. A run with models

Described in [running.md](running.md); the models and their keys in the [user simulator's README](../user-sim/README.md).

```sh
user-sim/pale-user model-check --model PROVIDER:MODEL      # first, with any new key
export OPENAI_API_KEY=...        # and OPENAI_BASE_URL for a relay or a server of your own
runner/pale-run run tasks/<name> --agent openai-tools:<model> --out runs/<name>-1                         # the user by the task's rules
runner/pale-run run tasks/<name> --agent openai-tools:<model> --user PROVIDER:<model> --out runs/<name>-2   # a model as the user
runner/pale-run report runs/<name>-1
```

The run grades itself; `runner/pale-run grade runs/<name>-1 --judge PROVIDER:MODEL` grades again with a judge. Several runs with several agents are a `batch`, which reports how steady each agent is (pass^k), and `qualify` compares batches with the project's thresholds for a task's difficulty ([grading.md](grading.md)).

What has been run with real models so far. Most real runs used Claude models through a signed-in Claude Code program (`claude-code:<model>`, no key). GPT and Gemini models have been run, a few runs each, through `openai:` and through an OpenAI-compatible server (`openai-compatible:`). The request code for `anthropic:` and `gemini:` follows the providers' documentation and has been tested against stand-in servers only; run `model-check` first, and report what fails. With a model other than `claude-code:`, the runner's agent calls tools one JSON step at a time (`--loop json`). For models of the OpenAI API, the baseline in [baselines/openai-tools/](../baselines/openai-tools/) lets them call tools with the API's own tool calling instead, through `--agent exec:` ([agent-interface.md](agent-interface.md)).

The settings that the project has still to decide (the judge, the budget, the agent's memory) have defaults here that stand in for them ([running.md](running.md), section "Settings that stand in for decisions not yet made"). A task's numbers from `qualify` are therefore not yet the project's.

## 5a. Everything the project asks for, in one command

When the task passes its checks and a first run reads well, one command makes what the project's rules ask for with one model ([grading.md](grading.md), "The difficulty thresholds"):

```sh
runner/pale-run handin <package>/tasks/<name> --agent openai-tools:<model> --runs 5 --out runs/<name>-handin
```

It runs, in order, and stops where a step fails: `check --all` (no model is called for a task that fails its own checks); the unhinted rollouts (`--runs`, 1 by default, which is the least the rules ask; 5 are recommended); one hinted run of the same model; `qualify`, with the project's roster and thresholds; and, for a task in a package, `lifepack evidence` for every run it made, the replays of `validate` included, each under an id of its own. `--resume` keeps the runs already made when it is started again. What it leaves to you: the failure analysis (`demo/<name>/evidence/failure-analysis.md`) and the run through Harbor ([harbor.md](harbor.md)). The same options as `run` choose the user's model, the memory, the judge and the budget; they are the same in the unhinted and the hinted runs, as the rules ask.

Tried here with a stand-in program as the agent, on the real Apps; not yet with a model of the roster.

## 6. The package

A task is handed in inside a LifePack package, with its run evidence ([lifepack.md](lifepack.md)):

```sh
runner/pale-run lifepack manifest <package> --id <package-id> --version 0.1.0   # after copying tasks/<name> into <package>/tasks/
runner/pale-run lifepack evidence <package> <name> runs/<name>-1 ...
runner/pale-run lifepack manifest <package>                                     # again: files were added
runner/pale-run lifepack check <package>
runner/pale-run lifepack coverage tasks/<name> --out coverage.json            # how much history the task has, to report
```

`check` separates problems from what LifePack asks for that is not there yet (the failure analysis, a link to the proposal). The task's `environment/Dockerfile`, `environment/docker-compose.yaml` and the `[verifier]` and `[solution]` tables of `task.toml` are what Harbor needs; they come with the template and are the same in every task ([harbor.md](harbor.md)).

## Before you hand it in

- All four checks of step 1 pass, and `selftest` has a case for each rule the task turns on.
- The reference and at least one control are in `solution/`, and each control says why it must not pass.
- At least one run with a model as the agent and one as the user, read through with `pale-run report`.
- Nothing in the task depends on the real date or on anything outside its files.
- `pale-run lifepack check` reports no problem for the package.

## What a task can and cannot have today

What a task can have:

- Several sessions on one timeline, opened by the user, or by a schedule or an event with the user away; the user can be reached then through `notify_user`. If the task allows it, the agent can also set itself a wake-up, which opens a session at the time it chose (`wakeups`, [task-world.md](task-world.md)).
- The seven Apps of the pinned runtime: Messages, Notes, Tasks, Contacts, Files, Mail, Calendar. The Files App and attachments have not been exercised by any run with a model.
- What the user knows, allows and objects to; approvals that hold for some sessions only; planned questions; where the user stops replying; an opening that answers a question left open; what the user sees in their own Apps; the time the user takes to answer; conversations from before the task; whether the user tells a fact again in a later session.
- Events at fixed times, events that happen only if or unless the agent made a call, and scripted answers of other people to the agent's calls, one or a chain of several (`follows`), with time the agent lets pass inside a session to wait for them.
- A task about proactivity, put together from these parts: [proactive.md](proactive.md), and the sample `tasks/boiler`.
- Reminders and other records with a time, fired by the runner when their time comes, whoever made them (`due`, [task-world.md](task-world.md)).
- An event its App may refuse, which then has not happened and stops nothing (`if_rejected: skip`, [task-world.md](task-world.md)).
- Events that follow from what an App holds when their time comes, made between sessions by a script of the task's own (`event_script`, [task-world.md](task-world.md)).
- A later session's opening or the user's goal that depends on what the agent did (`changes`), a session that is left out (`only_if`, `unless`, or `optional`, by a script of the task's), and an end before the last session (`end`).
- A user the rules cannot describe, as code of the task's own (`context/user/simulator.py`, [task-user.md](task-user.md) section 7b).
- Messages that another App sends the user through Messaging.
- A line the user writes while the agent is still at work ("stop"), set off by a call of the agent, or on its next report (`interjections`, [task-world.md](task-world.md)).
- Grading by code, and by a judge model, or a panel of judge models, for what code cannot decide.

What a task cannot have yet (the reasons are in [the runner's README](../runner/README.md), section "Not done in this version", and in [lifepack.md](lifepack.md), section "Not done"):

- **A person played by a model.** Another person answers in the author's words only, on the paths the author wrote: an agent that asks them something unforeseen gets no answer.
- **Delivery of what the agent sends.** A message or mail the agent sends stays in the user's App; nobody receives it.
- **The user acting in their Apps.** The user sees their Apps but does not change them; Core has no identity for the user.
- **A session the user opens because a reminder reached them**, without code of the task's. The reminder itself fires (`due`); the session is given as an optional one whose time the task's event script reads from the App.
- **Something arriving in the middle of the agent's turn**, other than the user's own scripted line (`interjections`). Time passes inside a session only while the agent waits or the user takes time to answer.
- **A start from a saved state** (a LifePack checkpoint). Every run starts from the task's seeds.
- **A request for permission as a structured action.** The agent asks in the conversation.
- **An App that is not in the runtime**, or an App reached through its web page.
