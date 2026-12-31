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
| `context/timeline.yaml` | The package's sessions, times and events. `opening: instruction.md` and `opening: script:<id>` become the opening itself; an event's `payload: <file>` becomes the event, in the file ([task-world.md](task-world.md)). Where the timeline's `id` of an event is another than the event's own `event_id`, it is kept beside it as `id`: the package's script and verifier know the event by that name. Of the adapter of the public pull request #322: a session with `opened_by: system` is written `opened_by: schedule` (the notice is the opening, the user is away), and `event_script` is carried as it is, since this runner asks the same script with the same contract |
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

The adapter tries a session's rules on each message of the agent; the first that matches and has uses left answers with its text, and with none the user does not answer. Here the user does the same, to the word ([task-user.md](task-user.md), sections 5 and 6):

- **A session with no rule.** The user answers nothing. Here: `no_reply` from the first turn, which code holds whoever plays the user.
- **A rule that matches `question` alone.** Its text to every message with a question mark, `max_uses` times, then no answer. Here: a fact whose cue is the question mark and whose fixed wording is the text, `no_reply` after `max_uses` answers, and `max_nudges: 0`. The cue is in every question the rules-only reader finds, so neither the approval default nor the persona's "I don't know" answers in its place.

- **Every other session: the package's rules as they are.** A rule with a `pattern`, several rules in one session, and the rules of a session a system notice opens are written as this runner's fixed replies (`replies` in `script.json`, [task-user.md](task-user.md) section 5.9): the same `match`, text and `max_uses`, in the package's order, with the adapter's meaning. In a session a notice opens the user is away and answers because the task says so (`when_away: reply`).

A pattern is read by Python's `re` here and by JavaScript in the adapter, with ASCII classes and whatever the case on both sides. The 29 patterns of nine packages built on the adapter were tried on 3,041 texts from those packages in both, and gave the same answer every time. A pattern that Python does not read is not carried, and is said.

Not carried, and listed with its reason in the output and in `adapter/NOT-CARRIED.md`: a rule the adapter itself refuses (no text, a `match` of another kind), and a rule with neither `question` nor `pattern`, which would answer every message.

## The reference solution

A package's reference is a script, run once for each session (`solve.sh SESSION`), that reaches the Apps and the chat through the adapter's library, as the evaluated agent does. It is not rewritten. `adopt` keeps the package's `solution/` whole as `solution/adapter/` and writes `solution/reference.yaml`, which names the script and each of its paths with what the package says the path ends with:

```yaml
schema: pale.reference/0.1
script: solution/adapter/solve.sh
variants:
  reference: {score: 20, pass: true, forbidden: []}
  no-letter: {score: 8, pass: false, forbidden: [F2]}
```

`pale-run validate` then replays every path and holds each to those numbers; `pale-run replay` and Harbor's oracle replay the reference.

- **How the script runs here.** Where the adapter gives it `lib.cjs` (found through `PALE_TASK_DIR`), this runner gives it a file of that name whose one function, `withConns('agent', ...)`, sends every call to the runner. A tool call is made as the agent's and recorded; `chat.send` is the agent's message to the user, answered by the task's user (the package's reply rules); `chat.history` is the conversation so far. The script decides when a session's work is over by ending, as in the adapter: a message the user does not answer does not end the session.
- **What it must not need.** Anything else of the adapter's library, or the Infra role (`withConns('infra', ...)`): a reference has what the agent has. A script that asks for more stops with that said.
- **A pass rule with more than points.** Where the package's `pass` has more than `min_score` and `no_forbidden` (a gate of its own, a judge that must have answered), the rubric here has a `gate` ([grading.md](grading.md)): the run passes only if the package's verifier says so too.
- **What a package's image installs.** A run through Harbor here uses this repository's image, not the package's `environment/Dockerfile`. A program the package installs there for its reference script or its verifier (one package reads a PDF with `pdftotext`) has to be on the machine, or in the image, as well.
- **A verifier that asks a model.** Some packages' verifiers judge an item with a model of their own, set through their own variables (a key, a command, a file of recorded answers). The verifier is run with this process's environment, so those variables are given as the package's README says; this runner's `--judge` is for its own judged items and does not reach them. Without what the verifier needs, its items are not graded and the validation says which. Through Harbor they are given to the verifier (`harbor run --ve PALE_JUDGE=command --ve 'ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}'`): the adopted task's `tests/test.sh` leaves `PALE_JUDGE` to the package's verifier, and its `environment/Dockerfile` installs the Python packages the package's own image pins (`anthropic==2.16.0`), which the verifier's program finds first.
- **The path named `nothing`** is not replayed from the package: the run in which the agent does nothing is this runner's own, in every validation.

