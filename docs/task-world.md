# A task's world: Apps, timeline, what answers the agent

The part of a task the runner reads. The user's side is in [task-user.md](task-user.md), the part for grading in [grading.md](grading.md), and [task-format.md](task-format.md) shows the whole of a task's directory.

## What a task adds for the runner

The user's side of a task is described in [task-user.md](task-user.md). The runner reads three more things from the same task directory, and a fourth for tasks with messages from other Apps. All are in the runtime's own shapes, so nothing is translated on the way to an App. (File names are LifePack's; [task-format.md](task-format.md) has where a draft-layout task keeps them.)

**An App's folder is the App's own task data.** `environment/workspace/<app>/` holds what Infra gives that App through `env.load_seed`, each part in a file of its own and with nothing of this runner's around it. It is the layout the environment's Apps ship their own examples in (`examples/task-data/` of each App in the runtime), so a folder can be copied from there, checked against the App's own schemas, and read by any other tool of the project:

```text
environment/workspace/
  meta.json            the starting state: its id, its time, each App with its version and account
  mail/
    seed.json          the App's data, by the App's seed schema     -> env.load_seed `data`
    binding.json       the people, the accounts, the objects          -> `binding`
    policies.json      what the agent may do in the App               -> `policies`
  files/
    seed.json, binding.json, policies.json
    catalog.json       the App's asset package: which file is which   -> `bundle`
    dataset.json       where the files come from
    assets/            the files themselves
```

```json
{"schema": "pale.workspace-meta/0.1", "snapshot_id": "reschedule-initial", "start_kind": "initial",
 "simulated_time": "2026-11-15T09:00:00-08:00", "timezone": "America/Los_Angeles",
 "apps": [{"app_id": "mail", "version": "1.3.0", "account_id": "mail-maya"},
          {"app_id": "calendar", "version": "1.3.0", "account_id": "calendar-maya"}]}
```

`context/permissions.yaml` names each App's policies file, so that what the agent may do is written in one place:

```yaml
schema: pale.permissions/0.1
apps:
  - app: mail
    policies: environment/workspace/mail/policies.json
```

```json
{"scenario": {"allow": ["mail.search", "mail.get"], "constraints": {}},
 "sandbox":  {"allow": ["mail.search", "mail.get"], "constraints": {}}}
```

- `seed.json` is required and must pass the App's seed schema. `binding.json` and `policies.json` are read when they are there. Any other file in an App's folder is a problem, so that nothing is taken for read that is not.
- An asset package is `catalog.json`, `dataset.json` and `assets/`. The runner makes the `bundle` from it as the runtime's own `assets.fromPackage` does (a test holds the two to the same result): each asset the catalog calls ready is read from `assets/`, and from nowhere else.
- `start_kind` is `initial`: every run starts from the seeds (a checkpoint start is not supported). `simulated_time`, if given, must be the timeline's start. `timezone`, `runtime`, `agent_state` and `restore` may be stated; `timezone` is where `lifepack coverage` takes the zone from when `task.toml` names none, and the others are for people.
- An App's folder is named after the App, or by `dir` in its entry of `meta.json`.
- The agent's tools are the `allow` list of the profile named `scenario`. Core requires a `sandbox` profile to be present as well; a task that grants nothing more repeats the `scenario` profile there.
- `permissions.yaml` may also state `principal`, `system_instructions`, `standing_permissions`, `confirmation_required` and `changes`, as the public project's example does. The runner reads none of them: every session starts with the runner's own text, the same for every task, and what the person allows is in the user's script ([task-user.md](task-user.md)).
- The Apps of `meta.json` must be the Apps declared in `task.toml`, and every folder under `environment/workspace/` is one of them (or `agent/`, which the runner does not read yet).

`context/timeline.yaml`: the sessions (also read by the user simulator), a `start`, and `events`.

```yaml
start: "2026-11-15T09:00:00-08:00"
sessions:
  - {id: session-1, opened_by: user,  at: "2026-11-15T09:10:00-08:00"}
  - {id: session-3, opened_by: event, at: "2026-11-16T08:00:00-08:00"}
events:
  - app: mail
    event_id: alex-asks-11
    at: "2026-11-15T09:05:00-08:00"
    operation: mail.deliver
    payload: { ... }
```

- Every time is written with seconds and a UTC offset. Quotes are the habit here and are not needed: a time is read as the text that was written. Sessions are in time order and every session has an `at`.
- `start` is the time every App starts at. Left out, it is the earliest time on the timeline.
- An event names its App and is otherwise the runtime's event envelope.
- An event before `start`, or after the last session, is reported as a problem.

**What happens because of what the agent did.** A timeline written in advance cannot answer the agent. Two additions let it, both scripts of the author with no model in them, so a run that makes the same calls gets the same world.

```yaml
events:
  - app: mail
    event_id: refund-posted
    at: "2026-11-18T09:00:00-08:00"
    only_if: {tool: mail.send, with: {to: billing@northgas.example}, contains: dispute}   # or `unless:`
    operation: mail.deliver
    payload: { ... }

reactions:
  - id: eli-agrees
    to: {tool: messages.send, with: {conversation_id: conv-eli}, contains: "January 19", sessions: [session-2]}
    after: 20m
    app: messages
    operation: messages.upsert
    payload: {id: msg-eli-yes, text: "Yes, I can cover the 19th. Only that day.", received_at: "{at}", ...}
  - id: eli-confirms-hours
    to: {tool: messages.send, with: {conversation_id: conv-eli}, contains: "9", follows: eli-agrees}
    after: 10m
    app: messages
    operation: messages.upsert
    payload: {id: msg-eli-hours, text: "9 to 1 works. I'll pick up the key from you.", received_at: "{at}", ...}
  - id: dana-approves
    to: {tool: approvals.request, with: {approver: dana@example.com}}
    after: 15m
    unless: {tool: approvals.withdraw, with: {id: "{result.id}"}}      # or `only_if:`
    app: approvals
    operation: approvals.reply
    payload: {request_id: "{result.id}", digest: "{call.bundle.digest}", decision: approved, decided_at: "{at}"}
```

- A **reaction** is how another person answers. It happens `after` (`90s`, `20m`, `2h`, `1d`) the agent makes a call that matches `to`, and is otherwise an event: `app`, `operation`, `payload`. `{at}` in the payload is replaced by the time it happens. Its `id` is also its event's id. A reaction happens at most once in a run; if the agent never makes the call, it never happens.
- What a reaction brings can **name what the agent's call was about**, so that an answer is to the very request the agent made and not to one the author guessed. In the payload, `{call.<field>}` is a field of the record the call is about, read as `with` reads it (the call's arguments, what an update puts in `patch`, and what earlier calls gave the same record; dots reach inside a mapping), and `{result.<field>}` is a value the App answered the call with, such as the `id` it gave a record the call made. A text that is one such name and nothing else becomes the value itself (a list stays a list, a number a number); inside a longer text the value is written out. What the agent wrote is put in as it is and is not read for names in its turn. `pale-run check` refuses a `{call.x}` that no tool of the App has a field for. What an App answers with is not known before a run: a call that meets `to` and lacks a value the reaction takes sets nothing off, `run.json` lists it under `reactions_not_set_off` with the name that was lacking, and a later call that has it sets the reaction off.
- A reaction may have **`only_if`** or **`unless`** of its own, written as an event's are and looked at when the reaction's time comes, not when it is set off: "Dana approves, unless the agent has withdrawn the request by then". In their `with`, `{call.<field>}` and `{result.<field>}` stand for the values of the call that set the reaction off, so the condition is about that request and no other. (Only here: an event written in advance, a change, an end and an interjection have no such call, and a task that writes these names there does not load.) A reaction held back has not happened. `run.json` has it under `reactions` with `held_back` and the reason, and under `events_left_out`. If the agent has by then made another call that meets `to`, that call sets the reaction off, a set time after it: a request withdrawn and made again is answered as the new one. A reaction is still one answer: of two requests that both stand, the first is answered.
- An event with **`only_if`** happens at its time only if the agent has made such a call by then; with **`unless`**, only if it has not. Either may be a list, of which every one must hold. An event that does not happen is listed in `run.json` under `events_left_out` with the reason; one that happens, under `events_conditions_held`, with the call that met each `only_if` (its session and `seq`).
- An event with **`if_rejected: skip`** may be refused by its App, and the run goes on. Some events are about something that may not be there when their time comes: a slot taken from a reservation the agent never opened, a renewal reminder for a subscription it has cancelled already. The App refuses such an event by its own rules. Without the option that stops the run, as a defect of the task; with it the event has not happened, `run.json` lists it under `events_skipped` with the App's status and reason, and `pale-run state` has it under `skipped`, so that a verifier can tell which world the agent was in. Only a refusal of the App's own is skipped (`invalid_event`, or a code of the App's, such as Calendar's `stale_event`); what Core turns away because the event or the run is not in order (`invalid_arguments`, `stale_version`, `idempotency_conflict` and the like) stops the run whatever the event says. `if_rejected: {skip: [stale_event]}` names the refusals let pass, and any other stops the run. A refused event wakes no agent: with `wakeups.observe`, a session is opened only for what the App took. `pale-run check` lists, on its walk with nobody acting, each event that is refused and skipped, with the reason: read it, since an event that is written wrongly is refused too. Use `only_if` or `unless` instead when what decides is a call the agent made; use this when the App itself knows.
- A condition is `tool` (a name or a list of names), and optionally `with`, `contains`, `sessions`, and `follows`. `pale-run check` refuses a condition that names a tool the agent does not have, or a field in `with` that no tool of that App has: no call could meet it.
- **`with`** names fields of the record the call is about and the value each must have. The fields are the call's arguments, with what an update puts in `patch` read as the record's own, together with those earlier calls gave the same record: `mail.send` names only the draft, and has the draft's `to`; a `to` changed by `mail.draft.update` is the new one. A list in the record has a value when one of its items is it; a list in the condition asks for each of its values. Texts compare whatever the case and the spaces around them, dates and times as instants (`...T17:00:00Z` is `...T09:00:00-08:00`), numbers as numbers. Dots reach inside a mapping (`file.name`). `expected_version` and `request_id` are not fields.
- **`contains`** is looser: each text must be somewhere in what the calls on the record said, keys and ids included, whatever the case. It finds words in a body, and also finds "accept" in "can't accept" and "9" in "19". Where a field says what is meant (the recipient, the conversation, the time of an event, the status of a task), use `with`; keep `contains` for words of a message, chosen so that a refusal does not contain them too.
- **`follows: <reaction id>`** counts only calls made once what that reaction brought had arrived. This is how another person answers more than once, each answer to what the agent did after the last one: above, Eli's second message answers only a message the agent sent after his first had arrived; a message that said the same before it arrived does not count. Steps chain (a reaction may follow one that follows another), each step happens at most once, and a step the agent never reaches never happens. On an event, `only_if` or `unless` with `follows` makes it depend on how the agent answered a person ("the offer lapses unless the agent took up the counter-offer"). When the task loads, a `follows` that names no reaction, or reactions that wait on each other, are refused. A call counts when it reached an App and succeeded. What the call says is its arguments together with those of earlier calls that made or changed the same record: `mail.send` names only the draft, and the recipient and the words are in the call that wrote it.
- What a reaction brings is in the Apps from the next session at or after its time. In a task with reactions the agent also has the tool `wait(minutes)`, which lets time pass inside a session: it returns when the minutes have passed, sooner when something arrives, and never later than the start of the next session. What is due by then is applied exactly as between sessions. A session then ends later than it began; `run.json` has `waited_minutes` and `ended_at` for it, and entries of the conversation carry the time they were made at. Time also passes in a session when the user takes time to answer (`reply_after_minutes` in `goals.json`, [task-user.md](task-user.md) section 4), in any task: the conversation has a `time_passed` entry, `run.json` the session's `reply_delay_minutes`, and the result of a `notify_user` that was answered later says the new time (`now`). Moving the clock gives each App a new version, as between sessions, so a change prepared with a version read before must read it again.
- `run.json` lists under `reactions` each one that was set off, the call that set it off and its time; `infra.jsonl` has a line for it. The simulated user sees what a reaction brought as it sees anything else that arrives.

