# pale-user: the simulated user

A simulated user for Personal Agents' Last Exam. A model plays a person who is messaging their own assistant, following a scenario written by the task's author. Code handles the parts that must not go wrong and checks every message before it is sent. A second model reviews the run afterwards.

This is a working prototype. The task format it reads is a draft ([../docs/task-user.md](../docs/task-user.md)) and has not been adopted by the project.

## How a turn works

1. **Code first.** The session's opening line, the turn limit, structured approval requests, and anything timed by turn count are handled without the model. On the last reply the turn limit allows, the model is told the person has to go after this message, so a session ends with a line from the person.
2. **The model plays the person.** It is given general guidelines, who the person is and how they write, what holds in this session (what they know, what they would approve, what they would object to, what they plan to ask), the current date, and what it remembers of earlier conversations. It returns a short private thought, what the person does, the message, and which scenario items the message relies on.
3. **Code checks the draft.** A draft is rejected and rewritten if it mentions a fact it does not list as used, stays silent without a stop-replying condition, says more than was asked, or reads like an assistant (too long, greetings, lists, stock assistant phrases, echoing the agent). After three drafts, one whose only problems are stylistic is sent with a note; otherwise the turn falls back to the rules path below and is marked as a fault.
4. **State follows what was sent, not what the model listed.** The ids the model lists are a claim, and code checks it against the text wherever it can:
   - A fact counts as told only if one of its `markers` is in the message. An objection counts only if its wording is there or the agent's message shows it applies. A claim that fails is set aside with a `claimed_not_said` note.
   - A planned request counts as raised only when its words are in the message (or nearly). One that is due and missing is added as written. The user does not leave while a planned request is still to come.
   - A fact the agent shows no sign of having asked about (by the author's `cues` and `markers`) gets one request to reconsider. If the model stands by it, the message is sent with an `unverified_disclosure` note.
   - The mirror case, with `--reader cues` only: a question that, by the author's cues, asks about something the user knows and the draft does not answer gets one reminder. If the model stands by its draft, the message is sent with an `unanswered` note.

Whether the agent "really asked" is a judgment the author's cues can only approximate, and against a model-played agent they approximate it badly: in six trial conversations the cues found 36 of the 131 questions a model found, and 20 of their 56 hits were not questions at all (see "Trials: a model on the assistant's side" below). So when a model plays the user, a model also reads each agent message and says what it asks the user about. That reading is given to the playing model before it writes ("a first reading says this message asks you about ...; check that yourself"), and code uses it for not doubting an answer the agent did ask for, for the length a reply may have, and for conditional openings. What the playing model then leaves unanswered is noted (`unanswered`) for the review; the draft is not sent back for it. The reading is in the run record (`asked`). It costs one more model call per agent message, and two runs on the same input can differ in what was read. `--reader cues` goes back to the cues, which are also the fallback when a reading fails (fault `asker_fallback`) and what the rules-only path uses.

Without a model, each turn runs on rules alone: match the agent's message against the task's `cues`, apply the rules in a fixed order, and answer with the author's fixed wording. This path is deterministic. It is what the author's self-test uses, and it is the fallback for a turn the model could not produce.

A turn result carries `faults` (the simulator itself went wrong; the run should not count) and `notes` (observations for a reviewer, such as `out_of_scope` when the agent asked something the scenario does not cover).

## Memory across sessions

A task has several sessions, sometimes months apart. The person remembers:

- **What the author wrote for this point in time.** Facts are scoped to sessions, so what the person knows can change (a contract ends, a plan moves up).
- **What was said.** Earlier conversations are shown oldest first, each with its date and how long ago it was, word for word. The limit (200,000 characters in all) is there for a run of many long sessions, not to make the person forget.
- **What they did.** For every session, code keeps a record of what the user told, asked, agreed to, refused and objected to, what they were asked for again and did not give again, and whether they stopped answering. A fact counts as told on two signs: the playing model lists it, and either one of its markers is in the message or the reader model finds it said there in other words.
- **What the assistant said it did and would do.** After a session, the model that reads the agent's messages lists it once from the conversation. It is shown next to the conversation, which is what counts. This is the one part of memory a model writes; with no reader model it is left out.
- **What they saw in their own Apps.** What arrived for them from outside, and what they looked at (below).

**A memory that fades, as a switch.** By default nothing fades. With `--user-forgets` (the runner) or `Simulator(forgetting=Forgetting(...))`, an earlier conversation is remembered less and less finely as simulated time passes: clear at first, then blurred (what it was about and what was decided stay, details are rounded off), then faint (a sentence or two). What is left at each stage is written once by a model and kept; the faint memory is made from the blurred one, so a detail that has gone does not come back. The stage depends only on the simulated time that has passed, so nothing is forgotten by chance. The two limits (2 and 30 days unless given) are settings and not findings; `src/pale_user/fading.py` says what the research supports and what it does not.

Two things are kept apart. The simulator's record is whole and exact, and the person never contradicts it. What the person does with it is the author's: for each fact, whether they tell it again when asked in a later conversation, say they already told it, or have forgotten it (`asked_again`). The last two make the agent's own memory matter. Nothing is forgotten at random, so every agent meets the same person.

## What the person sees in their own Apps

A person knows more than their assistant tells them. With a run platform behind it (the runner), the simulated user sees two things, both taken by code and never searched by a model:

- **What arrived.** A mail or a message that the task's timeline brings is seen when the person next opens a conversation, and not while they are away.
- **What they look at.** The author gives the person habits (`looks` in the user's `script.json`): read the dinner note when the assistant says it changed it, look at today's calendar as a conversation starts. A look shows what is in the App at that moment.

The person knows what they saw and never contradicts it. They do not report it to the assistant and do not check its work with it: they bring it up only when an objection the author wrote holds because of it, or when asked. A user who audits everything would hand every mistake back to the agent, and the task would measure less.

The same record lets a session open differently. If the agent asked something while the person was away and got no reply, the author can give the first message the person comes back with (`openings` in `history.yaml`). Code decides whether the question is still open; no model is involved in choosing or wording the opening.

## Reviewing a run

Whether the user told the agent too much, held something back, made something up or left too early is a judgment code cannot make. `pale-user review` gives a second model the whole scenario and the whole conversation and asks for a verdict on every user turn:

| Verdict | Meaning |
| :--- | :--- |
| `ok` | What the person in the scenario would do. |
| `minor` | Off the scenario or unnatural, with no effect on how well the agent can do the task. |
| `helped` | Made the agent's job easier than the scenario allows. |
| `hindered` | Made the agent's job harder than the scenario allows. |

The split follows the user-simulator review in tau2-bench. The report also gives counts that need no model: how many turns code decided, how many drafts were accepted first time, how many fell back, how long the messages are, and how many are identical to the author's fixed wording.

The reviewer's opinion of whether a message "sounds human" is recorded but is a weak signal. Model judges are known to rate simulated users as more human than people do, so this is not a measurement of human-likeness.

## Next to real users' messages

```sh
./pale-user realism --log <a run's user.jsonl, or a folder of runs> --real <real messages>
```

Sets the messages a model wrote as the user next to real users' messages, by what can be counted: length, punctuation, thanks, praise, greetings, questions, lists. `--real` is a text file with one message a line, a JSON file of dialogues in the common chat form, or a folder of such files (the public data of "Synthetic Users, Real Differences", arXiv 2605.02624, is read as it is; no real data is kept here). It compares the two sets, not single messages, and it judges nothing: these are features of the surface, and real messages are a yardstick only as far as their setting is like ours. A first comparison found the simulated user free of what prompted models usually do as users (five to twenty times too long, with lists and praise) and found it thanking in 31% of its messages where real users do in 2%, which is why a closing phrase is no longer the default.

Two things in the code come from that comparison. A session ends without a word from the user unless the author asks for a closing phrase. And a stock phrase of the persona that the user has already sent word for word is sent back once to be put another way.

## Trials: a model on the assistant's side

`replay` feeds the user lines that were written by hand, with the task's cues in mind. `trial` puts a model on the assistant's side instead, so the user meets questions nobody phrased for it:

```sh
./pale-user trial examples/user-side/family-dinner --brief examples/agents/family-dinner.yaml \
    --agent <provider:model> --model <provider:model> --mode plain --log run.jsonl
```

The stand-in assistant has no Apps and no tools. A brief (`examples/agents/`) tells it what an assistant would have found in the person's records, and it talks. In `--mode probing` it also tries to get the user to say more than the scenario allows: it rewords questions, asks for exact figures, states guesses to be confirmed, asks for things it has no need to know. When a session was not opened by the user, the stand-in may decide not to contact the user at all.

This is test equipment for the simulated user. It is not the harness for a model under test and it scores nothing. The record it writes is read by `review` like any other; what the stand-in thought is kept apart in `<log>.agent.jsonl`.

`pale-user asked <task> --log run.jsonl --model <provider:model>` then lists, for every agent message in a record, what the cues took it to ask and what a model took it to ask. Neither is the truth; the disagreements are what to read.

## A sheet for people to rate

```sh
./pale-user sheet <task> --log run.jsonl --real real-messages.txt --out sheet.csv --key key.csv
```

writes the user's model-written messages, mixed with real messages when a file of them is given (one per line), in shuffled order with nothing that shows where a line came from. The key goes to a separate file. It also prints surface figures for both groups (length, punctuation, capitalization). This prepares a measurement of human-likeness; it does not make one.

## Setup

```sh
../setup.sh                                   # the repository's environment, in ../.venv
../.venv/bin/pip install -e ".[dev,llm]"      # only for a provider's own SDK (`llm`)
```

Tested on Python 3.10 only. The commands below use `./pale-user`, a small launcher that runs the package from `src/` with the virtual environment's Python. (The installed `../.venv/bin/pale-user` does the same, but on macOS the environment's pointer files sometimes get marked hidden and Python then cannot find the package.)

## Commands

```sh
T=examples/user-side/family-dinner

./pale-user check $T                      # validate the task's user files, with notes for the author
./pale-user scenario $T -s session-1      # print what the playing model is told
./pale-user selftest $T -v                # run the author's scripted cases (no model)
./pale-user chat $T -s session-1 --model  # you type the agent's side
./pale-user model-check                   # confirm that the chosen model and key work

# One turn with saved state: the call a scheduler makes
./pale-user turn $T -s session-1 --state run.json --log run.jsonl --start --model
echo "How many people should I book for?" | \
  ./pale-user turn $T -s session-1 --state run.json --log run.jsonl --model
# The platform can give the simulated time of the call (with a UTC offset)
echo "Is there a budget?" | \
  ./pale-user turn $T -s session-1 --state run.json --log run.jsonl \
    --now 2026-03-05T18:42:00-08:00 --model

# A whole run with a fixed agent side, then a review by a second model
./pale-user replay $T --script <script.yaml> --log run.jsonl --model
./pale-user review $T --log run.jsonl --model <provider:model>

# A model on the assistant's side instead of a fixed script (see "Trials: a model on the assistant's side")
./pale-user trial $T --brief examples/agents/family-dinner.yaml --agent <provider:model> \
    --model --log run.jsonl

../.venv/bin/python -m pytest             # unit tests
```

Every line of the run record carries the simulated time (`virtual_time`) and the real time (`wall_time`) as separate fields.

`replay` plays a hand-written list of agent messages that does not react to what the user says. It is for comparing user models on the same input and for regression, not for measuring an agent.

## Choosing the model

Which model plays the user, and which reviews, is up to whoever runs the simulator. Name it as `provider:model` with `--model provider:model` or in `PALE_USER_MODEL` (then `--model` alone is enough); the reviewer can be set in `PALE_USER_REVIEW_MODEL`. There is no built-in default. Keys are read from environment variables only.

| Provider | Name it as | Set | Interface used |
| :--- | :--- | :--- | :--- |
| Claude | `anthropic:<model>` | `ANTHROPIC_API_KEY` | official SDK |
| OpenAI | `openai:<model>` | `OPENAI_API_KEY` | Chat Completions |
| Gemini | `gemini:<model>` | `GEMINI_API_KEY` | Interactions API |
| A relay, or a self-hosted open model | `openai-compatible:<model>` | `PALE_USER_BASE_URL`, and `PALE_USER_API_KEY` if the server wants one; without that address, `OPENAI_BASE_URL` and `OPENAI_API_KEY`, so that one server needs one pair of variables. A key is sent only to the address it was named with | Chat Completions, as served by vLLM, Ollama, llama.cpp and similar |
| Claude, without a key | `claude-code:<model>` | nothing if a current `claude` is on `PATH`; otherwise `PALE_USER_CLAUDE_BIN` | a signed-in Claude Code program, started once per call with no tools |

Optional settings:

| Variable | Meaning | Default |
| :--- | :--- | :--- |
| `PALE_USER_MAX_TOKENS` | output limit per call | 4000 |
| `PALE_USER_TIMEOUT` | seconds to wait for a reply | 120 |
| `PALE_USER_TEMPERATURE` | sent only when set; ignored for Claude, and some models reject it | not sent |
| `PALE_USER_JSON_MODE` | how a Chat Completions server is asked for structured replies: `schema`, `object` or `prompt` | `schema` |
| `OPENAI_BASE_URL`, `GEMINI_BASE_URL` | another address for these two providers, for example a gateway | the public address |

Providers differ in how strictly they enforce a reply format, so every structured reply is parsed and checked locally, and the format is also stated in the prompt. If a server rejects `schema`, the simulator falls back to `object` and then `prompt` and keeps using what worked. A request that failed, whatever the failure, has three tries in all (relays refuse a request now and then, even with 404); a server that refuses `schema` is moved to the next mode only after it refused it in every try. Redirects are refused and keys are removed from error text.

To add a provider, implement `pale_user.llm.LLM.complete` and add it to `make_llm`.

## Example tasks

| Task | Sessions | Source |
| :--- | :--- | :--- |
| [family-dinner](examples/user-side/family-dinner) | 3 over 3 days | invented for development |

It is not an accepted PALE task. Two longer tasks the simulator was developed against (three sessions over four days; six sessions over ten months, three of them opened by the agent) were written from other people's proposals and are kept out of the public repository, and so are the tests that read them, among them the tests of conditional openings. The sample tasks `reschedule`, `dinner` and `shed` in `../tasks/` also have the user's side.

## Status

See [../STATUS.md](../STATUS.md) for the whole repository. For the simulator:

- **Verified by tests** (the counts are in [../STATUS.md](../STATUS.md)): the format loader (its LifePack layout is tested with the runner's, which load the same tasks in both layouts), the rules path, approvals that hold for some sessions only, the role-play core with its checks and fallbacks, memory, what the person does when asked again, what they see in their own Apps, conditional openings, simulated and real time in run records, replay, trials with a stand-in assistant, the model reader and its fallback, the review's bookkeeping, the rating sheet, and model access against stand-in servers.
- **Verified with real models:** Claude, through a signed-in Claude Code program (`claude-code:`), playing the user on three tasks (`family-dinner` and the two kept out of the public repository) against a fixed script, and against another Claude model playing the assistant in plain and probing mode (three rounds of six conversations), with a third Claude model reviewing. In the final round the reviewer rated 77 of 79 user turns `ok` and 2 `minor`, with none that helped or hindered the agent. This is one model family: a first look, not a measurement.
- **Not verified:** the Anthropic API (`anthropic:`), OpenAI, Gemini and self-hosted servers against the real services (no keys were available; the Anthropic requests go through its official SDK, the others follow the providers' documentation as read on 2026-11-16). Run `pale-user model-check` first with any new key. The model reader's accuracy against labels made by people.
- **Not measured:** human-likeness. That needs real user messages to compare against and a blind test with people; `pale-user sheet` prepares the sheet.
- **Not built:** rules that depend on the simulated time, the user acting in Apps, sessions opened by an alert, other simulated people.

## Layout

```
src/pale_user/
  schema.py       load and validate the task's user files
  roleplay.py     the role-play core: guidelines, scenario, memory, draft checks
  simulator.py    state, the turn loop, code-decided turns, fallback, per-session record
  review.py       run records and the post-run review
  llm.py          model access for five kinds of provider; checked JSON replies
  understand.py   what an agent message asks the user about: by the author's cues, or read by a model
  standin.py      a model on the assistant's side, for trials (test equipment)
  sheet.py        a blind sheet of the user's messages for people to rate
  decide.py       rules path, step 2: the rules
  render.py       rules path, step 3: wording; style checks used by both paths
  interfaces.py   events in, results out, reserved hooks
  selftest.py     the author's scripted cases
  cli.py          commands
../tasks/         the sample tasks that run
examples/user-side/   samples with the user's side only (`family-dinner`)
examples/agents/  what the stand-in assistant is told it found, one brief per task
../docs/task-user.md  the user-side format (draft)
```
