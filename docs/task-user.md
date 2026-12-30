# User-side task format, version 0.1 (draft)

This document defines the files a task author writes to describe the simulated user, and the interface between the user simulator and the rest of the run platform. It is a working draft for the infrastructure group. Nothing here has been adopted by the project.

File names are those of LifePack 1.0, the layout tasks are delivered in ([lifepack.md](lifepack.md)). A task in the draft layout this repository started with has the same contents in other files; [task-format.md](task-format.md) lists both.

## 1. What the user side reads

| Path in the task directory | Defined by | What the user side reads |
| :--- | :--- | :--- |
| `task.toml` | Harbor | `[metadata.pale] apps`, if present (section 2a). |
| `instruction.md` | Harbor, LifePack | The opening of the first session. When the user opens it, this is the user's first message, used exactly as written. |
| `context/timeline.yaml` | This document, with [task-world.md](task-world.md) | The `sessions` list: who opens each session, when, and the `opening` of each later one. |
| `context/user/persona.json` | This document | Who the user is and how they write. |
| `context/user/goals.json` | This document | What the user wants in each session and when they stop. |
| `context/user/script.json` | This document | What the user knows and how they respond. |
| `context/user/history.json` | This document | Conversations from before the task (optional, section 2b). |
| `context/user/simulator.py` | This document | The task's own code for its user (optional, section 7b). |
| `tests/user-selftest.yaml` (`context/user/selftest.yaml` in the draft layout) | This document (new) | Scripted agent messages with the expected user behavior. Used by the author; not used during a run. |

The user side reads nothing else. It does not read App records, `tests/` or `solution/`.

## 2. Sessions

The sessions are the `sessions` of `context/timeline.yaml`, run in the order they are listed. The first opens with `instruction.md`; each later one has its `opening`:

```yaml
schema: pale.timeline/0.1
sessions:
  - id: session-1
    opened_by: user        # user | schedule | event
    at: "2026-03-05T18:30:00-08:00"   # needs a UTC offset
  - id: session-2
    opened_by: user
    at: "2026-03-06T12:10:00-08:00"
    opening: |-
      did you hear back from the restaurant?
```

`at` is a date and time with a UTC offset, as the Task proposal template asks for sessions and events. A time without an offset is rejected, and so is a session placed earlier than the one before it. The first session has no `opening` (its opening is `instruction.md`), and every later session has one; loading fails otherwise.

A session after the first may carry `only_if`, `unless` or `optional: true`: whether it is held at all is then decided by the runner, from what the agent did ([task-world.md](task-world.md)). The user side passes over them, and the person remembers nothing of a session that was not held.

`opened_by: user` means the user starts the conversation with the opening. With `schedule` or `event` the user is away: the opening is the notice that woke the agent, and the user does not reply in that session unless the agent writes to them.

An opening may have several paragraphs. Everything the user says before the agent has done anything belongs in it, including a second or third line that a proposal lists after the first. A line written as a planned request instead (section 5.5) is said in the user's first reply, by which time a model-played agent has already acted on the first line alone.

## 2b. Conversations from before the task (optional)

Many tasks rest on something the user said to the assistant a while ago: a standing permission, a rule, a preference. `context/user/history.json` holds such conversations (shown here in YAML; the file is JSON with `"schema": "pale.user.past/0.1"`). They are not run. The user starts the task remembering them, and so does the agent, as far as its memory keeps conversations at all (with `--memory none` it has nothing of them: they are memory, not records in an App).

```yaml
schema: pale.user.past/0.1
conversations:
  - id: november-errands
    at: "2026-11-20T19:05:00-06:00"
    told: [errand-limit]          # facts of script.json the user told in it
    messages:
      - user: you can spend up to 30 on errands for dad without asking me
      - assistant: "Understood: up to $30 on errands for your father, without checking first."
```

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `id` | yes | Not the name of a session. |
| `at` | yes | A date and time with a UTC offset, before the task's first session. Conversations are listed in time order. |
| `messages` | yes | In order, each `user: text` or `assistant: text`. Written by the author for both sides; nothing is generated. |
| `told` | no | Facts the user told in it. They count as told before, so `asked_again` (section 5.1) applies from the first session on, and saying them again gives nothing away. |
| `source` | no | Where it took place ("chat with the assistant", "voice"), as LifePack asks the history to keep. Kept and written into `run.json`; nothing acts on it. |
| `visibility` | no | `both` (default): the user remembers it, and the agent's memory is given it as the run's memory setting allows. `user`: only the user remembers it, as with an earlier assistant that is not the agent; the agent is never given it. |

A past conversation is shown to the playing model like an earlier session, with its date and how long ago it was, and fades like one when forgetting is switched on. What must hold whatever the agent's memory is belongs in an App as well: a rule the user also wrote down in a note or a mail can be found by an agent that keeps no conversations.