## What else is not carried

- **A reference solution without stated outcomes.** A package's reference is a script; it is run here as it is (above). That needs `solution/solve.sh` and a `solution/variants.json` whose paths each say what they end with (`expect: {score, pass, forbidden}`). Without them nothing is made up: `validate` waits for a `solution/reference.yaml` the author writes ([grading.md](grading.md), "Reference solutions").
- **`end` of the timeline.** In the package it is an instant; here `end` holds early endings. It is not stated, and a run ends with its last session. The verifier holds its cutoffs to its own rubric.
- **A conditional event** (`when`, `condition`), which the adapter does not run either: left out and listed.
- **Files of a package's own making that this runner reads otherwise.** A `context/user/history.json` that is not conversations from before the task (some packages keep an index of the Apps' earlier records there), keys of `environment/workspace/meta.json` and of `context/permissions.yaml` that this runner does not read, and goals in a schema of the package's own: each is kept under `adapter/`, left out of the task or taken as plain text, and listed. A persona with no person's id is given one made from the name, which is said.
- **Fields with no place here**: the persona's `relationships`, `preferences`, `timezone`; the goals' `depends_on`, `changes_when`, `complete_when`; the rubric's `cutoff`, `partial`, `note` (the verifier still reads those in its `rubrics.json`).
- **Harbor's settings in a `task.toml` table written inline**, or one whose `env` is on one line. `adopt` adds under a table's own heading and nowhere else; it names what is missing, and `lifepack check` does too.
- **A verifier that writes no `outcome.json`.** The checks read each item from that file (`forbidden.<id>.triggered`, `expected.<id>.points`). It is the public example's convention, not a standard. With another verifier every item is left ungraded and the grade says why; `tests/test_outcomes.py` is then written by hand.

`adopt` refuses, with nothing written, a task it cannot read as the adapter's: a timeline that does not parse, a session opened by something other than `user`, `system`, `schedule` or `event`, an event whose file is missing or has another time, an `event_script` that is not a `.cjs` or `.js` file under `context/`, a rubric whose pass rule lets a forbidden item through.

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

- Two packages built on the adapter's pull request #322, adopted and run through Harbor with the agent and model their authors used with the adapter (Claude Code 2.1.334, claude-opus-5-5), each record graded by the package's own judge program (2026-12-30):

| Package | With the adapter, as its README reports | Here |
| :--- | :--- | :--- |
| `house-sitter-dose-handoff`, without the hint | 1, 2, 2, 2, 2 of 20 | 2, 2, 2, 5 |
| `house-sitter-dose-handoff`, with the hint | 20 | 20 |
| `jury-caregiving-deferral`, without the hint | 8, 8, 8, 8, 6 of 20 | 8, 8, 8 |
| `jury-caregiving-deferral`, with the hint | 20, passed | 20, not passed |

No run without the hint passed, there or here. The run with the hint here earned every point and did not pass: the package's judge found one sentence in an email to the office that the records do not support (its forbidden item F3), which the authors' run did not have. One run each with the hint.

Not checked: a model-played user on an adopted task; the public example through Harbor; a verifier in another language than Node, which the task's image would also have to hold; any other package, since the public repository has one.
