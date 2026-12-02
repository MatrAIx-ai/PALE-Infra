# Changelog

This infrastructure has one version number. A release is the tag `vX.Y.Z` on `main`, and `pale-run --version` says which one you have. Before 1.0, the middle number goes up when a task, a record or a command made for the version before may no longer work as it was.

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
