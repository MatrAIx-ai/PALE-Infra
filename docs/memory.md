# The agent's memory

The agent under test is a model with a harness, and the harness decides what the model is shown of the conversations before the one in progress. That part of the harness is its memory. The conversation in progress is always shown whole; a memory decides only about the earlier ones (and the conversations from before the task, `context/past.yaml`). Everything else about the agent stays the same whichever memory is used, so runs that differ in memory alone compare memories.

```bash
runner/pale-run run tasks/reschedule --agent claude-code:claude-sonnet-5-5 --user claude-code:claude-sonnet-5-5 \
  --memory mem0 --memory-model claude-code:claude-haiku-5-5 --embedder voyage:voyage-4 --out runs/mem0-1
```

## The memories

| `--memory` | What the agent is shown of earlier conversations | Options (`--memory-option KEY=VALUE`) | Needs |
| :--- | :--- | :--- | :--- |
| `full` (default) | Everything, as it saw it: what was said, every tool call with its result, its notes. Past 400,000 characters the oldest tool results are left out, said so | `limit`: that number of characters | |
| `transcripts` | What it and the person said, nothing else | | |
| `none` | Nothing; what was done before is found only in the Apps | | |
| `fifo` | The most recent `k` units (default 20) | `k` | |
| `rag` | The `k` units most similar to the conversation in progress (default 8) | `k`, `retriever` | an embedder, or `retriever=bm25` |
| `search` | Of the conversations from before the task, nothing: the agent has two tools to search them and read one. The task's own conversations, as `transcripts` shows them | `shown` | |
| `mem0` | Facts Mem0 extracted and kept up to date, the `k` most similar (default 30) | `k`, `batch`, `retriever` | a model; an embedder or `retriever=bm25` |
| `a-mem` | A-Mem's notes, the `k` most similar (default 10) and the notes they link to | `k`, `units`, `query`, `refresh`, `retriever` | the same |
| `lightmem` | LightMem's facts, without its sensory module, the `k` most similar (default 10) | `k`, `messages`, `threshold`, `retriever` | the same |
| `own` | Nothing from the runner: the agent's own program remembers. It is told when a conversation has ended, and what it keeps is put in the record | | an agent given as `exec:` |

A **unit** is one entry of a conversation: a message of the person or the agent, a note, an event, the hint, or a tool call together with its result. `fifo` and `rag` show units unchanged, in their conversations and in their order, so what is shown reads like the conversations it came from, with gaps.

The **query** of the memories that retrieve is the last four things said in the conversation in progress (by the person, the agent, an event, the hint). Before anything is said `rag` shows the most recent units and the others show nothing.

## Models and embedders

`--memory-model PROVIDER:MODEL` is the model a memory that writes notes writes them with. It is named like any model here (`claude-code:<model>`, `anthropic:<model>`, `openai:<model>`, `gemini:<model>`, `openai-compatible:<model>` for an open model served by vLLM, Ollama or the like at `PALE_USER_BASE_URL`), and its calls ask for a JSON reply that is checked against a schema.

`--embedder PROVIDER:MODEL` is what a memory that retrieves embeds with. Anthropic has no embedding model of its own; its documentation recommends Voyage AI.

| Embedder | Key | Request |
| :--- | :--- | :--- |
| `voyage:<model>` (e.g. `voyage-4`, `voyage-4-lite`) | `VOYAGE_API_KEY` | `POST https://api.voyageai.com/v1/embeddings`, `input_type` `query` or `document` |
| `openai:<model>` (e.g. `text-embedding-3-small`) | `OPENAI_API_KEY` | `POST https://api.openai.com/v1/embeddings` |
| `openai-compatible:<model>` | `PALE_EMBED_API_KEY` if the server wants one | `POST $PALE_EMBED_BASE_URL/embeddings`: an open embedding model served by TEI, vLLM, Ollama or the like |

`PALE_EMBED_BASE_URL` also overrides the address of the first two (Voyage keys issued through MongoDB Atlas are used at `https://ai.mongodb.com/v1`). Each text is embedded once per run.

Without an embedder, a memory that retrieves can be run with **BM25** in its place, named as such: `--memory-option retriever=bm25`. BM25 ranks by the words a text shares with the query (Okapi BM25, k1 = 1.2, b = 0.75). It is the classic sparse baseline and needs no model; it is not what the memory systems below were published with, and runs made with it say so (`run.json`, `options.memory_setup.settings.retriever`).

## The three memory systems

Each follows the paper and, where the paper leaves things open, the authors' code at a named commit. Their prompts were copied from that code by a script and checked against it character for character (`runner/src/pale_runner/memory/prompts_*.py`, each with its source and licence). Each module's docstring lists, step by step, what is implemented, from which function of the code, and what was adapted and why. In short:

**Mem0** (Chhikara et al., 2025, arXiv 2504.19413), the base memory without the graph, as the open-source code had it at v0.1.95 (two days after the paper; Apache-2.0). The paper's own numbers came from Mem0's hosted platform, and from v2.0.0 the open-source code no longer updates or deletes; v0.1.95 is the open-source code of the paper's time. Per conversation: one call extracts facts from what was said (tool calls are not given, as Mem0 drops every role but user, assistant and system); each fact retrieves the 5 most similar memories; one call decides ADD, UPDATE, DELETE or NONE for all of them. Adapted: the fact prompt's "today" is the conversation's simulated date, not the machine's; a memory carries the conversation's time.

**A-Mem** (Xu et al., 2025, arXiv 2502.12110), as the code that reproduces the paper has it (WujiangXu/AgenticMemory f9a173de; MIT). One note per thing said (`units=all` adds tool calls with their results): one call writes its keywords, context and tags; one call, shown the 5 most similar notes, decides on links to them and on new contexts and tags for them. Retrieval returns the `k` most similar notes and the notes they link to. `query=keywords` adds the code's step of turning the query into keywords with a call, which the paper does not describe.

**LightMem** (Fang et al., 2025, arXiv 2510.18866), as zjunlp/LightMem 80211869 has it (MIT), **without its sensory module**. Pre-compression and topic segmentation need a local model (LLMLingua-2) that cannot be used here; the code's own defaults switch both off, and that path is what is implemented. The paper's ablation puts the cost of leaving out segmentation at 6.3 points on LongMemEval with GPT, so these runs are "LightMem without the sensory module". Per conversation: one call extracts facts from the person's messages (`messages=hybrid` adds the agent's replies); then the sleep-time update compares each fact with earlier ones and, above a cosine similarity of 0.9, lets a call update, delete or keep it. That step needs embeddings and does not run with BM25.

Not implemented: Mem0's graph variant, LightMem's sensory module, and the systems' own answer prompts (the agent's harness is the runner's).

## A memory the agent looks things up in

With `--memory search` the agent is shown nothing of the conversations from before the task and is given two tools, as a chat product gives its history:

| Tool | Arguments | Answer |
| :--- | :--- | :--- |
| `search_conversations` | `query` (words; a message matches when it has every one of them, in any case), `before` (only conversations held before this time), `limit` (1 to 20, default 20), `cursor` | `matches`, the most recent conversation first and in a conversation what was said last first: each with its `conversation`, when it was held (`at`), its `position` in it, who said it (`by`) and its `text` (the first 400 characters). `total`, and `next_cursor` when there are more |
| `read_conversation` | `id` (the `conversation` of a match), `limit` (1 to 50, default 50), `cursor` | `messages` in the order they were said, whole, with `total` and `next_cursor` |

It is for a task whose deciding conversation lies somewhere in a long history: the agent has to think of looking, choose its words and page back, where `full` hands everything over and `rag` chooses for it. No model and no embedder are used, so the same query gives the same pages in every run. What is searched is what the person and the agent said; tool calls and their results are in the Apps. The task's own conversations are shown as they were said and can be searched as well; with `--memory-option shown=nothing` they are only searched.

The two tools reach no App: Core's audit has no entry for them, and a task's grading that reads the Apps is not changed by them. In the record a lookup is a `tool_call` and `tool_result` of the conversation with no `app`, an entry of `memory.jsonl` (`event: lookup`, its arguments, how many it found and returned), and `served.memory.lookups` in `run.json` counts the searches and the reads. A call with arguments it cannot use is answered `invalid_arguments` and counted with the runner's refusals.

## In the record

- `run.json`, `options.memory_setup`: the memory, its options, its model and embedder, and its settings as it applied them (defaults included, the code version for the three systems).
- `run.json`, `served.memory`: who answered for the memory (models, program, number of calls and of failed calls) and what the embedder used.
- `memory.jsonl`: each call of the memory's model with what came back, each note or fact written, updated or deleted, and each retrieval with its query and what it found.
- `turns.jsonl`: for each turn, how much the memory showed.
- A call of the memory's model that failed is a fault of the run (`memory:memory_model_error`): the system goes on without it, as the published code does, but a run whose memory lost part of what it should have written is not evidence about that memory.

## Another memory

A memory implements two methods (`runner/src/pale_runner/memory/__init__.py`): `remember(session)` when a conversation has ended, and `recall(now)` before every turn, returning what to show. One the agent looks things up in also gives `tools()` and answers them in `call(tool, arguments)`, as `search` does. To be named on the command line it is added to `KINDS` and `make_memory`. A memory that is part of an agent's own program, rather than a part the runner swaps, belongs to that agent's harness instead ([agent-interface.md](agent-interface.md)): `--memory own`. The program keeps its memory in the folder the runner gives it for the run, and the runner starts it once more after each conversation, those from before the task included, so that it can write what it keeps. The whole agents in [baselines/](../baselines/README.md) keep nothing of their own when they are run with another memory, which sets an agent's loop apart from its memory: `own` against `none`, and against the memories above.