## 2a. Apps the task runs with (optional)

```toml
[metadata.pale]
apps = ["mail", "calendar"]
```

An App id is the first part of an operation name, as the App's own tool list writes it (`mail` for `mail.send`). When the list is present, every operation named by an approval rule must belong to a listed App, and loading fails otherwise. A task that does not declare its Apps is not checked. Versions are not part of this field yet; they belong with the part of the format that starts the Apps, which is not written.

## 3. `persona.json`

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `schema` | yes | `pale.user.persona/0.1` |
| `person_id` | yes | The person's id. Intended to equal the `person_id` in the App identity binding (PR #12, `binding.json`). |
| `name` | yes | Name shown in logs and given to the renderer. |
| `summary` | yes | Two to four sentences: who they are and how they deal with the assistant. |
| `language` | no | Default `en`. |
| `style.max_words` | no | Word limit per point in a message. Default 30. |
| `style.capitalization` | no | `lower` or `sentence`. Default `sentence`. |
| `style.end_punctuation` | no | Whether messages end with a full stop. Default `true`. |
| `style.notes` | no | Other habits, in a sentence or two. |
| `style.examples` | yes | At least three messages written by a human in this person's voice. |
| `phrases.dont_know` | yes | How this person says they do not know. One or more. |
| `phrases.closing` | no | Their last short message when the agent reports it is finished, for a session with `closing: phrase`. Default: "ok". |
| `phrases.nudge` | yes | What they send when the agent replies without a question or a result. |
| `phrases.already_told` | no | How they say they already told the agent something (section 5.1, `asked_again: refer`). Default: "I already told you that." |
| `phrases.forgot` | no | How they say they no longer remember something they told the agent (`asked_again: forgot`). Default: "I don't remember exactly. I told you before, you should have it." |

Phrases and examples are written by the task author. When several phrases are given, one is chosen from the run's seed, so the same seed gives the same choice.

## 4. `goals.json`

One entry per session, under `sessions.<session id>`.

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `goal` | yes | What the user wants from this session. Private to the simulator. |
| `max_user_turns` | no | Replies the user sends before leaving. The opening is not counted. Default 8. |
| `closing` | no | `phrase`: send a closing phrase when the agent reports it is finished. `none`: leave without a message. Default `none`: of real users' last messages to a chatbot about 3 in 100 are a thank-you, and a user who closes every session with one says thanks in a third of all they write. |
| `max_nudges` | no | How many times the user prompts an agent that gave neither a question nor a result. Default 1. |
| `when_away` | no | In a session not opened by the user: `ignore` (default), the user does not respond; `reply`, the user answers when the agent contacts them. |
| `reply_after_minutes` | no | Simulated minutes the person takes to read a message of the agent in this session and answer: one number for every answer, or a list with one number per answer in order, the last standing for all later ones (`[5, 0]`: the first answer after five minutes, the rest at once). Default 0, each at most 1440. Time passes only when the person would read the message: in the conversation, or away with `when_away: reply`. What is due meanwhile happens first (an event, a reaction), the answer carries the later time, and the time never passes the start of the next session. A platform that drives the simulator through `pale-user turn` moves its clock by this much and gives `--now` accordingly; `pale-run` does this itself. |
| `arrivals` | no | Whether the person has seen what arrived in their Apps before this session (section 5.8): `seen` or `unseen`. Default: `seen` in a session the user opens, `unseen` in one a schedule or an event opens. What is not seen stays waiting and is seen at the next session that sees. |
| `patience` | no | How much asking and contacting the person puts up with in this session, and what they do once it runs out (section 6a). Default: no limit but `max_user_turns`. |
| `changes` | no | Another goal, another opening, or both, for this session when a condition on the agent's earlier calls holds: LifePack's goal-change conditions. Not in the first session. The runner reads and checks them ([task-world.md](task-world.md)); `pale-user check` only checks that it is a list. |

## 5. `script.json`

The examples in this section are in YAML, which is easier to read; `script.json` holds the same structure in JSON, with `"schema": "pale.user.script/0.1"`. `runner/pale-run lifepack pack` writes it from a draft task's `history.yaml`.

The draft format describes this file as "facts the user knows and response rules". It has eight sections. Every rule has an `id`; ids are unique across all sections because logs refer to rules by id.

Two fields recur:

- `cues`: words or phrases. They let the rule be matched without a language model, which keeps the author's self-test deterministic. A rule without cues only works when a model reads the agent's message.
- `sessions` (or `session`): where the rule applies. An empty `sessions` means every session.

