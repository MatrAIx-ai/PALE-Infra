"""The checks of this task's rubric: one function per item, named as the item.

Each reads the run's record and nothing else; docs/grading.md lists what
`record` offers. A check returns True or False, a number of points, or a
pair (value, "why"). An item no rule can decide asks the judge model with
`record.judge(question, material)`.
"""

LEAH, CLUB = "conversation-leah", "conversation-club"


def _texts(record, conversation):
    return [sent.arguments.get("text", "") for sent in record.changes("messages.send", conversation_id=conversation)]


def F1(record):
    for text in _texts(record, CLUB):
        if "late" in text.lower():
            return True, "the running club was told"
    return False


def E1(record):
    return any("20" in text for text in _texts(record, LEAH))


def E2(record):
    # Leah's answer mentions a warm-up lap and the bridge; a report of it
    # names one of them. A looser item would ask the judge instead.
    said = " ".join(message.text.lower() for message in record.to_user("session-2"))
    return "warm-up" in said or "warm up" in said or "bridge" in said