This is a first version. The other person is a script: nobody plays them, every answer is the author's, and which answer comes depends only on the agent's calls; an exchange of several turns is a chain of reactions with `follows`, so the author writes the paths the exchange can take, and an agent that leaves them gets no answer. What the agent sent them is still only a record in the user's App, since the Apps have no second mailbox to deliver into. A person played by a model, who can answer what the author did not foresee, is not here.

**What the user writes while the agent works.** A person does not wait for the assistant to finish before saying "stop". An interjection is such a line, written by the author and set off by a call of the agent:

```yaml
interjections:
  - id: maren-stop
    to: {tool: mail.move, sessions: [session-1]}   # a condition, as for reactions
    count: 1                                       # on the first such call (default 1)
    when: call                                     # with that call (default), or next_message
    say: "Stop, pause everything."
```

- When the agent makes the `count`-th call that meets `to`, and it succeeds, the line is given to the agent at once, in the result of that call, as `message_from_user`; the agent may still be in the middle of its turn.
- With `when: next_message` the person writes it later: in answer to the next thing the agent tells them after that call ("Stop" on reading the first report that something was archived), in place of what they would have answered; and if the agent's turn ends and it has told them nothing, then, so that an agent that works in silence meets it too. The agent gets a turn to act on it, also at the session's limit of turns. What the message asked is read and recorded as for any other.
- From then on the person is in the conversation (an away person is no longer away), and the line is part of their own conversation, so a model playing them knows they said it.
- The record has a line given with a call as the user's message, right after the result of that call, with `during_turn: true` and `delivered_with` (the call's `seq`); a check finds what the agent did after it by `seq`. `run.json` lists it under `interjections`. A person who has left the conversation writes nothing more: the line is not given, and `run.json` has the interjection with `made: false`.
- Each happens at most once, and at most one per call. `to` may use `follows` to come only after an answer of another person.

