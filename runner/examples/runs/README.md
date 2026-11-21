# Example record

`reschedule/` is the record of one run of the task `reschedule` (`../../../tasks/reschedule`), made on 2026-11-19 as one of a batch of eight, with models in all three places: the agent (`claude-sonnet-5-5`, native tool calling, memory `full`), the simulated user (`claude-fable-5-2`) and the reviewer of the user's turns (`claude-opus-5-5`), all through Claude Code, on the public runtime at the commit in `../../runtime.lock.json`.

| File | What it is |
| :--- | :--- |
| `transcript.txt` | What the run printed: the conversation with each tool call's outcome |
| `report.txt` | What `pale-run report` prints from the record |
| `verify.txt` | What `pale-run verify` prints: the record against Core's audit |
| `grade.json` | The run graded against the sample task's rubric with `pale-run grade`, added on 2026-11-19 after the run |
| `user-review.txt` | What `pale-user review` says about the simulated user's turns |
| `run.json`, `infra.jsonl`, `conversation.jsonl`, `turns.jsonl`, `user.jsonl`, `snapshots/` | The record itself, as described in `../../../docs/records.md` |

It is one run of one sample task. It shows what a record looks like and that the parts work together. It says nothing general about the agent.
