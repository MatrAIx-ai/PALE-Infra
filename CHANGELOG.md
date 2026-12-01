# Changelog

This infrastructure has one version number. A release is the tag `vX.Y.Z` on `main`, and `pale-run --version` says which one you have. Before 1.0, the middle number goes up when a task, a record or a command made for the version before may no longer work as it was.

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
