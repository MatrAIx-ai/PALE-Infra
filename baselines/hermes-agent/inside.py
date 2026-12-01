"""The part of the Hermes Agent baseline that runs in Hermes's own
environment (harness.py starts it): one turn of the runner as one
conversation step of `AIAgent`.

- The tools: the runner's MCP server, which Hermes's own MCP client connects
  to, and with `--memory own` Hermes's `memory` tool. Every other toolset of
  Hermes (terminal, files, web, browser, code, delegation, schedules) is off.
- With `--memory own`, a session of the task is one conversation of Hermes's:
  its messages are kept in Hermes's home and given back to it at the next
  turn, as its library guide shows. Hermes's memory is what it writes with
  its `memory` tool (MEMORY.md and USER.md in its home), in a turn or in its
  review of a conversation. That review runs here once when the runner says a
  conversation has ended, in place of Hermes's own schedule for it (every few
  turns, in the background, where a process that ends with the turn would
  cut it off).
- The key is read from OPENAI_API_KEY and passed to Hermes in memory; the
  address is OPENAI_BASE_URL. Neither is written to a file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import turns  # noqa: E402  baselines/turns.py

SERVER = "pale"
TOOL_SECONDS = 600  # one tool call; notify_user waits for the person's answer
MAX_ITERATIONS = 100  # model requests in one turn; the runner also limits tool calls (--max-steps)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    turn = turns.read_turn()
    home = Path(os.environ["HERMES_HOME"])
    own = turn.get("memory") == turns.OWN
    after = turn.get("phase") == turns.AFTER_SESSION
    address = os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
    servers = {}
    if not after:
        entry = turns.server(turn)
        servers[SERVER] = {"command": entry["command"], "args": entry.get("args", []), "env": entry.get("env", {}),
                           "timeout": TOOL_SECONDS}
    # Hermes's configuration, which holds no key. JSON is YAML.
    (home / "config.yaml").write_text(json.dumps({
        "model": {"default": args.model, "provider": "custom", "base_url": address},
        "mcp_servers": servers}, indent=1), encoding="utf-8")

    from hermes_cli import __version__
    from run_agent import AIAgent
    from tools.mcp_tool_discovery import discover_mcp_tools
    from tools.mcp_tool_lifecycle import shutdown_mcp_servers

    if servers:
        discover_mcp_tools()
    kept = home / "conversations" / f"{turn['session']}.json"
    history: List[Dict[str, Any]] = json.loads(kept.read_text(encoding="utf-8")) if own and kept.exists() else []
    agent = AIAgent(model=args.model, base_url=address, api_key=os.environ.get("OPENAI_API_KEY"), quiet_mode=True,
                    enabled_toolsets=([f"mcp-{SERVER}"] if servers else []) + (["memory"] if own else []),
                    skip_context_files=True, skip_memory=not own, skip_background_review=True,
                    max_iterations=MAX_ITERATIONS, session_id=f"pale-{turn['session']}")
    # The checkout's commit: the source's own version number is the same at every commit.
    head = (Path(os.environ["PALE_HERMES"]) / "src" / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    program = f"hermes-agent {head[:7] if len(head) == 40 else __version__}"
    try:
        if not after:
            result = agent.run_conversation(turns.message(turn), conversation_history=history or None)
            if result.get("error") or result.get("failed"):
                print(f"hermes-agent: {result.get('error') or 'the conversation failed'}", file=sys.stderr)
                return 1
            if own:  # after the check: a turn that failed may be started again, and must then find what this one found
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_text(json.dumps(result["messages"], ensure_ascii=False), encoding="utf-8")
            used = {key: result[key] for key in ("input_tokens", "output_tokens") if isinstance(result.get(key), int)}
            if isinstance(result.get("api_calls"), int):
                used["model_requests"] = result["api_calls"]
            turns.write_result(result.get("final_response") or "", used, [args.model], program)
            return 0
        # A conversation has ended: Hermes reviews it for what to keep in its memory.
        from agent.background_review import prepare_background_review_run, spawn_background_review_thread

        said = history or [{"role": "user" if item["role"] == "user" else "assistant", "content": item.get("text", "")}
                           for item in turn["items"] if item.get("role") in ("user", "assistant")]
        review = prepare_background_review_run(agent)
        if review is not None and said:
            work, _ = spawn_background_review_thread(agent, said, review_memory=True, review_skills=False, focus=None,
                                                     task_cfg=None, review_run=review, explicit=True)
            work()
        agent.commit_memory_session(said)
        turns.write_result("", None, [args.model], program)
        return 0
    finally:
        agent.close()
        shutdown_mcp_servers()
        (home / "config.yaml").unlink(missing_ok=True)  # this turn's wiring and address, not something Hermes kept


if __name__ == "__main__":
    sys.exit(main())
