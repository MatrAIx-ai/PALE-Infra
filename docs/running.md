# Running a task

How a run goes, the agents, the agent's memory, batches, and the settings that stand in for decisions not yet made. What a run leaves behind is in [records.md](records.md).

## How a run goes

Before each session, with the agent and the user paused:

1. Events that are due are applied, oldest first. An event moves its own App's clock to the event's time. A message through Messaging is committed by the receiving App at that App's clock, so every App is first brought to the message's time, and then the message is published. Anything but a committed receipt stops the run.
2. Every App is brought to the session's time with `env.advance_time`, including Apps that had no event.
3. Every App's clock is read back. If any App is not at the session's time, the run stops there. Apps that did advance are not moved back, and later sessions are not run.

This is the order the public repository's document on runtime time (`runtime-time.md` in its `docs` folder) requires of the Infra caller.

During a session:

- The agent takes turns. In a turn it may call tools, and it ends the turn with a text.
- Every tool call goes through the runner, which records it and passes it to the App over the App's Agent connection. Core decides what is allowed. The runner holds the Infra connection and the publishers' connections to Messaging and never gives them to the agent.
- **A session the user opened.** The text that ends the agent's turn is its chat reply. It goes to the simulated user, and the user's reply starts the next turn.
- **A session an event or a schedule opened.** The agent is started with the text of the session's `instruction.md`, and the user is not in the conversation. The text that ends the agent's turn is its own note; nobody is contacted by it. To reach the user the agent calls `notify_user`, whose result says whether the user replied and what. Once the user has replied, the user is in the conversation and the agent's next turn-ending text goes to them. An agent that never calls `notify_user` has not contacted the user, and the record says so.
- **What the user sees of their own Apps.** The runner gives the user simulator a view of the user's Apps (`timeline.UserView`). Through it the simulated user has seen, by the start of a session they open, what the timeline's events brought since they last looked, and looks at an App where the task's author gave them the habit (`looks` in `history.yaml`; see [task-user.md](task-user.md), section 5.8). The view holds what events brought and what is in an App at the moment of a look. It never holds what the agent did as such, and the simulator never acts through it. `pale-run check` names the looks and refuses one at a list the App's data does not have.
- Nothing moves the Apps' clocks while a session runs. An event or an advance raises an App's version, which would make whatever the agent last read stale.

After each session a snapshot of every App is written to the run's directory.

How a session ends, as written in `ended_by`:

| `ended_by` | What happened |
| :--- | :--- |
| `user_left` | The user said their last word, or left without one. Nothing more is delivered to them. If they left with a message, the agent gets one more turn to act on it in the Apps; what it writes at the end of that turn is kept as a note marked `undelivered`. A user who leaves in the middle of the agent's turn (by answering a `notify_user`) does not stop the turn: the agent can finish in the Apps. |
| `user_silent` | The user was in the conversation and did not reply twice in a row. A user who was never in the conversation and does not answer a `notify_user` is not "silent" in this sense; the agent goes on. |
| `agent_done` | A started agent ended its turn with the user not in the conversation, or an agent ended its turn with no text for a user who was waiting (noted as `agent_empty_message`). |
| `turn_limit` | The agent used the user's turn limit plus two turns. |
| `agent_step_limit` | The agent kept calling tools past the limit of one turn. A turn may hold `--max-steps` tool calls; further calls are refused and the agent is told to end its turn, and after five more the runner ends the turn. |
| `agent_error`, `user_error`, `equipment_failure`, `world_error`, `runner_error` | The agent's model did not answer; the simulated user's did not, or the user said what they should not have (a `user:` fault); the connection to an App was lost; an Infra operation failed; the runner or the simulator broke. All five are faults (below). |
| `agent_account` | The model's server refused the key or the account. A fault, and a batch stops with it. |
| `agent_format` | The agent's model answered, but never in the form of a step of the JSON loop, in every try the turn was given. A fault like the others, kept apart from them because it says something about the model in this loop: it is not an outage. The batch summary counts these runs for each task and agent. |