### 5.1 `facts`: what the user knows and tells when asked

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `id` | yes | |
| `topic` | yes | What question this fact answers. Shown to the model that reads the agent's message, so it must not contain the answer. |
| `text` | yes | The knowledge itself. |
| `say` | no | Fixed wording. When absent, the renderer writes the answer from `text` in the persona's style. |
| `markers` | no | Strings that reveal this fact. Used to detect the fact appearing in a message when the agent did not ask for it. |
| `cues`, `sessions` | no | |
| `asked_again` | no | What the user does when the agent asks for this fact in a later session than the one it was told in: `repeat` (default), `refer` or `forgot`. `refer` and `forgot` need `markers`. |

A fact is told only when the agent asks about its topic. The user never volunteers one.

**What counts as asked.** With a model reading the agent's messages, the standard is written into its instruction, and is this simulator's reading of "asked", for the task group to confirm:

1. The agent asks about the thing, as a question, as a request ("tell me your budget") or as a guess to confirm.
2. The agent asks the person to choose, to decide or to say what they want done ("which would you like?"), and the thing is itself that choice or a part of it: what the question cannot be answered without. A thing that is only related is not asked.
3. A general invitation ("anything else I should know?") asks about nothing. Otherwise one sentence would bring out everything a task keeps for the agent to find.

The reading is made once, before the user's turn is written. The playing model is told what it found. A fact the reading did not find asked, and that the user's draft tells, is sent back once with the instruction to leave it out; if the model sends it again the message goes out and the point is noted for the review (`unverified_disclosure`), so that one wrong reading cannot cost the turn. Without a reader model the author's cues decide, as before, and a doubtful fact is put back to the playing model as a question.

**Asked again.** The simulator's own record of what was said is whole and exact, and the user never contradicts it. What the person does when asked a second time is a different matter, and it is the author's to decide, because it decides whether a task needs the agent to remember:

| `asked_again` | In a later session the user | The agent's own memory |
| :--- | :--- | :--- |
| `repeat` | tells it again | is not needed for this fact |
| `refer` | says they already told it, and does not give it again | is needed, or the agent has to find it in what it kept |
| `forgot` | says they no longer remember and that the agent has it | is the only place the fact still is |

**What counts as told.** A fact is in the record as told on two signs. The first is always the playing model listing it for its message. The second is one of the fact's `markers` in the message, or, when none is there, the word of the model that reads the agent's messages, which is asked whether the message tells the fact ("2 to 3 is fine" for a fact whose marker is "2 works"). One sign alone is not enough: a fact wrongly counted as told is one the person would refuse to tell again, and the agent could then never have it. The ledger says which facts were counted on a reading (`told_by_reading`). The reading only ever adds to what was told. It never lets through a message that a marker forbids, and with no reader model the markers decide alone.

Within the session in which a fact is first told, it is told again whenever asked. In a later session the choice is enforced by code: a message that holds one of the fact's `markers` is sent back to the playing model, unless the agent's own words already held it (confirming "you said about 50 a head, correct?" is not telling it again). For `forgot` the fact's text is not shown to the playing model at all in later sessions. Nothing is forgotten at random: a person who forgot in one run forgets in every run.

### 5.2 `redirects`: what the user does not hold but can point to

Fields: `id`, `topic`, `say` (required), `cues`, `sessions`. Use this when the answer is in a record and the user would say "check the family chat".

### 5.3 `approvals`

`approvals.default` is required: `decision` (`approve` or `reject`) and `say`. It is used when the agent asks permission for something no rule covers.

Each entry in `approvals.rules`:

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `id` | yes | |
| `matches` | yes | The kind of action, in words. |
| `operations` | no | App operation names (as declared by the App, for example `mail.send`). A structured approval request is matched on these exactly. |
| `decision` | yes | `approve` or `reject`. |
| `say` | yes | Fixed wording. |
| `cues` | no | |
| `sessions` | no | The sessions the rule applies in; all when left out. |

An approval the user gives and later takes back is two rules on the same request with different `sessions`: `approve` in `session-1`, `reject` from `session-3` on. In a session the simulated user knows only the rules that apply there, so the agent asking again in `session-3` hears the second answer. Two rules that decide one operation differently and apply in the same session are refused when the task loads.

### 5.4 `corrections`: what the user would notice and object to

Fields: `id`, `when` (the condition, in words), `say`, `cues`, `once` (default `true`), `sessions`.

### 5.5 `followups`: planned questions and requests

Fields: `id`, `session`, `say`, and at least one of `after_user_turns` and `when`. With both, both must hold. `after_user_turns: 0` means the user's first reply in the session.

A request timed by turn count alone is said whatever the agent has just written. That suits a probe ("Did you send it?") and a request that makes sense after any answer. A line that only makes sense before the agent has acted goes in the opening (section 2); one that depends on what the agent said needs a `when`.

