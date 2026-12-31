# When something does not work

Short answers to what goes wrong most often. If yours is not here, open an issue with the command, what it printed, and the task's files or the smallest part of them that shows it.

## Setting up

**"Node.js was not found."** Install Node 18 or later, or set `PALE_NODE` to the `node` binary. `./setup.sh` checks both Node and Python (3.10 or later) before it does anything.

**"could not make .venv" or ".venv has no pip".** On Debian and Ubuntu, `python3 -m venv` needs the package `python3-venv` (`sudo apt install python3-venv`). Run `./setup.sh` again after installing it; if it says that `.venv` has no pip, remove `.venv` first.

**"no public runtime: run ./setup.sh, or give --runtime PATH ..."** `setup.sh` fetches the runtime at the commit in `runner/runtime.lock.json` into `.upstream/runtime`. Run it again, or point `--runtime` (or `PALE_RUNTIME`) at a checkout of the public repository.

**A note that the runtime "is not at the commit in runtime.lock.json".** The runner is tested against that commit; another one may work, and the record says which was used (`runtime.pinned` in `run.json`).

**Run the tools through `runner/pale-run` and `user-sim/pale-user`.** They set the import path themselves, so they keep working when macOS marks the virtual environment's files hidden.

## Writing a task

**`pale-user check` or `pale-run check` lists problems.** Every problem is listed at once, each naming its file and field. Fix them from the top; a later one can follow from an earlier one.

**`check` refuses a condition: "the agent has no tool ..." or "'with' names '...', and no tool of ... has such a field".** The condition could never be met: a misspelt tool, a tool the task's permissions do not give the agent, or a field name that is not an argument of any tool of that App (an update's `patch` fields count). The App's `tools.json`, in the runtime checkout, lists the arguments.

**`validate` says "NOT DECIDED without a judge" (exit 3).** Some rubric items ask the judge a question, and no judge was given. Validate with `--judge PROVIDER:MODEL --judge-votes 3`. CI has no model, so it notes such a task and goes on.

**A solution's call "came back with 'invalid_arguments'".** The call does not fit the tool's input schema; read the tool in the App's `tools.json`. A call that names an object of another version comes back `stale_version`: read the record again before changing it.

**"meta.json: not found" for a task with the user's side only.** It has no Apps, so the runner cannot run it; the user simulator reads it (`pale-user check`, `chat`, `selftest`).

**I have a task in the old draft layout (`steps/`, `history.yaml`, `context/apps/`).** It is still read. `runner/pale-run lifepack pack <task> <package>` writes it in LifePack and checks that it loads as the same task.

## Models and keys

**Check a key before a run:** `user-sim/pale-user model-check --model PROVIDER:MODEL` sends one small request. Keys are read from the environment only (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, and `OPENAI_BASE_URL` or `PALE_USER_BASE_URL` for another server); they are never written into a record.

**HTTP 401, "Invalid token".** The key is wrong or withdrawn, or it does not belong to the server it is sent to: a relay's key goes with the relay's address in `OPENAI_BASE_URL`, an OpenAI key with OpenAI's. `curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer $OPENAI_API_KEY" "$OPENAI_BASE_URL/models"` prints 200 when the two belong together, without printing the key.

**HTTP 403 from a relay.** Some relays turn away the default user agent of Python's HTTP client; the requests here send `User-Agent: pale-infra`. If a relay still refuses, it is the relay's own rule.

**A Claude model through an OpenAI-compatible relay fails on the "developer" role.** Use `openai-compatible:<model>` rather than `openai:<model>`: it sends the system prompt as a system message.

**A run ended in a fault ("not clean").** A fault is the equipment's (a model that did not answer, an App that did not, a record that disagrees with Core's audit), not the agent's, so the run is not graded and batches leave it out. The run stops at its first fault, since going on would pay for a record nobody can use; `failures` in `run.json` says whose failure it was (the environment, the agent, a model's server, the simulated user, the runner) and in which session ([running.md](running.md)). To make it again in a batch, remove the run's folder and give the same command with `--resume`. `runner/pale-run report <run>` and `verify <run>` say what happened.

## Containers and Harbor

**Can tasks run in Docker or through Harbor?** In containers, yes: `docker/check.sh` passed every check on a Linux server ([STATUS.md](../STATUS.md)). Through Harbor, the runner is Harbor's agent and every task has the environment definition it needs ([harbor.md](harbor.md)); `docker/harbor-check.sh` has run it with Harbor 0.27.0 and Docker on a Linux server, where the oracle and an agent with a model each got the reward 1.

**A batch stopped with "the model's server refused the key or the account".** The server answered that the key is not valid or that the account has no credit left (401, 402, or a 403 that names a quota). The run in which it happened stops at that turn, and the runs not yet started are not started, since each would be refused the same way: nothing more is paid for. Its record says `stopped` with the server's words and the fault `agent_account`; it is a fault of the equipment and is never scored. `model-check` cannot foresee this: its one small request may be answered by an account that cannot pay for a whole turn. Put the account right, remove the stopped run's folder, and give the same command with `--resume`.