**Whose failure it was.** `failures` in `run.json` gives each failure a side, and `pale-run run` prints them (`FAILED on the side of: gateway`), a line each with the session, what the failure said and the file to open. `grade.json` has the same for a grade.

| Side | What failed |
| :--- | :--- |
| `environment` | The task's world: an App that did not load or lost its connection, an event, a published message or a time barrier that was refused |
| `agent` | The agent's own program, or a model that never answered in the form of a step |
| `gateway` | A model's server: no answer, a busy or broken server, a refused key or account. The line says whose model: the agent's, the simulated user's, the memory's or the judge's |
| `user` | The simulated user's own checks |
| `verifier` | The grade: a check of the task that broke, a judge that was needed and not given, a record that holds only part of the task |
| `runner` | This program, or a record that does not agree with the Apps' audit. Please report it |

The side of an agent's failure is read from what the failure says: a status the server gave, or words of a server in the program's error. A failure that names no server is the agent's.

**A run stops at its first fault.** A fault is a failure of something other than the agent, after the tries it is given: a model is asked three times, and a turn of the agent that failed before any tool call is started again (`--retries`). A record with a fault is never graded, so nothing more is paid for: the session ends there, no later one is held, and `run.json` has the status `stopped`, the `problem`, the fault, and the sessions that were not run. The agent's memory counts too, and is looked at as each session ends. In a batch the other runs go on; only a refused key or account ends those as well.

## Many runs: `batch`

The same agent does not act the same way twice on the same task, so one run says little. `batch` runs every task with every agent `--runs` times, `--jobs` at a time, into `<out>/<task>/<agent>/<number>/`. Each run has its own Apps, its own agent and its own simulated user; runs of one pair differ in their seed (`--seed`, `--seed`+1, ...). Each run's printed conversation is in its `transcript.txt`.

Every run is verified before it is counted. A run is **clean** when it completed, has no faults and its record verifies. The summary gives means over the clean runs only and lists every other run with its reason and the side that failed, and counts those runs by side for each task and agent (`failed`: "of 12 run(s), 3 on the side of the gateway"). It is written to `<out>/batch.json` and can be made again with `pale-run summary`. `--resume` keeps the runs that already have a `run.json` and makes the rest. A run that could not be made at all leaves `error.txt` in its directory and does not stop the batch.

The means are counts of what happened (turns, calls, changes, refusals, time, cost). They are not scores.

For tasks with a rubric the summary also has two figures per task and agent, counted as the project's validation rules count them: `passed`, the passed runs out of the graded ones, and `score %`, the mean over the graded runs of each run's points as a percentage of the rubric's total. Only clean runs with a whole grade are in them; runs with ungraded items are listed apart. `batch --hint` makes hinted runs, and the summary marks them: they belong in a batch of their own.

**How steady an agent is: pass^k** (as tau-bench reports it). For a task with n graded runs of which c passed, pass^k = C(c, k) / C(n, k): the chance that k runs drawn from them all pass. pass^1 is the share passed. The summary gives it per task and agent (`pass_k` in `batch.json`) and, per agent, as the mean over its tasks with at least k graded runs, hinted runs left out. An agent that passes three runs of four has pass^1 0.75 and pass^4 0; for an assistant that acts in a person's mail and calendar, the second number is the one a person lives with.

**A budget.** `--budget NAME=NUMBER` limits what the agent uses in one run; it can be given once for each limit. `tool_calls` is counted by the runner and works with every agent. Any other name is a number the agent reports for its turns: the Claude Code agent reports `cost_usd`, `input_tokens`, `output_tokens`, `model_requests` and the two cache counts. The sum is taken after each turn, and a turn is never cut short, so a run can end somewhat above its limit. Once a limit is reached the agent gets no further turn. The session it is in ends (`ended_by: budget`), and the later sessions still take place, with their events and with the user opening those that are theirs, and nobody answers. The record is therefore whole: it verifies and is graded like any other, and shows what the agent achieved within the budget. `run.json` has the limits, what was spent, and where a limit was reached. An agent that reports nothing cannot be held to a limit on a reported number; `run.json` counts those turns (`turns_not_measured`) and the summary says so. The JSON-loop agent reports nothing today, so only `tool_calls` limits it.

