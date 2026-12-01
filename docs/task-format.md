# A task

A task is one directory, laid out as LifePack 1.0, the format tasks are delivered in ([lifepack.md](lifepack.md)). This page shows what is in it and which document describes each part. To write one step by step, start with [first-task.md](first-task.md): `runner/pale-run new` makes a whole task from a template. The sample tasks in [`../tasks/`](../tasks/) are worked examples: `reschedule`, `dinner` and `shed` have every part (`shed` also has conversations from before the task, `context/user/history.json`). [`../user-sim/examples/user-side/family-dinner`](../user-sim/examples/user-side/family-dinner) has the user's side only, so it is not among the runnable tasks.

```
<task>/
  task.toml                          Harbor's configuration ([verifier.env], [solution.env]), and [metadata.pale]: the Apps, the domain, the time zone
  instruction.md                     what opens the first session: the user's first words, or what woke the agent
  context/
    timeline.yaml                    the sessions (each later one with its `opening`), events, reactions, ...
    permissions.yaml                 what the agent may do in each App
    user/
      persona.json                   who the user is and how they write
      goals.json                     what the user wants from each session
      script.json                    what the user knows, allows, objects to, asks, and looks at
      history.json                   conversations the user and the assistant had before the task (optional)
  environment/
    Dockerfile, docker-compose.yaml  the task's image for Harbor: the same in every task (harbor.md)
    workspace/meta.json              the starting state's id and time; each App's version and account
    workspace/<app>/                 the App's own task data: seed.json (what it holds when the task starts),
                                     binding.json, policies.json; for files' contents an asset package
    workspace/messaging.json         only when another App sends the user something
  tests/
    rubrics.yaml                     the forbidden and the expected items: points, how each is decided, from what
    test_outcomes.py                 how each item is checked
    hints.md                         the hint of a hinted run
    test.sh                          grades a run and writes Harbor's reward
    user-selftest.yaml               the author's own cases for the user's side (optional)
  solution/
    <name>.yaml                      the reference solution, other accepted approaches, controls
    solve.sh                         replays the reference (graded when tests/ is there)
```

| Part | Document | Checked by |
| :--- | :--- | :--- |
| The sessions and the user's side: `instruction.md`, the `sessions` of `timeline.yaml`, `context/user/` | [task-user.md](task-user.md) | `user-sim/pale-user check`, `selftest` |
| The world: `environment/workspace/`, `permissions.yaml`, the rest of `timeline.yaml` | [task-world.md](task-world.md) | `runner/pale-run check` |
| Grading: `tests/`, `solution/` | [grading.md](grading.md) | `runner/pale-run validate` |
| The package around tasks: `manifest.json`, evidence of runs | [lifepack.md](lifepack.md) | `runner/pale-run lifepack check` |
| A run through Harbor: `environment/Dockerfile`, `docker-compose.yaml`, Harbor's tables of `task.toml` | [harbor.md](harbor.md) | `docker/harbor-check.sh` |

A task needs the first part to be played by the simulated user, the first two to be run, and all three to be graded. How a run goes is in [running.md](running.md), and what it leaves behind in [records.md](records.md).

These formats are what the code reads today. LifePack fixes which file holds what; what is inside each file is this repository's, and has not been reviewed by the task group.

## The draft layout

The runner and the simulated user also read the layout this repository started with, and tests use it ([`../fixtures/draft-layout/`](../fixtures/draft-layout/)). Do not write a new task in it. The same parts are in other places:

| LifePack | Draft layout |
| :--- | :--- |
| `instruction.md`, and `opening` in `timeline.yaml` for each later session | `[[steps]]` in `task.toml` and `steps/<session>/instruction.md`, one per session |
| `context/user/script.json` | `context/user/history.yaml` |
| `context/user/history.json` | `context/past.yaml` |
| `environment/workspace/<app>/` (`seed.json`, `binding.json`, `policies.json`, an asset package) and `context/permissions.yaml` | `context/apps/<app>.json`: `data`, `binding`, `policies` and `bundle` in one file |
| `environment/workspace/messaging.json` | `context/messaging.json` |
| `tests/rubrics.yaml`, `tests/test_outcomes.py` | `tests/rubric.yaml`, `tests/checks.py` |
| `tests/hints.md` | `hint.yaml` |

`runner/pale-run lifepack pack <draft task> <package>` writes a draft task in LifePack and checks that it loads as the same task.
