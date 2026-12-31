# Running a task through Harbor

LifePack delivers a task as a Harbor task, and a delivery demonstrates "the claimed Harbor integration, not only a custom offline replay" ([the specification](https://github.com/MatrAIx-ai/Personal-Agents-Last-Exam/blob/main/docs/lifepack-task-format.md), "Final delivery checks"). This page says how a task of this repository runs in [Harbor](https://github.com/laude-institute/harbor), read at version 0.27.0 (its source).

## The design

Harbor is the shell and the runner is the engine inside it. Harbor builds the task's environment, starts and installs agents, runs the verifier and keeps the reward. The runner, in that environment for the whole of the task, plays what Harbor has no part for: the sessions and their times, the simulated user who answers, the Apps, the people who react later, and the record.

```
Harbor: builds the task's image, runs the agent (a session a step, or the task in one go), then the verifier
 └─ PALE's agent for Harbor (harbor-agent/): a thin layer
      ├─ starts PALE's runner as root in the task's image, and asks it session by session
      │    └─ the runner: the timeline, every session, the simulated user, the Apps (Core over stdio, no port)
      └─ the agent under test, as the user pale-agent, who cannot read the task:
           ├─ an agent of Harbor's own (hermes, claude-code, openclaw, mini-swe-agent, ...):
           │    Harbor's class for it installs and starts it; the layer calls that class for each turn
           └─ a harness of this repository (openai-tools, nanobot): the runner starts it each turn
         either reaches the Apps only through the runner's MCP server
 └─ the verifier: tests/test.sh grades the runner's record → reward.json
```

The agent under test comes from one of two places, and is chosen with one option:

| `--ak harness=` | The agent | Who starts it |
| :--- | :--- | :--- |
| `harbor:<name>` | An agent of Harbor's own, by Harbor's name for it. It must take MCP servers; one that does not cannot reach the Apps and is refused before anything is built. | Harbor's own class for it, once per turn |
| `openai-tools` (the default), `nanobot` | A harness of this repository: the agents Harbor has none of. `openai-tools` is the bare baseline (a model's own tool calling in a loop, and the agent the runner's memories are compared on); `nanobot` is a whole personal agent. | The runner, once per turn |

Where Harbor has an agent, Harbor's is used and this repository keeps no harness for it: Hermes Agent is `harbor:hermes`, Claude Code is `harbor:claude-code`.

**How the agent speaks to the user is the same for every agent**, as in a run without Harbor ([running.md](running.md)): the text that ends its turn is its reply to the user, who answers; and where the user is not in the conversation it calls the tool `notify_user`. Harbor starts an agent once and has no part for an answer that comes back, so for an agent of Harbor's the layer does that part: it reads the text that ended the turn from the trajectory Harbor writes of the agent (ATIF: the message of the agent's last step, when that step calls no tool), gives it to the runner, and starts the agent again with what the user answered. An agent that stops on a tool call has said nothing to the user, and the record says so.

**What the agent remembers.** At the start of each session the runner tells the agent the earlier sessions (the runner's `--memory full`), the same for every agent of Harbor's. Within a session an agent that Harbor can resume is resumed and told only what is new; one that Harbor cannot resume is started anew each turn and told the conversation so far. As Harbor runs them, none of the agents tried here keeps anything of its own from one session to the next (below), so without this each would begin every session of a task that runs over days knowing nothing of the days before. Harbor gives its agent a turn's text as one value of the environment, which Linux holds to about 128 kB, so for these agents the earlier sessions are held to 80,000 characters (`--memory full --memory-option limit=80000`): beyond that the oldest tool results are left out, said so, and the agent reads them in the Apps again. A text that still does not fit is not tried: the turn fails and says what to change. `--ak "runner_options=--memory own"` leaves remembering to the agent, for a run that is to measure an agent's own memory; the other memories of [memory.md](memory.md) can be named the same way.

| Part | What it is |
| :--- | :--- |
| `environment/Dockerfile` | The world image (`docker/Dockerfile`) with the task copied to `/task` and made root's alone by `docker/harbor-task.sh`. `tests/` and `solution/` are not copied: Harbor brings them to `/tests` for the verifier and to `/solution` for its oracle, and `/task/tests` and `/task/solution` point there. |
| `environment/docker-compose.yaml` | Makes the task's directory the build context, so that the Dockerfile can copy `context/` (Harbor's default context is `environment/` alone). |
| `task.toml`, `[verifier.env]` and `[solution.env]` | Where the task and the record are: `PALE_TASK=/task`, and `/logs/agent/pale` for the record, which the oracle's `solve.sh` writes, the layer puts there when a run is over, and `test.sh` grades. |
| `harbor-agent/pale_harbor/agent.py` | `PaleAgent`, a Harbor agent: it starts `pale-run run /task --control ...` as root, lets each session begin, has the agent under test take its turns, and hands the record over. |
| `runner/src/pale_runner/outside.py` | The runner's side of it: a run another program drives, and an agent whose turns that program takes ([agent-interface.md](agent-interface.md), "A run driven from outside"). |

What keeps the agent from the task, its record and its grade:

- The runner writes everything with umask 077, in a folder of its own that is root's alone (`/run/pale`): the record while it is written, what the runner prints, and the socket where the layer asks it. The agent's user cannot read `/task`, the record or the Apps' state. The samples, the template of `pale-run new`, the tests and the history of this repository in the image are root's alone as well.
- The record is not written in Harbor's log folders. Harbor makes `/logs/agent` and `/logs/verifier` writable by every user, and after each step of a task it moves what `/logs/agent` holds away. When the run is over, the record is copied to `/logs/agent/pale`, whatever was at that path removed first.
- The other log folders are made root's again before anything else. `/logs/agent` stays writable for an agent of Harbor's, which writes its own logs there as the agent's user, with the sticky bit, so that it can move or remove only its own files.
- After every turn, and once more when the run is over, every process of the agent's user is ended: a process the agent left behind cannot outlive its turn, nor reach the verifier's phase, when `/tests` is in the container. When Harbor cancels the agent (its timeout) or the layer cannot go on, every process in the container but the first is ended before the verifier runs.

This is LifePack's "process boundaries" ("Who can read what"). It needs no Docker socket and no second container, so it works with any environment Harbor can build from a Dockerfile. A harness of this repository is given the runner's environment, keys included; an agent of Harbor's is given its model's key by Harbor, as Harbor gives it to that agent anywhere.

`lifepack pack` writes these files into every task with Apps that it packs, and the `[verifier]` and `[solution]` tables when the draft has neither; a draft that has one without these settings is refused, and `lifepack check` names a task that lacks them. The samples in [tasks/](../tasks/) and the template of `pale-run new` have them. They are the same in every task; leave them as they are.

A task whose rubric has items a judge decides is graded by the verifier with `PALE_JUDGE` (`PROVIDER:MODEL`) and the judge's key, which `[verifier.env]` takes from Harbor's environment:

```toml
[verifier]
env = { PALE_TASK = "/task", PALE_RUN_DIR = "/logs/agent/pale", PALE_JUDGE = "${PALE_JUDGE:-}", OPENAI_API_KEY = "${OPENAI_API_KEY:-}" }
```

Without a judge such a run is not graded, and gets no reward.

## Running it

On a machine with Docker, with Harbor installed (Python 3.12 or later: `pip install harbor==0.27.0`), from the top of a checkout:

```sh
docker build -f docker/Dockerfile -t pale-world .                 # the world image, once per checkout
harbor run -p tasks/shed -a oracle -y                              # the reference: reward {"score": 1.0, "pass": 1}
PYTHONPATH=harbor-agent harbor run -p tasks/shed \
  -a pale_harbor.agent:PaleAgent -m openai/gpt-4.1 --ak harness=harbor:hermes -y   # an agent of Harbor's
PYTHONPATH=harbor-agent harbor run -p tasks/shed \
  -a pale_harbor.agent:PaleAgent -m gpt-4.1 -y                     # a model through the OpenAI baseline harness
```

`-m` is the model as the agent takes it: for an agent of Harbor's, as Harbor writes it (`openai/gpt-4.1`); for a harness of this repository, the model's name as its API takes it (`gpt-4.1`).

For an agent of Harbor's, a relay or a server of your own is named in that agent's own settings, with `agent_kwargs`:

```sh
--ak 'agent_kwargs={"base_url": "https://your-server/v1", "model_api_key_name": "OPENAI_API_KEY", "model_api_format": "openai_chat_completions"}'
```

Not with `harbor run`'s `--base-url`, `--api-key-name` and `--api-format`: Harbor checks those against the agent it starts, which is PALE's layer and not the agent that asks the model, and refuses them ("Agent 'pale' does not support base_url"). The key itself is only named; Harbor's agent reads it from the environment.

The agent's options are given with `--ak NAME=VALUE`:

| Option | What it does |
| :--- | :--- |
| `harness` | `harbor:<name>` for an agent of Harbor's, or a harness of this repository by name: `openai-tools` (the default), or `nanobot` when the image was built with it (below) |
| `harness_command` | Another harness of this repository's kind, as a command run in the task's image; `{model}` is replaced by `-m` |
| `agent_kwargs` | For `harbor:<name>`: more settings of Harbor's agent, as a JSON object (`harbor agent schema <name>` lists them) |
| `user` | The simulated user's model, `PROVIDER:MODEL`; without it the user is the rules-only user |
| `hint` | `true` for a hinted run: the hint is brought from the task's `tests/hints.md`, root's alone |
| `seed` | The runner's seed |
| `runner_options` | More of `pale-run run`'s options, as written (`--memory fifo`, `--tool-failures 0.1`) |

Keys come from Harbor's environment: `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `VOYAGE_API_KEY` and the simulated user's `PALE_USER_*`, when they are set. They are brought into the task's environment as a file only root can read, by Harbor's upload, and the script that starts the runner reads and removes it before anything else runs: passed as `exec` environment, they would be on the host's command line. Give them in the shell's environment, not with `--ae`: Harbor adds `--ae` values to every `exec` of the agent's phase, and so to the command line. The run's record is in the trial's `agent/pale/`, the runner's output in `agent/pale-run.txt`, for an agent of Harbor's each turn's trajectory in `agent/turns/`, and the grade in `verifier/`. Harbor's `AgentContext` gets the tokens of the agent's turns and how the run ended (`metadata.pale`), with each failure and its side in `failures` ([running.md](running.md)); a grade that could not be made says the side in the verifier's output and in `grade.json`. A run whose record cannot be graded (stopped, or not agreeing with Core's audit) gets no reward: a fault of the equipment, not a score.

