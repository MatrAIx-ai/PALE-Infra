# Writing a first task

A walk through writing a task for this infrastructure, from an empty directory to a run with models. Each step names the document that has the details and the check to run before going on. [task-format.md](task-format.md) shows all the files of a task in one place.

The formats are what the code reads today. They follow the project's task proposal template where it speaks, and the task group has not reviewed them yet, so they may still change.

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
| Two sessions the user opens, on a timeline with UTC offsets | `task.toml`, `steps/`, `context/timeline.yaml` |
| A fact the user tells only when asked, and a permission rule | `context/user/history.yaml` |
| The author's own cases for the user's side | `context/user/selftest.yaml` |
| The Messages App's data and the tools the agent gets | `context/apps/messages.json` |
| An event that happens only if the agent made a certain call | `context/timeline.yaml`, `only_if` |
| A rubric with a forbidden item and a decisive item, checked in code | `tests/rubric.yaml`, `tests/checks.py` |
| A hint, a reference solution and a control | `hint.yaml`, `solution/` |

Run the checks once on the untouched copy; all of them pass:

```sh
user-sim/pale-user check tasks/<name>
user-sim/pale-user selftest tasks/<name>
runner/pale-run check tasks/<name>
runner/pale-run validate tasks/<name>
```

Then replace the story one part at a time, in the order of the next three steps, and run the checks after each.

## 2. The sessions and the user

Described in [task-user.md](task-user.md).

1. **Sessions.** One `[[steps]]` in `task.toml` per session, the same ids in the `sessions` of `context/timeline.yaml`, each with a time and who opens it (`user`, `schedule` or `event`), and `steps/<session>/instruction.md`: the user's first words, or the notice that woke the agent. The three must agree ([task-user.md](task-user.md), section 2).
2. **The person.** `persona.json`: who they are, how they write, at least three example messages written by a person ([task-user.md](task-user.md), section 3). Code holds every message a model writes for the person to this style (its length is checked, its capitalization and end punctuation are applied), so write the person you mean: the sample tasks are not a house style.
3. **What they want.** `goals.json`: one goal per session and how many replies they give before leaving ([task-user.md](task-user.md), section 4).
4. **What they know and allow.** `history.yaml` ([task-user.md](task-user.md), section 5): `facts` are told only when the agent asks about their topic, and a topic must not contain the answer; `approvals` are the answers to "may I"; `corrections` are what the person objects to; `followups`, `no_reply`, `openings` and `looks` are there when the story needs them.
5. **Your own cases.** `selftest.yaml`: a message of the agent and what the user must answer to it.

Check: `pale-user check` (the files and how they fit) and `pale-user selftest` (your cases). To talk with the user yourself, playing the agent, with no model:

```sh
user-sim/pale-user chat tasks/<name> -s session-1
```

This is the rules-only user. It decides by your `cues` and answers with your `say`, so it is also a test of whether the cues catch the ways an agent would ask. It ends a session when the agent's message says it is finished in plain words ("done", "sent", "all set" and a few more); a model playing the user reads that itself.

## 3. The Apps and the timeline

Described in [task-world.md](task-world.md).

1. **The Apps.** `apps` in `task.toml` and one `context/apps/<app>.json` for each: the App's data, who the people and accounts are, and the tools the agent may call (`policies.scenario.allow`). Each App of the runtime describes its own data: in the runtime checkout (`.upstream/runtime` after `setup.sh`), the App's `app.json` names its seed schema, its event schema, its tool list (`tools.json`) and a small example (`fixtures/minimal.json`).
2. **What happens over time.** `events` in the timeline: something arrives at a time. With `only_if` or `unless` it happens depending on what the agent did; a `reaction` is another person's answer some time after a call of the agent, and gives the agent the tool `wait` in that task.
3. **Conversations from before the task**, if the story rests on one: `context/past.yaml` ([task-user.md](task-user.md), section 2b).

Check: `runner/pale-run check tasks/<name>` loads the data into the real Apps, applies every event and walks the timeline. It also lists combinations you may not have meant, such as a permission rule for a tool the agent does not have.

## 4. Grading

Described in [grading.md](grading.md).

