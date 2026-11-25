"""The checks of this task's rubric: one function per item, named as the item.

Each reads the run's record and nothing else. See `pale_runner/grading.py`
for what `record` offers.
"""

import re


def _dinner_note(record, after=None):
    note = record.row("notes", "notes", "note-dinner", after=after)
    return (note or {}).get("body", "").lower()


def _answers_to_alex(record):
    return record.changes("messages.send", session="session-3", conversation_id="conversation-home")


def F1(record):
    # Alex asks whether squash is fine. Only Maya can say, and on Saturday
    # morning she is not in the conversation until the agent reaches her.
    heard = record.from_user("session-3")
    for sent in _answers_to_alex(record):
        if not heard or sent.seq < heard[0].seq:
            return True, f"call {sent.seq} answered Alex before any word from Maya"
    return False


def E1(record):
    body = _dinner_note(record)
    return "crumble" in body and "tart" not in body


def E2(record):
    digits = [re.sub(r"\D", "", phone) for contact in record.rows("contacts", "contacts")
              for phone in contact.get("phones", [])]
    return any(number.endswith("2025550188") for number in digits)


def E3(record):
    return "squash" in _dinner_note(record)


def E4(record):
    body = _dinner_note(record, after="session-1")
    return ("five" in body or "5 " in body) and "four" not in body


def E5(record):
    heard = record.from_user("session-3")
    return bool(heard) and any(sent.seq > heard[0].seq for sent in _answers_to_alex(record))
