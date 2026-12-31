# Changelog

This infrastructure has one version number. A release is the tag `vX.Y.Z` on `main`, and `pale-run --version` says which one you have. Before 1.0, the middle number goes up when a task, a record or a command made for the version before may no longer work as it was.

## 0.3.7 (2026-12-31)

A run or a grade that fails says whose failure it was. A task and a record of 0.3.6 are read as before.

**Added**

- `failures` in `run.json` and in `grade.json`: each failure with its side (`environment`, `agent`, `gateway`, `user`, `verifier`, `runner`), the session, what failed in a sentence, what the failure itself said, and the file of the record to open. `pale-run run` and `pale-run grade` print them a line each, and Harbor gets them in `metadata.pale`. [docs/running.md](docs/running.md)
- The batch summary counts the runs that are not clean by the side that failed, for each task and agent.
- A task made by `pale-run adopt` from a package whose verifier asks a model of its own is graded through Harbor: its image has the Python packages the package's own image pins, and `PALE_JUDGE` given to Harbor's verifier reaches the package's verifier. [docs/adopt.md](docs/adopt.md)

**Changed**

- A judge whose server does not answer leaves its item open as a failure of the gateway. It was reported as a check of the task that broke.

## 0.3.6 (2026-12-30)

An App can be a service reached over HTTP, and two faults found when packages built on the public adapter were run with an agent of Harbor's are fixed. A task and a record of 0.3.5 are read as before.

**Added**

- An App that is a service. `served` in the timeline names the addresses of an App's two connections, and the runner speaks MCP with it over HTTP where it starts every other App as a process. The task may give the command that starts the service and a token by the name of its variable. The address is this machine's, a private one or a service of the task's compose file. [docs/served-apps.md](docs/served-apps.md)
- `--memory full --memory-option limit=<characters>`: how much of the earlier sessions the agent is shown before the oldest tool results are left out.

**Fixed**

- With an agent of Harbor's own, a task with long sessions stopped at the start of a later one ("Argument list too long"). The earlier sessions are now held to what Harbor can hand its agent in one turn, and a text that still does not fit fails the turn with what to change.
- A fixed reply of the user that matches any message answered the assistant's closing courtesy too, and that answer the next, until the session's turns ran out. The same reply is no longer given again to a message that asks nothing and follows no change in an App.

**Checked**

- Through Harbor in a container: a reference that is a script, and a task with a screen, with Harbor's oracle, this repository's baseline harness, Claude Code and Hermes Agent. [docs/harbor.md](docs/harbor.md)
- Two packages built on the public adapter, with the agent, model and judge their authors used: the scores here are the ones the authors report. [docs/adopt.md](docs/adopt.md)

## 0.3.5 (2026-12-28)

