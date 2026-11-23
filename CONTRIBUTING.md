# Contributing

This repository is the infrastructure of [Personal Agents' Last Exam](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam): the format a task is written in and the platform that runs it. There are three ways to contribute, each with its own starting point. All of them begin with a prepared checkout (`./setup.sh`, see the [README](README.md)).

The formats here are what the code reads today and have not been adopted by the project yet. Before building much on one, read how far it can be relied on (the README's progress list, and the documents it links).

## A task

Start with [docs/first-task.md](docs/first-task.md). It walks from `runner/pale-run new` to a run with models, and ends with what a task can and cannot have today. A task proposal is written and reviewed in the project's main repository, under its contribution rules; where a finished task package is handed in is the task group's decision. The tasks in [tasks/](tasks/) here are samples for the infrastructure, not accepted PALE tasks.

What helps most from a task author: a part of a proposal that the format cannot express, a check that refuses something it should accept or the other way round, and a message of the documentation that was wrong or unclear. Open an issue with the task's files or the smallest part of them that shows it.

## An agent harness

Any harness runs as the agent under test as a program, once per turn: it reads the turn as JSON, reaches the task's tools through an MCP server and answers with one JSON line. The interface is [docs/agent-interface.md](docs/agent-interface.md); [baselines/](baselines/) has a working example with its own environment, and the runner's tests use a stand-in harness that needs only the standard library (`runner/tests/fake_harness.py`). A new baseline goes into its own folder under `baselines/`, with pinned dependencies and the command that runs it.

## A change to the infrastructure

- **Tests.** Both suites pass, the runner's against the real runtime:

  ```sh
  (cd user-sim && ../.venv/bin/python -m pytest -q)
  (cd runner && PALE_REQUIRE_RUNTIME=1 ../.venv/bin/python -m pytest -q)
  ```

  A fix comes with a test that fails without it. The runner's tests run on the public runtime with a scripted agent and the rules-only user, and need no model or key. Code that calls a model is tested against a stand-in, and says so where it is described until it has been run against the real service.
- **Sample tasks.** `user-sim/pale-user check` and `selftest`, and `runner/pale-run validate`, pass for every sample task they apply to. The workflow in `.github/workflows/tests.yml` runs all of this on every push.
- **Documents.** A change to what the code reads or does changes the document that describes it in the same commit. `python3 tools/check_refs.py` checks that every link, path and section the documents point to exists.
- **What is claimed.** Every statement of what works says how it was checked: by which tests, or by which runs with which models. What has not been checked is said to be unchecked.
- **Keys** come from environment variables only and are never written into a record, a log or a file of the repository.
