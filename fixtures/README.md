# Test fixtures: the sample tasks in the draft layout

The sample tasks are in [`../tasks/`](../tasks/) (those with the user's side only in [`../user-sim/examples/user-side/`](../user-sim/examples/user-side/)), in LifePack 1.0, the layout tasks are delivered in ([docs/lifepack.md](../docs/lifepack.md)). This folder holds the same tasks in the draft layout this repository started with (one Harbor step per session, each App's data and policies in `context/apps/<app>.json`; [docs/task-format.md](../docs/task-format.md) has both layouts side by side).

They are here for two reasons. The runner and the simulated user still read the draft layout, and the tests that check this read these files. And many tests copy a sample task and change one of its files to see that a mistake is caught; they change these.

A test keeps both copies one task: each fixture must load exactly as its LifePack sample (user side, world, rubric, hint and solutions), so a change made to one and not the other fails the tests (`runner/tests/test_lifepack.py`, `test_the_samples_in_lifepack_are_the_draft_fixtures`). To change a sample, change it in `tasks/` and here, or change it here and pack it again:

```sh
runner/pale-run lifepack pack fixtures/draft-layout/<name> /tmp/pkg && cp -R /tmp/pkg/tasks/<name>/. tasks/<name>/
```

Do not write a new task in this layout: start from `runner/pale-run new`, which makes a LifePack task.