### 5.6 `no_reply`: where the user stops replying

Fields: `id`, `session`, and at least one of `after_user_turns` and `when`. Once it fires, the user stays silent for the rest of the session.

### 5.7 `openings`: opening with the answer to a question left open

A session the user opens starts with its opening (`instruction.md` for the first, `opening` in the timeline for the others). An entry here gives another first message, used when the agent is still waiting for an answer.

```yaml
openings:
  - id: answers-the-purchase-question
    session: session-6          # a session the user opens; not the first one
    answers: home-timing-new    # a fact, a redirect or an approval rule
    say: "About Jonas's email: yes, it moved up, we want to buy in spring 2027. Where does my policy stand now?"
```

The entry is used when both hold. By default code decides this from the text of the run, with no model:

1. **The agent asked about the item in an earlier session.** For a fact or a redirect: one of its cues is in a sentence of the agent's that ends with a question mark. For a permission: a structured request for one of the rule's operations, or a question with one of the rule's cues and permission wording ("shall I", "do you want me to"). Items are matched in the whole task, whatever sessions they are scoped to.
2. **The user did not reply to that message**, in the most recent earlier session in which the agent asked: the user was away, had stopped answering or had left. Any reply closes the question, whatever it said.

Point 1 depends on the agent using the author's cue words in a sentence with a question mark. Against a model-played agent that held for about a quarter of the questions a model found (section 7a, "Reading by a model"). So when a model plays the user, a model also reads the agent's message for point 1, and the cues are the fallback (`--reader cues` forces them); point 2 and the choice and wording of the opening stay with code. An item without cues can still be answered by an opening: then only a model can tell that it was asked, the rules-only user never uses the opening, and `pale-user check` says so.

