# A screen for the agent

Some tasks are about doing a thing by hand in an App's own page: a drag on a board, a form filled in a window. For those the agent is given a screen. It sees an App's page as a person does and works it with a pointer and keys, and every call is recorded with the requests it caused in the App, so a task's verifier can tell what was done by hand from what was done through a tool.

## In the task

One line in `context/timeline.yaml`, naming the Apps that have a window on the agent's screen:

```yaml
screen: tumblebar            # one App, or a list: [mail, calendar]
```

To leave the agent the window and not the App's own tools:

```yaml
screen:
  - app: tumblebar
    tools: false             # the window only; default true: the window and the tools
```

Nothing else changes: the task's files, its Apps, its policies and its rubric are as before. `pale-run check` says which windows the screen has and which browser it found on the machine.

- **The App needs a page.** It is the App's own `gui/`, served by the public runtime's Web Host (`runtime/web/server.cjs`), which every App with pages on the project's `main` has.
- **With `tools: false` the policy still allows the operations.** The page acts with the agent's rights in Core, so `policies.json` must allow what the page does. The runner is what leaves the agent only the window: it is not given the App's tools, and a call of one is answered as a tool it does not have.

## What the agent has

Six tools. Each takes `window` (the App's id; it may be left out when there is one window) and answers with what the window shows afterwards.

| Tool | What it does | Arguments |
| :--- | :--- | :--- |
| `screen_look` | Lists what is in view | |
| `screen_click` | A click, or a double click | `element` or `x`, `y`; `count`: 2 |
| `screen_drag` | Press, move, let go | `from_element` or `from_x`, `from_y`; `to_element` or `to_x`, `to_y` |
| `screen_type` | Types where the cursor is | `text` |
| `screen_key` | One key: `Enter`, `Tab`, `Escape`, `Backspace`, `Delete`, `Space`, an arrow, `Home`, `End`, `PageUp`, `PageDown`, `Control+A` | `key` |
| `screen_scroll` | Turns the wheel by `dy` pixels, down when positive | `dy`; `element` or `x`, `y` |

What a window shows is a list of its elements in view, one line each, with the role, the name and the point of the middle. The screen is 1280 by 800.

```text
button "Compose" at 107,110
textbox "Search" = "" at 523,40
button "Dumbbell, level 2, row 1, column 3" at 412,236 [pressed]
alert "This record changed. Close this form and refresh before trying again." at 640,657
```

- **A place is an element's name or a point.** A name is matched whole, as the list gives it. With none or several of that name in view the call is refused and says so, and the agent gives `x` and `y`.
- **Only what a person could reach is listed.** An element out of view, hidden, or under a form that is open is not in the list.
- **A window is opened anew at the start of every session,** and shows the App as it then is. Inside a session a page does not learn by itself of what happened elsewhere (an event, a call through a tool). The page's own controls refresh it, and the App refuses a change made on what is no longer there; the window then shows the page's own message.
- **The screen shows the task's Apps and nothing else.** The browser finds no other machine.

## What the record has

| Where | What |
| :--- | :--- |
| `conversation.jsonl`, the call's result | `window`: the App. `caused`: the requests the call caused in the App, each as `audit_seq`, `tool`, `decision`, `status`, `state_changed`, its `arguments`, and for a change its `request_id` and the `object_id` of the record it made. `shot`: the picture's file |
| `screens/<session>-<seq>.png` | A picture of the window after each call, for a person who reads the run |
| The file `pale-run state` writes, `tool_calls` | The same `window` and `caused` on each screen call. Core's audit and receipts in `apps.<app>` have the same `request_id` |
| `infra.jsonl`, `screen_open` | What a page asked for when its window was opened for a session: the runner's doing, and no call's |
| `run.json`, `screen` | The windows, the Apps the agent had the window only of, and the browser |

A call that caused nothing (a look, a click that opened a form, typing) has `caused: []`. A request the App refused is listed with its status, for example `stale_version` with `decision: deny`. In a check, `call.caused` and `call.window` are on each of `run.calls("screen_drag")`.

**How a call is tied to its requests.** A page's requests reach the App through the Web Host, which names itself `pale-business-web` in Core's audit. The runner reads the App's audit before and after each screen call, and the Host's rows in between are that call's: nothing else reaches an App while a call of the agent is being run. `pale-run verify` checks that every request of a window in the audit belongs to exactly one screen call or one opening in the record, with the same tool and status.

## What it needs

- **A Chromium or Chrome on the machine.** One that Playwright installed (`npx playwright install chromium`, which an App's own browser tests use) or one on the PATH is found; `PALE_BROWSER=/path/to/chrome` names one. No package is installed for it.
- **In the world image:** `docker build -f docker/Dockerfile --build-arg SCREEN=1 -t pale-world .` puts Chromium in it.
- **A runtime with the Web Host.** The pinned one has it.

The browser is spoken to through a pipe and listens on no port, and a Web Host gives its page only to who holds the link it printed. An agent with a shell in the same container has the screen through these tools and no other way.

## Limits

- **The agent reads the window as a list of elements, not as a picture.** The picture is in the record. A page that draws on a canvas, with nothing named in it, cannot be read this way.
- **Conditions and reactions see a change made by hand as a call of its tool.** `only_if`, `unless` and `reactions` are met by a request a page made as by the agent's own call of that tool, with the same arguments. For a request that only read, Core keeps few of the arguments (its `id`), so a condition on other words of a read is not met by a page's read.
- **Run on:** Mail's page of the pinned runtime; a page of the tests' own for the drag, the double click, the keys and the wheel; and Tumblebar Gym of the public pull request #355 (a drag that merged two tiles, and one on a page gone stale after an event, each with its request).