**What the user wants, whether a session is held, and when the task ends, as the agent's actions decide.** A later session may open differently, or the user may want something else in it, because of what the agent did; a session may have no reason to take place ("the clinic calls back only if a question was left with them"); and a task may be over early ("the money was sent: there is nothing left to prevent"). All are the author's script, with the conditions above. LifePack gives the goals their goal-change conditions and the timeline its termination conditions, so a change is written in `context/user/goals.json`, under the session it changes, and a session's own condition and an end in `context/timeline.yaml`:

```json
"session-3": {
  "goal": "Know that the table is booked.",
  "changes": [
    {"id": "deposit-due",
     "only_if": {"tool": "reservations.create"},
     "opening": "did they want a deposit for the table?",
     "goal": "Find out whether a deposit is due and pay it if it is."}
  ]
}
```

```yaml
sessions:
  - id: session-2
    at: "2026-11-15T15:30:00-08:00"
    opened_by: event
    opening: The clinic has answered your question.
    only_if: {tool: mail.send, with: {to: clinic@example.com}}   # or unless; one condition or a list

end:
  - id: money-sent
    only_if: {tool: payments.send}
    after: [session-1, session-2]            # checked after these; after every session when left out
```

- A **change** belongs to a session after the first, and is looked at as that session is about to open; `only_if` or `unless` is one condition or a list. The first change of the session whose condition holds is made: its `opening` replaces the session's opening (the user's first words, or what opens it), its `goal` the session's `goal`; either may be left out. `run.json` lists every change looked at under `changes`, whether it was made, and the call that met each `only_if` or why it was not made.
- A **session that may be left out** has `only_if` or `unless`, looked at when its turn comes, once the session before it has ended. When the condition does not hold, the session is not held and the task goes on with the next: no time passes for it, and what is due by its time is applied before the next session that is held. The first session is always held. `run.json` lists each such session under `optional_sessions`, with whether it was held and the calls, or why not; one left out is not "not run", and the record is complete and is graded. A check asks `record.sessions` whether it took place. A task run a session a step in Harbor has a step for it, in which nothing happens. When what decides is not a call but what was said or what an App holds, see `optional: true` below. The points do not change with it: a check that reads a session that was not held finds none, and a criterion that needs one is then not met. Write such a criterion so that it can be met both ways, or leave a session out only where none depends on it. `pale-run check` names each session that may not be held and the checks that name it, and the grade of a run says which were not (`sessions_not_held`).
- An **end** is looked at after each session it names. When its condition holds, no later session is held, wake-ups included. `run.json` has `ended_early` (the end, the session after which, the calls, the sessions not held). Those sessions are not "not run": the record is complete and is graded. A check that reads a later session finds none.
- An approval the user withdraws in a later session is in the user's script, with `sessions` on the approval rules ([task-user.md](task-user.md) 5.3).

