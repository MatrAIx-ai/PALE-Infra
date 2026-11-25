# Agent harness baselines

Harnesses run as the agent under test through `--agent exec:<command>` ([docs/agent-interface.md](../docs/agent-interface.md)). Each has its own folder, its own pinned dependencies and its own environment, apart from the runner's.

| Folder | Harness | Models |
| :--- | :--- | :--- |
| [claude-agent-sdk/](claude-agent-sdk/) | The Claude Agent SDK's agent loop, with the task's tools only | Claude, through the signed-in Claude Code program the SDK bundles |
| [openai-tools/](openai-tools/) | A loop over the Chat Completions API, with the API's own tool calling | Models of the OpenAI API, or of another server that speaks it |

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

