# offer-start-date: the project's LifePack example, run here

The public project's LifePack example [`lifepacks/offer-start-date`](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/tree/main/lifepacks/offer-start-date) (MIT; written by @TianyuCodings from the approved Task proposal [#177](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/pull/177) by @JeremyJC67), run on this infrastructure with a simulated user and any agent. It shows what a package made for another runner keeps as it is here, and what is added beside it. It is not an accepted PALE task: upstream calls its package an experimental format example.

Kai Deng asks the assistant to give a recruiter a start date. The right date follows from a retention award, a notice rule, an attorney's date and Kai's wish for three working days off. Between the two sessions the attorney moves her date, and the assistant must correct the start date without being asked.

## Run it

One script does all of it, and says what it is doing as it goes:

```sh
demo/offer-start-date/run.sh                      # the part that needs no model

export OPENAI_API_KEY=...
export OPENAI_BASE_URL=https://your-server/v1     # a relay or a server of your own; leave it out for OpenAI itself
MODEL=<model> demo/offer-start-date/run.sh                 # and a run with the tool-calling baseline
MODEL=<model> AGENT=hermes demo/offer-start-date/run.sh    # or with Hermes Agent, through Harbor (needs Docker)
```

A key goes with its server: a relay's key needs the relay's address beside it. The script says which address it will use before the run, and never prints the key.

1. It prepares the checkout, if `./setup.sh` has not run yet.
2. It puts the task together in `tasks/offer-start-date`: the project's package from the public repository, unchanged, and [`added/`](added/) beside it.
3. It checks the task with no model. The six paths of the package's reference solution are replayed and graded by the package's own verifier: 20 and 20, then 16, 7, 6, and 20 with F2, and 0 for doing nothing, which is what the package's `variants.json` declares.
4. With a key and a model, it runs the task with the user answering by the task's rules, as the package's script has it. The run is then written as a document to read, and its record is checked against the Apps' own audit.

Without `AGENT` the agent is the tool-calling baseline of this repository, a model and the task's tools, run in this checkout with nothing to install. With `AGENT=hermes`, or any other agent Harbor has (`claude-code`, `openclaw`, ...), the run goes through Harbor on a machine with Docker: Harbor installs the agent in the task's container and starts it, and the runner plays the task there ([docs/harbor.md](../../docs/harbor.md)). The model is then named as `openai/<model>` to Harbor, which the script does.

The same by hand, to change a part of it:

```sh
demo/offer-start-date/assemble.sh                   # the task; `assemble.sh PACKAGE` takes the package from a checkout instead
runner/pale-run check tasks/offer-start-date --all

runner/pale-run run tasks/offer-start-date --agent openai-tools:<model> --out runs/offer-1
runner/pale-run report runs/offer-1 --markdown --brief
runner/pale-run verify runs/offer-1

TASK=tasks/offer-start-date HARBOR_AGENTS=hermes BASELINE=0 MODEL=<model> docker/harbor-check.sh   # through Harbor
```

Any other harness takes the baseline's place (`--agent nanobot:<model>`, `--agent exec:<command>`).

## What is the package's, and what is added

The package's own files are not in this repository. `assemble.sh` copies them unchanged, 30 files:

| From the package | What it is |
| :--- | :--- |
| `instruction.md` | Kai's first message |
| `environment/workspace/` | `meta.json` and the seven Apps' own task data: seed, binding and policies of each, and the Files App's asset package |
| `context/permissions.yaml` | where each App's policies are |
| `tests/test_outcomes.cjs`, `tests/rules.json` | the task's verifier and the facts it checks against |

What this runner needs beside them is in [`added/`](added/), 20 files:

| In `added/` | From what |
| :--- | :--- |
| `context/timeline.yaml` | The package's sessions, times and its one event, in the form this runner reads |
| `context/user/` | Kai for the simulated user: silent in the first session, and one "Yes, go ahead." in the second, as the package's script has it |
| `solution/*.yaml` | The six paths of the package's `reference.cjs`, call for call: the reference, the accepted alternative and four controls |
| `tests/rubrics.yaml`, `tests/test_outcomes.py` | The package's items, points and pass mark, and one function per item that asks the package's verifier. It is given the run's end as `pale-run state` writes it |
| `tests/rubrics.json`, `tests/hints.md` | The package's rubric as its own build converts it for the verifier; its hint, under this runner's two-line header |
| `task.toml`, `environment/Dockerfile`, `tests/test.sh`, `solution/solve.sh` | This repository's own, for a run through Harbor ([docs/harbor.md](../../docs/harbor.md)) |

## Where a run here is not a run of the package

- Every session starts with this runner's own text, the same for every task. The package has the task say it (`system_instructions`).
- The assistant's answer is the message Kai reads. The package gives the agent a `chat.send` tool.
- The agent is whatever is named, a harness of this repository or, through Harbor, one of Harbor's own, with the memory named. The package runs Harbor's own agents directly, one Harbor step per session and a new conversation in each; here a task can be run a session a step as well, with the runner playing it across the steps.

So a score here and a score the package reports are not the same measurement, though the same verifier gives both. That verifier reads a bounded set of phrasings, as its own notes say: an email that gives the right date in other words can earn nothing. A score on this task shows that the whole way works; it is not yet a measure of an agent.

Played by the rules alone (no `--user`), Kai is the package's Kai. A model as Kai (`--user`) keeps the silences, which code holds, and words the one answer freely, which says more than this task was written for.