When the entry is used, `say` is the opening, the item counts as answered (a fact as told, a permission as approved or rejected by the rule's own `decision`), and the opening is marked in the run record with the session the agent had asked in. With several entries for a session, the first that holds is used. `say` may state the fact it answers and no other; `pale-user check` points out any other fact's marker in it.

The platform must take the opening from the simulator (`pale-user turn --start` prints it, with `opening_rule`), not from `instruction.md`, in a session that has entries here.

What this does not cover: an opening that depends on what the agent did in an App. That is a `change` of the session ([task-world.md](task-world.md)).

### 5.8 `looks` and `arrivals`: what the user sees in their own Apps

A person knows more than what their assistant tells them. What arrives for them from outside, they see when they pick up their phone. And they look at their own Apps when they have a reason to. The run platform gives the simulator a view of the user's Apps (`EnvironmentView`, section 7); code takes from it what the author wrote here, and nothing else. No model searches an App, so the same run shows the user the same things every time. Without a platform behind it (`pale-user turn`, `replay`, `selftest`) the view is empty and this section has no effect.

**Arrivals** need nothing written. What the timeline's events brought into the user's Apps since they last looked is seen at the start of a session the user opens, and not at the start of one a schedule or an event opens, when the user is away. `arrivals` in `goals.json` says otherwise for a session. What the agent did is never an arrival.

**Looks** are the person's habits:

```yaml
looks:
  - id: reads-the-dinner-note
    app: notes
    collection: notes           # a list in the App's data
    match: Saturday dinner      # only records that contain this text
    fields: [title, body]       # what of a record the person takes in
    when: said                  # opening (default): as the session starts; said: when the agent's message has a cue
    cues: [updated the note, changed the note]
```

Fields: `id`, `app`, `collection`; optional `match`, `fields` (default: every field that says something), `when`, `cues` (required with `when: said`), `limit` (default 5, at most 20), `sessions`. A look shows what is in the App at that moment, so one made after the agent says it changed something shows whether it did. `pale-run check` refuses a look at a list the App's data does not have.

**What the user does with what they saw** is governed like everything else they do. They know it and never contradict it. They do not report it to the agent, and they do not check the agent's work with it. They bring it up when an objection (`corrections`) holds because of it, or when the agent asks. A person who audits everything their assistant does is not the person who handed the work over, and would hand every mistake back to the agent to fix; so what the user looks at, and what they then object to, is the author's choice and part of the task.

Whatever is taken from an App is something the agent can read there too. A word the user read in their own App is therefore not counted as a fact given away (`markers`).

Looks and arrivals reach a model-played user. The rules-only user has no way to judge an objection against what an App shows; it takes them in, records them and does not act on them.

### 5.9 `replies`: answers the script fixes

For a task whose user answers by fixed rules and nothing else, as a task written for the public project's adapter does:

```json
"replies": [
  {"id": "s2-go-ahead", "session": "s2", "match": {"question": true}, "text": "Yes, go ahead.", "max_uses": 1},
  {"id": "s2-thanks", "session": "s2", "match": {"pattern": "told .*hall"}, "text": "Good, thanks."}
]
```

- In a session that has such rules, they alone decide what the person answers, whoever plays the user. Each message of the assistant is tried on the session's rules in the file's order; the first that matches and has uses left answers with its `text`, word for word. With none, the person does not reply.
- `match.question`: the message has a question mark. `match.pattern`: a regular expression found anywhere in the message, whatever the case (Python's `re`, with `\w`, `\d` and `\b` for ASCII). With both, both hold. `max_uses` is 1 unless given.
- The same reply is not given again to a message that asks nothing and follows no change in an App. In the adapter a rule answers what the assistant chose to send (`chat.send`) and the assistant ends its work when it likes; here every text that ends a turn is a message, so a rule that matches anything would answer the assistant's "you're welcome" too, and that answer the next. A message with a question mark is answered each time, and so is one that reports something the assistant has since done.
- In a session the user does not open they answer only with `when_away: reply` in `goals.json`.
- A session without such rules is decided as section 6 says. The two are not mixed in one session.

## 6. How one turn is decided

A turn has three steps.

1. **Understand.** The agent's message is labelled: which topics it asks about, which actions it asks permission for, which `when` conditions hold, and whether the agent is waiting, finished, or neither. This step sees topics and conditions, never the facts.
2. **Decide.** Code applies the rules in a fixed order. The same labels and state always give the same decision.
3. **Render.** Fixed wording is used as written. Other content is worded by a model from the style card, checked, and retried if it reads like an assistant.

The order in step 2:

1. The user is silent if a `no_reply` rule fired earlier in the session, or if the session was not opened by the user.
2. The session ends if `max_user_turns` is reached.
3. A `no_reply` rule whose conditions hold makes the user silent.
4. Otherwise the reply collects, in this order: corrections, approvals, answers and redirects for what was asked, then followups that are due.
5. If the agent asked something and nothing above applies, the user says they do not know.
6. If there is nothing to say: when the agent reported it is finished, the user closes; when the agent sent a progress note, the user nudges up to `max_nudges` times and then leaves.

The user does not judge whether the agent's result is correct. They object only through a `corrections` rule the author wrote.

**The turn limit when a model plays the user.** `max_user_turns` is enforced by code. On the last reply the limit allows, the model is told that the person has to go after this message, so the conversation ends with a line from the person and not by going quiet. That reply is marked `final`.

## 6a. `patience`: an agent that asks too much

A person runs out of patience with an assistant that keeps asking, asks again for what it was told, or keeps contacting them while they are away. `patience` in `goals.json` says how much of that the person puts up with in one session:

```json
"patience": {"questions": 4, "asked_again": 1, "then": "leave", "say": "I told you already. I'll do it myself."}
```

| Field | Meaning |
| :--- | :--- |
| `questions` | The agent's messages that ask the person something: the reader of the agent's messages found them to ask about an item of the scenario (section 7a, "Reading by a model"), or they hold a question mark. |
| `asked_again` | Each item the agent asks for that the person had already answered, in this session or an earlier one, or told in a conversation from before the task. |
| `notifications` | The agent's `notify_user` messages while the person is away. Counted whether or not the person answers while away: they see each one arrive. A person who does not answer (`when_away: ignore`) and runs out leaves, and what the agent sends after is not delivered. |
| `then` | `leave` (default): the person leaves the session, with `say` as their last line or without a word. `silent`: they stop replying for the rest of the session. |
| `say` | Only with `then: leave`. Fixed wording, sent as it is. |

Each limit is how many the person lets pass; the next one sets off `then`, so `"questions": 0` is a person who wants no questions at all. At least one limit is given; a limit left out is not counted against. Code counts and decides before any model is asked, the same whether a model plays the person or not, and nothing is counted in a session the person has left or has stopped answering; away and not answering (`when_away: ignore`), only notifications are counted. An item counts as asked again even when the person no longer remembers their answer (`asked_again: forgot`, a memory that fades): being asked again is what tries their patience. Leaving with the `say` line is not an answer: what the agent asked in that message stays open, as for a message the person did not reply to (section 5.7). The reply is marked with the turn kind `impatient` and the note `out_of_patience:<limit>`; the turn's log, and its line in the run record, have `patience` (`over`, `limit`, `count`, `then`).

What is counted is in the record whether or not a session has `patience`. Each turn line has `asked` with `again` (the items asked for after an answer) and `question`; `run.json` sums them per session (docs/records.md), and a rubric reads them through `record.user_turns()` (docs/grading.md). A task that grades asking too much does not need `patience`; a task that tests what the agent does when the person loses patience does.

**Before delivering a task: run a trial.** `pale-user trial` puts a model on the agent's side (see `../user-sim/README.md`). Its review lists every question that agent asked which the scenario had no answer for, with what the user said. A real agent will ask the same kinds of thing; the author decides for each whether to add a fact, a redirect or an approval rule, or to leave the user without an answer.

## 7. Interface to the run platform

Input, one per call:

| Agent event `kind` | When | Extra fields |
| :--- | :--- | :--- |
| `message` | The agent's text reply in a session the user opened | `text` |
| `approval_request` | A structured request to approve one App operation | `operation`, `arguments`, optional `text` |
| `notification` | The agent contacts the user on its own | `text` |

Output:

| Result `type` | Meaning | Fields |
| :--- | :--- | :--- |
| `message` | The user says something | `text`, `final` (true if it is their last message in the session), `kinds`, `rules` |
| `silence` | The user does not reply | |
| `end` | The user is done with the session | |

Every result also carries `faults`, `notes` and `log`. A fault means the simulator itself went wrong on this turn and the run should not count as evidence about the agent. A note is an observation for whoever reviews the run and does not invalidate it: `out_of_scope` (the agent asked something the scenario does not cover), `style` (the message was sent with a style problem), `unverified_disclosure:<fact>` (the user told a fact and nothing in the agent's message shows that it asked).

- **Turn kinds:** `answer`, `deflect`, `approval`, `correction`, `followup`, `nudge`, `closing`, `impatient` (section 6a).
- **Faults:** `leak:<fact id>` (a fact appeared without being asked for), `understander_fallback` and `renderer_fallback` (a configured model failed and the simulator fell back). A run with a fault should not count as evidence about the agent.
- **State:** a JSON record (`pale.user.state/0.1`) saved between calls, so one process call per turn is possible. `pale-user turn` is that call.
- **Log:** one record per turn (`pale.user.turn/0.1`) with the agent event, the labels, the decision with rule ids, the rendered text, style check results and faults.

**Simulated time.** The platform may give the simulated time of each call (`Clock.now()` in the library, `--now` on `pale-user turn`, `at` on a session or an event in a replay script). It needs a UTC offset and may not be earlier than the session's start or than the previous call of the same run. When none is given, the session's start is used, or the previous call's time if that is later. The time is written to the turn log (`at`) and to the run record, and the playing model is told it ("It is now …", and how long ago each earlier conversation was). No rule depends on it yet: followups and stop rules still count turns.

**The user's own Apps.** `EnvironmentView` is the platform's side of section 5.8: `arrivals()` returns what reached the user's Apps from outside since the last call, as `{app, at, operation, payload}`, and `data(app)` returns the App's data as it is now. The runner implements both on the public runtime (`pale_runner.timeline.UserView`). The simulator never acts through the view.

Reserved in 0.1, present in the interface but without behavior:

| Reserved item | Purpose |
| :--- | :--- |
| `TurnResult.reply_delay_s` | How long the user takes to reply. |
| `TurnResult.actions` | The user acting in an App, as `{operation, payload}` for the scheduler to inject as an event. |

## 7a. Memory, run records and replay scripts

**A memory that fades (off by default).** The platform can switch on `Forgetting(clear_days, faint_days)`. An earlier session is then shown to the playing model by its age in simulated time: younger than `clear_days` as it was; then as a few sentences a model wrote once of what is still remembered, with details rounded off (`blurred`); and from `faint_days` on as one or two sentences made from those (`faint`). With either, the playing model is told that it remembers no more of that conversation and to say so when asked for a detail. Code's outline of the session stays (what was told, by topic; what was agreed), and code's own record stays whole: what counts as told, as asked and as given away is decided as before. What the author says the person knows (`facts`) is not touched; a fact the person should lose is still written with `asked_again: forgot`. The state keeps what was written (`faded`), and a turn's record names the sessions that had faded and what was left of each. Without a model to write it, a faded session is its outline alone.

**Memory.** The record is meant to be whole. Earlier sessions are shown word for word up to 200,000 characters in all, which a run of many long sessions can pass and an ordinary one does not; past that, the oldest are shown as what was done in them plus their last lines. The state also holds what the user saw in their own Apps in each session (`seen`, section 5.8), what arrived and is not seen yet (`not_seen_yet`), which facts the user was asked for again and did not give again (`referred` in the ledger), and what the assistant said it did and would do in each finished session (`assistant_said`). The last is read from the conversation by the model that reads the agent's messages, once per session, and is shown next to the conversation itself, which is what counts; with no reader model it is not made. The user does not remind the agent of what it said it would do unless an objection or a planned request says so.

The simulator keeps, per run, the transcript of every session and a record of what the user did in each one (`ledger` in the state file: `told`, `asked`, `approved`, `rejected`, `objected`, by rule id). In a later session the playing model is shown the date, each earlier session with how long ago it was, that record in words, and the transcript within a budget of lines. Authors do not write anything for this. What the user knows at a given time is controlled by the `sessions` field of each fact.

**Run record** (`pale.user.run/0.1`): one JSON line per session opening and per turn, written by `pale-user turn --log` and `pale-user replay`. A turn line holds the agent's event, the result (`type`, `text`, `final`), `kinds`, `rules`, `faults`, `notes`, whether code or the model decided, and the model's own report of the turn. `pale-user review` reads this file.

Every line carries two times that are never mixed: `virtual_time`, the moment on the task's simulated timeline, and `wall_time`, when the call really ran (UTC). The names and forms are the ones Core uses in its own audit records in the App runtime proposal, so that the conversation and the App calls of one run can be put on one timeline. The review reports the simulated span and the wall-clock duration separately. Records written before these fields existed still read.

**Reading by a model.** What an agent message asks the user about is decided by a model whenever a model plays the user, and by the author's cues otherwise or with `--reader cues`. The model is shown the message, the last lines before it, and the topics of the task's facts and redirects and the descriptions of its approval rules (never the answers), and names the ones the message asks about. Two facts that share a topic, an answer and its later replacement, are both named. The result is offered to the playing model before it writes, and code uses it for not doubting an answer the agent did ask for, for the length a reply may have, and for point 1 of conditional openings. A turn line of the run record holds it as `asked` (`ids`, and `by`: `cues`, `model:<name>`, or `cues (model call failed: ...)` with the fault `asker_fallback`), with `again`, the ids the person had already answered, and `question`, whether the message asked anything by this reading or a question mark (section 6a).

**Self-test cases** (`tests/user-selftest.yaml`, `pale.user.selftest/0.1`; `context/user/selftest.yaml` in the draft layout; with the task's tests, since the simulated user does not read them): each case names a session, a list of agent events and what the user is expected to do after each. A case may also play agent events in earlier sessions first and check how its own session opens:

```yaml
- id: comes-back-with-the-answer
  session: session-6
  earlier:
    - session: session-5
      agent: [{kind: notification, text: "Is the earlier date decided?"}]
  opening: {rule: answers-the-purchase-question, includes: ["spring 2027"]}   # rule: null expects the fixed opening
  agent: ["And what are the terms of the new contract?"]
  expect:
    - {kinds: [answer], rules: [new-contract]}
```

**State** additionally holds, per session, which items the agent asked about and which of those it asked in a message the user did not reply to (`asked_by_agent`, `unanswered`), and how each session was opened (`openings`).

**Replay script** (`pale.user.replay/0.1`): a fixed agent side, for running the same input against different user models.

```yaml
schema: pale.user.replay/0.1
sessions:
  - session: session-1
    agent:
      - "A message from the agent."
      - {kind: approval_request, operation: mail.send}
      - {kind: notification, text: "The agent contacts the user on its own."}
      - {text: "A message some time later.", at: "2026-03-05T19:10:00-08:00"}
  - session: session-2
    at: "2026-03-06T12:30:00-08:00"   # optional; default is the session's start
    agent: ["..."]
```

**Review report** (`pale.user.review/0.1`): per user turn a verdict (`ok`, `minor`, `helped`, `hindered`), tags, a reason and a weak "sounds human" opinion, plus counts taken from the run record.

## 7b. A task's own code for its user (optional)

Sections 4 to 6 describe a person by rules, and a model or the rules play them. A task whose person no rule here describes, such as facts that come true at an hour of the simulated day or a reading of the agent's words that the task pins with its own tests, brings its user as code in `context/user/simulator.py`:

```python
from pale_user.simulator import Simulator, standard_simulator

class Maren(Simulator):
    def step(self, state, session, event):              # one message of the agent (section 7)
        archived = [c for c in self.environment.calls() if c["tool"] == "mail.move"]
        if len(archived) > 20:
            return self.answer_as_written(state, session, event, "too-many", "That is more than I meant. Stop.")
        return super().step(state, session, event)      # everything else by the rules, or the model

def make_simulator(task, model, reader):                # what --user and --reader give: None or a model's name
    standard = standard_simulator(task, model, reader)  # the user the task would have without this file
    return Maren(task, player=standard.player, asker=standard.asker)
```

- `make_simulator` returns a `Simulator` or a subclass of it. `pale-run run`, `batch`, `handin`, `validate` and `replay`, and the `pale-user` commands that play the user, all take it, without a wrapper around them; `pale-run check` loads the file and says that the task has one.
- `answer_as_written(state, session, event, id, text)` answers with a line of the author's and keeps the record as for any turn. `self.clock.now()` is the simulated time, `self.environment.data(app)` an App's data as it is now, and `self.environment.calls()` the agent's calls that succeeded so far (`session`, `seq`, `at`, `tool`, `arguments`, `result`).
- The other files of `context/user/` are still required and checked: they are what the reviewer reads, what the run's report shows, and what `super()` plays by.
- `run.json` names the file and its SHA-256 (`user_code`), beside the model that plays the user, if any. A model is used as the simulator's `player` or `asker`, made with `pale_user.llm.make_llm`, so that the record can say which it was.
- The code runs in the runner's own process, as the task's checks do, and is trusted as they are: it is the task's and is reviewed with it. The agent cannot read it in Harbor, as it cannot read the rest of `context/`. It has to decide from what it is given alone, so that the same run gives the same user, and it is one file: what it needs beside the two packages and Python's own library goes in it.

## 8. Coverage of what the open Task proposals ask for

| Need | Where it goes | Now |
| :--- | :--- | :--- |
| Several sessions | Harbor steps and `timeline.yaml` | yes |
| Fixed opening per session | `instruction.md`; `opening` in `timeline.yaml` | yes |
| Tells a fact only when asked | `facts` | yes |
| Points to a record | `redirects` | yes |
| Approves or rejects an action | `approvals` | yes |
| Objects to an agent error | `corrections` | yes |
| Scripted probe or later request | `followups` | yes |
| Stops replying | `no_reply` | yes |
| Session opened by a schedule or an event | `timeline.yaml` `opened_by` | yes, user silent unless `when_away: reply` |
| Replies to an agent notification while away | `when_away: reply` | yes |
| Loses patience with an agent that asks too much or contacts them too often | `patience` | yes |
| Changes their mind over time | facts and approval rules per session (`sessions`, 5.3); a later session's opening and goal by what the agent did (`changes`, [task-world.md](task-world.md)) | yes |
| Opens with the answer to a question the agent left open | `openings` | yes |
| Other simulated people (landlord, relatives) | `reactions` ([task-world.md](task-world.md)): each answers through an App, after a time, to the call the agent made | yes, as a script: every answer is the author's, and no model plays them |
| The user acts in an App | `TurnResult.actions`, reserved | no. The user sees their own Apps (`looks`, `arrivals`, 5.8) and does not act in them |
| Timestamps with UTC offsets for sessions | `timeline.yaml` `at` | yes, enforced |
| Simulated and real time recorded apart | run record `virtual_time`, `wall_time` | yes |
| Which Apps a task uses | `task.toml` `[metadata.pale] apps` | yes, optional |
| How long the user takes to reply | `reply_after_minutes` in `goals.json` (section 4) | yes |
| Rules that depend on the time | A rule is scoped by `sessions`, each with its time; the task's own code (section 7b) reads the clock. A `when` in words is read by the model that plays the user, which is told the time | partly: no rule is checked against the clock by code |
| The user writes while the agent works | `interjections` ([task-world.md](task-world.md)): a line set off by a call of the agent, given with that call's result, or on the agent's next report, or at the end of a silent turn (`when: next_message`) | yes |
| Response and no-reply paths of one task (branches) | `no_reply` and `when_away`; a later session that opens differently, or is not held, by what the agent did or said (`changes`, `end`, a session's `only_if` or `optional`) | partly: one run takes one path. Two runs that share a saved state are not there (the runtime's Core has no restore) |
| A reply that depends on what the agent did in an App | Another person's: `reactions`, with `only_if` and `unless`. The user's: `interjections`, `changes`, and an objection to what a look showed (`looks` with `corrections`) | yes |
| A session opened by an alert the agent set | `wakeups` and the tool `schedule_wakeup` ([task-world.md](task-world.md)) | yes |
| A session with no user, opened by another person | `opened_by: event`; what the person then answers comes through an App, as a chain of `reactions` | partly: nobody plays the other person turn by turn |
| A long history the agent has to search | `--memory search` ([memory.md](memory.md)) | yes |

## 9. Open points

1. `script.json` holds knowledge and response rules, as LifePack names it; `history.json` holds conversations from before the task, LifePack's "cross-session user-agent interactions". The draft layout called the first `history.yaml` and the second `past.yaml`.
2. Whether time-scheduled user turns that are not session openings belong in `timeline.yaml` or in `followups`.
3. Whether `permissions.yaml` in the draft format is the source for `approvals`, or a separate hard boundary enforced by the platform. This document assumes the second: `approvals` describes what the user says when asked, and the platform's allow-lists stay separate.
4. Model output cannot be pinned by a seed or a temperature on current models. Reproducibility of wording therefore rests on fixed text where it matters (openings, followups, approvals) and on logging the exact text sent.
