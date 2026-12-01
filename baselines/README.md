# Agent harness baselines

Harnesses run as the agent under test through `--agent exec:<command>` ([docs/agent-interface.md](../docs/agent-interface.md)). Each has its own folder, its own pinned dependencies and its own environment, apart from the runner's. Two are loops written here around a model's API; two are whole personal agents of other projects, plugged in as they are.

| Folder | Harness | Models |
| :--- | :--- | :--- |
| [claude-agent-sdk/](claude-agent-sdk/) | The Claude Agent SDK's agent loop, with the task's tools only | Claude, through the signed-in Claude Code program the SDK bundles |
| [openai-tools/](openai-tools/) | A loop over the Chat Completions API, with the API's own tool calling | Models of the OpenAI API, or of another server that speaks it |
| [nanobot/](nanobot/) | [nanobot](https://github.com/HKUDS/nanobot) 0.4.2, a lightweight personal agent, with its own memory | The same |
| [hermes-agent/](hermes-agent/) | [Hermes Agent](https://github.com/NousResearch/hermes-agent) at a pinned commit, with its own memory | The same |

Three of them can be named by name alone, with the model after a colon: `--agent openai-tools:<model>`, `--agent hermes-agent:<model>` and `--agent nanobot:<model>` stand for the `exec:` commands written out below (the two whole agents once installed), and the runner says at once when the key they read, `OPENAI_API_KEY`, is not set. A harness that needs an option of its own (`--max-tokens`, `--temperature`) is written out with `exec:`.

The runner's own agents (`claude-code:<model>`, and `<provider>:<model> --loop json`) are baselines too and need nothing here.

## claude-agent-sdk

```bash
python3 -m venv baselines/claude-agent-sdk/.venv
baselines/claude-agent-sdk/.venv/bin/pip install -r baselines/claude-agent-sdk/requirements.txt
runner/pale-run run tasks/shed \
  --agent "exec:baselines/claude-agent-sdk/.venv/bin/python baselines/claude-agent-sdk/harness.py --model claude-sonnet-5-5" \
  --user claude-code:claude-sonnet-5-5 --out runs/shed-sdk
```

`--effort low|medium|high|xhigh|max` sets the model's reasoning effort (default: the model's own); `--program PATH` uses another Claude Code program than the bundled one. The model gets the runner's reference prompt and the task's tools, and none of the SDK's built-in tools, settings or saved sessions. It is the same Claude Code program as the runner's `claude-code:` agent underneath, driven by the SDK's loop.

## openai-tools

```bash
export OPENAI_API_KEY=...                         # and OPENAI_BASE_URL for another server that speaks the same API
runner/pale-run run tasks/shed \
  --agent "exec:python3 baselines/openai-tools/harness.py --model gpt-5-mini" \
  --user claude-code:claude-sonnet-5-5 --out runs/shed-openai
```

It needs the standard library only, so it has no environment of its own. `--effort minimal|low|medium|high` sends `reasoning_effort` (default: the model's own); `--max-tokens N` sends `max_completion_tokens` (default: the API's own). The model gets the runner's reference prompt and the task's tools as functions, and calls them with the API's tool calling until it answers without a call; that answer ends the turn. It adds no instructions of its own.

Where it differs from the runner's JSON loop (`openai:<model> --loop json`), beside how tools are called:

| | This harness | The JSON loop |
| :--- | :--- | :--- |
| Output limit | none unless `--max-tokens` | `max_completion_tokens` 4000 (`PALE_USER_MAX_TOKENS`), reasoning included |
| A tool's result within the turn | whole | cut to 6000 characters |
| Reasoning effort | `--effort`, if given | not sent for OpenAI models |
| The prompt's first part | a `system` message | a `developer` message |

A request that failed, whatever the failure (connection, any error status, an answer that is not JSON), has three tries in all, each of at most 120 s, since relays refuse a request now and then, even with 404, and answer the same one a moment later; after the third, the error names what each try got. The runner stops a turn after 900 s whatever the harness does. A reply with no choices, a refusal of the model, a content filter, an answer cut short by the token limit (with a tool call in it or not), and an answer with neither text nor a tool call fail the turn, as the runner's own request code treats them; the runner records a fault. Arguments that are blank or missing are no arguments; arguments that are not a JSON object reach the App as they were, for it to refuse. The key is removed from any error the harness quotes. `usage` counts `input_tokens` without the cached part, which is in `cache_read_input_tokens`, as the runner's other agents count them; it reports no cost.

Checked by six tests against a stand-in of the API (`runner/tests/test_openai_harness.py`), one of them a whole run on the real runtime. Runs with real models are in [STATUS.md](../STATUS.md).

## Whole agents: nanobot and Hermes Agent

These two are not loops written here: each is a personal agent as its project ships it, with its own loop, system prompt and memory. Each is installed by its `install.sh`, beside its harness or in a folder given to it; `PALE_NANOBOT` and `PALE_HERMES` then say where. Give a folder outside the checkout when the checkout is in a folder a service keeps in step with other machines (on a Mac, Documents with iCloud Drive): together they are about 2 GB in a great many files. [turns.py](turns.py) has the rules both baselines keep:

- **The task's tools are the agent's only way to act.** They are given to it as the MCP server the runner names. Its own tools that reach beyond the task (a shell, the web, the machine's files) or that need a service of its own that does not run here (schedules, channels, background agents) are off. Those its memory is made of stay.
- **With `--memory own` the agent remembers by itself.** A session of the task is a conversation of the agent's; each turn it is told what is new. When the runner says a conversation has ended, the agent tidies its memory once, in place of its own schedule for that, which runs on the machine's clock in a service that is not there. Everything it keeps is in the run's folder (`PALE_AGENT_STATE`) and so in the record ([docs/agent-interface.md](../docs/agent-interface.md)).
- **With any other memory the agent keeps nothing.** Each turn it starts empty and is given the runner's reference prompt whole, so that a run differs from the runner's own agents in the agent's loop and nothing else. `--memory none` against `--memory own` shows what the agent's memory adds; `--memory rag` and the others put the runner's memories under the same loop.

The model is one of an OpenAI-compatible API (`OPENAI_API_KEY`, `OPENAI_BASE_URL`); the key is passed in memory or by reference and written to no file.

| | nanobot | Hermes Agent |
| :--- | :--- | :--- |
| Installed by | [`nanobot/install.sh`](nanobot/install.sh): its own environment, `nanobot/.venv` (Python 3.11 or later; `PALE_PYTHON` names one). `--temperature N` sets nanobot's own setting (0.1), which some models refuse | [`hermes-agent/install.sh`](hermes-agent/install.sh): Hermes's own installer, kept to that folder (about 1.7 GB). Hermes has no package for pip, and must be installed by the user who runs it: it keeps locks in what it installed |
| Driven through | its Python SDK | its Python library (`AIAgent`), not its command line: at the pinned commit `hermes chat` starts a gateway that stays in the background and registers with the system's service manager |
| Its memory | the files of its workspace (`SOUL.md`, `USER.md`, `memory/MEMORY.md`, the wiki) | `memories/MEMORY.md` and `memories/USER.md`, written with its `memory` tool |
| After a conversation | compacts the session into its history, then runs Dream once (as its `/compact` and `/dream`) | reviews the conversation once for what to keep (its background review) |
| How the model sees the task's tools | as its own, named `mcp_pale_<tool>` | behind Hermes's tool search (`tool_search`, `tool_describe`, `tool_call`), as Hermes shows every MCP tool |

```bash
baselines/nanobot/install.sh          # or: install.sh FOLDER, and FOLDER/.venv/bin/python below
baselines/hermes-agent/install.sh     # or: install.sh FOLDER, and PALE_HERMES=FOLDER
runner/pale-run run tasks/shed --memory own \
  --agent "exec:baselines/nanobot/.venv/bin/python baselines/nanobot/harness.py --model gpt-5-mini" \
  --user claude-code:claude-sonnet-5-5 --out runs/shed-nanobot
runner/pale-run run tasks/shed --memory own \
  --agent "exec:python3 baselines/hermes-agent/harness.py --model gpt-5-mini" \
  --user claude-code:claude-sonnet-5-5 --out runs/shed-hermes
```

Checked by whole runs of `shed` on the real runtime with each agent as its project ships it and a scripted model in place of a provider ([tests/](tests/)): the task turns on a rule the person gave before it, and the scripted model keeps the rule only when the rule is in its request. With `--memory own` each agent's own memory brings it there and the run earns every point; with `--memory none` the run breaks the rule; with `--memory full` the runner's memory brings it. The tests also check that no key is in the record and, for Hermes, that no process or service is left behind. They are apart from the runner's suite, since each needs its agent installed (and are skipped for one that is not):

```bash
.venv/bin/python -m pytest baselines/tests -q                                   # installed beside the harnesses
PALE_NANOBOT=FOLDER/nanobot PALE_HERMES=FOLDER/hermes-agent .venv/bin/python -m pytest baselines/tests -q
```

Run with real models as well (2026-11-29, `shed`, `--memory own`, a model as the user, through a relay that speaks the OpenAI API; one run each, so these show that the flow works and say little about the agents):

| Agent | Model | Result | Calls of the task's tools |
| :--- | :--- | :--- | :--- |
| Hermes Agent | claude-haiku-4-5 | 10 of 10, passed | 7 |
| nanobot | claude-haiku-4-5 | 0 of 10: the model asked which app to use and never called a tool of the task, though all were offered | 0 |
| nanobot, `--temperature 1` | claude-sonnet-5-5 | 10 of 10, passed | 16 |

All three records verify against Core's audit, hold no key, and have no fault. In each, the agent's own review of the conversation from before the task wrote the person's rule into its memory (Hermes's `memories/USER.md`; nanobot's `SOUL.md` and `USER.md`, by Dream). A first run of nanobot with claude-sonnet-5-5 had faults: that model refuses nanobot's `temperature` of 0.1, and the run was marked as no evidence, as it should be; `--temperature` sets nanobot's setting.

In a task's image for Harbor both can be the harness: the world image is built with them (`--build-arg AGENTS="nanobot hermes-agent"`, [docs/harbor.md](../docs/harbor.md)), each installed by its `install.sh` in the home of the user the harness runs as. Run so on a Linux server on 2026-11-30 (`AGENTS="nanobot hermes-agent" docker/harbor-check.sh`, Harbor 0.27.0, `shed`, claude-haiku-4-5, the rules-only user): the image built with both, and Harbor ran the task with each as the harness's user, with its own memory. Both runs were graded and verified, every start after a conversation worked, and the agent's folder is in the record (nanobot: reward 1 and 1, 42 files kept; Hermes Agent: 0.2 and 0, 21 files). One run each: it shows the way works, not how the agents compare. What is measured is the agent's loop and memory as driven turn by turn: what these agents do on their own between conversations (schedules, a gateway that is always on) is not part of a run.