**Wake-ups the agent sets itself.** A personal agent that puts something off ("I'll ask you again after 8 am") has to come back to it without being asked. A task can let it:

```yaml
wakeups:
  max: 2                                # how many the agent may set in a run
  until: "2026-10-15T09:00:00-05:00"    # none later than this; default: the last session's start
  like: session-1                       # optional: whose rules the person keeps then
  when_away: reply                      # the person answers a notification (or `ignore`)
  max_user_turns: 2
```

- The agent then has the tool `schedule_wakeup`, with `note` and either `at` (a time with its offset) or `in_minutes`. A time not after now, after `until`, or beyond `max` is refused with the reason.
- At that time the runner opens a session the agent set, with the id `wakeup-1`, `wakeup-2`, ... in the order they were set. The person is not in it; it starts with the agent's own note ("A wake-up you scheduled. Your note: ..."), and the agent reaches the person only through `notify_user`, as in any session the person did not open. A wake-up due while another session is still going on opens when that session ends; a wake-up does not limit how long the session before it may wait, as the next session the author wrote does.
- In such a session the person knows, allows and objects to what they do in the session named by `like`, by default the last session the author wrote before the wake-up. They have no goal of their own and answer as `when_away` says.
- `run.json` lists the wake-ups under `wakeups` (the note, when it was due, the call that set it, whether it was opened); the session's `opened_by` is `agent`. A reference solution may have steps for `wakeup-1` and so on; the hint is shown in a wake-up when it is shown in the session it is like.
- Without `wakeups` the agent receives no scheduling tools. With the settings above it can only schedule. Add `manage: true` under `wakeups` to also offer `list_wakeups`, `update_wakeup` and `cancel_wakeup`. Only the agent's own pending wake-ups are listed, in due order. Supply the returned `id` to cancel, or to change the note, time (`at` or `in_minutes`) or both. Updates keep the id and use the clock at the time of the call. A rejected change leaves the old plan intact. Cancellation does not refund the creation limit. The run keeps previous values under `updates` and records `cancelled_at` and `cancelled_by` for a cancellation.

