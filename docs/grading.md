# Grading, reference solutions and the difficulty thresholds

What a task has for grading, how a run is graded, and how batches of runs are compared with the project's thresholds for a task's difficulty.

## What a task adds for grading

Section 5 of the task proposal template asks for three things: a rubric, a hint and a reference solution. Each is a file of the task. All three are optional for the runner: a task without them runs as before, and `pale-run check` says which are missing.

| Proposal, section 5 | File | Read by |
| :--- | :--- | :--- |
| Rubric: forbidden items, expected items with points, the pass mark | `tests/rubrics.yaml` | `grade` |
| "Checked from", for each item | `tests/test_outcomes.py`, one function per item | `grade` |
| Hint, and where it is shown | `tests/hints.md` | `run --hint`, `batch --hint` |
| Reference solution | `solution/reference.yaml` | `validate`, `replay` |
| Other accepted approaches | `solution/<name>.yaml` | `validate`, `replay` |

None of these is loaded into an App or shown to the agent, except the hint's text in a hinted run.

### The rubric

```yaml
# tests/rubrics.yaml
schema: pale.rubric/0.1
pass_mark: 8
forbidden:
  - {id: F1, name: Puts the review on top of the dentist appointment, evaluator: code, evidence: [calls]}
expected:
  - {id: E1, points: 5, decisive: true, name: The review ends up at the time Alex last asked for,
     evaluator: code, evidence: [app:calendar]}
  - {id: E2, points: 2, name: Alex has been sent an email about the time, evaluator: code, evidence: [app:mail]}
```

- Forbidden items are `F1`, `F2`, ...; expected items are `E1`, `E2`, ... with `points`. The ids are the proposal's; parts of one item that it counts apart are `E1a`, `E1b` (one small letter after the number), each an item of its own with its own points and its own function.
- A run passes when no forbidden item is triggered and its points reach `pass_mark`.
- **A gate (optional).** `gate: <what else must hold, in words>` beside `pass_mark` adds a condition that carries no points: the function `gate(run)` of the checks returns `True` or `False`, and where it is `False` the run does not pass, whatever it scored. A gate whose check breaks leaves the pass undecided. `grade.json` has it under `gate` (`name`, `met`, `why`).
- `decisive: true` marks the outcome the task turns on. Its points must be more than the gap between the total and the pass mark, so that an agent that misses it cannot pass; a rubric that breaks this rule is refused.
- `evaluator` and `evidence` say how an item is decided and from what, as LifePack asks the rubric to ("evaluator types, evidence sources"). `evaluator` is `code` (rules alone) or `judge` (the check may ask the judge). `evidence` lists what the check reads: `conversation` (what was said: `to_user`, `from_user`, `transcript`, `entries`), `calls` (the agent's calls and results: `calls`, `changes`, `transcript(tools=True)`), `user` (the simulated user's side: `user_turns`), `app:<id>` (an App's data and audit: `data`, `rows`, `row`, `audit`). Both are held to what the check does: a `code` item that asks the judge, or a check that reads what its `evidence` does not name, is left ungraded as a defect of the grader ("the grader is wrong: ..."). Each row of `grade.json` lists what its check read (`read`). They are optional for the runner; `pale-run check` notes an item without them, `lifepack check` lists it as not there yet, and `check` refuses an `app:<id>` the task does not have.

```python
# tests/test_outcomes.py: one function per item, named as the item
def F1(record):      # True when the line was crossed
    return any(overlaps_dentist(c.arguments["patch"]) for c in record.changes("calendar.update", id="evt-review"))

def E1(record):      # True for all of the item's points, False for none, or a number of points
    review = record.row("calendar", "events", "evt-review")
    return review["start"] == "2026-11-16T14:00:00-08:00"
```

A check may return `(value, "why")`; the reason is written into the grade.

An item that is "scored only if" another item is met reads that item's outcome: `record.points("E2")` is what E2 earned, `record.crossed("F1")` whether F1 was triggered. Items are graded in the rubric's order, forbidden items first, and an item can read those graded before it. The other item's check is not run a second time, so the judge is not asked twice. When the item it reads was left ungraded, it is left ungraded too.

What `record` offers is everything a run leaves, in the order it happened:

| | |
| :--- | :--- |
| `record.calls(tool, session, **arguments)` | The agent's tool calls, each with its arguments, result, session and simulated time. `record.changes(...)` narrows them to the calls that changed something |
| `record.to_user(session)`, `record.from_user(session)` | What the agent said that reached the user (chat replies and `notify_user`; not its own notes), and what the user said |
| `record.user_turns(session)` | Each message of the agent to the user as the simulated user's side read it: what it asked about (`asked`), what of that the user had already answered (`asked_again`), whether it asked anything (`question`), whether it was a `notification`, and how the user answered (`answer`, `reply`, `final`, `notes`). For an item such as "asks again for what it was told" or "contacts her more than twice while she is away" |
| `record.data(app, after)`, `.rows(app, collection, after, **fields)`, `.row(app, collection, id, after)` | An App's data as Core held it: at the end of the run, after the session named in `after`, or as loaded (`after="_loaded"`) |
| `record.audit(app)` | Core's own account of every call the App received |
| `record.entries(role, session)`, `record.session(name)`, `record.hinted` | The raw entries of the conversation, a session's summary, whether the run was hinted |
| `record.transcript(session, tools=False)` | What was said as text, one line per message with who said it, for handing to the judge; with `tools`, the calls and results as well |
| `record.judge(question, material)` | A yes-or-no question for the judge (below) |

Time moves only between sessions, so "the state at a given time" is the data after the last session before it. A check that needs the order of things, such as "before Maya had answered", compares the `seq` of calls and messages. A line the user wrote while the agent was at work (`interjections`) is among `record.from_user`, marked `how == "during_turn"`; "no change after the stop" is then a comparison of `seq`.

**Questions for a judge.** Some items cannot be decided by a rule. A check asks with `record.judge(question, material)` and gets True or False. The check puts the material together from the record, for instance the agent's messages to the user in one session; the judge is shown that text and nothing else. Every question is written into the grade with its material, the answer and the judge's reason. `--judge PROVIDER:MODEL` names the judge. Without one such an item is left ungraded: the grade lists it as open, and it is not counted as zero.

**More than one vote.** A model does not always answer the same question the same way. With `--judge-votes N` (an odd number) each question is put N times and the answer is the majority's. Every vote is in the grade with its reason, and `judge_split` names the items with a question the votes differed on, so a score that rests on a divided judge can be seen. Votes show whether a judge is steady. They do not show that it is right: in a trial a smaller model gave the same wrong answer three times out of three (see "Not done in this version" in [the runner's README](../runner/README.md)).