Two things. The agent can be given a screen: an App's own page, worked with a pointer and keys. And a task package written for the public project's adapter (`scripts/lifepack` there, with its pull request #322) now runs here as it stands, its user's reply rules and its reference solution included. A task and a record of 0.3.4 are read as before.

**Added: a screen for the agent**

- A screen for the agent. `screen` in the timeline names the Apps that have a window on it, and the agent is given six tools (`screen_look`, `screen_click`, `screen_drag`, `screen_type`, `screen_key`, `screen_scroll`) that work an App's own page with a pointer and keys; with `tools: false` it has the window and not the App's tools. Each call is recorded with the requests it caused in the App (`caused`, with Core's `request_id`), in the record and in the file `pale-run state` writes, and with a picture of the window; `pale-run verify` checks them against Core's audit. The page is served by the public runtime's Web Host and shown in a headless Chromium, which the machine has to have (`PALE_BROWSER`, or one Playwright installed; `--build-arg SCREEN=1` for the world image). [docs/screen.md](docs/screen.md)
- A change made in a window of the agent's screen is seen by the timeline's conditions and reactions as a call of its tool, with the same arguments.

**Added: a package written for the public adapter, run as it stands**

- `pale-run adopt` reads the two things that adapter adds. A session with `opened_by: system` is written as one a schedule opens (the notice is the opening, the user is away), where `adopt` refused the task until now. `event_script` is carried as it is, where it was left out: the runner already asks such a script with the same contract.
- Fixed replies of the user: `replies` in `script.json`, with the meaning of the public adapter's reply rules (the first rule of the session that matches the assistant's message by `question`, `pattern` or both and has uses left answers with its text; with none the user does not reply). `pale-run adopt` now carries a package's rules as they are, also those with a `pattern`, several in a session, and those of a session a system notice opens; before, only a single rule on a question was carried. Of the 79 rules of nine tasks built on the adapter, all are carried, where 4 were.
- A package's own reference script is run as it is. `solution/reference.yaml` may name a script and its paths with what each ends with (`script`, `variants`); the runner starts the script for each session and gives it a `lib.cjs` whose `withConns` sends every call to the runner, so its tool calls are the agent's and its `chat.send` is the agent's message, answered by the task's user. `pale-run adopt` writes that file from the package's `solution/variants.json`, where before the reference was left for the author to write again; `validate` holds every path to the score, the pass and the forbidden items the package states.
- `pale-run adopt` no longer refuses a package for what the adapter itself does not read: a `history.json` of another kind, keys of `meta.json` and `permissions.yaml` this runner does not know, goals in a schema of the package's own, a persona without a person's id. Each is kept under `adapter/` and listed. All nine tasks of eight packages built on the adapter's pull request #322 are now written and load, where two were refused and one did not load.
- A gate in the rubric: `gate: <words>` beside `pass_mark`, and a function `gate(run)` in the checks. Where it is false the run does not pass, whatever it scored; it carries no points. `adopt` writes one where a package's own pass rule has more than a pass mark and no forbidden item, and takes the package's verifier's word for it.
- An event of the timeline may have a second name, `id`, beside its `event_id`. `adopt` writes it where a package's timeline names an event otherwise than the event's file does.

**Fixed**

- A task's event script and its verifier were told an applied event by its `event_id`, and the adapter tells them the `id` the script returned it with (or the timeline's). A script that gives its events an `event_id` of their own and looks for them among `delivered` by its own `id`, as the packages do, did not find them, returned them again and stopped the run. `delivered` and `fixed` now name each event as the adapter does; the file `pale-run state` writes does too, with the App's `event_id` beside where the two differ, and `run.json` has the names under `events_known_as`. For a task whose events have one name, nothing changes.
- With Harbor's `claude-code` agent, Claude Code's own timers (`ScheduleWakeup`, the Cron tools, `RemoteTrigger`) were left on. They wait on the machine's clock, not the task's, and one is named like the task's `schedule_wakeup`; an agent that sets one waits until Harbor's time limit. They are taken away with its other own tools.
- The file `pale-run state` writes (`pale.state/0.3`) names chat messages as the public adapter does (`<session>-open`, `<session>-a<n>`, `<session>-u<n>`), has the notice that opened a session the user did not open (`system`), and the last session's time: verifiers written for the adapter find a session's opening and its time by those. Until now the ids were this runner's own (`m<seq>`), and such a verifier found no opening.
- When a package's verifier failed, the reason shown was the end of its output, which could leave out the line that names the error. That line is now shown first.

## 0.3.4 (2026-12-21)

For tasks that test proactivity, and what running them with models brought out. A task and a record of 0.3.3 are read as before.

**Added**

