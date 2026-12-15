# A task written for the public adapter, run here

The public repository documents one way to run a LifePack task: its `harbor-steps` adapter (`scripts/lifepack/` there). A task written for that adapter has the folder layout this runner reads, and other contents in a few files. `pale-run adopt` writes those files in this runner's forms from the package's own, so that the task runs here with any agent harness, a simulated user, the memories and the record ([running.md](running.md)). The task itself is not rewritten.

## The command

```sh
runner/pale-run adopt <package>/tasks/<task-id> --out tasks/<name>
runner/pale-run check tasks/<name> --all
runner/pale-run run tasks/<name> --agent openai-tools:<model> --out runs/<name>
```

`--out` must not exist: `adopt` writes a new folder and changes none. The task's primary domain is taken from the package's `manifest.json`, else from the one domain that `task.toml`'s keywords and tags name; with neither, give `--domain NAME` (and `--secondary-domain NAME`, as often as needed). It needs no runtime and no model. It ends with what it took as it is, what it wrote, what it did not carry, and the next commands; exit status 0, 1 when the written task does not load yet (the output says why), 2 when nothing was written.

## What it writes

Every file of the task is copied unchanged. The files below are then written in this runner's form, and where the package had a file of that name, its own is kept under `adapter/<the same path>`. The package's `tests/` is kept whole as `tests/adapter/`: Harbor brings a task's `tests/` to the verifier and nothing beside it, so what the package's verifier reads has to be inside.

| File | From what |
| :--- | :--- |
| `context/timeline.yaml` | The package's sessions, times and events. `opening: instruction.md` and `opening: script:<id>` become the opening itself; an event's `payload: <file>` becomes the event, in the file ([task-world.md](task-world.md)) |
| `context/user/persona.json` | `name`, `person_id`; `background` and `communication` as the summary; as examples, what the package has the person say (the openings and the replies). The two phrases this runner requires are stock wording |
| `context/user/goals.json` | For each session, every goal's `summary`, and the words of the package's `no_reply` for that session; the session's limits |
| `context/user/script.json` | The reply rules that have an equal here (below), and silence where the package's user does not answer |
| `tests/rubrics.yaml` | The package's items, points and pass mark. An item's name is its `title` and `rule`. Ids that are not of the form `F1`, `E1` or `E1a` are numbered in order |
| `tests/test_outcomes.py` | One check per item. It writes the run's end as `pale-run state` does, runs the package's verifier once per record through the package's own `test.sh` (`PALE_STATE_FILE`, `PALE_LOG_DIR`), and gives each item its result |
| `tests/adapter/rubrics.json` | The package's rubric as the adapter's build converts it, which the verifier reads |
| `tests/hints.md` | The package's hint under this runner's header, for every session ([grading.md](grading.md)) |
| `tests/user-selftest.yaml` | A case for each session that holds the user here to the package's reply rules |
| `task.toml` | The package's, every line of it, with `[metadata.pale]` added (format, time zone, domains, Apps) and where Harbor finds the task and the record (`[verifier.env]`, `[solution.env]`). The timeouts the package states stand |
| `environment/Dockerfile`, `environment/docker-compose.yaml`, `tests/test.sh`, `solution/solve.sh` | What a run through Harbor needs, the same in every task of this repository ([harbor.md](harbor.md)). The adapter's own build its image, run its verifier on a state file and call its reference script; they are kept |
| `adapter/NOT-CARRIED.md` | What the task does not have of the package, each with its reason and the file to edit |

The verifier is run in a copy of `tests/adapter/`, among the package's own files, so a verifier that reads its own `rubrics.yaml` finds it and not this runner's.

## Reply rules

The adapter tries a session's rules on each message of the agent; the first that matches and has uses left answers with its text, and with none the user does not answer. A rule is carried only where this runner's rules-only user then does the same, to the word ([task-user.md](task-user.md), sections 5 and 6):

