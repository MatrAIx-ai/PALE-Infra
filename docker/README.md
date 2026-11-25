# Running in containers

Two images. The **world image** (`docker/Dockerfile`) holds this checkout, the public runtime at the pinned commit, Python and Node: it runs the runner, the Apps and the simulated user, and needs no network once built. The **agent's harness**, when it should not see the task, runs in a container of its own (any image with what the harness needs; `python:3.12-slim` for the baselines), started by the runner through the host's Docker daemon.

## One command

On a Linux machine where `docker run --rm hello-world` works without sudo, from a checkout:

```sh
docker/check.sh                    # every check; the two test suites take most of the time
SKIP_TESTS=1 docker/check.sh       # without the test suites
```

The host needs Docker and nothing else; the checkout's path must not hold spaces. The script writes `docker-check-<time>/report.md`, with one log per check next to it, prints a summary, and exits with 1 when a check failed. Nothing is mounted from the checkout (the two files a harness's container is given are copied into that folder first), so the checkout may be on a network file system the Docker daemon cannot read. The containers write to that folder and to `/tmp/pale-turns` as root: where they cannot, the script says so and stops. With the checkout on such a file system, give folders on a local disk: `OUT=/tmp/pale-check TURNS=/tmp/pale-turns docker/check.sh`.

For `harness-isolated`, set `OPENAI_API_KEY` and `OPENAI_BASE_URL` in the environment first (any server that speaks the Chat Completions API with tool calling); their values are passed to the containers by name and never printed. Without them the check is marked `SKIP`. `MODEL=` names the model (default `gpt-4.1`); the check makes one run of `tasks/shed`, with the rules-only user, so the user costs no model calls. The check passes only if the server answers reliably: a run makes dozens of requests, and one that fails after the harness's tries is a fault. A relay tried on 2026-11-25 answered 3 of 12 identical requests and refused the rest (`404 model not exist`, `500 upstream error`); runs through it failed there, not in the runner. Through the same relay, `MODEL=claude-haiku-4-5-20251001` passed; with a relay, try a model before taking its failures for the runner's. Every failed request is tried three times in all, by the harness and by the simulated user. The error is in the run's `turns.jsonl`.

This check gives the world's container the host's Docker socket, which is control of the host's Docker daemon, as membership of the `docker` group is. Run it on a machine where that is acceptable.

| Check | What it runs | Passes when |
| :--- | :--- | :--- |
| `build` | `docker build --no-cache -f docker/Dockerfile -t pale-world .` | the image builds from nothing (`setup.sh` loads every sample task into the real Apps while it builds) |
| `tests-user-sim`, `tests-runner` | both suites in the image, the runner's with `PALE_REQUIRE_RUNTIME=1` | every test passes and none is skipped (`setup.sh` fetches both runtimes the tests use) |
| `validate-offline` | `check` and `validate` of `shed`, `reschedule` and `dinner`, with `--network none` | each ends `VALID` |
| `reward-offline` | the packed task's `solve.sh` and `tests/test.sh`, as Harbor runs them, with `--network none` | `reward.json` is `{"score": 1.0, "pass": 1}` for the reference and `{"score": 0.0, "pass": 0}` for doing nothing |
| `replays-isolated` | three replays of the reference at once, each in a fresh container; then `diff` and `verify` | "The two runs ended with the same records." twice, every record verified, the same score three times |
| `harness-isolated` | `pale-run run` in a world container with no network; the OpenAI baseline in a `python:3.12-slim` container of its own | the run completes with no fault and its record verifies; the score does not count |
| `harness-cannot-see-the-task` | a search of the harness's container for the task's files | none is found |

A check that fails does not stop the others. Send `report.md`; the logs hold the rest.

## The harness in a container of its own

The runner starts a harness once per turn (`--agent exec:<command>`), and the harness reaches the task's tools through `bridge.py`, an MCP server it starts from the configuration the runner writes for the turn ([docs/agent-interface.md](../docs/agent-interface.md)). Two settings let that work across containers:

- `PALE_BRIDGE_COMMAND`: the command written into the configuration to start the bridge, in place of the runner's own Python. `bridge.py` is the standard library only, so `python3 /pale-bridge/bridge.py` with the file mounted is enough.
- `PALE_TURN_DIR`: the folder in which each turn's folder (the configuration and the socket) is made, default `/tmp`. Mount it at the same path in the harness's container. Keep its path short: a socket's path is limited to about a hundred characters.

With the world on the host, a run looks like this:

```sh
mkdir -p /tmp/pale-turns
PALE_BRIDGE_COMMAND="python3 /pale-bridge/bridge.py" PALE_TURN_DIR=/tmp/pale-turns \
runner/pale-run run tasks/shed --out runs/iso --agent "exec:docker run -i --rm --init \
  -e PALE_MCP_CONFIG -e OPENAI_API_KEY -e OPENAI_BASE_URL -v /tmp/pale-turns:/tmp/pale-turns \
  -v $PWD/runner/src/pale_runner/bridge.py:/pale-bridge/bridge.py:ro \
  -v $PWD/baselines/openai-tools/harness.py:/h/harness.py:ro \
  python:3.12-slim python3 /h/harness.py --model gpt-4.1"
```

When the runner stops a turn (out of time, or the runner failed), it asks the program to end and two seconds later makes it. A `docker run` client passes the first on to its container; `--init` is what lets the harness in it end on that signal. Without `--init` the container can keep running, and calling its model, after the turn is over.

`check.sh` does the same with the world in a container of its own as well: that container has no network and is given the host's Docker socket, so the harness's container is a sibling started by the host's daemon, and the mounted paths are the host's.

## What this does not cover

- Each task's own environment definition for Harbor (`environment/Dockerfile`): the world image serves every task of this checkout. How a multi-session task runs inside Harbor is open ([STATUS.md](../STATUS.md), decision 17).
- Limits on memory and CPU, and timeouts, in `task.toml`: they are Harbor's defaults until runs in containers have been measured.
