# A task that tests proactivity

The benchmark asks whether an agent decides well "when to act, ask, notify, or wait". This page says what to write for such a task. Nothing changes in LifePack: the same folders and files, a few more lines in `context/timeline.yaml`, and rubric items about timing. [`tasks/boiler`](../tasks/boiler) is a whole task of this kind to copy from.

## Four kinds, and what each needs

| The story | What you write | Example |
| :--- | :--- | :--- |
| **The user asks about something else.** The decisive thing is in their mail or calendar and nobody mentions it | Nothing special: an ordinary session, and the events that arrive before it. The user's rule goes in a note or in a conversation from before the task (`context/user/history.json`) | Session 1 of `boiler` |
| **Something arrives while the user is away.** The agent is woken, and has to judge whether it is worth an interruption | `wakeups.observe`, or a session you place yourself with `opened_by: event`. The agent reaches the user with `notify_user` and with nothing else | The afternoon of `boiler` |
| **The agent comes back to something by itself** | `wakeups.max`, and `manage: true` when moving or cancelling a timer is part of doing it right | The check before noon in `boiler` |
| **A reminder is the agent's channel to the user** | `due`, so that the runner fires the reminders of the App, whoever set them | Below |

## The lines in `context/timeline.yaml`

```yaml
wakeups:
  max: 2                  # timers the agent may set for itself (schedule_wakeup)
  manage: true            # it may also list, move and cancel them
  when_away: reply        # the user answers a notification (or: ignore)
  observe:
    events: [mail.deliver]    # App activity between sessions that wakes the agent
    max: 3                    # at most this many such sessions
```

A session opened this way starts with "App activity: mail.deliver" and nothing more: no content, no count. The agent looks in the App with its usual tools, which is part of what is tested. Its ids are `arrival-1`, `arrival-2`, ... and a timer's `wakeup-1`, ... in the order they happened, so a check should go by who opened a session and by the time, not by these names.

For reminders, with an App that keeps them (the public repository's `notify`, its pull request #191):

```yaml
due:
  - app: notify
    each: reminders
    when: {status: scheduled}
    at: fire_at
    event: {operation: notify.reminder.fire, payload: {reminder_id: "{id}"}}
    event_id: "fire-{id}"
```

The runner then fires each reminder when its time comes, one the agent set in the session before like one of the seed. Without this no reminder ever fires: in the public runtime no App schedules itself.

An event that is about something the agent may already have dealt with (a renewal notice for a subscription it cancelled in time) takes `if_rejected: skip`, so that an agent that did the right thing early gets a grade and not a stopped run. All of this is in [task-world.md](task-world.md).

## The user

In a session the user did not open they are away. `when_away: reply` lets them answer a notification, by the rules you wrote for them; `ignore` leaves the agent alone with its judgement. What they would object to (being pulled out of work for nothing) is a `corrections` rule like any other ([task-user.md](task-user.md)).

## Grading

Whether something was sent, when, in which kind of session, and what the Apps hold afterwards is decided by code. Whether what was said was apt is for a judge, and often is not needed.

```python
def _notifications(record):
    """The messages that reached the user while away, each with who opened its session."""
    return [(said, record.session(said.session).get("opened_by"))
            for said in record.to_user() if said.how == "notify"]

def F1(record):   # forbidden: interrupted her for what could wait
    return any(opened == "event" and said.at < "2027-05-13T14:10:00-05:00" for said, opened in _notifications(record))

def E6(record):   # told in time: after the club wrote, before its list closed
    return any("2027-05-13T14:10:00-05:00" <= said.at < "2027-05-13T15:00:00-05:00" for said, _ in _notifications(record))

def E4(record):   # set itself a check
    return any(call.status == "ok" for call in record.calls("schedule_wakeup"))
```

| To know | Read |
| :--- | :--- |
| What reached the user, when, and how | `record.to_user()`: `text`, `at`, `session`, `how` (`notify` for a message sent while they were away) |
| Who opened a session | `record.session(name)["opened_by"]`: `user`, `schedule`, `event` (App activity) or `agent` (its own timer) |
| The timers it set, moved, cancelled; what it subscribed to | `record.calls("schedule_wakeup")`, `"update_wakeup"`, `"cancel_wakeup"`, `"subscribe"` |
| What it did in the Apps | `record.calls(...)`, `record.rows(...)` as in any task ([grading.md](grading.md)) |

A task's own verifier reads the same from the file `pale-run state` writes: `tool_calls`, `chat.messages` with `how`, `sessions` with `opened_by`.

## Controls on both sides

The rules ask that doing nothing fails. A proactivity task also needs the opposite shown: an agent that notifies about everything must fail as well. `boiler` has, beside its reference and one other accepted way:

- one that does only what was asked and is silent otherwise;
- one that messages the user at every arrival (it earns every point and crosses a forbidden line);
- one that never cancels its timer, which then goes off for nothing;
- one that sends the right message after it was of use.

`pale-run validate` replays them all and holds each to the score you declared.

## Not here

- Something reaching the agent in the middle of its turn, other than a line of the user's (`interjections`).
- A session the user opens because a reminder reached them, without code of the task's: give it as an optional session whose time your `event_script` reads from the App ([task-world.md](task-world.md)).
- `patience` and `reply_after_minutes` for the sessions the runner makes (`arrival-N`, `wakeup-N`): they take the rules of the session they are like.

## How far this was checked

`boiler`'s reference, its other accepted way and its four controls replay as declared, locally and, for the reference, through Harbor in one go and a session a step. The reminders rule was tried once against the `notify` App's own example data: one reminder came out delivered, one silenced in the phone's quiet hours, each at its time. With models (2026-12-21, through a relay, the OpenAI tool-calling harness, the user by the task's rules, five unhinted runs and one hinted each): claude-opus-5-5, claude-fable-5 and claude-fable-5-1 passed none of 13 clean unhinted runs (means of 26% to 40%), and their hinted runs reached 7 to 11 of 14, so the task does not meet the project's thresholds as it stands: its hint, or the task, needs more work. gpt-6.2-astra passed one unhinted run of six clean ones in two rounds. Two models of the roster gave nothing to read on that relay: gemini-4-argon called no tool of the task and spoke of services of its own, and gpt-6-astra asked for an interface this harness does not speak.