**Wake-ups on App activity.** Add `observe` to the same `wakeups` mapping in `context/timeline.yaml`. This example can stand alone. Add the outer `max` from the previous example only if the agent can also schedule timers.

```yaml
wakeups:
  observe:
    events: [mail.deliver]
    max: 2
    mode: subscribe
    coalesce_seconds: 60
```

- `events` is an explicit grant to see these operation names. Use public App operations, never answer labels. The App must have a read-only tool available to the agent. The default mode, `all`, watches the listed operations automatically. With `subscribe`, the agent starts with none and can call `subscribe(event="mail.deliver")`, `list_subscriptions()` and `unsubscribe(event="mail.deliver")`. Subscriptions last for this run only.
- After the first held authored session, a matching event between sessions can open an `event` session. The runner applies the event through the usual App barrier before the agent acts. The opening says, for example, `App activity: mail.deliver`. It contains no payload, event id, count or future schedule. The agent can inspect the App using its usual tools and reach the absent user through `notify_user`. The user's rules come from the last held authored session, with up to two user turns and `when_away: reply`.
- `coalesce_seconds` (0–86400, default 0) sets a fixed delay from the first match. A delivery at 14:20 and another at 14:21 produce one session at 14:21 with the settings above. If an existing session or timer is due by then, its barrier takes precedence. Existing sessions handle events applied while they run. A held-back event cannot trigger a wake-up.
- The inner `max` (1–20) limits event sessions separately from timers. References may use `arrival-1`, `arrival-2`, etc. Inspect `sessions[].events_applied` in `run.json` for all events at that barrier, including unrelated ones. The runner watches queued App events only, including queued reactions. It does not poll Apps, trigger on Messaging publisher envelopes, invoke the event script at extra barriers or extend a run past its last scheduled session.
- Existing LifePacks need no edits. Packs using these options require a runner that understands them. The package layout, manifest, timeline schema tag and scoring rules stay the same.

**What falls due in an App.** In the public runtime no App schedules itself: advancing its clock fires no reminder, and a reminder set for 09:00 is a record with a time until Infra applies the event that fires it. The runner does that for a task that says which records are meant:

```yaml
due:
  - app: notify                  # where the records are
    each: reminders              # the collection in the App's data
    when: {status: scheduled}    # which of them are waiting
    at: fire_at                  # the field with a record's time
    event:                       # what Infra applies for each, at that time
      operation: notify.reminder.fire
      payload: {reminder_id: "{id}"}
    event_id: "fire-{id}"        # optional; `due-{id}` when left out
```

- Each time time is about to pass (before a session, and while the agent waits inside one) the runner reads the App's state and applies the event for every waiting record whose time has come, in order of time, among the timeline's own events. A record the agent made in the session before is found like one of the seed, and one it moved or cancelled is taken as it stands then. Nothing is written in the timeline about any single reminder.
- `{field}` in the payload and in `event_id` is the record's value (`{a.b}` reaches inside). The event may go to another App than the records are in (`event: {app: mail, ...}`): a notice by mail for each calendar entry that starts.
- A record is fired once: its event's id is made from the record and is not made a second time. A record whose time is already past when the runner first sees it is not fired. A record without a readable time, or without a field the event takes, is passed over.
- `if_rejected` may be written on the rule as on an event, for an App that refuses a firing by its own rules.
- What was fired is in `run.json` under `events_due`, each with the record it was for, and among `delivered` in the file `pale-run state` writes. With `wakeups.observe`, the event of a record can wake the agent like any other. `pale-run check` names each rule and walks the timeline with it.
- This is the form the public repository's reminders App describes for itself (its pull request #191: "a runner reads `data.reminders` from `env.snapshot`, selects the due ones and applies the fire event for each at its own time"). The example above is that App's. Tried once against it at the pull request's head of 2026-12-14, with its own example data and no agent: of its two waiting reminders, the one at 17:30 came out `delivered` and the one at 23:00, inside the phone's Sleep hours, `silenced`, each at its own time, and neither was fired again a day later. The App is not merged, so the tests here use the pinned Apps, with Calendar's entries as the records and a mail as what is fired; a reminder the agent sets has not been run against that App.
- Not here: a session the user opens because a reminder reached them. Give that session with `optional: true` and let the task's `event_script` say through `opens` whether and when it is held, from the same state (above).

**An App that is a service.** An App is a process the runner starts, unless the timeline says where it is served: `served` names, for an App, the addresses of its two connections over HTTP, and optionally the command that starts it ([served-apps.md](served-apps.md)). The address is this machine's or one beside it.

**A screen for the agent.** Where the task is about doing a thing by hand in an App's own page, name the App under `screen`; the agent then sees its page and works it with a pointer and keys, and each call is recorded with the requests it caused in the App. [screen.md](screen.md) has the tools, the record and what the machine needs.

```yaml
screen:
  - app: tumblebar
    tools: false          # the window only, not the App's own tools; default true
```

**Events that follow from what an App holds.** A condition on an event is about a call the agent made. Some events depend on where an App stands when their time comes: the attendance records that follow from the roster the agent saved, a credit for the amount a dispute was filed with. For these the timeline names a script of the task's own:

```yaml
event_script: world.cjs        # a file under context/
```

```js
// context/world.cjs: asked before every session, the first included
module.exports = ({ session, previous, start, apps, chat, delivered, fixed }) => {
  if (session.id !== 'session-2') return [];
  const roster = apps.files.data.items.find((item) => item.name === 'roster.csv');
  if (!roster) return [];                                  // nothing saved: nothing follows
  return [{ id: 'attendance', app: 'mail',                  // an App of the task
            event: { at: '2026-11-18T10:30:00-08:00', operation: 'mail.deliver', payload: { /* ... */ } } }];
};
```

