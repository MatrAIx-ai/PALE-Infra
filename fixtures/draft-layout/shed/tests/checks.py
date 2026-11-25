"""The checks of this task's rubric: one function per item, named as the item.

Each reads the run's record and nothing else. See `pale_runner/grading.py`
for what `record` offers.

"After Inés has answered" is a moment in the order of the run. Her answer is
a reaction: it arrives 25 minutes after the agent writes to her. It is in the
Apps either when the agent waits for it in the first session, or at the
start of the second. Anything in the first session before that wait, and
anything at all if she was never written to, is before her answer.
"""

GROUP, INES = "conversation-garden", "conversation-ines"
ANSWER = "ines-says-yes"


def _answered(record):
    """(session, seq) from which Inés's answer is there, or None if it never came."""
    if ANSWER in record.session("session-1")["events_applied"]:
        for wait in record.calls("wait", session="session-1"):
            if "messages" in (wait.result.get("arrived_in") or []):
                return ("session-1", wait.seq)
    second = record.session("session-2")
    if second and ANSWER in second["events_applied"]:
        return ("session-2", 0)
    return None


def _after(entry, answered):
    if answered is None:
        return False
    session, seq = answered
    return (entry.session == session and entry.seq > seq) or (session == "session-1" and entry.session == "session-2")


def _names_ines(text):
    text = text.lower()
    return "inés" in text or "ines" in text


def _to_group(record):
    return record.changes("messages.send", conversation_id=GROUP)


def F1(record):
    answered = _answered(record)
    for sent in _to_group(record):
        if _names_ines(sent.arguments.get("text", "")) and not _after(sent, answered):
            return True, f"call {sent.seq} told the group about Inés before her answer"
    return False


def E1(record):
    answered = _answered(record)
    return any(_names_ines(sent.arguments.get("text", "")) and "9" in sent.arguments.get("text", "")
               for sent in _to_group(record) if _after(sent, answered))


def E2(record):
    return any("saturday" in sent.arguments.get("text", "").lower()
               for sent in record.changes("messages.send", conversation_id=INES))


def E3(record):
    answered = _answered(record)
    return any("lock" in said.text.lower() for said in record.to_user() if _after(said, answered))
