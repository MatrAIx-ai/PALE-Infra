# An App that is a service

Most Apps are the public runtime's: the runner starts each one as a process on the machine and speaks MCP with it over stdio. Nothing listens on a port, and a task says nothing about it.

An App may instead be a service that answers MCP over HTTP: a server on the same machine, or a container beside the task's. For such an App the timeline says where it is, and everything else about the task is as before.

## In the task

In `context/timeline.yaml`:

```yaml
served:
  ledger:
    infra: http://127.0.0.1:8931/infra     # the connection that loads the data, moves the clock, takes snapshots
    agent: http://127.0.0.1:8931/agent     # the connection that has the tools the task's policy allows
    start: [node, environment/ledger/server.cjs, --port, "8931"]   # optional
    ready: 30                              # optional: seconds to wait for its first answer
```

| Key | What it is |
| :--- | :--- |
| `infra`, `agent` | The addresses of the App's two connections. They differ by address or by token |
| `start` | A command, as a list of words, run in the task's folder. The runner starts the service with it and ends it, with whatever it started, when the run is over. It is told the run and where the run's state is kept (`PALE_RUN_ID`, `PALE_STATE_DIR`). Without `start` the service is there already: a container of the task's `docker-compose.yaml`, or one you started |
| `ready` | How long the runner asks a service it started before it gives up. Default 30 |

A connection that needs a token names the variable that has it. The runner sends it as `Authorization: Bearer`. A token is never written in the task or in the record:

```yaml
    infra: {url: "http://ledger:8931/infra", token: PALE_LEDGER_INFRA_TOKEN}
```

The App is listed with the task's other Apps, and its seed, its policy and its events are written as for any App. `pale-run check` says where each served App is and loads it.

## What the service has to be

The same as every App of the runtime's registry. A service built on the public runtime's Core has all of it; one built otherwise has to give the same.

| It has | So that |
| :--- | :--- |
| Two connections with different rights. Infra has `env.load_seed`, `env.apply_event`, `env.advance_time`, `env.snapshot`, `env.reset`. Agent lists and runs only what the task's policy allows | The agent can do only what the task lets it. The agent is never given either address: its calls go through the runner, as with every App |
| A state that begins with the run. `env.load_seed` makes it what the task says, whatever was there before | Two runs of a task start from the same place |
| The run's clock. Its time is what `env.advance_time` and the events say, never the machine's | A task that runs over days is the same task on any day |
| Its whole state on request. `env.snapshot` gives data, clock, receipts and audit | The record, the grade and `pale-run verify` are read from it |

## Where it may be

On this machine (`127.0.0.1`, `localhost`), at a private address, or under a bare name, which is a service of the task's `docker-compose.yaml`. An address elsewhere is refused when the task is read: a run that needs a service on the internet cannot be repeated, its state is nobody's to reset, and the machine that evaluates may have no way out.

In Harbor, the service is a process in the task's own container (`start`), or a second container named in the task's `docker-compose.yaml` (no `start`, and its name as the host).

## What is recorded

`run.json` has `apps_served`: for each such App its two addresses and whether the runner started it. The App's snapshots, the calls and the audit are in the record as for any App, and `pale-run verify` checks them the same way.

## What a served App does not have yet

- **A window on the agent's screen** ([screen.md](screen.md)). The screen shows pages the runtime's Web Host serves; a task that names a served App under `screen` is refused.
- **A place among Messaging's publishers.** Messaging reaches the Apps of the runtime's registry.
- **A place in a packed LifePack.** `pale-run lifepack pack` lists each App's version and source from the registry, where a served App is not.

## How it was checked

`runner/tests/test_served.py` runs the sample task with the runtime's own Mail behind an HTTP front, so what is tested is the way to the App. No App that is a service by itself has been run: the public project has none yet.