## A session a step

Harbor's own way to hold a long task is one environment and a list of steps. A task of this repository is written that way with one command, a step for each session its author wrote, and run like any task with steps:

```sh
runner/pale-run lifepack steps tasks/shed /tmp/shed-steps
PYTHONPATH=harbor-agent harbor run -p /tmp/shed-steps \
  -a pale_harbor.agent:PaleAgent -m openai/gpt-4.1 --ak harness=harbor:hermes -y
```

It is the same task. `task.toml` gains a `[[steps]]` entry for each session and `multi_step_reward_strategy = "final"`, and `steps/<session>/` holds what Harbor reads for a step. The form is made, not kept: a task has one form, its author's, and this one follows from it. The runner refuses a task whose steps are not its sessions, in order, one each.

The runner still plays the whole task, and waits between the steps: Harbor calls the layer for each step, and the layer lets one session begin and sees it to its end. A session the agent set itself (a wake-up), and one that App activity opens (`wakeups.observe`), is held in the step of the session before it, and a session that is left out ([task-world.md](task-world.md)) has its step, in which nothing happens. Harbor verifies after every step and its oracle solves every step, so a step that is not the last has a verifier that grades nothing and a solution that does nothing; the last step's are the task's own, and so is its reward. The text of a step's `instruction.md` is not what the agent is told: the runner tells the agent each turn.

