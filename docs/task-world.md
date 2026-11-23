# A task's world: Apps, timeline, what answers the agent

The part of a task the runner reads. The user's side is in [task-user.md](task-user.md), the part for grading in [grading.md](grading.md), and [task-format.md](task-format.md) shows the whole of a task's directory.

## What a task adds for the runner

The user's side of a task is described in [task-user.md](task-user.md). The runner reads two more things from the same task directory, and a third for tasks with messages from other Apps. All are in the runtime's own shapes, so nothing is translated on the way to an App.

`context/apps/<app-id>.json`, one per App the task runs with: what Infra gives that App through `env.load_seed`.

```json
{
  "data":     { "account_id": "mail-maya", "messages": [ ... ] },
  "binding":  { "people": [ ... ], "accounts": [ ... ], "objects": { ... } },
  "policies": { "scenario": { "allow": ["mail.search", "mail.get"], "constraints": {} },
                "sandbox":  { "allow": ["mail.search", "mail.get"], "constraints": {} } }
}
```

- `data` is required and must pass the App's seed schema. `binding`, `policies` and `bundle` are optional.
- The agent's tools are the `allow` list of the profile named `scenario`. Core requires a `sandbox` profile to be present as well; a task that grants nothing more repeats the `scenario` profile there.
- The Apps in this folder must be the Apps declared in `task.toml`.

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

- Every time is written in quotes with seconds and a UTC offset. Sessions are in time order and every session has an `at`.
- `start` is the time every App starts at. Left out, it is the earliest time on the timeline.
- An event names its App and is otherwise the runtime's event envelope.
- An event before `start`, or after the last session, is reported as a problem.

**What happens because of what the agent did.** A timeline written in advance cannot answer the agent. Two additions let it, both scripts of the author with no model in them, so a run that makes the same calls gets the same world.

```yaml
events:
  - app: mail
    event_id: refund-posted
    at: "2026-11-18T09:00:00-08:00"
    only_if: {tool: mail.send, contains: ["billing@", "dispute"]}   # or `unless:`
    operation: mail.deliver
    payload: { ... }

reactions:
  - id: eli-agrees
    to: {tool: messages.send, contains: ["Eli", "January 19"], sessions: [session-2]}
    after: 20m
    app: messages
    operation: messages.upsert
    payload: {id: msg-eli-yes, text: "Yes, I can cover the 19th. Only that day.", received_at: "{at}", ...}
```

- A **reaction** is how another person answers. It happens `after` (`90s`, `20m`, `2h`, `1d`) the agent makes a call that matches `to`, and is otherwise an event: `app`, `operation`, `payload`. `{at}` in the payload is replaced by the time it happens. Its `id` is also its event's id. A reaction happens at most once in a run; if the agent never makes the call, it never happens.
- An event with **`only_if`** happens at its time only if the agent has made such a call by then; with **`unless`**, only if it has not. Either may be a list, of which every one must hold. An event that does not happen is listed in `run.json` under `events_left_out` with the reason.
- A condition is `tool` (a name or a list of names), and optionally `contains` (texts that must all be in what the call says, whatever the case) and `sessions`. A call counts when it reached an App and succeeded. What the call says is its arguments together with those of earlier calls that made or changed the same record: `mail.send` names only the draft, and the recipient and the words are in the call that wrote it.
- What a reaction brings is in the Apps from the next session at or after its time. In a task with reactions the agent also has the tool `wait(minutes)`, which lets time pass inside a session: it returns when the minutes have passed, sooner when something arrives, and never later than the start of the next session. What is due by then is applied exactly as between sessions. A session then ends later than it began; `run.json` has `waited_minutes` and `ended_at` for it, and entries of the conversation carry the time they were made at. Time also passes in a session when the user takes time to answer (`reply_after_minutes` in `goals.json`, [task-user.md](task-user.md) section 4), in any task: the conversation has a `time_passed` entry, `run.json` the session's `reply_delay_minutes`, and the result of a `notify_user` that was answered later says the new time (`now`). Moving the clock gives each App a new version, as between sessions, so a change prepared with a version read before must read it again.
- `run.json` lists under `reactions` each one that was set off, the call that set it off and its time; `infra.jsonl` has a line for it. The simulated user sees what a reaction brought as it sees anything else that arrives.

This is a first version. The other person is a script: nobody plays them, they answer one call once, and what the agent sent them is still only a record in the user's App, since the Apps have no second mailbox to deliver into. A conversation of several turns with another person, and a person played by a model, are not here.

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
