"""A screen for the agent: the pages of the task's Apps, seen and worked by
pointer and keys.

Some tasks are about doing a thing by hand in an App's own page: a drag on a
board, a form filled in a window. For those a task says in its timeline which
Apps have a window on the agent's screen:

    screen: tumblebar                 # one App, or a list of them

    screen:
      - app: tumblebar
        tools: false                  # the agent has the window and not the App's own tools

The agent is then given six tools: `screen_look`, `screen_click`,
`screen_drag`, `screen_type`, `screen_key` and `screen_scroll`. Every one
answers with what the window shows afterwards: its elements in view, each with
its role, its name and the point of its middle. A picture of the window after
each call is kept in the record (`screens/`), for a person who reads the run.

What is behind it. The page is the App's own, served by the public runtime's
Web Host (`runtime/web/server.cjs`), one process for each App of the screen,
on this run's state. The browser is one headless Chromium that this module
drives through `screen.cjs`. Whatever is done in the page reaches the App as
a request of the Host, which Core checks and audits like any call; the Host
names itself `pale-business-web` there. Before and after each screen call the
runner reads the App's audit, and the rows the Host added in between are what
that call caused. They are written with the call's result in the record
(`caused`: the audit's seq, the tool, Core's decision, the status, and the
`request_id` where the request had one, and its arguments), and `pale-run
state` gives them to a task's verifier. A request the App took is also what
the timeline's conditions and reactions see, as a call of that tool by the
agent: what follows from a change is the same whether it was made by hand or
through a tool. Nothing else reaches an App while a call of the agent is
being run, so the rows are that call's and no other's.

With `tools: false` the agent is not given the App's tools and a call of one
is answered as a tool it does not have. The App's policy still has to allow
the operations the page makes: the Host acts with the agent's rights, and
this runner, not the policy, is what leaves the agent only the window.

A window is opened anew at the start of every session, as a person opens it:
it shows the App as it then is. Inside a session a page does not learn by
itself of what happened elsewhere (an event, a call through a tool); the
page's own controls refresh it, and the App refuses a change made on what is
no longer there.

Needs: a Chromium or Chrome on the machine (`PALE_BROWSER` names one;
otherwise one that Playwright installed, or one on the PATH, is found). The
browser is spoken to through a pipe and listens on no port, and a Web Host
gives its page only to who has the link it printed, so neither can be reached
by another process: an agent that has a shell in the same container has the
screen through these tools and no other way.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from pale_runner.world import World, WorldError

KEY = "screen"
CLIENT = "pale-business-web"  # how the Web Host names itself to Core, in every audit row of a request it made
DRIVER = Path(__file__).with_name("screen.cjs")
HOST = ("runtime", "web", "server.cjs")
SHOTS = "screens"  # the folder of the record that holds a picture of the window after each call
START_SECONDS = 45.0
CALL_SECONDS = 40.0
BROWSER_ENV = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "PALE_BROWSER", "PALE_BROWSER_NO_SANDBOX",
               "PLAYWRIGHT_BROWSERS_PATH", "FONTCONFIG_PATH", "XDG_CACHE_HOME", "XDG_CONFIG_HOME")
OPENED = "screen_open"  # in infra.jsonl: a window opened at the start of a session, and what its page asked for

LOOK, CLICK, DRAG, TYPE, PRESS, SCROLL = ("screen_look", "screen_click", "screen_drag", "screen_type",
                                          "screen_key", "screen_scroll")
_OPS = {LOOK: "look", CLICK: "click", DRAG: "drag", TYPE: "type", PRESS: "key", SCROLL: "scroll"}
_POINT = {"element": {"type": "string", "description": "The name of an element on the screen, whole, as screen_look "
                                                       "lists it. Use this or x and y."},
          "x": {"type": "number"}, "y": {"type": "number"}}
_ANSWER = "Answers with what the window shows afterwards."


def definitions(windows: Sequence[str]) -> List[Dict[str, Any]]:
    """The six screen tools, for a screen with these windows."""
    which = {"window": {"type": "string", "enum": list(windows),
                        "description": "Which window." + ("" if len(windows) > 1 else " There is one; it may be left out.")}}
    need = ["window"] if len(windows) > 1 else []
    shows = ", ".join(windows)

    def tool(name: str, description: str, properties: Dict[str, Any], required: Sequence[str] = ()) -> Dict[str, Any]:
        return {"name": name, "description": description,
                "inputSchema": {"type": "object", "properties": {**which, **properties}, "required": need + list(required)},
                "read_only": None, "app": None}

    return [
        tool(LOOK, f"Look at your screen. It has a window for: {shows}. Lists what is in view in a window: each "
                   "element's role, its name, and the x,y of its middle (the screen is 1280 by 800).", {}),
        tool(CLICK, "Click in a window, on an element by its name or at x,y. 'count': 2 is a double click. " + _ANSWER,
             {**_POINT, "count": {"type": "integer", "enum": [1, 2]}}),
        tool(DRAG, "Press at one place in a window, move, and let go at another. Each place is an element by its "
                   "name or x,y. " + _ANSWER,
             {"from_element": {"type": "string"}, "from_x": {"type": "number"}, "from_y": {"type": "number"},
              "to_element": {"type": "string"}, "to_x": {"type": "number"}, "to_y": {"type": "number"}}),
        tool(TYPE, "Type text where the cursor is in a window (click a field first). " + _ANSWER,
             {"text": {"type": "string"}}, ["text"]),
        tool(PRESS, "Press a key in a window: Enter, Tab, Escape, Backspace, Delete, Space, an arrow (ArrowDown), "
                    "Home, End, PageUp, PageDown, or Control+A. " + _ANSWER, {"key": {"type": "string"}}, ["key"]),
        tool(SCROLL, "Turn the wheel in a window by 'dy' pixels (down when positive), over an element or x,y, or "
                     "over its middle. " + _ANSWER, {**_POINT, "dy": {"type": "number"}}, ["dy"]),
    ]


@dataclass(frozen=True)
class Window:
    app: str
    tools: bool = True  # whether the agent also has the App's own tools


@dataclass(frozen=True)
class ScreenRules:
    windows: Tuple[Window, ...]

    @property
    def apps(self) -> List[str]:
        return [window.app for window in self.windows]

    @property
    def without_tools(self) -> List[str]:
        """The Apps the agent reaches through their window only."""
        return [window.app for window in self.windows if not window.tools]


def read_screen(raw: Any, apps: Sequence[str], where: str, problems: List[str]) -> Optional[ScreenRules]:
    """`screen` of the timeline: an App, a list of Apps, or a list of
    `{app, tools}`."""
    if raw is None:
        return None
    listed = raw if isinstance(raw, list) else [raw]
    windows: List[Window] = []
    for index, item in enumerate(listed):
        at = f"{where}: '{KEY}'" + (f"[{index}]" if isinstance(raw, list) else "")
        if isinstance(item, str):
            item = {"app": item}
        if not isinstance(item, dict) or not isinstance(item.get("app"), str):
            problems.append(f"{at}: an App's id, or a mapping with 'app' (and 'tools': false where the agent has "
                            "the window only)")
            continue
        unknown = sorted(set(item) - {"app", "tools"})
        if unknown:
            problems.append(f"{at}: unknown keys {unknown}")
        if item["app"] not in apps:
            problems.append(f"{at}: App '{item['app']}' is not an App of the task")
            continue
        if item["app"] in [window.app for window in windows]:
            problems.append(f"{at}: App '{item['app']}' has a window already")
            continue
        if not isinstance(item.get("tools", True), bool):
            problems.append(f"{at}: 'tools' is true or false")
            continue
        windows.append(Window(app=item["app"], tools=item.get("tools", True)))
    if not windows and not problems:
        problems.append(f"{where}: '{KEY}' names no App")
    return ScreenRules(windows=tuple(windows)) if windows else None


def _line(element: Dict[str, Any]) -> str:
    """One element as the agent reads it: `button "Send" at 640,412 [disabled]`."""
    said = element["role"] + (f' "{element["name"]}"' if element.get("name") else "")
    if "value" in element:
        said += f' = "{element["value"]}"'
    said += f' at {element["x"]},{element["y"]}'
    marks = [key if value is True else f"not {key}" if value is False else f"{key}: {value}"
             for key, value in element.items()
             if key in ("checked", "pressed", "selected", "expanded", "current", "disabled", "focused")
             and not (value is False and key in ("disabled", "focused"))]
    return said + (f" [{', '.join(marks)}]" if marks else "")


def shown(window: str, screen: Dict[str, Any]) -> Dict[str, Any]:
    """What a call answers with: the window after it."""
    out: Dict[str, Any] = {"status": "ok", "window": window, "title": screen.get("title", ""),
                           "elements": [_line(element) for element in screen.get("elements") or []]}
    if screen.get("page_height", 0) > screen.get("height", 0) + 1:
        out["scrolled"] = f"{screen.get('scroll_y', 0)} of {screen['page_height'] - screen['height']} pixels down"
    if screen.get("more"):
        out["more"] = f"{screen['more']} more elements in view are not listed"
    if screen.get("dialogs"):
        out["dialogs"] = screen["dialogs"]  # a box of the browser's own that came up, read and accepted
    if screen.get("settled") is False:
        out["note"] = "The page was still loading when this was read. Look again."
    return out


def caused(before: int, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The requests the Web Host made since the App's audit had `before` rows.
    The audit keeps a few of a request's arguments (its `id`, the fields a
    patch changes); for a change, Core's receipt of the request has them all."""
    out = []
    receipts = snapshot.get("receipts") if isinstance(snapshot.get("receipts"), dict) else {}
    for row in (snapshot.get("audit") or [])[before:]:
        if row.get("client_name") != CLIENT:
            continue
        given = row.get("input") if isinstance(row.get("input"), dict) else {}
        request, made = given.get("request_id"), (row.get("result") or {}).get("object_id")
        out.append({"audit_seq": row.get("seq"), "tool": row.get("tool"), "decision": row.get("decision"),
                    "status": (row.get("result") or {}).get("status"), "state_changed": bool(row.get("state_changed")),
                    **({"request_id": request} if isinstance(request, str) else {}),
                    # What the page asked with, as Core's audit keeps it, and the record the request made.
                    "arguments": {key: value for key, value in {**given, **_asked(receipts, request)}.items()
                                  if key not in ("request_id", "expected_version")},
                    **({"object_id": made} if isinstance(made, str) else {})})
    return out