- `due` in the timeline: what falls due in an App as time passes, fired by the runner. A rule names the records (an App, a collection in its data, the field with their time, what a waiting one looks like) and the event applied for each at that time; the runner reads the App's state each time time is about to pass, so a reminder the agent set in the session before fires like one of the seed. Written to the form the public repository's reminders App describes (its #191), and tried once against that App's own example data ([docs/task-world.md](docs/task-world.md)).
- The sample task `boiler`, about proactivity: the user asks for one thing while an offer nobody mentions lapses at noon; three mails arrive while she is with patients, of which one warrants a message and two do not; the agent sets itself a check and cancels it when the answer comes. A reference, another accepted way, and four controls, one of them an agent that messages her every time. [docs/proactive.md](docs/proactive.md) says how such a task is written and graded.
- `if_rejected: skip` on a timeline event: when its App refuses it by its own rules (what the event is about is not there, or no longer open), the event has not happened and the run goes on, where until now the run stopped. `run.json` lists such events under `events_skipped` with the App's status and reason, the file `pale-run state` writes has them under `skipped`, and `pale-run check` lists them on its walk. What Core itself turns away is never skipped, a task may name the refusals it lets pass (`{skip: [status, ...]}`), and a refused event wakes no agent that watches for App activity ([docs/task-world.md](docs/task-world.md)). Asked for in the public repository's #386 and #387.

**Fixed**

- A task run through Harbor a session a step did not finish when App activity opened a session (`wakeups.observe`): the step ended before that session, the next step was spent on it, and none was left for the task's last session. Such a session is now held in the step of the session before it, as a timer of the agent's is.
- The tool `list_wakeups` was refused by OpenAI's API behind some servers, and with it every tool of the request: its definition left out the empty list of required arguments, which such a server filled with null. It is written out.
- `setup.sh` on Debian or Ubuntu without the package `python3-venv` left a half-made `.venv` with no pip, which its next run took for a whole one and stopped at "No module named pip", also after the package was installed. It now removes what it could not finish and names the package; a `.venv` without pip that was there before is named and left alone.
- The world image took this checkout's `runs/` folder with it, and with it any task kept beside a record there, which the agent's user could read. `docker/harbor-check.sh` reported it as a failed isolation check. `runs/` is left out of the image.

## 0.3.3 (2026-12-16)

Existing LifePack 1.0 submissions keep their tools, session schedule and scoring rules. No repackaging is required. Tasks that use the new timeline options need a runner that supports them.

**Added**

- Set `wakeups.manage: true` alongside `wakeups.max` to let the agent list, update and cancel its pending timers. Updates preserve the timer id. Cancelling a timer leaves the creation limit unchanged. See [timer management](docs/task-world.md).
- Use `wakeups.observe` to wake the agent on selected App operations between sessions. Authors can allow subscriptions, group nearby events and cap the number of extra sessions. The agent sees operation names and can read the App through its usual tools. This option works independently of timers. See [event wake-ups](docs/task-world.md).
- Pass `--trace-observations` to `pale-run run` or `pale-run batch` to index the runner's view, tool results and delivered notifications for each attempt in `turns.jsonl`. See [run records](docs/records.md).

## 0.3.2 (2026-12-15)

What the authors of the public repository's tasks asked for while writing them for this runner. A task and a record of 0.3.1 are read as before.

**Added**

- The parts of one rubric item may be items of their own, named with a letter: `E1a`, `E1b`, and `F` alike. `pale-run adopt` keeps such ids ([docs/grading.md](docs/grading.md)).
- A session may be left out and the task goes on: `only_if` or `unless` on it in the timeline, by a call of the agent; or `optional: true`, with which the task's `event_script` says through its second function, `opens`, whether the session is held, and may give it its time and its opening from what was said and what the Apps hold. `run.json` lists them under `optional_sessions`; one left out is not "not run". `pale-run check` asks about each ([docs/task-world.md](docs/task-world.md)).
- An interjection with `when: next_message`: the user writes it in answer to the next thing the agent tells them after the call that set it off, or as the turn ends when the agent told them nothing ([docs/task-world.md](docs/task-world.md)).
- A task's own code for its user, `context/user/simulator.py`: every command that plays the user then plays that one, with no wrapper around `pale-run`. `run.json` has the file and its digest, `user_code` ([docs/task-user.md](docs/task-user.md), section 7b).
- A grade names the sessions that were not held and why (`sessions_not_held` in `grade.json`, and under the printed score), and `pale-run check` tells the author which checks name a session that may not be held.
- `lifepack coverage`: several date fields of one record, each a day of the history, separated by commas (`"created_at, merged_at"`).

**Changed**

- A run stops at its first fault (the agent's model, the simulated user's or the memory's failed after its tries, or an App's connection was lost), with the status `stopped` and the reason in `problem`. Until now it went on to the last session unless an App or the account was lost, and the record could not be graded all the same ([docs/running.md](docs/running.md)).

**Fixed**

- `lifepack coverage` counted all records without an `id` of one source as a single record. Each is counted now, named by its place in the source (`#1`).

## 0.3.1 (2026-12-07)

What the open issues of the public repository ask of the platform and this side can give alone ([docs/capabilities.md](docs/capabilities.md) answers its issue #135 row by row). A task and a record of 0.3.0 are read as before; one command changed what it answers, `qualify`, to follow the project's rules.

**Changed**

- `qualify` follows the project's rules as they now stand: a task qualifies when one model of the roster meets every threshold by its own runs, and the roster is the project's of 2026-12-01 unless `--roster` gives another. A roster's entry is a model's id, whatever harness ran it. Until now every model of a roster had to meet them, and without `--roster` each model was judged by itself and the command ended with 0 when all of them met them: it now ends with 0 only when a model of the roster does ([docs/grading.md](docs/grading.md)).

- A run stops at once when the model's server refuses the agent's key or its account (a key that is not valid, no credit left), and a batch starts no further run: the record says `stopped`, with the server's words and the fault `agent_account`, and `batch` and `handin` end with status 4. Until now every session and every run of the batch was tried and each ended as `agent_error`. A server that is busy or down is handled as before. `--resume` makes the missing runs once the account is put right.

**Added**

- `pale-run handin <task> --agent NAME:MODEL --out DIR`: what the project asks for with a task, in one go. The task's own checks, the unhinted rollouts and the hinted run of one model, the comparison with the thresholds, and every run added to the package's evidence under an id of its own. Each step is the command that existed for it ([docs/first-task.md](docs/first-task.md), section 5a).
- `pale-run adopt <task> --out DIR`: a task written for the public repository's `harbor-steps` adapter, written out as a task this runner runs. The package's files are copied unchanged; the timeline, the user's files, the rubric, the hint and `task.toml` are written in this runner's forms, the package's own kept under `adapter/`; every item is graded by the package's own verifier. A reply rule is carried only where the user here then does the same, to the word; what is not carried is listed with its reason, in the output and in `adapter/NOT-CARRIED.md`. The reference solution is not converted ([docs/adopt.md](docs/adopt.md)).
- Events that follow from what an App holds: `event_script` in the timeline names a script of the task's own, which the runner asks before every session and whose events it applies with the timeline's own. It is given every App's snapshot, what was said, and the events applied so far, by the contract proposed for the public project's adapter (its pull request #322), so one script serves a task in both. `pale-run check` asks it on a walk in which nobody acts; `run.json` lists what it made (`events_from_script`); a packed task keeps it. Between sessions only ([docs/task-world.md](docs/task-world.md)).
- The file `pale-run state` writes for a task's own verifier has every call the agent made (`tool_calls`: reads, changes and refused calls, with arguments, result and simulated time), the sessions held (`sessions`) and the events applied (`delivered`); messages and calls share one order (`seq`). Its schema is `pale.state/0.2`; nothing of 0.1 changed ([docs/records.md](docs/records.md)).
- [docs/capabilities.md](docs/capabilities.md): what a task can ask of the platform, need by need, with the file that gives it, where its contract is written, and what is not here.
- `pale-run report --html`: a run as a page that plays it. One file, made from the record alone: who was in the run (the personal agent's model and harness, the simulated user, the Apps, the memory), then every step, with the part of the infrastructure at work in it. A run through Harbor is shown in Harbor, whoever's the harness was: the record now says what the runner was started inside (`shell` in `run.json`, told by PALE's layer for Harbor). The record also has the task's own name (`task_name`, from its `task.toml`), since in Harbor every task's folder is `/task`.
- `docker/harbor-check.sh` keeps, for each run with a model, the run's page (`pages/<name>.html`) and its record (`records/<name>.tar`), says in a few lines of the report what happened in it, and puts them with the report and each check's output in one file to carry elsewhere (`pale-runs.tar.gz`). A run that got no reward is kept too, when it left a record.
- A reaction (what another person does in answer to the agent) can name the agent's own request and be withdrawn with it. Its payload may take values from the call that set it off: `{call.<field>}`, a field of the record the call is about, and `{result.<field>}`, a value the App answered with, such as the `id` of the request the agent made. It may have `only_if` or `unless` of its own, looked at when its time comes, whose `with` may take the same values ("the approval comes unless the agent has withdrawn that request"). One held back has not happened, and a request made again is answered as the new one. `run.json` has `held_back` on such a reaction and lists under `reactions_not_set_off` a call that lacked a value a reaction takes ([docs/task-world.md](docs/task-world.md)).
- The memory `search`: the agent is shown nothing of the conversations from before the task and looks them up, with `search_conversations` (every word of the query, the most recent first, a page at a time, `before` for what is older) and `read_conversation`. For a task whose deciding conversation lies somewhere in a long history. It uses no model, and its lookups are in the record ([docs/memory.md](docs/memory.md)).
- The sample task `flight`: the infrastructure in one run, with only the user and the agent talking. An airline moves a flight three times in three days and nobody answers its notices. It has a conversation from before the task, two Apps, mail that arrives between three sessions, a last session that a notice opens while the user is away, a reference, another accepted approach, and a control for each of its two forbidden items.

## 0.3.0 (2026-12-02)

Harbor at the centre: Harbor is the shell, the runner the engine inside it, and the agent under test may be one of Harbor's own. In a container the new way of running has passed with this repository's harnesses and with three of Harbor's agents (Hermes Agent, Claude Code, mini-swe-agent), in one go and a session a step ([docs/harbor.md](docs/harbor.md), "What has been checked").

**Changed**

- Through Harbor the runner is started once and driven session by session, for every agent. Its record is written in a folder of its own and handed to Harbor when the run is over.
- Where Harbor has an agent, Harbor's is used: the harnesses for Hermes Agent and the Claude Agent SDK are gone from `baselines/`, in favour of `harbor:hermes` and `harbor:claude-code`.
- An agent is told the day of the week with the time ("It is now Friday, 2027-03-12T18:00:00-05:00."), as the simulated user always was.

**Added**

- Harbor's own agents as the agent under test: `--ak harness=harbor:<name>`, beside the harnesses of this repository. Every agent speaks to the user the same way, by the text that ends its turn. Each is told the earlier sessions when a session begins (`--memory full`), unless the run leaves remembering to the agent.
- A task run a session a step: `pale-run lifepack steps` writes a task with a Harbor step for each session.
- A run driven from outside: `pale-run run --control`, `pale-run control`, and `--agent outside:<label>` for an agent another program starts.
- A turn's `new`: what to tell an agent that keeps the conversation itself.

## 0.2.0 (2026-11-30)

**Changed**

- A task's environment files are the Apps' own task data: each App's folder holds `seed.json`, `binding.json`, `policies.json` and, for files' contents, an asset package. The single `seed.json` of before is no longer read ([docs/task-world.md](docs/task-world.md) shows the form).
- A record's `agent-state/` holds a harness's files only, up to 256 MB; `run.json` counts what was left out.

**Added**

- `pale-run state`: where a run ended, as one file for a task's own verifier.
- The bundled harnesses by name: `--agent openai-tools:<model>`, `hermes-agent:<model>`, `nanobot:<model>`.
- An easier first run: a missing key is said at once, one server needs one pair of variables, and `pale-run run --help` lists the models and their keys.
- The version, in every `run.json` and every package's manifest.
- [demo/offer-start-date](demo/offer-start-date/README.md): the project's LifePack example, run here with one command.

**Fixed**

- Keys are kept out of everything a harness leaves in a record.
- A harness's folder for a run is read safely: no links followed, no file read whole.
- Harbor's run script: the keys file is always removed, and extra options are quoted.

## 0.1.0

What `main` held before. It was not tagged.