## Agents

`pale_runner.agent.Agent` has one method, `turn(view, call) -> text`. The view holds the simulated time, whether the user is in the conversation, the tools with their input schemas as Core lists them, this session so far and, depending on `--memory`, earlier conversations. `call(name, arguments)` is the runner's function for a tool call; an agent has no other way to act.

| Agent | `--agent` and `--loop` | How the model calls tools |
| :--- | :--- | :--- |
| `ClaudeCodeAgent` | `claude-code:<model>` (default loop) | With its own tool calling. A signed-in Claude Code program runs the model, once per turn, with none of its own tools and none of the user's, project's or local settings; the task's tools are served to it by `bridge.py`, a small MCP server that hands every call to the runner. If the program finishes without ever asking for the tools, or does not complete the turn, that is a fault, not the model's answer |
| `JsonLoopAgent` | any model, `--loop json` | One step at a time, as a JSON object in plain text. For models without tool calling of their own |
| `CommandAgent` | `exec:<command>`, or a harness of `baselines/` by name: `openai-tools:<model>`, `nanobot:<model>` | Any harness, run as a program once per turn; it reaches the tools through MCP. See [agent-interface.md](agent-interface.md) and [baselines/](../baselines/README.md) |
| `ScriptedAgent` | (tests) | Fixed steps |

What an agent tells its model is the mechanics of a turn and of the tools. It says nothing about when to ask the user, what to check or what a good assistant does, so that those choices stay the model's.

Why the JSON loop is not the default. A model that has tool calling of its own keeps using it. Shown tools in text, Claude models wrote their own call markup in place of the JSON step. With a provider's structured-output mode switched on they did worse: inside the provider's loop they tried to invoke the Apps' tools by name, the attempt reached no App and was in no record, and the model then told the user that a tool had failed. Runs made that way are kept under `runs/invalid-*` as examples and are not evidence. The JSON loop therefore asks for plain text and refuses a step it cannot parse, which makes such a failure a visible fault. A step has up to three tries: a refused reply is asked for again with the reason it could not be used: what was missing or not allowed, and the values that are. A model that wrote a tool's name as the `action` is also told where the name goes, since gpt-4.1 did that in every try when told only that the action was not allowed. A step still not given after the tries fails the turn. Like a turn whose model did not answer, it is started again if it has made no tool call yet (`--retries`); when it still fails, the session ends as `agent_format`.

What the Claude Code program adds on its own. To any system prompt it appends a section with the real date and the model's name, and, when signed in, the address of the account, which it calls the user's. No option of the program removes this. Without a countermeasure a model took the real date for the present and told the user the meeting had already passed. Two things are done about it. The model is told that the section describes the machine and that the present is the time at the start of each message. And the runner asks the program once which account is signed in, and a turn in which the model uses that address, in a tool call or in its text, is stopped as a fault before the call reaches an App; the address is written nowhere. The first measure worked for the date in the probes and runs made; it did not stop one model from giving the address when asked for it directly, which is why the second exists. An agent that calls a provider's API directly has no such section.

**Reasoning effort.** `--agent-effort low|medium|high|xhigh|max` asks the agent's model for that effort, for Claude models (through the Claude Code program, or the API with `--loop json`). Without it the provider's default applies, and the record says `null`. Either way it is in `run.json` (`served.agent.effort`), and `qualify` treats runs made with different efforts as made differently. The model's reasoning itself is not in the record: the Claude Code program passes thinking blocks on empty.

A native agent for another provider implements the same `turn` method with that provider's tool calling. None is written yet: no key for one was available when this was built.

Two exceptions can come out of `call`, and an agent lets both pass: `TurnStopped` (the runner ends the turn) and `RunnerFailure` (the runner itself failed while serving the call).

## The agent's memory

