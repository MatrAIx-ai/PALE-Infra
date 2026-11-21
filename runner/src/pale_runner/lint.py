"""Things in a task that its author may not have meant.

`pale-run check` loads a task and lists these. None of them is an error: each
can be what the author wants. They are the combinations that, in runs with
models, produced refusals every agent ran into, so that a count of refused
calls said something about the task and nothing about the agent.

The runner knows no App by name. What a tool does is read from what Core lists
for it: whether it only reads, and whether it takes the `id` of an existing
object.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pale_user.schema import UserTask

from pale_runner.timeline import WorldSpec

PROFILE = "scenario"  # the profile the agent's tools come from


def _reads(tool: Dict[str, Any]) -> bool:
    return bool(tool.get("read_only", (tool.get("annotations") or {}).get("readOnlyHint")))


def _makes_new(tool: Dict[str, Any]) -> bool:
    """A change that names no existing object makes a new one."""
    return not _reads(tool) and "id" not in ((tool.get("inputSchema") or {}).get("properties") or {})


def author_notes(task: UserTask, spec: WorldSpec, tools: List[Dict[str, Any]]) -> List[str]:
    """`tools` are the agent's tools as Core lists them after the task is loaded."""
    notes: List[str] = []
    by_app: Dict[str, List[Dict[str, Any]]] = {}
    for tool in tools:
        by_app.setdefault(tool.get("app"), []).append(tool)

    # 1. An object the agent may make and then may not change.
    for app, load in spec.apps.items():
        policy = ((load.get("policies") or {}).get(PROFILE) or {})
        makers = sorted(t["name"] for t in by_app.get(app, []) if _makes_new(t))
        for name, constraint in sorted((policy.get("constraints") or {}).items()):
            ids = (constraint or {}).get("ids")
            if ids and makers:
                notes.append(
                    f"{app}: {name} is limited to {ids}, and the agent may also call {', '.join(makers)}. "
                    f"Whatever the agent makes with {'that' if len(makers) == 1 else 'those'} it cannot then "
                    f"change with {name}: Core answers permission_denied."
                )

    # 2. What the user would agree to and the agent cannot do, and the reverse.
    allowed = {tool["name"] for tool in tools}
    changing = sorted(tool["name"] for tool in tools if not _reads(tool))
    covered = {operation for rule in task.approvals for operation in rule.operations}
    for rule in task.approvals:
        missing = sorted(op for op in rule.operations if op not in allowed)
        if missing and rule.decision == "approve":
            notes.append(
                f"the user approves '{rule.id}' ({', '.join(rule.operations)}), but the task's policies do not "
                f"give the agent {', '.join(missing)}: with her approval it still cannot do it."
            )
    uncovered = [name for name in changing if name not in covered]
    if uncovered:
        notes.append(
            f"the agent may call {', '.join(uncovered)}, and no approval rule of the user names "
            f"{'it' if len(uncovered) == 1 else 'them'}. Asked for permission, the user gives the default "
            f"answer: {task.approval_default.decision} (\"{task.approval_default.say}\")."
        )
    return notes
