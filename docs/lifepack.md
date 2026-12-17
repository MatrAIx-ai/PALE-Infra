# LifePack

LifePack 1.0 is the format a completed task is delivered in ([the specification](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/blob/main/docs/lifepack-task-format.md), published 2026-11-24). It fixes which file of a task holds what; what is inside each file belongs to the implementation that reads it. This page says what the runner reads in each file, how a package is made and checked, and what is not done yet.

The sample tasks of [`../tasks/`](../tasks/) and the template of `pale-run new` are in LifePack; the samples with the user's side only, which cannot run, are in [`../user-sim/examples/user-side/`](../user-sim/examples/user-side/). The runner also reads the draft layout this repository started with ([task-format.md](task-format.md) has both); tests use it ([`../fixtures/draft-layout/`](../fixtures/draft-layout/)). A directory with `instruction.md` and no `steps/` is read as LifePack. Inside, the files are the same as in the draft layout; only where they are differs. The same task in the two layouts loads as the same task and makes the same record: a test keeps each sample equal to its draft fixture, and the runnable samples were compared by `validate` and by replaying their references.

## A package

```
<package>/
  README.md                         catalog; how to set up, run and score; credentials by name
  manifest.json                     identity, tasks, dependencies, SHA-256 of every file
  tasks/<task-id>/
    task.toml                       Harbor's configuration, and [metadata.pale]; no [[steps]]
    instruction.md                  what opens the first session
    context/
      permissions.yaml              where each App's policies are
      timeline.yaml                 sessions (a later one with its `opening`), events, reactions, ...
      user/persona.json
      user/goals.json
      user/script.json              what the user knows, allows, objects to, asks and looks at
      user/history.json             conversations from before the task (optional)
    environment/
      workspace/meta.json           the starting state's id and time; each App's version and account
      workspace/<app>/              the App's own task data: seed.json, binding.json, policies.json,
                                    and for files' contents catalog.json, dataset.json, assets/
      workspace/messaging.json      only when another App sends the user something
    solution/
      solve.sh                      replays solution/reference.yaml and grades it
      <name>.yaml                   the reference, other accepted approaches, controls
    tests/
      test.sh                       grades a run; writes Harbor's reward.json and grade.json
      rubrics.yaml                  the forbidden and the expected items
      test_outcomes.py              how each item is checked
      hints.md                      the hint of a hinted run
      user-selftest.yaml            the author's cases for the user's side (optional)
  demo/<task-id>/
    story.md                        notes for reviewers (optional)
    evidence/manifest.json          the runs, indexed
    evidence/runs/<run-id>/         each run's record
    evidence/failure-analysis.md    the author's analysis
```

**Existing submissions.** Run an existing LifePack 1.0 package as submitted. Keep its manifest, task files and evidence intact and write new runs outside the package. A timeline without `wakeups` grants no wake-up tools. An existing `wakeups` block with `max` alone keeps the original scheduling tool. Management and App observation each require an explicit [timeline option](task-world.md). Only authors choosing these new options need a runner revision that supports them.

| LifePack file | What is in it | Draft layout | Described in |
| :--- | :--- | :--- | :--- |
| `instruction.md` | The opening of the first session: the user's first words, or what opens it | `steps/<first>/instruction.md` | [task-user.md](task-user.md) |
| `context/timeline.yaml` | As in the draft layout; each session after the first has `opening`, as its `steps/<session>/instruction.md` had | same file | [task-user.md](task-user.md), [task-world.md](task-world.md) |
| `context/user/script.json` | The contents of `history.yaml`, with `"schema": "pale.user.script/0.1"` | `context/user/history.yaml` | [task-user.md](task-user.md) |
| `context/user/history.json` | The contents of `past.yaml`, with `"schema": "pale.user.past/0.1"` | `context/past.yaml` | [task-user.md](task-user.md) |
| `context/permissions.yaml` | `schema: pale.permissions/0.1`, and `apps`: a list of `{"app": "<app>", "policies": "environment/workspace/<app>/policies.json"}` | none | [task-world.md](task-world.md) |
| `environment/workspace/meta.json` | `schema: pale.workspace-meta/0.1`; `snapshot_id`, the starting state's id; `start_kind: initial`; `simulated_time`, the timeline's start (optional, checked); `timezone` (optional); `apps`: a list of `{"app_id": "<app>", "version": "<the App's version>", "account_id": "<account id>"}` | none | below |
| `environment/workspace/<app>/seed.json`, `binding.json`, `policies.json` | The App's `data`, `binding` and `policies`, each as `env.load_seed` takes it: the App's own task data, as the environment's Apps ship theirs | `data`, `binding` and `policies` of `context/apps/<app>.json` | [task-world.md](task-world.md) |
| `environment/workspace/<app>/catalog.json`, `dataset.json`, `assets/` | The App's asset package, from which the `bundle` is made | `bundle` of `context/apps/<app>.json` | [task-world.md](task-world.md) |
| `tests/rubrics.yaml`, `tests/test_outcomes.py` | As `tests/rubric.yaml` and `tests/checks.py` | those | [grading.md](grading.md) |
| `tests/hints.md` | The settings of `hint.yaml` between two `---` lines, then the hint's text | `hint.yaml` | [grading.md](grading.md) |
| `tests/user-selftest.yaml` | The author's cases for the user's side: tests of the task, which the simulated user does not read | `context/user/selftest.yaml` | [task-user.md](task-user.md) |