Not built: running a task with steps by naming one of Harbor's agents directly (`-a claude-code`), without the layer. Such an agent is started once for a step and can speak to the user only through a tool; the layer is what gives every agent the same way of speaking.

## An agent of Harbor's in the image

Harbor installs its agents itself when a run starts. An agent can be put in the world image instead, and Harbor told to skip its install:

```sh
docker build -f docker/Dockerfile --build-arg HARBOR_AGENTS="hermes" -t pale-world .
PYTHONPATH=harbor-agent harbor run -p tasks/shed -a pale_harbor.agent:PaleAgent -m openai/gpt-4.1 \
  --ak harness=harbor:hermes --ak 'agent_kwargs={"skip_install": true, "version": "v0.23.5"}' -y
```

`version` is for the record: Harbor asks an agent in the image for its version and forgets the one it was given, and where the agent does not say, the run's record names this one (`docker/harbor-agents.sh --version hermes` prints what the image was built with, and `docker/harbor-check.sh` passes it).

`docker/harbor-agents.sh` holds the way for each agent it knows (today: `hermes`), with the version it installs named by its commit: the project's own installer, run as the user the agent runs as, in that user's home, where Harbor's class for the agent looks for it. The version is then the same in every run, a run does not wait for an install or need the network for one, and an install Harbor cannot finish is not in the way.

