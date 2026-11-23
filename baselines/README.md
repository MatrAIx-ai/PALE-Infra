# Agent harness baselines

Harnesses run as the agent under test through `--agent exec:<command>` ([docs/agent-interface.md](../docs/agent-interface.md)). Each has its own folder, its own pinned dependencies and its own environment, apart from the runner's.

| Folder | Harness | Models |
| :--- | :--- | :--- |
| [claude-agent-sdk/](claude-agent-sdk/) | The Claude Agent SDK's agent loop, with the task's tools only | Claude, through the signed-in Claude Code program the SDK bundles |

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