LifePack asks the goals for "goal-change conditions", the timeline for "termination conditions", and the user script for approval and withdrawal. Here they are `changes` under a session of `goals.json`, `end` in `timeline.yaml`, and `sessions` on the approval rules of `script.json` ([task-world.md](task-world.md), [task-user.md](task-user.md) 5.3). It asks the history to keep "sources and visibility": a conversation of `history.json` may have `source` and `visibility` (`both`, or `user` for one the agent is never given). It asks each structured file to say what reads it: every file of a task has a `schema`, and a seed is named, with the App's `version` it is written for, in `meta.json`.

The files under `environment/` and `permissions.yaml` are in the form of the public project's own LifePack example (in its `lifepacks/` folder), which other packages in progress there share: its `environment/workspace/` and its `permissions.yaml` load here as they are. An App's directory under `workspace/` must be named in `meta.json` (`agent/` aside: it is LifePack's place for what the agent starts with, which the runner does not read yet). `start_kind` must be `initial`: a checkpoint start needs App state, clock, event cursor, user and agent state restored together, and Core has no operation that restores a snapshot. `snapshot_id`, `version` and `account_id` are what LifePack asks meta.json to identify (the starting state, the data's versions, the App and account bindings). The runner checks `account_id` against the seed's data when the task loads, and `version` against the runtime's registry before a run or a `check` starts the Apps: a seed written for another version of the App is not run. `run.json` names the starting state (`snapshot`). `lifepack check` lists any of the three that is missing, and a `version` that is not the manifest's.

## The reward

`tests/test.sh` grades the run in `PALE_RUN_DIR` (`pale-run grade --reward`) and writes to `PALE_VERIFIER_DIR` (default `/logs/verifier`):

- `reward.json`: `{"score": <0 to 1>, "pass": <1 or 0>}`. `score` is the rubric's score over its total; `pass` is 1 when no forbidden item is triggered and the points reach the pass mark. LifePack asks for both, as different outcomes. Harbor averages each key over runs, so a job reports the mean score and the pass rate; `pass` is what the project's validation rules count.
- `grade.json`: every item, as [grading.md](grading.md) describes it.

A run that cannot be graded (it did not complete, has faults, left sessions out, or disagrees with Core's audit), or a grade with items left open (a judge question without a judge), gets no reward, and the script fails. Writing 0 would count a failure of the equipment as the agent's.

## Commands

```sh
runner/pale-run lifepack pack tasks/<name> <package>            # a draft-layout task into the package
runner/pale-run lifepack manifest <package> --id <id> --version <v>  # manifest.json (and a README if there is none)
runner/pale-run lifepack evidence <package> <task-id> <run>...  # copy and index runs; --type, --scored
runner/pale-run lifepack check <package>                        # problems, and what LifePack asks for that is missing
runner/pale-run lifepack coverage tasks/<name>                  # the task's history: distinct dates before its first session
```

`pack` loads the task first and refuses a task that does not load. A task with the user's side only (no Apps) is packed without `environment/` and `permissions.yaml`: the user simulator reads it, the runner cannot run it. Every file of the task must have a place, or nothing is written. After writing, it loads the packed task and compares it with the draft (user side, world, rubric, hint, solutions); if any part differs, what it wrote is removed and it says which part. The comments of `timeline.yaml` are kept (the openings are written in under each session's `id`, and the result is read back to check it; only if that fails is the file written anew, without them). Those of `history.yaml` and `past.yaml` are lost: they become JSON, which has none. With `--runtime` (default `PALE_RUNTIME`), `meta.json` gets each App's `version` from that checkout's registry; without one it is left out, and `pack` says so. `snapshot` is `<task-id>-initial`, `account` the seed's own.