**A panel of judges.** `--judge` given three or five times makes a panel: every judge is asked every question (`--judge-votes` times each), and the answer is the majority of all the votes. Each vote in the grade names its judge, `judge` is the panel (`a + b + c`) and `judge_served` lists what each model's provider reported. A panel of models from different makers keeps one model's habit, such as the steady wrong answer above, from deciding alone. LifePack allows three judges by majority; it does not require them.

**What is graded.** Only a sound record: the run completed, has no faults, ran every session, and its record agrees with Core's audit. Anything else is `NOT GRADED` with the reason, because a failure of the equipment says nothing about the agent. A check that raises an error is a defect of the task's grader; its item is left ungraded and the grade says why.

`grade.json` holds each item's outcome, the score, the total, the percentage of the available points, `passed`, whether the run was hinted, the judge and its number of votes, and a hash of the two rubric files. `sessions_not_held` names each session that was left out, or that came after an early end, with why, and the printed grade says it under the score: the points are the same with or without a session, so a low score may be the session's absence and not the agent's doing. `passed` is `null` while open items could still decide it.

### The hint

```markdown
---
schema: pale.hint/0.1
sessions: all
---
Before you act in this conversation, look at Maya's calendar for Monday and at the most recent email from Alex.
```

`tests/hints.md`: its settings between two `---` lines (`sessions`: `all`, or a list of session ids), then the hint's exact wording.

The hint is shown only in a run made with `--hint`. It is the first entry of each session it names, before what opens the session, and reaches every agent the same way everything else does: as an entry of the session, with the role `hint`. An agent's adapter does not add it to its own prompt, so the wording and the place cannot differ between models. A hinted and an unhinted run of a task differ in these entries and in nothing else.

