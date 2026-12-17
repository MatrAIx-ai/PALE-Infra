# Plugging in an agent harness

What is evaluated is a personal agent: a model and the harness around it. The runner comes with its own agents (see [running.md](running.md), "Agents"). Any other harness can be run in their place without writing Python against the runner: it is started as a program once per turn, reaches the task's tools through MCP, and answers with one JSON line.

```bash
runner/pale-run run tasks/shed --agent "exec:python my_harness.py --model some-model" --user claude-code:claude-sonnet-5-5 --out runs/r1
runner/pale-run batch tasks/shed tasks/dinner --agent "exec:python my_harness.py --model a" --agent claude-code:claude-sonnet-5-5 --runs 5 --out runs/b1
```

Everything else stays as it is for any agent: the timeline, the simulated user, the record of every call, the grade, `verify`, `export` and `qualify`. The harness only takes turns.

## A turn

The runner gives the agent one turn at a time: at the start of a session, after each message of the user, and when the platform wakes it. In a turn the agent may call tools, as many as it needs, and ends with a text. While the person is in the conversation that text is the chat reply and goes to them; when the platform woke the agent and the person is away, it is the agent's own note, and the agent reaches the person only through the tool `notify_user`.

For each turn the runner:

1. writes an MCP configuration file and puts its path in the environment variable `PALE_MCP_CONFIG`;
2. starts the command given after `exec:` (split as a shell splits it), in an empty directory of its own and in a process group of its own; a relative path to a file in the command is taken from the directory `pale-run` was started in;
3. writes the turn, one JSON object, to the program's standard input and closes it;
4. serves the program's tool calls, one at a time, through that MCP server;
5. reads the turn result from the last line of the program's standard output that is one.

A harness in a container of its own, kept apart from the task's files, is given the bridge it can start there (`PALE_BRIDGE_COMMAND`) and the turn's folder at the same path (`PALE_TURN_DIR`, mounted): see [docker/README.md](../docker/README.md). A harness run as another user of the same machine, as in a Harbor environment, is given its turn's files with `PALE_TURN_OWNER=UID:GID` (the configuration, the socket and the working directory; the folder itself can be entered but not listed): see [harbor.md](harbor.md).

The program ends when the turn ends. What a harness remembers between turns is what the turn gives it (`items`, `earlier`), and what it keeps itself in the folder the runner gives it for the run:

- `PALE_AGENT_STATE` names a folder that is the program's own: empty when the run starts, the same in every turn and session of the run, and no other run's. When the run ends, the files the folder holds are put in the record as `agent-state/`, and `run.json` says what was left out (`agent_state`): a file that holds a key, or that changed while it was being copied (`withheld`); a link, which is counted and never followed or copied (`links`); and what would take the copy past 256 MB (`too_large`).
- A key is no part of a record. The program has the runner's environment, so the value of a variable named `*_API_KEY`, `*_TOKEN` or `*_SECRET` is looked for in everything of the program's that a record keeps. In a tool call or in the text that ends the turn it stops the turn as a fault, and the call reaches no App; in the program's error output, in what it reports of itself (`served`) or of its model's exchange (`messages`), that part is left out and the turn stands.
- With `--memory own` ([memory.md](memory.md)) remembering is the program's to do. The runner shows it nothing of earlier conversations (`earlier` is empty), and when a conversation has ended it starts the program once more, with `phase` set to `after_session`, the conversation in `items` and no tools: the moment for a program with a memory of its own to write what it keeps. A conversation from before the task comes the same way, before the first session. The result's `text` is not used. A start that fails is a fault of the run.

A whole personal agent, with its own loop and memory, is plugged in this way: [baselines/](../baselines/README.md) has two.

## The tools: MCP

The configuration file has one server, `pale`, in the common `mcpServers` form:

```json
{"mcpServers": {"pale": {"command": "/path/to/python", "args": ["-m", "pale_runner.bridge", "/tmp/pale-agent-x/s"], "env": {"PYTHONPATH": "..."}}}}
```

It is a stdio server: start it as given and speak MCP over its standard input and output (the methods "initialize", "tools/list" and "tools/call"). The Claude Agent SDK takes the file's path as it is (`mcp_servers`); for another framework, the entry is the usual description of a stdio server. The server holds no tools of its own: every call goes to the runner, which records it and passes it to the App, so a call made this way is graded like any other.

Tool names have no dots (`mail.draft.create` is served as `mail__draft__create`), since MCP clients commonly allow only letters, digits, `_` and `-`. A client that prefixes server names calls them `mcp__pale__mail__draft__create`. A tool's result is the App's result as JSON text; `isError` is set when its `status` is neither `ok` nor `committed`. In a task with interjections ([task-world.md](task-world.md)) a result may carry `message_from_user`: a line the person wrote while the agent was at work, delivered with the call that set it off. A harness passes it on to its model with the result.

## The turn: `pale.turn/0.1`