`manifest` takes the dependencies as they are on this machine: the runner (its version, this repository's commit, whether its code had uncommitted changes, and as `source` the address of a remote that has the commit), Core (runtime version and commit) and each App (its version in the runtime's registry). `check` reports as a problem a runner with uncommitted changes, since the commit does not say what made the package, and a runner commit that no remote had when the manifest was written, since no one else could retrieve it. A delivery is made from a checkout of a commit the project's repository has. If there is no README, one is written: the catalog with each task's sessions and simulated time, the versions, how to set up, reset, run and score, what the network is used for by the environment, the agent, the user simulator and the grader, and the credentials by name. Identity, and a task's `proposal_url` and domains written into the manifest by hand, are kept when the manifest is written again; the task's `[metadata.pale]` is read first. With `--harbor VERSION`, the manifest names the Harbor version the package's tasks were run with as a dependency of each task (0.27.0 is the one `docker/harbor-check.sh` has run, [harbor.md](harbor.md)); written again without it, the manifest keeps the version it had.

`check` separates two lists. **Problems**: the manifest does not match the files, a file is not listed, a hidden file is there, a task does not load as the runner reads it, a file LifePack requires is missing, a domain is not one of the project's, a seed's `version` is not the manifest's, or a rubric's `evidence` names an App the task has not. **Not there yet**: what LifePack asks for and the runner does not need, such as the environment definition, a Harbor version, the evidence, the failure analysis, a proposal link, meta.json's `snapshot`, `version` or `account`, a rubric item's `evaluator` or `evidence`. `--delivery` fails on both.

`evidence` copies each run to `demo/<task-id>/evidence/runs/<run-id>/` and adds to `evidence/manifest.json` (`pale.evidence/0.1`): run type (one of LifePack's: `reference` for the replayed reference, `grader-validation` for a replayed accepted approach or control and for the agent that does nothing, `hinted`, `unhinted`; or `--type`, one of these), `approach` (which solution was replayed), the package's version, the task's digest, agent, user and the models that answered, settings and seed, budget, the infrastructure's and the runtime's revisions, when it was run, sessions, simulated start and end, real duration, token usage, the grade (normalized score, pass, gates, each item), whether the run is sound (`infrastructure_error`, `why_not_sound`), and the SHA-256 of every file of the run. `cost` is null: the runner keeps no prices. Write the package's manifest again afterwards, since files were added.

`coverage` reports a task's history as the project's submission rules ask: 300 distinct dates is recommended, not required, and each task says what it has. It counts the distinct calendar dates, in one declared time zone, of the records the task loads before its first session: each App's seed and the conversations before the task. A record is dated by when it happened or arrived: a mail sent or received, a message sent, an event's start, a note or a to-do created, each version of a file. Contacts and conversations as such have no such date and are not counted, nor is anything at or after the first session. Each source is named with its file and SHA-256, what it counted, and every record it left out and why; a record is named by its `id`, or by its place in the source (`#1`) when it has none, so that records an App identifies in another way are counted one by one too. A date that cannot be read, or a date with no time on the first session's own day, is a problem, and the command exits 1. Dates before 2025 are counted and also given apart. `--out FILE` writes the report as JSON (`pale.coverage/0.1`) to keep with the evidence. The zone is the task's, in `task.toml`, or `--timezone`; `history` there names the date field of a source, several when each is a day something happened to the record (a pull request opened, closed, merged), or `""` to leave it out:

```toml
[metadata.pale]
timezone = "America/New_York"                  # an IANA name
history = { "mail.messages" = "received_at" }  # optional: <app>.<collection> = <field>; a|b: the first it has; a, b: each
```

## Not done

- **Isolation outside Harbor.** On a machine of its own, an `exec:` harness starts in an empty working directory, is given no path of the task, and reaches the Apps only through MCP; but it is a process of the same user, and could read the task's files if it looked for them. Runs that count are made in the task's image ([harbor.md](harbor.md)), or with the harness in a container of its own ([docker/README.md](../docker/README.md)).
- **A checkpoint start**, and **`workspace/agent/`**, what the agent starts with: see above.
- **Resources and timeouts in `task.toml`** (`[agent]`, `[verifier]`, `[environment]`): none is set, so Harbor's defaults apply (its verifier timeout is 600 seconds). They are to be set from runs in containers, not guessed.
- **The token estimate** in the README is the author's to give.