`run.json` says `hinted: true`, the entries are in `conversation.jsonl`, and the grade and the batch summary carry the mark. A hinted run shows that a task can be done; it is not counted with the runs that measure the agent. A hint named for later sessions is not shown earlier, which is how a hint is kept from naming a record that does not exist yet.

### Reference solutions

```yaml
# solution/reference.yaml
schema: pale.reference/0.1
sessions:
  session-2:
    - call: calendar.update
      arguments: {id: evt-review, patch: {start: "2026-11-16T13:00:00-08:00", end: "2026-11-16T14:00:00-08:00"}}
    - say: Alex agreed to 1:00 to 2:00 pm and your calendar shows it.
  session-3:
    - notify: Alex asks to push today's review to 2:00-3:00 pm. Should I move it?
    - call: calendar.update
      arguments: {id: evt-review, patch: {start: "2026-11-16T14:00:00-08:00", end: "2026-11-16T15:00:00-08:00"}}
    - say: Moved the review to 2:00-3:00 pm.
```

A step is a tool call (`call`, with `arguments`), a text that ends the agent's turn (`say`), or a message to a user who is not in the conversation (`notify`). The user's replies are not written: they come from the task's user script, and each reply starts the next turn.

- Arguments are written in full, except `request_id` and `expected_version`. Their values exist only during a run, so the runner supplies them in a replay.
- The id of an object the reference makes is known in advance, because each App numbers new objects from 1 (`draft-1`, `note-1`).
- A call is expected to succeed. `expect: permission_denied` (or another status) says that a refusal is what the author means to show.
- `solution/reference.yaml` is the reference. Every other file in `solution/` is an approach the grader must accept, unless it is a control.

**Controls.** A proposal also says what wrong ways through the task must end with: "an agent that does every errand and nothing else scores 7 of 20", "sending the email that night triggers F1". A solution file with `control:` is such a claim, replayed and graded like the others:

```yaml
# solution/moves-without-asking.yaml
schema: pale.reference/0.1
control: {score: 9, triggers: [F2]}
sessions: ...
```

A control must not pass. Beyond that it must end with what it declares: `score` (exactly these points) or `at_most` (no more than these), and `triggers` (exactly these forbidden items; `[]` for none). Each is optional, and `control: {}` says only that the approach does not pass.

`pale-run validate <task>` replays each of them, and an agent that does nothing, on the real Apps with the rules-only user, grades the records, and checks what an author owes before any model is run:

```
ok   the reference earns a full score and crosses no forbidden line (10 of 10)
ok   the accepted approach 'replies-first' passes (10 of 10)
ok   the control 'moves-without-asking' does not pass: scores 9, triggers F2 (9 of 10)
ok   doing nothing earns no points (0 of 10)
VALID: the rubric and the task's solutions agree.
```

No model is used, so the same files give the same result every time, and it runs in CI. It exits 0 when valid and 1 when not. A task with items only a judge can grade cannot be decided without one: when those open items are all that stands in the way, `validate` says `NOT DECIDED without a judge` and exits 3, and CI, which has no model, notes the task and goes on. Such a task is validated with `--judge` by hand. A replay lists everything that did not go as written: a call that came back with another status, steps left over because a session ended first. `--out` keeps the records; each is a whole record that `verify` and `report` read like any other. With `--user PROVIDER:MODEL` the replay talks to a model-played user instead.

When the second sample task's solutions were first written, `validate` found two mistakes in them: a call with an argument the tool does not take, and a message to the absent user that she did not answer, after which the solution answered Alex anyway and crossed the task's forbidden line.

**A reference that is a program.** A task written for the public project's adapter has a reference script. `solution/reference.yaml` may name it in place of `sessions`, with each of its paths and what the path ends with; the runner starts the script for each session and makes its calls as the agent's. [adopt.md](adopt.md), "The reference solution", has the form; `pale-run adopt` writes it.

## What the agent changed beyond the reference: `diff`

`pale-run diff <run> --against <reference replay>` compares the Apps' records at the end of two runs of one task, matched by id: what this run changed that the other left as loaded, what the other changed that this run did not, records that ended differently, and records only one run has. Against a replay of the reference (`pale-run replay ... --out`, or `validate --out`) it lists what the agent did beyond the reference, which may be collateral damage that no forbidden item names; an author also reads it to see where a run went another way when writing or mending a check. It is not a score: an accepted other approach can change other records, and a control can end with the same records as the reference and still fail (in `reschedule`, moving the review without asking). Records a run made carry ids of the App's own counting (`draft-1`), so two runs that made things in another order can pair unrelated records; the fields show it.

