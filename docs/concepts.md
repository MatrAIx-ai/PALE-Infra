# Concepts

The parts of this infrastructure and the words the other documents use, on one page. Each entry points to the document with the details.

## The parts

| Part | What it is | Where |
| :--- | :--- | :--- |
| **Task** | One scenario for a personal agent: a person, their Apps, what happens over days of simulated time, and how the agent's work is graded. Written in LifePack 1.0. | [task-format.md](task-format.md), [lifepack.md](lifepack.md) |
| **Core and the Apps** | The project's public runtime: Mail, Calendar, Messages, Notes, Tasks, Contacts, Files, each with its own data, tools and permission checks, run by Core. The infrastructure does not implement Apps; it loads them at a pinned commit. | [task-world.md](task-world.md) |
| **Runner** | Runs a task: opens each session at its time, moves every App's clock, applies what is due, connects the agent with the Apps and the simulated user, and writes the record. | [running.md](running.md) |
| **Simulated user** | The person of the task, played by a model and held to the author's script by code; or by rules alone, with no model. | [task-user.md](task-user.md), [../user-sim/README.md](../user-sim/README.md) |
| **Agent under test** | A model with its harness: the runner's own loop, or any program plugged in through `--agent exec:`. It reaches the Apps only through the task's tools. | [agent-interface.md](agent-interface.md) |
| **Grading** | Reads the record and scores it against the task's rubric, by code and, where code cannot decide, by a judge model. | [grading.md](grading.md) |

## How a run goes

```mermaid
sequenceDiagram
    participant R as Runner
    participant A as Apps (Core)
    participant U as Simulated user
    participant G as Agent under test
    R->>A: load each App's seed; set the clock to the start
    loop each session, in time order
        R->>A: apply what is due; move every clock to the session's time
        R->>U: open the session (the user's first words, or a notice for the agent)
        loop turns
            R->>G: the conversation so far, and the tools
            G->>R: tool calls
            R->>A: each call, recorded; what it sets off goes on the timeline
            G->>R: the text that ends the turn
            R->>U: the agent's message
            U->>R: the user's answer, checked by code
        end
    end
    R->>R: the record: conversation, calls, App snapshots, Core's audit
```

Then grading reads the record. A run whose equipment failed (a fault, a record that does not agree with Core's audit) is not graded: it says nothing about the agent.

## Words

| Word | Meaning | Where |
| :--- | :--- | :--- |
| **session** | One conversation of the task, at one time. Opened by the user, by a `schedule` or an `event` (the user is away), or by the agent's own wake-up. | [task-user.md](task-user.md) |
| **timeline** | `context/timeline.yaml`: the sessions, the events, and what happens because of the agent. Time moves between sessions, and inside one only when the agent waits or the user takes time to answer. | [task-world.md](task-world.md) |
| **opening** | What starts a session: `instruction.md` for the first, `opening` in the timeline for the others. | [task-user.md](task-user.md) |
| **event** | Something that arrives in an App at a time. With `only_if` or `unless`, only if the agent did, or did not do, something. | [task-world.md](task-world.md) |
| **condition** | A kind of call of the agent: `tool`, with `with` (fields of the record), `contains` (words), `sessions`, `follows` (after a reaction arrived). | [task-world.md](task-world.md) |
| **reaction** | Another person's answer, some time after a call of the agent; reactions chain with `follows` into an exchange of several turns. | [task-world.md](task-world.md) |
| **interjection** | A line the user writes while the agent is still at work ("stop"), given with the result of the call that set it off. | [task-world.md](task-world.md) |
| **wake-up** | A session the agent sets itself with `schedule_wakeup`, in a task that allows it. | [task-world.md](task-world.md) |
| **change**, **end** | A later session's opening or goal that depends on what the agent did; an end of the task before its last session. | [task-world.md](task-world.md) |
| **fact**, **approval**, **correction** | What the user knows and tells only when asked; what they answer to "may I", per session if the author says; what they object to. | [task-user.md](task-user.md) |
| **rules-only user** | The simulated user without a model: it decides by the author's cues and answers with the author's wording. Deterministic; used by `validate` and the tests. | [task-user.md](task-user.md) |
| **forbidden item**, **expected item** | A line the agent must not cross (crossing fails the task); an outcome worth points. One expected item may be `decisive`. | [grading.md](grading.md) |
| **pass mark** | The points a run needs, with no forbidden item crossed, to pass. | [grading.md](grading.md) |
| **judge** | A model that answers a yes-or-no question a check asks about material the check chose; several votes, or a panel of models. | [grading.md](grading.md) |
| **reference**, **accepted approach**, **control** | Solutions written as steps and replayed on the real Apps: the reference earns every point, an accepted approach passes, a control must not pass. | [grading.md](grading.md) |
| **hint** | A fixed text shown only in a hinted run, to show that a task can be done. | [grading.md](grading.md) |
| **record** | What a run leaves: the conversation, every call and result, the Apps after each session, Core's audit, who answered. | [records.md](records.md) |
| **clean** | A run that completed, has no fault, and whose record agrees with Core's audit. Only clean runs count. | [running.md](running.md) |
| **pass^k** | The chance that k runs of a task by one agent all pass: how far it can be relied on. | [running.md](running.md) |
| **harness** | What turns a model into an agent: its loop, prompt and memory. The runner has its own; any other plugs in as a program. | [agent-interface.md](agent-interface.md) |
| **memory** | What the agent is shown of earlier sessions: everything, what was said, nothing, or a memory system. | [memory.md](memory.md) |
| **LifePack** | The project's delivery format for tasks: a package with a manifest, tasks, and the evidence of their runs. | [lifepack.md](lifepack.md) |
| **reward** | What Harbor reads of a grade: `score` (0 to 1) and `pass` (1 or 0). | [lifepack.md](lifepack.md) |
| **draft layout** | The layout this repository started with; still read, used by the tests' fixtures. | [task-format.md](task-format.md) |