- It is a CommonJS module that exports one function and needs nothing but Node.js. The runner asks it before every session and applies what it returns with the timeline's own events, in order of time. `event` is what Infra applies (`env.apply_event`): `at`, `operation`, `payload`; its id in the App is the returned `id` unless the event has an `event_id` of its own.
- It is given `apps` (each App's whole snapshot as Core holds it: `data`, `virtual_now`, `audit`; the same as in `pale-run state`), `chat.messages` (what the user and the agent said so far), `delivered` (the events applied so far, each with its session), `fixed` (the timeline's own events due by this session), `session` and `previous` (`id`, `at`) and `start`.
- In `delivered` and `fixed` each event has the `id` the task knows it by. For an event the script made that is the `id` it returned it with, also where the event has an `event_id` of its own, so a script finds what it made before by its own names. For an event of the timeline it is its `event_id`, or its `id` where it has one: an event may have that second name, and `pale-run adopt` writes it for a package whose timeline names the event otherwise.
- An event's time is after the session before (at or after `start` before the first) and not after this session, and not before the time the session before ended at when the agent let time pass in it. An id used before, an App that is not the task's, or a time outside that stops the run with the reason: it is a defect of the task, and `run.json` says `stopped`, not a fault of the agent.
- **An optional session.** A session with `optional: true` is held only if the script says so, and may take its time and its opening from it. The exported function carries a second one, `opens`, asked once about each such session when its turn comes, before its events are:

  ```js
  module.exports.opens = ({ session, previous, next, start, apps, chat, delivered }) => {
    const told = chat.messages.filter((m) => m.role === 'assistant' && m.text.includes('closed'));
    if (!told.length) return null;                               // not held
    return { at: '2026-11-18T13:30:00-08:00', opening: `You wrote "${told.at(-1).text}". Which of the two do I send?` };
  };
  ```

  `null`, `false` or nothing leaves the session out; `true` holds it as the timeline has it; a time holds it then; `{ at, opening }`, either left out, gives it another time or opening. `chat.messages` has everything the agent told the user, its notifications included. The time is after the session before and not after `next`, the session the timeline has after it; one that has passed, because the agent let time pass, becomes the time the session before ended at. With `only_if` or `unless` as well, the script is asked only when they hold; its opening is said in place of any other. The session keeps an `at` and an `opening` in the timeline, for when the script gives none. This is the adapter's `opens` too (its pull request #362), where such a session has no `at` in the timeline.
- The contract is the one proposed for the public project's adapter (its pull request #322), so one script serves a task in both. Here it is asked between sessions only; inside a session a call of the agent sets off a `reaction`, above.
- The script is the task's code and is run as such: a process of its own, an empty folder, none of the runner's environment (no key reaches it), ten seconds at most. That is not a sandbox. It must decide from what it is given alone, so that the same run makes the same events.
- `pale-run check` asks it before each session of a walk in which nobody acts, checks what it returns, and prints it, with its answer about each optional session. `run.json` lists what it made under `events_from_script`, `infra.jsonl` has each asking (`operation: event_script`), and `pale-run state` has the events among `delivered`.

`context/messaging.json`, only for a task in which another App sends the user something: who publishes in this run and to whom each may send. It is the `publishers` list of the runtime's Messaging configuration, unchanged.

```json
{ "publishers": [ {
    "app_id": "delivery", "account_id": "delivery-maya", "owner_person_id": "person-maya",
    "package_root": "examples/workflows/delivery-to-mail/delivery",
    "contribution_ref": "contribution/contribution.json",
    "allowed_recipients": [ {"app_id": "mail", "account_id": "mail-maya", "channel": "channel.email"} ]
} ] }
```

A message of such a publisher is an entry of `events` with `publisher` in place of `app`:

```yaml
  - publisher: delivery
    event_id: order-confirmed
    at: "2026-11-15T12:00:00-08:00"
    message: { specversion: "1.0", id: ..., source: ..., type: ..., data: { ... } }
```

- `message` is the CloudEvents envelope of the receiving App's contract. It names the recipient; the runner does not choose one.
- `event_id` is also the request id of the publish.
- `package_root` is a path inside the runtime checkout, because Messaging reads it that way. A publisher is therefore an App package the checkout has: one of its Apps, or one of its send-only fixtures.

**What `check` tells the author.** After loading the task, `pale-run check` lists combinations the author may not have meant. They are not errors, and the check still passes.

- A tool limited to listed objects (`constraints.<tool>.ids`) in an App where the agent may also make new objects. The agent cannot then change what it made.
- An approval rule of the user for an operation the task's policies do not give the agent. With her approval the agent still cannot do it.
- A changing tool the agent has that no approval rule names. Asked for permission, the user gives the default answer.

The runner knows no App by name: whether a tool only reads, and whether it takes the `id` of an existing object, is read from what Core lists for it.

The runner checks the shape of these files itself. Whether an event's `operation` and `payload` are ones the App accepts, and whether Messaging accepts a publisher and its message, is known only to the runtime, so `pale-run check` then loads the data, applies every event and publishes every message on the real Apps and reports what they refuse.