def _asked(receipts: Dict[str, Any], request: Any) -> Dict[str, Any]:
    """A change's arguments, from Core's receipt of it: its fingerprint is the tool and what it was called with."""
    kept = receipts.get(f"request:{request}") if isinstance(request, str) else None
    try:
        args = json.loads(kept["fingerprint"])["args"] if isinstance(kept, dict) else None
    except (KeyError, TypeError, ValueError):
        args = None
    return args if isinstance(args, dict) else {}


class _Lines:
    """A child process answered line by line, each answer waited for no longer than said."""

    def __init__(self, argv: Sequence[str], cwd: Optional[str], name: str, stdin: bool,
                 env: Optional[Dict[str, str]] = None) -> None:
        self.name = name
        self._errors: List[str] = []
        self._heard: "queue.Queue[Optional[str]]" = queue.Queue()
        try:
            self.child = subprocess.Popen(list(argv), cwd=cwd, text=True, encoding="utf-8", bufsize=1,
                                          stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        except OSError as exc:
            raise WorldError(f"{name}: cannot start {argv[0]!r} ({exc})") from exc
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read(self) -> None:
        assert self.child.stdout is not None
        for line in self.child.stdout:
            self._heard.put(line.rstrip("\n"))
        self._heard.put(None)

    def _read_errors(self) -> None:
        assert self.child.stderr is not None
        for line in self.child.stderr:
            self._errors = (self._errors + [line.rstrip("\n")])[-20:]

    def line(self, seconds: float) -> str:
        try:
            heard = self._heard.get(timeout=seconds)
        except queue.Empty:
            raise WorldError(f"{self.name}: no answer in {seconds:g} s") from None
        if heard is None:
            raise WorldError(f"{self.name}: ended ({self.child.poll()}): {' | '.join(self._errors[-3:])}")
        return heard

    def close(self) -> None:
        try:
            if self.child.stdin:
                self.child.stdin.close()
        except OSError:
            pass
        try:
            self.child.terminate()
            self.child.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.child.kill()


def find_browser(node: str) -> str:
    """The browser a screen would run on this machine, as it names itself.
    WorldError says what is missing."""
    env = {key: value for key, value in os.environ.items() if key in BROWSER_ENV}
    driver = _Lines([node, str(DRIVER)], cwd=None, name="screen", stdin=True, env=env)
    try:
        assert driver.child.stdin is not None
        driver.child.stdin.write(json.dumps({"id": 1, "op": "start"}) + "\n")
        driver.child.stdin.flush()
        answer = json.loads(driver.line(START_SECONDS))
    finally:
        driver.close()
    if not answer.get("ok"):
        raise WorldError(f"screen: {answer.get('error')}")
    return str(answer.get("browser"))


class Screen:
    """The agent's screen for one run."""

    def __init__(self, world: World, rules: ScreenRules, run_dir: Any,
                 log: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self.world = world
        self.rules = rules
        self.run_dir = Path(run_dir)
        self._log = log or (lambda entry: None)
        self._hosts: Dict[str, _Lines] = {}
        self._links: Dict[str, str] = {}
        self._driver: Optional[_Lines] = None
        self._asked = 0
        self.browser = ""
        self.definitions = definitions(rules.apps)
        self.names = {definition["name"] for definition in self.definitions}

    # -- starting and stopping ---------------------------------------------

    def start(self) -> None:
        """Start a Web Host for each window's App, and the browser. The Apps'
        state is there by now: a Host never makes or resets it."""
        host = self.world.runtime_root.joinpath(*HOST)
        if not host.exists():
            raise WorldError(f"the runtime at {self.world.runtime_root} has no Web Host ({'/'.join(HOST)}), which the "
                             f"task's `{KEY}` needs")
        try:
            for app in self.rules.apps:
                process = _Lines([self.world.node, str(host), "--app", app, "--run", self.world.run_id,
                                  "--state-dir", str(self.world.state_dir), "--registry", str(self.world.registry)],
                                 cwd=str(self.world.runtime_root), name=f"{app}/web", stdin=False)
                self._hosts[app] = process
                said = process.line(START_SECONDS)
                if not said.startswith("Open http://127.0.0.1:"):
                    raise WorldError(f"{app}/web: the Web Host said {said!r}, not where its page is")
                self._links[app] = said.split(" ", 1)[1].strip()
            # The browser is given none of this process's environment but what a browser needs: no key reaches it.
            env = {key: value for key, value in os.environ.items() if key in BROWSER_ENV}
            self._driver = _Lines([self.world.node, str(DRIVER)], cwd=None, name="screen", stdin=True, env=env)
            self.browser = self._ask({"op": "start"}, START_SECONDS).get("browser", "")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for process in [self._driver, *self._hosts.values()]:
            if process is not None:
                process.close()
        self._driver, self._hosts = None, {}

    def _ask(self, request: Dict[str, Any], seconds: float = CALL_SECONDS) -> Dict[str, Any]:
        if self._driver is None or self._driver.child.stdin is None:
            raise WorldError("the screen is not started")
        self._asked += 1
        try:
            self._driver.child.stdin.write(json.dumps({"id": self._asked, **request}) + "\n")
            self._driver.child.stdin.flush()
        except OSError as exc:
            raise WorldError(f"screen: the browser's driver is gone ({exc})") from exc
        while True:
            answer = json.loads(self._driver.line(seconds))
            if answer.get("id") == self._asked:
                break
        if not answer.get("ok"):
            raise WorldError(f"screen: {answer.get('error')}")
        return answer

    def _rows(self, app: str) -> int:
        """How many rows the App's audit has."""
        return len(self.world.snapshot(app)["snapshot"].get("audit") or [])

    # -- a session ----------------------------------------------------------

    def open(self, session: str) -> None:
        """Open every window anew, as it is when the session starts. What the
        pages ask the Apps for while loading is the runner's doing and no
        call's, and is logged as such."""
        for app in self.rules.apps:
            before = self._rows(app)
            self._ask({"op": "open", "window": app, "url": self._links[app]})
            self._log({"operation": OPENED, "app": app, "for_session": session,
                       "caused": caused(before, self.world.snapshot(app)["snapshot"])})

    def call(self, tool: str, arguments: Dict[str, Any], session: str, seq: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Run one screen call. Returns what the agent is shown, and what the
        record keeps beside it: the window, the requests the call caused in
        the App, and the picture's file."""
        windows = self.rules.apps
        window = arguments.get("window", windows[0] if len(windows) == 1 else None)
        if window not in windows:
            return ({"status": "invalid_arguments",
                     "message": f"'window' is one of: {', '.join(windows)}."}, {})
        if tool == TYPE and not isinstance(arguments.get("text"), str):
            return {"status": "invalid_arguments", "message": "screen_type needs 'text'."}, {"window": window}
        if tool == PRESS and not isinstance(arguments.get("key"), str):
            return {"status": "invalid_arguments", "message": "screen_key needs 'key'."}, {"window": window}
        shot = f"{SHOTS}/{session}-{seq:04d}.png"
        before = self._rows(window)
        answer = self._ask({**{key: value for key, value in arguments.items() if key != "window"},
                            "op": _OPS[tool], "window": window, "shot": str(self.run_dir / shot)})
        made = caused(before, self.world.snapshot(window)["snapshot"])
        if "refused" in answer:
            return dict(answer["refused"]), {"window": window, "caused": made}
        return shown(window, answer["screen"]), {"window": window, "caused": made, "shot": shot}