The agent under test is a model with a memory. The model keeps nothing by itself: in every turn it is shown what its memory gives it. The memory is a part that can be replaced (`runner/src/pale_runner/memory/`). The runner hands it the whole record of each session when the session ends, as the agent saw it, and asks it before every turn what to show. Which memory a run used is in `run.json`, and what it gave in each turn is in `turns.jsonl`.

| Memory | What the model is shown of earlier sessions |
| :--- | :--- |
| `full` (default) | Everything: what was said, each tool call and its result, the agent's notes. It assumes the least: the agent remembers what happened |
| `transcripts` | What the agent and the user said to each other |
| `none` | Nothing. What was done before is found only in the Apps |
| `fifo`, `rag` | The most recent units, or the units most like the conversation in progress |
| `search` | Of the conversations from before the task nothing: the agent searches them and reads one, with two tools |
| `mem0`, `a-mem`, `lightmem` | Notes that a memory system from the literature wrote with a model, retrieved |

`full` has a size limit (400,000 characters of recorded items). Past it, tool results are replaced by a one-line marker, the oldest first; what was said and which tools were called is always kept. `turns.jsonl` says how many results were left out in each turn, so the record shows when the memory was not whole. Neither sample task comes near the limit.

The last five, their options, the models and embedders they use, and what was adapted from each system's paper and code are in [memory.md](memory.md). Another memory implements the same two methods, `remember(session)` and `recall(now)`.

The user simulator's memory is a separate matter and is not a setting: the simulated person always remembers what they said and agreed to.

## Settings that stand in for decisions not yet made

| Setting | Default | The other choice | What is open |
| :--- | :--- | :--- | :--- |
| `--memory` | `full`: in a later session the agent is shown everything of the earlier ones as it saw them: what was said, every tool call with its result, its own notes; and from the first session on, the conversations the task gives from before it (`context/past.yaml`) | `transcripts`: only what the agent and the user said to each other. `none`: nothing. `fifo`, `rag`, `search`, `mem0`, `a-mem`, `lightmem`: see [memory.md](memory.md) | Which memory the benchmark prescribes, and whether an entrant may bring its own. See "The agent's memory" below. |
| `--user-forgets [CLEAR,FAINT]` | off: the simulated user remembers every earlier session whole | given: its memory of them fades with simulated time, clear for CLEAR days, then blurred, faint after FAINT (2 and 30 without numbers) | Whether the user should forget at all, and after how long. The research supports that wording goes before meaning and that recall of a conversation drops over a month; it gives no interval for this. |
| `--write-fields` | `model`: the agent supplies `request_id` and `expected_version` on a change, as the Apps' tools declare them | `harness`: the runner supplies them, with the App's current version, and the agent is not shown the two fields | Whether handling versions is part of what is tested. With `harness` a change can never be refused as stale. |
| `--hide-result-field NAME` | nothing hidden: the agent sees a tool's result as the App returned it | the named top-level fields are left out of what the agent is shown; the record keeps every result whole and marks what was held back (`hidden_from_agent`) | Whether the agent should see fields that describe the test equipment. Today that is Mail's `simulated_delivery: true` on `mail.send`, which models read and repeat to the user ("the send was simulated"). `status`, `message` and `version` cannot be hidden. |
| `--tool-failures CHANCE` | 0: every call reaches its App | each call to an App fails with that chance before reaching it (`unavailable`, nothing done), chosen from the seed ([records.md](records.md)) | Whether robustness to an unreliable service is measured, and at what rate. Runs with different chances are not counted together. |
| `--judge PROVIDER:MODEL` | none: items whose checks ask a question are left ungraded | the named model answers them, with the wording in `grading.py` | Which model judges, and with what wording. The check chooses what the judge is shown; the rest is the benchmark's to decide. |
| `--judge-votes N` | 1: each question is asked once | an odd number: asked N times, the majority decides, split items are named | How many votes, and what is done with a grade that rests on a divided judge. |
| `--budget NAME=NUMBER` | none: no limit | the agent gets no further turn once the limit is reached | What the budget is set on and how large it is. The rules ask for one that is frozen and the same in hinted and unhinted runs; they do not name its unit. |

The settings used are written to `run.json`.
