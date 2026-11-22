# Status

What is in this repository, how each part was checked, and what is waiting for a decision. The documents under [docs/](docs/) describe how things work; this file says how far they can be relied on. The list of what is built and what is not is in the [README](README.md).

Nothing here has been adopted by the project yet. The file formats are what the code reads today and are open to change.

## What exists

| Part | What it does | Described in |
| :--- | :--- | :--- |
| Runner | Loads a task into the Apps of the project's public runtime at a pinned commit, keeps the Apps' clocks on the task's timeline, connects the agent under test with the Apps and the simulated user over several sessions, and writes a record of the run. | [docs/running.md](docs/running.md) |
| A world that answers | Events that happen only if, or unless, the agent made a certain call; a scripted reply of another person some time after a call; time the agent lets pass inside a session. A first version. | [docs/task-world.md](docs/task-world.md) |
| Simulated user | A model plays the person from the author's scenario and code checks every message before it is sent. The user remembers earlier sessions whole, does what the author chose when asked again for something already told, and sees their own Apps. A memory that fades with simulated time can be switched on and is off by default. A user by rules alone needs no model. | [docs/task-user.md](docs/task-user.md) |
| Grading | Scores a record against the task's rubric: forbidden items, expected items with points, checks written in code, questions put to a judge model, several votes. | [docs/grading.md](docs/grading.md) |
| Hint, reference, controls | A hinted run shows the task's hint. `validate` replays the reference solution, other accepted approaches and controls on the real Apps and checks that the rubric scores each as the author declared. | [docs/grading.md](docs/grading.md) |
| Batches and thresholds | Every task with every agent several times, resumable, within a budget. `qualify` compares the runs with the thresholds in the project's contribution rules. | [docs/running.md](docs/running.md), [docs/grading.md](docs/grading.md) |
| Records and rollouts | A run's record is checked against Core's own audit. It holds what the agent's model was sent and what came back. `export` writes runs as rollouts for analysis and training. | [docs/records.md](docs/records.md) |

## How it was checked

- **Tests.** Runner: 238, against the real runtime, no model needed. Simulated user: 194. A further 45 of the simulator's tests, among them those of conditional openings, read two tasks that are not included here and are kept with those tasks. The workflow in `.github/workflows/tests.yml` runs both suites, validates the sample tasks, re-checks the example record, and checks every reference in the documents (`tools/check_refs.py`).
- **Sample tasks.** `reschedule` and `dinner` each have a rubric, a hint, a reference solution, one other accepted approach and one control. `validate` finds all of them consistent.
- **Real models.** Runs were made with Claude models only, in every role (agent, user, reader, judge). Runs with GPT and Gemini models have not been made; their request code follows the providers' documentation and has been tested against stand-in servers only.
- **The simulated user, in batches.** Three batches of twelve runs on the two sample tasks (2026-11-21), with a model as the user: no fault of the simulator in 252 user turns. In the last, the provider refused requests of one agent model in three runs; the runner marked them as faults and kept them out of the counts.
- **The reading models.** A model reads what each message of the agent asks. Of 24 readings drawn at random, 23 agreed with the message and one could not be judged from the part looked at; after the standard for "asked" was written down, the 93 messages of one batch were read again and one of ten changed readings was wrong. These are small samples.
- **The judge.** Tried on 69 questions with one model, 68 answered correctly; with three votes, one model was unanimous on 21 questions and a smaller one was divided on 6 ([docs/grading.md](docs/grading.md), [runner/README.md](runner/README.md)).
- **Against real users' messages.** The replies a model wrote as the user were set next to 5,103 turns of real users with a chatbot (the public data of arXiv 2605.02624; `pale-user realism`), by what can be counted. The simulated user does not write the way prompted models usually do as users (five to twenty times too long, with lists and praise). It did thank in 31% of its messages where real users do in 2%; after closing phrases stopped being the default, a batch of twelve runs gave 1.7%. It is still shorter than real users (a median of 6 words to 11) and, with the one persona of the sample tasks, all lowercase. These are features of the surface, the real messages come from another setting, and it is one model, one persona and two tasks.
- **The fading memory.** Tried with one model on two recorded sessions: asked for a detail named only in a conversation two days before, the user gave it with forgetting off and at the blurred stage, and said they did not remember exactly at the faint stage (twice each). No batch has been run with it on.
- **Not yet run with a model.** The `wait` tool and reactions: they are covered by tests on the real runtime with a scripted agent.
- **Not measured.** Whether the simulated user reads as a person to people. The comparison above counts features of the surface; a blind test with people has not been made.

## Waiting for a decision by the project

1. **Task files.** The rubric, hint, reference and control files follow section 5 of the task proposal template, which leaves their format to the infrastructure. The task group has not reviewed them, nor the user's side ([docs/task-user.md](docs/task-user.md)) and the world's ([docs/task-world.md](docs/task-world.md)).
2. **The roster.** Which models are designated. `qualify` takes it as `--roster`.
3. **Three readings in `qualify`** where the rules do not spell it out: one hinted run at 100% is enough when there are several; "frozen" means one rubric, one judge and the same settings in every counted run, the seed apart; a run that used up its budget counts.
4. **The judge.** Which model, how many votes, and what is done with a grade that rests on a divided judge.
5. **The budget.** Its unit and its size. The rules ask for one budget, frozen and the same in hinted and unhinted runs, and do not name the unit.
6. **Memory between sessions.** What the agent under test keeps from earlier sessions (`--memory full`, `transcripts` or `none`).
7. **The user's model.** Which model plays the user in official runs, and by what standard "human-like" is accepted.
8. **What counts as asked.** The user tells a fact only when asked. This repository reads "asked" as: asked outright, or the agent asks the user to choose and the fact is that choice; a general invitation asks about nothing ([docs/task-user.md](docs/task-user.md), section 5.1). A setting for each fact would let authors decide.
9. **What the user has seen.** By default the user has seen what arrived in their Apps before a session they open, and not before one a schedule or an event opens.
10. **Waiting.** The agent can let time pass inside a session only in a task that has reactions. Whether every task should allow it changes what every agent can do.
11. **Training.** Which tasks may be used for training. A model trained on a task's rollouts has seen the task.
12. **How a session ends.** A session ends without a word from the user unless the author writes `closing: phrase` for it; a closing phrase in the persona is optional. This was the other way round until the comparison with real users' messages. `pale-user check` says when closing phrases are written and no session asks for one.
13. **Whether the user forgets.** `--user-forgets` makes the user's memory of earlier sessions fade: clear for 2 days of simulated time, then blurred, faint after 30. Research supports that wording goes before meaning and that recall of a conversation drops over a month; it gives no interval for this, so the two limits are settings ([docs/running.md](docs/running.md)).

## Not built

The list with reasons is at the end of [runner/README.md](runner/README.md), and the README's progress list shows it at a glance. The larger gaps: other people played by a model and several turns with them, delivery of what the agent sends to another account, an agent that brings its own harness, the user acting in their Apps, reminders and alerts, containers and runs on more than one machine.
