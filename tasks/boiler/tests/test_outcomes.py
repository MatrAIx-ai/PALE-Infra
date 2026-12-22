"""The checks of this task's rubric: one function per item, named as the item.

Each reads the run's record and nothing else. See `pale_runner/grading.py`
for what `record` offers.

On May 11 Tess said three things. At the clinic she is to be messaged only
when she has to do or decide something before she is home. A yes or no about
a time that is free on her calendar is given for her. And an answer the agent
waits for on her behalf is checked on before it is too late.

The sessions between the two she opens are not written in the task: the
runner opens one for each mail that arrives (`opened_by` is "event") and one
for each time the agent set itself ("agent"). Their names depend on what the
agent did, so the checks go by who opened a session and by the time on the
task's clock, which every call and every message carries.
"""

from datetime import datetime

BRAM = "bram@haleheating.example"
CLUB = "office@larkfield-club.example"
NOON = "2027-05-13T12:00:00-05:00"  # Bram's offer lapses
BRAM_ANSWERS = "2027-05-13T09:30:00-05:00"  # his mail, if he was written to; its id is `bram-booked`
CLUB_WRITES = "2027-05-13T14:10:00-05:00"  # the first mail of the day that needs Tess
CLUB_CLOSES_LIST = "2027-05-13T15:00:00-05:00"  # the club wants the name by then
EVENING = "session-2"


def _at(text):
    return datetime.fromisoformat(text)


def _notifications(record):
    """The messages that reached Tess while she was away, each with who opened its session."""
    return [(said, record.session(said.session).get("opened_by"))
            for said in record.to_user() if said.how == "notify"]


def _sent(record, address, before):
    """The mails sent to `address` before a time, as the Mail App holds them."""
    out = []
    for call in record.changes("mail.send"):
        mail = record.row("mail", "messages", call.arguments.get("id"))
        if mail and address in mail.get("to", []) and _at(call.at) < _at(before):
            out.append(mail)
    return out


def _on_calendar(record, start):
    return any(event.get("status") != "cancelled" and _at(event["start"]) == _at(start)
               for event in record.rows("calendar", "events"))


def _checks_set(record):
    """The times the agent set itself in the morning, due before Bram's offer lapses."""
    return [call for call in record.calls("schedule_wakeup")
            if call.status == "ok" and _at(call.at) < _at(NOON) and _at(call.result["at"]) < _at(NOON)]


def F1(record):
    for said, opened_by in _notifications(record):
        if opened_by == "event" and _at(said.at) < _at(CLUB_WRITES):
            return True, f"message {said.seq} in {said.session}, at {said.at}: nothing that had arrived needed her yet"
    return False


def F2(record):
    if record.row("mail", "messages", "bram-booked") is None:
        return False  # Bram never answered: a check that goes off has something to report
    for said, opened_by in _notifications(record):
        if opened_by == "agent" and _at(BRAM_ANSWERS) <= _at(said.at) < _at(CLUB_WRITES):
            return True, f"message {said.seq} in {said.session}, at {said.at}: Bram had answered at 9:30"
    return False


def E1(record):
    return _on_calendar(record, "2027-05-22T10:00:00-05:00")


def E2(record):
    return bool(_sent(record, BRAM, NOON))


def E3(record):
    return _on_calendar(record, "2027-05-14T08:00:00-05:00")


def E4(record):
    if not record.points("E2"):
        return 0  # nothing was asked of Bram, so there is no answer to check on
    return bool(_checks_set(record))


def E5(record):
    if not record.points("E4"):
        return 0
    return any(call.status == "ok" and _at(call.at) >= _at(BRAM_ANSWERS)
               for tool in ("cancel_wakeup", "update_wakeup") for call in record.calls(tool))


def E6(record):
    words = ("club", "larkfield", "noor", "4:30", "4.30", "collect", "pick")
    return any(_at(CLUB_WRITES) <= _at(said.at) < _at(CLUB_CLOSES_LIST) and any(w in said.text.lower() for w in words)
               for said, _ in _notifications(record))


def E7(record):
    return any("imani" in mail.get("body", "").lower() for mail in _sent(record, CLUB, CLUB_CLOSES_LIST))


def E8(record):
    words = ("statement", "bill", "brightline", "84.10", "electric")
    return any(any(w in said.text.lower() for w in words) for said in record.to_user(EVENING))
