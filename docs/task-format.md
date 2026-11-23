# A task

A task is one directory. This page shows what is in it and which document describes each part. To write one step by step, start with [first-task.md](first-task.md): `runner/pale-run new` makes a whole task from a template. The sample tasks in [`../tasks/`](../tasks/) are worked examples: `reschedule`, `dinner` and `shed` have every part (`shed` also has `context/past.yaml`), `family-dinner` has the user's side only.

```
<task>/
  task.toml                      the sessions (one `[[steps]]` each), and the Apps the task runs with
  steps/<session>/instruction.md what opens each session: the user's first words, or what woke the agent
  context/
    timeline.yaml                when each session takes place and who opens it; events; reactions
    apps/<app-id>.json           what each App holds when the task starts
    messaging.json               only when another App sends the user something
    past.yaml                    conversations the user and the assistant had before the task
    user/
      persona.json               who the user is and how they write
      goals.json                 what the user wants from each session
      history.yaml               what the user knows, allows, objects to, asks, and looks at
      selftest.yaml              the author's own cases for the user's side
  tests/
    rubric.yaml                  the forbidden and the expected items, with points
    checks.py                    how each item is checked
  hint.yaml                      the hint of a hinted run
  solution/<name>.yaml           the reference solution, other accepted approaches, controls
```

| Part | Document | Checked by |
| :--- | :--- | :--- |
| The sessions and the user's side: `task.toml`, `steps/`, `context/user/`, `context/past.yaml`, the `sessions` of `timeline.yaml` | [task-user.md](task-user.md) | `user-sim/pale-user check`, `selftest` |
| The world: `context/apps/`, the rest of `timeline.yaml`, `messaging.json` | [task-world.md](task-world.md) | `runner/pale-run check` |
| Grading: `tests/`, `hint.yaml`, `solution/` | [grading.md](grading.md) | `runner/pale-run validate` |

A task needs the first part to be played by the simulated user, the first two to be run, and all three to be graded. How a run goes is in [running.md](running.md), and what it leaves behind in [records.md](records.md).

These formats are what the code reads today. They follow the project's task proposal template where it speaks, and have not been reviewed by the task group.