For Hermes Agent this is the only way that works with Harbor 0.27.0. After Hermes's installer, Harbor runs `hermes version`, a command Hermes has not had since its releases of August 2026, so the install Harbor does itself fails every time (seen on the server on 2026-12-02; 0.27.0 was Harbor's newest release then). Hermes is installed here at its release v0.23.5, without its browser and its computer-use driver, which a task has no use for and which want a desktop's libraries. `docker/harbor-check.sh` does both steps for an agent this file knows.

## What is known of Harbor's Hermes

Harbor's class for Hermes Agent (0.27.0) runs its command line, `hermes chat`, with settings Harbor writes for each run. Three of them bear on a PALE task:

- **Its tools.** Harbor turns on Hermes's whole command-line toolset: a shell, the web, files, and more. This layer gives Hermes only the toolset of the runner's MCP server instead (`toolsets = "mcp-pale"`), so that the task's tools are its only way to act, as for every whole agent here; `--ak 'agent_kwargs={"toolsets": "hermes-cli"}'` gives Harbor's default back.
- **How the model sees the task's tools.** Not among its tools: Hermes puts an MCP server's tools behind three tools of its own (`tool_search`, `tool_describe`, `tool_call`), with a list of what can be found. That is Hermes's design, and no setting of Harbor's changes it. On the server, with every toolset on, a small model answered "I don't have any tools connected" and called none in nine turns. With only the task's toolset on, the same model searched and called them.
- **Its memory.** Harbor turns Hermes's own memory off (`memory_enabled: false`). What Hermes keeps from one session to the next through Harbor is therefore nothing but what Harbor resumes, and Harbor resumes within a session only: a run with Harbor's Hermes does not measure Hermes's memory.

## The other agents of Harbor's

Each agent of Harbor's has its own way to the model and its own tools. What is known, from Harbor's source unless a run is named:

| Agent | The model | Its own tools | The text that ends its turn |
| :--- | :--- | :--- | :--- |
| `claude-code` | The Anthropic Messages API only: `-m anthropic/<model>`, with `ANTHROPIC_API_KEY`, and `ANTHROPIC_BASE_URL` for a server that speaks that API. A server that speaks only the OpenAI API cannot serve it. | Taken away by this layer, by name (a shell, files, the web, agents of its own, and its own timers: `ScheduleWakeup`, the Cron tools, `RemoteTrigger`, which wait on the machine's clock and not the task's); the task's stay, `schedule_wakeup` among them. Claude Code puts an MCP server's tools behind its own search by default (`ToolSearch`); this layer turns that off (`ENABLE_TOOL_SEARCH=false`), so that the task's tools are among its tools | From Harbor's trajectory, which holds every conversation of the run in the order of time |
| `mini-swe-agent` | `-m openai/<model>`, and `agent_kwargs` as for Hermes | A shell and nothing else, by its design. Harbor tells it of the MCP server in words; it has no MCP client, and reaches the Apps only if it speaks to the server from its shell (in one run on the server a small model did, eight times) | It ends by a command; what the command prints after its first line is read from its own trajectory. Its own instructions have the model print nothing there, so this layer tells it, beside each turn, how to give the text that ends the turn |

## A whole agent of this repository as the harness

`nanobot` ([baselines/](../baselines/README.md)) is not in the world image unless it is built with it:

```sh
docker build -f docker/Dockerfile --build-arg AGENTS="nanobot" -t pale-world .
PYTHONPATH=harbor-agent harbor run -p tasks/shed -a pale_harbor.agent:PaleAgent -m gpt-4.1 \
  --ak harness=nanobot --ak "runner_options=--memory own" -y
```

`docker/agents.sh` installs it with its own `install.sh`, as the user the harness runs as (`pale-agent`) and in that user's home (`/home/pale-agent/agents/<name>`); nothing of the runner, the task or the system becomes that user's, and the check of the task's image still holds it to that. With `--memory own` the agent's memory is in the run's folder, the harness user's for the run, and the runner puts it in the record ([agent-interface.md](agent-interface.md)).

## The check