- **A session with no rule.** The user answers nothing. Here: `no_reply` from the first turn, which code holds whoever plays the user.
- **A rule that matches `question` alone.** Its text to every message with a question mark, `max_uses` times, then no answer. Here: a fact whose cue is the question mark and whose fixed wording is the text, `no_reply` after `max_uses` answers, and `max_nudges: 0`. The cue is in every question the rules-only reader finds, so neither the approval default nor the persona's "I don't know" answers in its place.

Not carried, and listed with this reason in the output and in `adapter/NOT-CARRIED.md`:

- **A rule with `pattern`.** It is a regular expression on the whole message. Rules here match the author's cue words, and no rule answers the words of a whole message with one fixed line and nothing else.
- **A second rule on a question in one session**, and a rule in a session the user does not open.

Nothing of a rule that is not carried is written. In its session the user answers as the carried rule says, or not at all.

## What else is not carried

- **The reference solution.** The package's is a script against the adapter's own library. `validate` needs `solution/reference.yaml`, and each other path as an accepted approach or a control, written by the author ([grading.md](grading.md), "Reference solutions"). Until then `check --all` says that part is missing; its other three parts pass.
- **`end` of the timeline.** In the package it is an instant; here `end` holds early endings. It is not stated, and a run ends with its last session. The verifier holds its cutoffs to its own rubric.
- **A conditional event** (`when`, `condition`), which the adapter does not run either: left out and listed.
- **Fields with no place here**: the persona's `relationships`, `preferences`, `timezone`; the goals' `depends_on`, `changes_when`, `complete_when`; the rubric's `cutoff`, `partial`, `note` (the verifier still reads those in its `rubrics.json`).
- **Harbor's settings in a `task.toml` table written inline**, or one whose `env` is on one line. `adopt` adds under a table's own heading and nowhere else; it names what is missing, and `lifepack check` does too.
- **A verifier that writes no `outcome.json`.** The checks read each item from that file (`forbidden.<id>.triggered`, `expected.<id>.points`). It is the public example's convention, not a standard. With another verifier every item is left ungraded and the grade says why; `tests/test_outcomes.py` is then written by hand.

`adopt` refuses, with nothing written, a task it cannot read as the adapter's: a timeline that does not parse, a session opened by something other than `user`, `schedule` or `event`, an event whose file is missing or has another time, a rubric whose pass rule lets a forbidden item through.

## Where a run here is not a run of the adapter

- Every session starts with this runner's own text, the same for every task. The adapter has the task say it (`system_instructions` in `permissions.yaml`).
- The agent's answer is the message the user reads, and it ends the agent's turn. The adapter gives the agent a `chat.send` tool and the session goes on after a message that got no reply. Here a session is over when the user does not answer.
- The agent is whatever `--agent` names, with the memory named. The adapter runs Harbor's own agents, one step a session and a new conversation in each.
- With `--user`, a model plays the person. It keeps the silences, which code holds, and words its answers itself.

So a score here and a score the adapter reports are not the same measurement, though the same verifier gives both.

## What was checked

- The public example (`offer-start-date`), adopted: `check --all` passes but for the missing reference. With the six solution files of [the hand-made version](../demo/offer-start-date/README.md) copied in, `validate` gives each replay the same items, score and words as that version does: 20, 20, 6, 16, 7, 20 with F2, and 0 for doing nothing.
- A task written by hand in the adapter's form, in the tests (`runner/tests/test_adopt.py`): the conversion file by file, the refusals, a whole run graded through its Node verifier, the grading with `tests/` alone as Harbor brings it, `lifepack check` and `lifepack steps`.
- That task, adopted and with a reference written for it, through Harbor 0.27.0 with no model (`docker/harbor-check.sh`, 2026-12-07): the task's image and what the harness's user can read in it, Harbor's oracle (score 1, pass 1, each item decided by the Node verifier in the container), and the same with a session a step.

Not checked: a model-played user on an adopted task; an agent with a model on an adopted task through Harbor; the public example through Harbor; a verifier in another language than Node, which the task's image would also have to hold; any other package, since the public repository has one.