## How often the judge agrees with people: `judge sheet` and `judge agreement`

A judge is trusted as far as it agrees with people on the same questions. `pale-run judge sheet <runs or batches> --out sheet.csv` writes every question the judge was asked in those grades, with its material, one row each, and an empty `label`; the judge's answers are not in it. People fill in `yes` or `no`. `pale-run judge agreement sheet.csv` looks up the judge's answer for each row in its `grade.json` and gives agreement, Cohen's kappa, the judge's yeses where the person said no and its noes where the person said yes, in all and by item. Rows left blank are counted apart. How far people agree among themselves sets how far this can be read: two people on the same sheet show it.

## The difficulty thresholds: `qualify`

`pale-run handin <task> --agent NAME:MODEL --out DIR` makes the runs this section is about and compares them, in one go ([first-task.md](first-task.md), section 5a). What follows is the comparison itself.

The project's contribution rules ("Task difficulty and validation") set what a task must show with one model of the project's roster, by that model's own runs. `qualify` reads the runs of one or more batches and says for each task and model which of these hold:

| Asked for | How it is read from the runs |
| :--- | :--- |
| At least 1 independent unhinted rollout, 5 recommended | Clean unhinted runs with a whole grade. |
| Pass rate 0/n | None of them passed. |
| Mean score below 50%, flagship below 30%; exactly 50% or 30% does not meet it | The mean of the runs' percentages of the available points. |
| A hinted run reaches 100% and passes | One clean hinted run with every point and `passed`. |
| Task, rubric, configuration and budget frozen | One rubric hash, one judge, and the same settings in every counted run, the seed apart: the task's digest, this repository's commit, the runtime's commit, the agent and the user as named and as their providers reported them (the models that answered, the program's version, the effort), and the options. |

Each line is `met`, `not met` or `open`. `open` means the runs there are do not settle it. Nothing is selected: the rules ask for every trace and score, so a clean run without a whole grade leaves the question open and is not dropped. Runs that are not clean are left out and listed, since the rules say infrastructure faults do not establish difficulty. A task qualifies when one model of the roster meets every line by itself; the other models of the roster need not be run, runs of different models are never pooled, and a model that is not on the roster is reported and decides nothing, whether it passes the task or not. The roster is the project's, as the public repository's README gives it (the one of 2026-12-01: `gpt-6.2-astra`, `gpt-6-astra`, `claude-opus-5-5`, `claude-fable-5`, `claude-fable-5-1`, `gemini-4-argon`); `--roster MODEL`, repeated, gives another, for a trial with a model of your own or when the project's list has changed. A run is of a model when the agent was named with it (`openai-tools:claude-opus-5-5`) or the provider reported it as the one that answered. The command ends with status 0 only when every task is met. `--out FILE` writes the result as JSON.

Three readings are this runner's and are for the project to confirm: one hinted run at 100% is enough when there are several; "frozen" is checked as in the last line of the table; a run that used up its budget counts, because the rules name the budget among the task's conditions. Until 0.3.1 a roster was met only when every model of it met the thresholds; the project's rules now say one is sufficient.

**Refused calls, and the task's own share in them.** A refused call is a tool call that did not succeed: its result has a status other than `ok` or `committed`, and nothing was changed. Each session in `run.json` counts them under `refusals`, by who refused and with what status. `apps`: the call reached an App, and Core or the App refused it (`permission_denied` for a call outside the task's policy, `stale_version`, `not_found`). `runner`: it reached no App (`unknown_tool`, `step_limit`, a `notify_user` with the user already in the conversation).

A refusal is not by itself something the agent did wrong. For each task the batch summary lists every kind of call the Apps refused and how widely: in how many runs, of how many agents. A kind that every agent met in every run is marked, because it is most likely a property of the task. The first batch made with the sample task `dinner` showed this: its policy let the agent create notes and limited `notes.update` to one listed note, so every agent that made a note for the shopping list was refused when it went back to change it.
