"""Index the runner's side of one agent attempt, without copying the conversation.

A change to an App, a tool result shown to the agent and a request made by
the agent to a model are different things. This index describes the first
two. Model requests, when recorded, belong to model.jsonl.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pale_runner.agent import NOTIFY_TOOL, View


def _ids(result: Dict[str, Any]) -> List[str]:
    """Direct record references in a visible result or its first page of objects."""
    ids: Dict[str, None] = {}

    def collect(row: Any) -> None:
        if isinstance(row, dict):
            for key in ("id", "conversation"):
                value = row.get(key)
                if isinstance(value, str):
                    ids[value] = None

    collect(result)
    for value in result.values():
        if isinstance(value, list):
            for item in value:
                collect(item)
        else:
            collect(value)
    return list(ids)


def _earlier(past: Dict[str, Any]) -> Dict[str, Any]:
    shown, omitted = [], []
    for item in past.get("items", []):
        if "seq" in item:
            hidden = item.get("role") == "tool_result" and item.get("result", {}).get("status") == "left_out"
            (omitted if hidden else shown).append(item["seq"])
    return {"session": past.get("session"), "items": len(past.get("items", [])),
            "seq": shown, "omitted_results": omitted}


class Observation:
    """Take the input boundary before turn() can mutate the live view."""

    def __init__(self, view: View, opened_by: str, applied: List[str]) -> None:
        self.start = len(view.items)
        self.reads = {tool["name"] for tool in view.tools if tool.get("read_only") is True}
        self.before = {
            "at": view.now, "opened_by": opened_by, "events_applied_in_session": list(applied),
            "items": [i["seq"] for i in view.items if "seq" in i],
            "earlier": [_earlier(past) for past in view.earlier],
        }

    def finish(self, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        results, notifications = [], []
        for item in items[self.start:]:
            if item["role"] != "tool_result":
                continue
            tool, result = item["tool"], item["result"]
            row = {"seq": item["seq"], "at": item["virtual_time"], "tool": tool,
                   "app": item.get("app"), "status": result.get("status")}
            if tool in self.reads:
                row["returned_ids"] = _ids(result)
            if tool == NOTIFY_TOOL and result.get("delivered") is True:
                notifications.append(item["seq"])
            results.append(row)
        return {"before": self.before, "results": results, "delivered_notifications": notifications}
