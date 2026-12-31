# What a task can ask of the platform

Task authors collected what their proposals need from the platform, as opposed to from one App, in [issue #135](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/issues/135) of the public repository. This page answers it row by row: what is here in version 0.3.7, what the author writes to have it, where the contract is written down, and what is not here. For an App that lacks an operation, see the App's own issue there.

"Here" means built, with tests on the real runtime. How far each part has been run with models is in [STATUS.md](../STATUS.md).

## The ten rows

| # | Need | Here | What the author writes | Contract |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Session runner.** Several sessions over simulated days, due events in order, every App's clock advanced, App state carried across sessions | Yes | `sessions` and `events` in `context/timeline.yaml`, each with a time and its UTC offset | [task-format.md](task-format.md), [task-world.md](task-world.md) |
| 2 | **Memory across sessions.** Earlier conversations the current request does not repeat | Yes | Conversations from before the task in `context/user/history.json`. What the agent keeps of them and of the task's own sessions is the run's choice, not the task's: `--memory full` (the default), `transcripts`, `none`, a retrieval or a memory system, the agent's own, or `search` | [task-user.md](task-user.md) section 2b, [memory.md](memory.md) |
| 2 | A long history that is searched, the most recent first, with paging (#258, #259) | Yes | The same file, and a run with `--memory search`: the agent has `search_conversations` (`query`, `before`, `limit` to 20, `cursor`) and `read_conversation` (`id`), and is shown nothing of that history | [memory.md](memory.md) |
| 3 | **Sessions opened without a user message.** A schedule, an event, a wake-up the agent registered | Yes | `opened_by: schedule` or `event` on a session; `wakeups.max` for agent timers, `wakeups.manage` to change them, `wakeups.observe` for selected App operations between sessions | [task-user.md](task-user.md) section 2, [task-world.md](task-world.md) |
| 4 | **A channel for the agent to message the user first** | Yes | Nothing: in a session the user did not open, the agent has `notify_user`. The message is in the record's conversation, and in the state file with `how: notify` | [agent-interface.md](agent-interface.md), [records.md](records.md) |
| 3 | A session that takes place, or not, by what the agent did or said (#74, #362) | Yes | On the session in the timeline: `only_if` or `unless` (a call of the agent), or `optional: true`, with which the task's `event_script` says whether it is held, when, and with what opening, from what was said and what the Apps hold | [task-world.md](task-world.md) |
| 5 | **User harness.** Fixed lines, scripted answers, a no-reply branch, the same in every run | Yes | `context/user/`: `persona.json`, `goals.json`, `script.json` (`facts`, `approvals`, `followups`, `no_reply`). By its rules alone the user needs no model and is the same in every run; a model can play the same person | [task-user.md](task-user.md) |
| 5 | A user no rule here describes: facts gated by the hour, a reader the task pins with its tests (#71, #529, #544) | Yes | `context/user/simulator.py`, the task's own code, with `make_simulator(task, model, reader)`: every command then plays that user | [task-user.md](task-user.md) section 7b |
| 6 | **Other scripted people** who answer the agent | In the author's words | `reactions` in the timeline: what another person does some time after a call of the agent, one answer or a chain (`follows`), naming the agent's own request (`{call.<field>}`, `{result.<field>}`). Several turns with one person inside a session, with `wait` | [task-world.md](task-world.md) |
| 7 | **A user message or a time jump inside a session** | Yes | `interjections` (a line the user writes while the agent works, such as "stop", with a call of the agent or, with `when: next_message`, on its next report or at the end of a silent turn); `wait`, given to the agent in a task with reactions, to let time pass until something arrives; `reply_after_minutes` for the time the user takes to answer | [task-world.md](task-world.md), [task-user.md](task-user.md) section 4 |
| 8 | **Events that depend on what the agent did** | Yes | By a call: `only_if` and `unless` on an event, and `reactions`. By the App's own rules: `if_rejected: skip` on an event the App may refuse, which then has not happened. By what an App holds: `event_script`, a script of the task's own asked before every session (new in 0.3.1; the contract of the adapter's pull request #322) | [task-world.md](task-world.md) |
| 9 | **Two variants from one saved state** | No | Core has no operation that restores a snapshot. Until it has, a variant is a task folder of its own that differs in the session where the paths part, and each run starts from the task's seeds | [STATUS.md](../STATUS.md), decision 18 |
| 10 | **Where hints are injected** | Yes | `tests/hints.md`, with `sessions: all` or the sessions named. It is shown at the start of each of those sessions in a run made with `--hint`, and in no other run | [grading.md](grading.md) |

## The two requests for every App

- **A forbidden action has to be callable.** Whether an operation exists is the App's. What is here: a call an App, Core or the runner refused is in the record with its arguments and the refusal, and a check reads it with `record.calls(...)`; a task's own verifier finds it under `tool_calls` in the file `pale-run state` writes ([records.md](records.md)). An attempt is scored as an attempt even though nothing changed.
- **A record of what the agent read.** Yes. The record's conversation has every call with its arguments and its whole result, reads included, and Core's own audit lists the reads on the agent's connection as well. `pale-run verify` checks one against the other.

## What the comments on the issue added

| Asked | Here |
| :--- | :--- |
| One audit record for attempts, with the action, its target, the outcome or the reason for a refusal, and the simulated time, also when the call was rejected before it reached an App | `tool_calls` in the state file, and `record.calls()` in a check: every call, refused ones with `status` and `message`, each with its simulated time |
| A reply of another person that targets the request the agent actually made, none when no request stands, and one bound to the request it was queued for when a request is cancelled and made again (#151, #152, #153) | `reactions` with `{result.id}` in the payload and `unless` on the reaction itself ([task-world.md](task-world.md)) |
| A hint injected in the sessions the author chooses | `sessions` in `tests/hints.md` |
| A script of the task's own that reads the saved state and makes the events before the next session (#310) | `event_script` |
| A built-in tool that works an App through its screen, with its calls and the App requests they caused in the verifier's file (#381) | `screen` in the timeline ([screen.md](screen.md)) |
| Search over several hundred conversations, newest first, with paging (#258, #259) | `--memory search` |

## Not here

- A start from a saved state (row 9), and so LifePack's checkpoints.
- Another person played by a model, turn by turn. Other people answer in the author's words, on the paths the author wrote.
- Several accounts of one App in a task, and delivery of what the agent sends into another person's account.
- An App that is not in the runtime's registry, shipped by the task.
- An event script asked inside a session.

The last three are asked for in open pull requests against the public project's adapter. They touch what an App and the runtime are, so they are for the environment and infrastructure leads to settle together, not for this repository alone.