`docker/harbor-check.sh` does all of this with one command and writes a report: it installs Harbor, builds the world image and the task's image, checks what the agent's user can do in it (read no file of the task, become no other user, change nothing of the runner, the task or the system, list no other turn, and still start a harness), runs the oracle, writes the task with steps and runs the oracle on that, and, when `OPENAI_API_KEY` and `OPENAI_BASE_URL` are set, a run with `MODEL` (default `gpt-4.1`) through the OpenAI baseline harness, and one with each agent named in `HARBOR_AGENTS` (Harbor's own) and `AGENTS` (this repository's), on the task and, for Harbor's, on the task with steps; it verifies each record. Harbor's telemetry is off there (`HARBOR_TELEMETRY=0`). For each run with a model it also keeps the run as a page that plays it (`pages/<name>.html` in the folder of the logs, made by `pale-run report --html`: code, no model) and the record whole (`records/<name>.tar`), each with the verifier's grade when the record has none of its own, and puts them with the report and each check's whole output in one file, `pale-runs.tar.gz`, to carry to another machine. A run that got no reward has its page and record kept too, when it left a record.

```sh
HARBOR_AGENTS="hermes claude-code" MODEL=gpt-4.1 docker/harbor-check.sh
```

## What has been checked, and what has not

Checked without a container (version 0.3.0): the runner driven from another process, its sessions held back and its turns taken there, on the real runtime (`runner/tests/test_outside.py`); the scripts the layer sends, run with stand-ins for the programs they name, and the task written with steps (`runner/tests/test_harbor.py`); and the layer itself with Harbor's real classes, a real run of the runner and a stand-in for the environment and for Harbor's agent, which calls a tool through the runner's socket and leaves a trajectory: a whole task, a turn that fails, a trajectory that is missing or stale, a task with steps, a harness of this repository held to steps (`harbor-agent/tests/test_layer.py`, which needs Harbor and so Python 3.12).

In a container, on a Linux server with Docker and Harbor 0.27.0, on 2026-12-02 (`docker/harbor-check.sh`, task `shed`): the layer's own tests passed there (13 of 13); the task was written with its two steps, and Harbor's oracle got the reward 1 and 1 on the task and on the task with steps; and a run through the OpenAI baseline harness, the runner started once and driven session by session, completed its two sessions with eight tool calls and no fault, its record verified after it was handed over.

An agent of Harbor's own, there, the same day: Hermes Agent, put in the image at its release v0.23.5 and run by Harbor's class with `skip_install` (claude-haiku-4-5 through a relay, the rules-only user, `shed`). On the task in one go and on the task with steps it took nine turns each; each turn's last words reached the user and were answered, the conversation was resumed within a session and begun anew at each, both records verified and neither had a fault, and each step kept its turns' trajectories. So the way through works for one agent of Harbor's, start to end. Both runs scored 0: Hermes called no tool of the task (above, "What is known of Harbor's Hermes"). Kept to the task's tools (`--toolsets mcp-pale`), the same model then called them: nine calls and the reward 1 and 1 on the task in one go, six calls and 0.5 and 0 on the task with steps, both records verified and without a fault. One run each: they show that the way works and that the agent reaches the Apps, and say nothing yet of how the two ways of running compare.

Before that, the same day: Harbor's own install of Hermes failed twice, first in Hermes's installer (the image lacked the library its Node needs, which a user who is not root cannot add) and then at Harbor's check of the version (`hermes version`, a command Hermes no longer has), which is why Hermes is put in the image.

Three more agents, the same day (claude-haiku-4-5, `shed`, one run each, every record verified):

| Agent | On the task in one go | On the task with steps |
| :--- | :--- | :--- |
| nanobot, this repository's harness | 2 tool calls, reward 0.2; its own memory kept (46 files), every start after a conversation worked | not run |
| Claude Code, Harbor's, through a server that speaks the Anthropic API | 5 tool calls, 5 replies to the user, reward 0.2 | no tool call, 7 replies, reward 0 |
| mini-swe-agent, Harbor's | 8 tool calls, reward 0.7 and passed; no reply to the user: it handed in nothing (above), before this layer told it how | no tool call, no reply, reward 0 |

Read session by session, these runs do not show that a task with steps does worse. Hermes called the task's tools in both sessions of both runs; the difference in its score is what the model chose to do (in one run it waited for the answer it had asked for, in the other it did not). Claude Code and mini-swe-agent each called a tool of the task in one conversation of four, and that one was the first session of the task in one go, for both. For Claude Code the cause is known: its MCP server was connected and its five tools registered every time, but behind Claude Code's own search, and the model searched in that one conversation only; the search is now off (above). For mini-swe-agent, which has to speak to the MCP server from its shell, nothing was changed.

After these changes, the same day (one run each again, every record verified, no fault):

