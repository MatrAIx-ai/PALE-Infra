# What a run leaves: the record, its check, and rollouts

## What a run leaves

| File | Content |
| :--- | :--- |
| `run.json` | What was run (task and its digest, agent, user, who answered on each side, this repository's commit, runtime commit and version, settings), how each session ended, the Apps' clocks at the end, events not applied, events left out because their condition did not hold, events whose condition held and the call that met each `only_if` (`events_conditions_held`), events the task's script made from what the Apps held (`events_from_script`, and under `events_known_as` the name the task knows an event by where that is not its `event_id`), events an App refused that the task lets it refuse (`events_skipped`), events the runner made for records that fell due in an App (`events_due`), sessions left out or not reached, reactions set off, interjections and wake-ups the agent set, the changes looked at and made (`changes`), the sessions that could be left out and whether each was held (`optional_sessions`) and an early end (`ended_early`), the task's own code for its user with its digest (`user_code`), faults |
| `infra.jsonl` | Every Infra operation: loads, events, clock advances, each barrier and its outcome, and Messaging's whole receipt for each published message, filed under the session it prepares |
| `conversation.jsonl` | Everything in the sessions in order: the hint in a hinted run, what woke the agent, what the user and the agent said, each tool call with its full arguments and its full result, the agent's notes |
| `user.jsonl` | The user simulator's own record of its turns, in the form `pale-user review` reads. Each session's opening line holds what the user had seen in their own Apps by then (`seen`); a turn holds what they looked at because of the agent's message (`looked`) |
| `turns.jsonl` | One line for every try of every agent turn: how long it took, how many tool calls it made, what the model used (tokens, requests, cost) when the agent can tell, and the error of a try that failed |
| `model.jsonl` | When a model was the agent: each thing the agent sent to its model and what came back, as it was. See "What the model was sent: `model.jsonl`" below |
| `grade.json` | For a task with a rubric: the run graded (see [grading.md](grading.md)); each item with its `evaluator`, when the rubric says it, and what its check read (`read`) |
| `replay.json` | For a replayed solution: what was played and what did not go as written |
| `snapshots/<session>/<app>.json` | Each App's whole state after the session, as Core holds it: data, clock, receipts and Core's audit of the calls. `snapshots/_loaded/` is the state before any session, `snapshots/_end/` the state when the run closed, whatever its status |
| `agent-state/` | For an `exec:` agent that kept files of its own: the files of its folder for the run (`PALE_AGENT_STATE`) as they were at the end, less any that held a key, with no links, and up to 256 MB; `run.json` names what was left out (`agent_state`) ([agent-interface.md](agent-interface.md)) |

Entries of `conversation.jsonl` carry the simulated time and the real time in separate fields.

**What the run was made with.** The contribution rules ask for each model's exact identifier, the agent's configuration and reasoning settings, and tool versions, and for the task to be frozen across a batch. `run.json` holds:

- `task_name`: the task's own name, from its `task.toml` (`pale-dev/flight`), or null. `task` is the folder it was run from, which in Harbor is `/task` for every task.
- `task_sha256`: a digest of everything in the task directory that a run or its grade reads, which is all of it except `README.md`, `solution/`, hidden files and `__pycache__`. Two runs with the same digest ran the same task; an edit to the persona, the timeline, the data, the hint or the rubric changes it.
- `infra`: the `version` of this infrastructure ([CHANGELOG.md](../CHANGELOG.md)), this repository's `commit`, and `modified` when the code of the runner or of the simulated user differed from it.
- `shell`: what the runner was started inside, as whoever started it said (`PALE_SHELL`): `Harbor 0.27.0` when PALE's layer for Harbor started it, null for a run on its own. It changes nothing about the run; `report --html` shows the shell from it.
- `snapshot`: the id of the starting state that `environment/workspace/meta.json` names (LifePack); null in the draft layout.
- `past`: the conversations from before the task, each with its `visibility` (`both`, or `user` when the agent was not given it) and its `source` when the task says one.
- `served.agent` and `served.user`: who answered, as the providers reported it. `models` are the models that wrote the answers, by the name each answer came back with, which can differ from the name asked for (an alias, a fallback). `also_used` are models a provider reports using that wrote no answer: the Claude Code program at times has a small model read the input and write a few tokens, for a purpose it does not state (seen with `claude-haiku-5-5` next to `claude-sonnet-5-5`, program version 2.1.330). `program` is the program's version, and `effort` the reasoning effort asked for, `null` for the provider's default. The agent's effort is set with `--agent-effort` (Claude models); the simulated user and the judge ask for `low`.

`grade.json` has the same for the judge, in `judge_served`. What a provider does not report stays empty; nothing is filled in from the name asked for.

Two reasons the calls are kept here and not only in Core's audit: the audit keeps only a few fields of a call's arguments (not a search query, not a message body), and Core clears it when an App is reset or reloaded.

`status` in `run.json` is `completed`, `stopped` (an App could not be loaded, an event, a published message or a time barrier failed, or the run met a fault: the agent's model, the simulated user's or the memory's failed, or the connection to an App was lost) or `failed` (the runner or the simulator itself broke, also when that happened while it served a tool call). The record is written in all three cases, with the Apps' clocks as they were left.

**What could the agent see?** Add `--trace-observations` to `pale-run run` or `pale-run batch` for an `observation` index on each attempt in `turns.jsonl`. The option is recorded in `run.json` only when enabled. It leaves the task, tools, prompts and grading alone.

- `before` records the virtual time, who opened the session, current item sequence numbers and earlier sessions in the runner's view. Use `seq` to find items in `conversation.jsonl`. Results replaced by a `left_out` marker are listed separately in `omitted_results`. A summary without sequence numbers has no item links.
- `events_applied_in_session` describes the world as of the start of this attempt. These event ids are for reviewers. An event can happen without the agent seeing it.
- `results` indexes tool replies during the attempt. For read-only tools, `returned_ids` lists direct string `id` and `conversation` fields on the visible result and its immediate records after field hiding. This is a partial index. A missing id does not establish that a fact was absent. `delivered_notifications` links successful notifications to their result sequence numbers.
- The index describes the runner's interface. An agent may further select or transform inputs before a model sees them. Consult `model.jsonl` when available. Use the attempt's existing time and usage fields for cost.

**Time and usage.** Each session in `run.json` has `agent_seconds`, the real time spent in the agent's turns with their tool calls, and `usage`, the sum of what the turns reported. `turns_without_usage` counts the turns that are not in that sum, so a missing figure is not read as zero. Usage is the agent's own: the Claude Code agent reports tokens, the number of requests to the model and the cost the program computes. What the simulated user's model used is not recorded.

**Asking and contacting the user.** Each session in `run.json` has `asked`, what the agent asked of the user as the simulated user's side read its messages: `messages` that asked something, the `items` of the scenario asked about, those asked `again` after the user had answered them (in that session or an earlier one), and `out_of_scope`, messages with a question the scenario does not cover (noted only when a model plays the user). `notifications` counts the agent's `notify_user` messages, sent while the user was away. `out_of_patience` is null, or the limit the user's `patience` went past and what they did ([task-user.md](task-user.md), section 6a). Each message's own reading is in `user.jsonl` (`asked`) and reaches a rubric as `record.user_turns()`. The counts are as good as the reading: with the author's cues alone they miss most of what a model-played agent asks.

**Calls that fail on purpose.** With `--tool-failures CHANCE`, each call to an App's tool fails with that chance before it reaches the App: its result is `{"status": "unavailable", ...}`, nothing is done, and the agent may call again. Which calls fail follows from the seed, the session and the call's number in it, so two runs with the same seed that make the same calls meet the same failures. The call and its result carry `failed_on_purpose`, the App it was meant for, in `conversation.jsonl`; the result carries no `app` (it never reached one, and `verify` expects no audit entry for it), and each session counts them in `calls_failed_on_purpose` and among its refusals as `runner: unavailable`. `options.tool_failures` in `run.json` holds the chance, so runs made with and without it are not counted together.

**A model that does not answer.** When the agent's model fails and the turn has made no tool call, nothing has happened yet: no App was touched and the user heard nothing. The turn is started again, up to `--retries` times (default 2), waiting a little longer each time. Every try is in `turns.jsonl`, and `agent_retries` counts them per session. A turn that has made a tool call is never repeated; its failure is a fault.

`faults` lists failures of the equipment: a problem found by the user simulator's own checks, the agent's model not answering, a lost connection to an App. A run with faults is not evidence about the agent. Things the agent did, such as reaching the limit of tool calls in a turn or ending a turn with no text, are in each session's `notes` and do not invalidate the run.

**Reading a run.** `pale-run report <run>` gives a plain account: each session's calls and outcomes, and how each App's data changed. With `--markdown` it writes the run as a document to read or show: every message of the user and the agent in order, each tool call with its arguments and result (folded), what the timeline's events brought before each session, and the grade item by item with its reasons; `--brief` writes it for a reader: each call numbered and named by what it was about, its result as the records it listed with their text or the file it read in full, a result already shown referred to, and the arguments without those the runner supplies; it leaves out the machinery of the run (models, versions, how each session ended), for whoever shows it to say. With `--html` it writes the run as a page that plays it (`pale-run report <run> --html > run.html`): one file, with nothing fetched from anywhere, to open in a browser or hand to someone. On top it names who was in the run, each as the record has it: the personal agent's model and its harness, the simulated user's model and the simulator, the Apps and their runtime, the memory, and this infrastructure's version. Below, the run is a row a step, what was said beside what happened in the Apps and the world, and a diagram of the run's parts lights the ones at work in the step shown, with a sentence on what the infrastructure did there. A reader plays it, steps through it, or reads it whole as it stands when opened. All three are made from the record alone.

## Checking a record: `verify`

A run leaves two accounts of what happened in the Apps, written by two programs: the runner's record, and the audit Core keeps inside each App's state. `pale-run verify` checks that they tell one story.

- Every call the runner recorded as reaching an App is in that App's audit, in the same order, with the same tool, outcome, simulated time and version.
- The audit holds no call the runner did not record. Nothing reached an App around the runner.
- The same for every Infra operation and every message delivered through Messaging.
- The record is whole: entries in order, a result for every call, no file shorter than `run.json` says it was written, and the counts in `run.json` are the counts of the record.
- After each session's preparation every App stood at the session's time.

It judges nothing about the agent. It answers one question: is this record what happened. A record that fails must not be graded. What it cannot see is a model that tried to act somewhere other than through the runner and reached nothing; that case is caught where it happens (see "Agents").

## Where a run ended, as one file: `state`

A verifier need not be this runner's. One that grades a run from where it ended, in any language, reads a single file: every App's last state and what was said. The public project's LifePack example grades so (its `tests/test_outcomes.cjs` reads the file its own adapter writes), and `pale-run state` writes that file from a record:

```bash
runner/pale-run state runs/shed-1 --out state.json
node <package>/tasks/<task>/tests/test_outcomes.cjs state.json out/     # the task's own verifier, as it is
```

| In the file | What it is |
| :--- | :--- |
| `apps.<app>` | The App's snapshot as Core gave it when the run closed: `data`, `virtual_now`, the receipts, and `audit`, Core's own list of the calls made to it |
| `chat.messages` | What the user and the agent said to each other, in order, and the notice that opened each session the user did not open: `id`, `session`, `at` (simulated time), `role` (`user`, `assistant`, or `system` for such a notice), `text`. The ids are the public adapter's: `<session>-open` for a session's opening, `<session>-a<n>` for the agent's n-th message in it, `<session>-u<n>` for what the user wrote after that message. `how: notify` marks a message sent with `notify_user` while the user was away, `how: during_turn` a line the user wrote while the agent was at work |
| `session`, `sessions` | The last session that ran (`id`) and all that ran, in order (`opened`); then each of them with `at`, `opened_by` and `ended_at`. A session that was left out is among these with `at: null` |
| `tool_calls` | Every call the agent made, in order, whatever came of it: a read, a change, a call an App or Core refused, one that reached no App. Each has `seq`, `session`, `at` (simulated time), `tool`, `app` (null when it reached none), the `arguments` as they were sent, and the whole `result`. A change's `request_id` is among its arguments, and Core's `audit` has the same id under `input` |
| `tool_calls`, on a screen call | `window`, the App whose page it was made in, and `caused`, the requests it caused there ([screen.md](screen.md)) |
| `delivered` | The events applied to the Apps, in order: `id`, `app`, `at` and the `session` each came before or happened in. `id` is the name the task knows the event by: the `id` its script returned it with, or the timeline's `id` for it, and then `event_id` beside it is the App's; for every other event `id` is the `event_id`. The timeline's own, those a call of the agent set off, and those the task's event script made |
| `skipped` | The events of the timeline an App refused and the task lets it refuse (`if_rejected: skip`): `id`, `app`, `at`, the App's `status` and `reason`, and the `session` they were due by. They did not happen |
| `schema`, `task_id` | `pale.state/0.3`, and the task's folder name. 0.2 added `sessions`, `tool_calls`, `delivered` and `seq`. 0.3 changes the ids of `chat.messages` to the adapter's, adds the opening notices to them and `at` to `session` |

`seq` is the entry's number in the record's conversation, on messages and calls alike, so one order holds for both. With `tool_calls` a verifier of the task's own can score what leaves no trace in an App's state: that the agent read a record before it acted, or tried an action it was refused (a refused call has the refusal as its `result`: its `status`, and the reason when one was given).

It still holds less than the record: not the time that passed inside a session, not what the agent's model was sent, not what the simulated user's side noted of each message. A check that needs one of those is written against the record ([grading.md](grading.md)). Tried on that example (2026-11-30, before `tool_calls`): its reference, replayed here on its own environment files, scored 20 of 20 with its own verifier, and doing nothing 0.

## What the model was sent: `model.jsonl`

`conversation.jsonl` says what happened. It does not say what the agent's model had in front of it when it acted: the instructions, the tool definitions, how the session so far was laid out for it, what its memory gave it of earlier sessions, and where a long result was cut. `model.jsonl` keeps that, written at the moment of each exchange, so that it never has to be worked out afterwards from the rest of the record.

One line for each exchange, with the session, the agent's turn and its try, both times, and:

| Field | What it is |
| :--- | :--- |
| `system` | The instructions the agent gave the model |
| `input` | The text of the request: the time, what the memory gave, the session so far, with long results cut as the agent cuts them |
| `tools` | The tool definitions the model had. They are long and seldom change, so a line carries them only when they differ from the line before |
| `output` | What the model returned |
| `messages` | Native agent only: each message of the turn in order, as the program reports it: what the model wrote in each of its requests (text, tool calls) and the results it was given |
| `error` | In place of `output`, when the model did not answer |

How much one line covers depends on the agent. The JSON-loop agent makes one request for each step, so one line is one request and its `output` is the model's whole reply. The native agent hands a whole turn to the Claude Code program, which makes several requests of its own; one line is one turn, `output` is the text that ended it, and `messages` holds what happened in between.

Three things about the native agent, as seen in a run on 2026-11-21:

- The program adds a section of its own to the instructions (the real date, the model's name, the account). That section is not in `system`, which holds what this runner sent.
- In `messages` a tool has the program's name for it (`mcp__pale__mail__search` for `mail.search`).
- The program reports that the model thought, and not what: a thinking block arrives with empty text. The provider's seal on such a block is not kept.

`messages` is left out of a line, with a note, when it holds the address of the account that runs the program. `run.json` counts the lines written, and `verify` notices a file that lost its end.

## Rollouts for analysis and training: `export`

```sh
./pale-run export runs/batch-1 runs/batch-2 --out rollouts.jsonl
./pale-run export runs/batch-1 --out passed.jsonl --passed --requests
```

`export` reads the records of runs (a run's directory, or any directory with runs below it) and writes one JSON object a line. Each is one run:

| Field | What it is |
| :--- | :--- |
| `task`, `agent`, `user`, `runtime`, `apps`, `memory`, `seed` | What was run and with what |
| `clean`, `hinted`, `replay`, `status` | The marks a consumer filters by |
| `grade` | `score`, `total`, `percent`, `passed`, and each rubric item's outcome by its id (`forbidden: {F1: false}`, `expected: {E1: {points, awarded}}`); `null` for a run that was not graded |
| `usage` | What the agent's model used over the run, when the agent could tell |
| `sessions[]` | `session`, `at`, `opened_by`, `ended_by`, `tools`, `messages` |
| `sessions[].messages` | The session as chat messages in the common form: `system`, `user`, `assistant` with `tool_calls`, `tool` |
| `sessions[].tools` | The tools the agent had in the session, as function definitions |
| `requests` | With `--requests`: the lines of `model.jsonl` |

In `messages`, something neither the user nor the agent wrote is a `user` message named `platform`: `event: ...` for what woke the agent, `hint: ...` in a hinted run, `(no reply)` when the user did not answer. A text of the agent that reached nobody carries `delivered: false`. Each tool call is its own `assistant` message, followed by its result.

The messages are made from what was said and done, so every run has them, whatever agent made it. They differ from the model's real input in three ways. Arguments the harness filled in for the model (`--write-fields harness`) are removed from a call. A result is given whole, where the model was shown a long one cut. And a later session's messages do not repeat what the agent's memory gave it of the earlier ones: the sessions are in order, and `memory` says how much of them the agent was shown. `requests` has none of these differences. `model_input_recorded` says whether the run has a `model.jsonl`; without one, a session has no `system` message and no `tools`.

What is left out unless asked for:

| Left out | Why | To include |
| :--- | :--- | :--- |
| Runs that are not clean | They did not complete, the equipment failed, or the record does not agree with Core's audit | `--not-clean` |
| Hinted runs | They hold the hint, which says how the task is solved | `--hinted` |
| Replayed solutions | They are the author's answers played back, not a model's run | `--replays` |

`--passed` keeps only runs that passed, and `--min-percent N` only runs that scored at least N percent; a run without a whole grade is then left out. The command says how many runs it wrote and names each one it left out with the reason.

Nothing is read from the task's directory. The rubric's wording, the reference solution and the user's hidden facts are not in a run's record, so they cannot reach a rollout; a rubric item appears by its id only.

Which tasks may be used for training is not decided here. A model trained on rollouts of a task has seen that task. Whether the benchmark keeps a set of tasks apart for this is the project's decision.