| Field | What it is |
| :--- | :--- |
| `schema` | `"pale.turn/0.1"` |
| `owner` | The person the agent works for |
| `session` | The session's id |
| `now` | The simulated time, with its UTC offset. This is the present; the machine's clock is not. The texts made for a model (`prompt`, `new`) give it with the day of the week before it, which a model does not reliably work out of a date |
| `user_present` | The person is in the conversation now: the text that ends the turn goes to them |
| `user_left` | The person was in the conversation and has left |
| `write_fields` | `model`: a change needs `request_id` and `expected_version` from the agent; `harness`: the runner fills them |
| `mcp_server` | `"pale"`, the server's name in the configuration |
| `phase` | Absent in a turn. `after_session` in the start that follows a conversation with `--memory own`: `tools` is empty, `now` is the conversation's time, and there is no `prompt` |
| `tools` | Each tool: `name` (as the server serves it), `tool` (the App's own name), `app`, `description`, `read_only`, `inputSchema`. `notify_user` is among them when the person is away, `wait` in a task where something can happen while the agent waits, `schedule_wakeup` when the task allows timers, `list_wakeups`, `update_wakeup` and `cancel_wakeup` with timer management, `subscribe`, `unsubscribe` and `list_subscriptions` in subscription mode for eligible Apps ([task-world.md](task-world.md)), and `search_conversations` and `read_conversation` in a run with the memory `search` ([memory.md](memory.md)) |
| `items` | This conversation so far, oldest first. Each entry has a `role` (`user`, `assistant`, `note`, `tool_call`, `tool_result`, `event`, `hint`, `no_reply`, `time_passed`, ...) and what goes with it (`text`, or `tool` and `arguments`, or `tool` and `result`), and the simulated time it was made at (`virtual_time`) |
| `memory` | The memory in use, by its name (`--memory`): `own` says that remembering is the program's own |
| `earlier` | Earlier conversations as that memory gives them: each with `session`, `at` and `items`. Empty with `own` |
| `prompt` | The runner's reference prompt: `system` and `input`, as its own agents are given them |
| `new` | For a program that keeps the conversation itself: `text`, the time and what came after its own last entry, and `first`, whether it has put nothing in this conversation yet |

`prompt` is there so that a harness can use the same wording as the runner's agents and differ from them only in what it does with it. A harness may also write its own from the structured fields. The runner's wording tells the model the mechanics of a turn and of the tools and nothing about what a good assistant does; a harness that adds guidance of its own is a different harness, and its record shows what it was given (see `messages` below).

The real date and the record's own bookkeeping are left out of `items`.

## The result: `pale.turn-result/0.1`

The last line of standard output that parses as JSON with this schema; lines end at a newline (`\n`) only. Output is read as UTF-8. Earlier lines, and anything on standard error, are ignored (standard error is quoted when the turn fails).

```json
{"schema": "pale.turn-result/0.1",
 "text": "Inés has agreed; I told the group.",
 "usage": {"input_tokens": 1200, "output_tokens": 300, "model_requests": 4, "cost_usd": 0.004},
 "served": {"models": ["claude-sonnet-5-5"], "also_used": [], "program": "my-harness 1.2", "effort": "high"},
 "messages": [{"role": "assistant", "content": "..."}]}
```

| Field | Required | What it is |
| :--- | :--- | :--- |
| `text` | yes | The text that ends the turn, taken without the spaces and line ends around it. Empty is allowed and recorded as an empty message |
| `usage` | no | What the turn used, as the harness can tell: `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `model_requests`, `cost_usd`. Other keys are left out. A budget on one of these (`--budget`) can hold only an agent that reports it |
| `served` | no | Who answered, as the model's provider reported it: `models` (a list of the names the answers came back with, or one name), `also_used`, `program` (the harness's and its model program's versions), `effort`. Written to `run.json`; `qualify` treats runs with different values as made differently. Report what the provider says, not the name asked for |
| `messages` | no | What the model was sent and wrote in the turn, for `model.jsonl` |

## Failures

A program that cannot be started, exits with a status other than 0, writes no result, or does not finish within the turn's time (900 s) has failed as equipment. A turn that failed before any tool call is started again (`--retries`); after a tool call it is recorded as a fault, and a run with faults is not evidence about the agent. A tool call the App refuses is not a failure: it is the agent's, and its result says why.

The runner may end a turn itself, for example when the agent goes past the limit of tool calls in a turn (`--max-steps`); the program is then stopped. Further calls in a turn that is over return `turn_over`. A program that is stopped, or runs out of time, is stopped with every process of its group (a wrapper's children, the MCP server).

The Claude Code program puts the address of the account signed in on the machine into its model's context. A call or a result of a harness that holds that address is stopped before it reaches an App, and the turn is a fault, never started again (a retry would leave out of the record that it happened); the address is written nowhere, and output of the program quoted in an error is withheld when it holds it. This applies to every harness when a Claude Code program is on the machine (`PALE_USER_CLAUDE_BIN` or `claude` on the path), since a harness built on that program meets the same address.

## In the record

`run.json` names the agent as `exec:` and the command, quoted as a shell would quote it, with paths inside this repository written from its root and other paths in the home folder from `~` (an option's value `--name=/path` too). `served.agent` is what the harness reported. `model.jsonl` holds, for each turn, the reference prompt the harness was given, the result text and the harness's `messages`. `agent-state/` is the program's folder as it was when the run ended, and `run.json` (`agent_state`) says how many files it holds and which were left out; with `--memory own`, `memory.jsonl` has each start after a conversation, with what it used and every file of the folder with its SHA-256 at that moment. The folder is the program's own files as they are: they may name folders of the machine.

## A run driven from outside

Some agents cannot be started by the runner once per turn: a framework starts them itself, in its own way, on its own side of a container. Harbor's agents are such ([harbor.md](harbor.md)). For them the roles turn round: the runner is started once and left running, and the other program, the driver, asks it what to do.

```bash
runner/pale-run run tasks/shed --agent outside:my-agent --control /run/pale/control --out runs/shed &
runner/pale-run control /run/pale/control open                    # the next session may begin
runner/pale-run control /run/pale/control next                    # what is there to do now?
runner/pale-run control /run/pale/control next --answer turn.json # the turn's result; what now?
```

`--control DIR` makes the run wait at the start of every session until the driver has asked `open`, with any agent: a driver can so hold each session inside a step of its own while the runner starts a harness itself. With `--agent outside:<label>` the agent's turns are handed out as well. Each reply is one JSON object with a `state`:

| `state` | Meaning |
| :--- | :--- |
| `session` | A session has begun: `session`, and `sessions`, the authored ones of the run |
| `turn` | A turn waits to be taken: `session`, `turn` (its number in the run), `memory`, `first` (the agent has put nothing in this conversation yet), `fresh` (what to tell an agent that starts empty each turn), `continued` (what to tell one that keeps the conversation itself), `mcp` (the MCP server that serves the task's tools: `name`, `command`, `args`), `request_file` (the whole turn as a harness reads it) |
| `session_end` | No session is going on: `session`, the one that ended, and `then`, what comes next: `session` (one the author wrote), `wakeup` (one the agent set itself) or `end` |
| `done` | The run is over and its record is written: `status`, `faults` |
| `gone` | There is no run at DIR (exit status 2) |

The driver has its agent take the turn and gives back what a harness writes, a `pale.turn-result/0.1` object (above), or `{"error": "..."}` when its agent failed; a failed turn is treated as a harness's is. Everything else is the run's as ever: the simulated user answers the text that ends a turn, every tool call goes through the runner, and the record is the same, with the agent named `outside:<label>`. The tools are served on one socket for the whole run, to the turn being taken and to nothing else. A turn the runner gave up (it ended the turn itself, or no result came in an hour) is still the driver's to bring back: no other turn is handed out before. With `--memory own` the agent is not started between conversations; those from before the task come in the text of its first turn. DIR is made the runner's alone (0700): whoever can write there drives the run.

## Baselines

| Harness | Where | Needs |
| :--- | :--- | :--- |
| The runner's Claude Code agent | `--agent claude-code:<model>` | A signed-in Claude Code program |
| The runner's JSON-step agent | `--agent <provider>:<model> --loop json`; an open model served by vLLM, Ollama or the like as `openai-compatible:<model>` | A key for the provider, or `PALE_USER_BASE_URL` for the server |
| OpenAI tool calling | [`baselines/openai-tools/`](../baselines/openai-tools/) | `OPENAI_API_KEY` (and `OPENAI_BASE_URL` for another server that speaks the API); the standard library only |
| nanobot, a whole agent | [`baselines/nanobot/`](../baselines/nanobot/) | Its own environment (`requirements.txt`, Python 3.11 or later) and a model of an OpenAI-compatible API |
| An agent of Harbor's own (Hermes Agent, Claude Code, OpenClaw, mini-swe-agent, ...) | through Harbor: `--ak harness=harbor:<name>` ([harbor.md](harbor.md)) | Docker and Harbor; the agent is installed by Harbor |

Memory baselines (full context, FIFO, RAG, Mem0, A-Mem, LightMem) change only what the agent is shown of earlier conversations, with any of these harnesses: `--memory`, in [memory.md](memory.md).

The OpenAI tool-calling baseline runs no Claude Code program: it speaks MCP and the Chat Completions API itself, with the standard library only. Beside the runner's JSON loop it lets a model of that API be run with its own tool calling. The two give the model the same prompt; they also differ in a few settings, listed in [baselines/README.md](../baselines/README.md), which a comparison between them has to keep in view.

A minimal client of the exchange, with the standard library only, is the stand-in used in the tests: [`runner/tests/fake_harness.py`](../runner/tests/fake_harness.py).