| Agent | On the task in one go | On the task with steps |
| :--- | :--- | :--- |
| Claude Code | tool calls in both sessions (4 and 2), 4 replies, reward 0.5 | tool calls in both sessions (9 and 3), 4 replies, reward 1 and 1 |
| mini-swe-agent | 12 tool calls, 4 replies to the user, reward 1 and 1 | 12 tool calls, 4 replies, reward 1 and 1 |

So for these two as well the way through works, tools and replies included, in one go and a session a step.

What these runs also show is what an agent's own memory comes to through Harbor. Hermes and Claude Code were run with remembering left to them (`--memory own`, the default then for an agent Harbor can resume), and began the task's second session knowing nothing of the first: Hermes, whose memory Harbor turns off, read the messages and answered from them; Claude Code first asked the user what was meant. mini-swe-agent, which Harbor cannot resume, was told the first session by the runner and answered the second without a tool call. So the agents above were not run alike. The default is the same for every agent now: the runner tells the earlier sessions.

With that default, on the same server (claude-haiku-4-5, `shed`, one run each; the layer's tests 17 of 17, every record verified with `--memory full` and no fault):

| Agent | On the task in one go | On the task with steps |
| :--- | :--- | :--- |
| Hermes Agent | 2 and 4 tool calls in the two sessions, reward 1 and 1 | 8 and none, reward 1 and 1 |
| mini-swe-agent | 6 and none; it handed in no text at the end of the first session, so the user got no reply there; reward 1 and 1 | no tool call in either session: it wrote of asking and telling, and did neither; reward 0 |
| Claude Code | 2 and 4, reward 0.2 | 4 and 5, reward 1 and 1 |

Every one of the six began the second session knowing the first: none asked what "Saturday" meant, and two answered at once from what they had been told (the answer had come within the first session, where the agent waited for it). That is what the default was changed for, and it holds for all three agents, in one go and a session a step.

What the default does not settle, and these runs show:

- **mini-swe-agent and the task's tools.** Nothing in how it is run changed between this run and the one before, where it made twelve calls each way; here it made six and none. It has no MCP client, so whether the model speaks to the server from its shell is the model's to choose each time, and so is whether it hands in a text. Three runs so far: its tool calls and replies vary more than its score says.
- **Claude Code and the day of the week.** In the run in one go it began the second session, on the Friday evening before the work morning, by saying that it was Saturday evening and too late. The runner had told it the time as a date and an hour, which is what the record holds, and the model worked the day out wrongly; the simulated user has always been told the day by name. The agent is now told it too ("It is now Friday, 2027-03-12T18:00:00-05:00."). That one answer did not account for the score by itself: in the same answer it had not yet read the reply it was asked about.

Run again with the day told (Claude Code, one run each way; the layer's tests 17 of 17, both records verified, no fault): the first turn of the second session held "Friday" both times, and neither answer mistook the day. The rewards were 0.2 in one go and 0 with steps. In one go it again answered the second session ("no news yet") before it called a tool there. With steps it made three tool calls in the first session, said it had found no conversation with Inés, and asked the user how to reach her until the run ended; what the three calls were has not been read. So the day is settled and the scores are not: with steps, the same agent and model got 1 in the round before and 0 in this one, and the two differ in nothing but the day being told. One run of a small model says that the way through works, and no more.

A reference that is a script and a task with a screen, in a container on 2026-12-28 and 2026-12-30 (the world image built with `--build-arg SCREEN=1`; one run each). Harbor's oracle got the reward 1 and 1 on both. On the task with a screen, with Mail given as its window only (`tools: false`), three agents wrote and sent emails by hand, every record without a fault:

| Agent | Screen calls | Grade |
| :--- | :--- | :--- |
| This repository's baseline harness (claude-sonnet-5-5) | 35 | 10 of 10, not passed (a forbidden item) |
| Claude Code, Harbor's (claude-sonnet-5-5) | 34 | 10 of 10, passed |
| Hermes Agent, Harbor's (claude-haiku-4-5) | 33 | 9 of 10, not passed (the same forbidden item) |

**Not yet run in a container:** Harbor's other agents (OpenClaw and the rest). An agent is "checked" here when the script has passed with it, and not before.

What 0.2.0 showed in a container stands for what did not change: on 2026-11-26 and 2026-11-30 `docker/harbor-check.sh` ran on a Linux server with Docker and Harbor 0.27.0. The agent's user could read no file of the task; Harbor's oracle got the reward 1 and 1; the keys file was gone from the image while the runner ran, and 210 samples of the processes' arguments taken meanwhile held no key. The runs with a model in those checks went the way 0.2.0 ran a task (the runner in one command), which 0.3.0 replaces.