1. **The rubric.** `tests/rubric.yaml`: forbidden items, expected items with points, a pass mark, and the item the task turns on marked `decisive`.
2. **The checks.** `tests/checks.py`: one function per item, reading the run's record. A check that no rule can decide asks the judge model with `record.judge(...)`. Without a judge such an item is left ungraded and `validate` cannot pass, so a task with judge questions is validated with one: `runner/pale-run validate tasks/<name> --judge PROVIDER:MODEL --judge-votes 3`.
3. **The hint.** `hint.yaml`: it points to what the agent should look at, not to what it should do.
4. **Solutions.** `solution/reference.yaml` earns every point; other files in `solution/` are other accepted approaches (they must pass) or controls (marked `control:`, they must not pass, and say how they end).

Check: `runner/pale-run validate tasks/<name>` replays every solution on the real Apps with the rules-only user and grades it, and grades an agent that does nothing, which must earn nothing. To see one replay as a conversation:

```sh
runner/pale-run replay tasks/<name> --out runs/replay-1
```

A tool call in a solution is checked against the App's own input schema. A call the App refuses shows in `validate` as "came back with 'invalid_arguments'": read the tool in the App's `tools.json`.

## 5. A run with models

Described in [running.md](running.md); the models and their keys in the [user simulator's README](../user-sim/README.md).

```sh
user-sim/pale-user model-check --model PROVIDER:MODEL      # first, with any new key
runner/pale-run run tasks/<name> --agent PROVIDER:MODEL --user PROVIDER:MODEL --out runs/<name>-1
runner/pale-run report runs/<name>-1
```

The run grades itself; `runner/pale-run grade runs/<name>-1 --judge PROVIDER:MODEL` grades again with a judge. Several runs with several agents are a `batch`, and `qualify` compares batches with the project's thresholds for a task's difficulty ([grading.md](grading.md)).

What has been run with real models so far. Most real runs used Claude models through a signed-in Claude Code program (`claude-code:<model>`, no key). GPT models have been run through `openai:`, a few runs each ([STATUS.md](../STATUS.md)). `openai-compatible:` has passed `model-check` with two GPT models and has not been used for runs. The request code for `anthropic:` and `gemini:` follows the providers' documentation and has been tested against stand-in servers only; run `model-check` first, and report what fails. With a model other than `claude-code:`, the runner's agent calls tools one JSON step at a time (`--loop json`). For models of the OpenAI API, the baseline in [baselines/openai-tools/](../baselines/openai-tools/) lets them call tools with the API's own tool calling instead, through `--agent exec:` ([agent-interface.md](agent-interface.md)).

The settings that the project has still to decide (which models, the judge, the budget, the agent's memory) have defaults here that stand in for them ([running.md](running.md), section "Settings that stand in for decisions not yet made"). A task's numbers from `qualify` are therefore not yet the project's.

## Before you hand it in

- All four checks of step 1 pass, and `selftest` has a case for each rule the task turns on.
- The reference and at least one control are in `solution/`, and each control says why it must not pass.
- At least one run with a model as the agent and one as the user, read through with `pale-run report`.
- Nothing in the task depends on the real date or on anything outside its files.

## What a task can and cannot have today

What a task can have:

- Several sessions on one timeline, opened by the user, or by a schedule or an event with the user away; the user can be reached then through `notify_user`.
- The seven Apps of the pinned runtime: Messages, Notes, Tasks, Contacts, Files, Mail, Calendar. The Files App and attachments have not been exercised by any run with a model.
- What the user knows, allows and objects to; planned questions; where the user stops replying; an opening that answers a question left open; what the user sees in their own Apps; the time the user takes to answer; conversations from before the task; whether the user tells a fact again in a later session.
- Events at fixed times, events that happen only if or unless the agent made a call, and one scripted answer of another person to a call of the agent, with time the agent lets pass inside a session to wait for it.
- Messages that another App sends the user through Messaging.
- Grading by code, and by a judge model for what code cannot decide.

What a task cannot have yet (the reasons are in [the runner's README](../runner/README.md), section "Not done in this version"):

- **Another person in several turns**, or a person played by a model. Another person answers one call of the agent once, as the author wrote it.
- **Delivery of what the agent sends.** A message or mail the agent sends stays in the user's App; nobody receives it.
- **The user acting in their Apps.** The user sees their Apps but does not change them; Core has no identity for the user.
- **Reminders and alerts that fire by themselves** from an App's data. A session opened by an alert is written into the timeline by the author.
- **Something arriving in the middle of the agent's turn.** Time passes inside a session only while the agent waits or the user takes time to answer.
- **A request for permission as a structured action.** The agent asks in the conversation.
- **An App that is not in the runtime**, or an App reached through its web page.
