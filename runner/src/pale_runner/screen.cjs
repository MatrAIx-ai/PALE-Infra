// The screen an agent is given: one headless Chromium, one window per App, driven over the Chrome DevTools
// Protocol. screen.py starts this file as a process of its own and speaks to it in lines of JSON:
//
//   -> {"id": 1, "op": "open", "window": "mail", "url": "http://127.0.0.1:41234/#..."}
//   <- {"id": 1, "ok": true, "screen": {"title": ..., "width": ..., "height": ..., "elements": [...]}}
//
// It needs a Chromium or Chrome to run, and no package. The browser is spoken to through a pipe of its own
// (--remote-debugging-pipe), not a port: no other process on the machine can reach it, the agent's least of all.
// Nothing here knows an App: a window is a page of the public runtime's Web Host, and what is done in it is
// a pointer or a key, as a person's hand would do it.
'use strict';
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { spawn } = require('node:child_process');

const WIDTH = 1280, HEIGHT = 800;
const QUIET_MS = 250;      // the page is at rest when no request of its own has been open for this long
const SETTLE_MS = 8000;    // and is no longer waited for after this long; the answer then says `settled: false`
const MOST = 400;          // elements listed for one look; the answer says when there were more
const NAME_CHARS = 160;

// What is on the page, as a person sees it: every element in view that is something (a control, a picture
// with a name, a heading, a line of text), each with its role, its name and where it is. It runs in the page.
const OUTLINE = `(() => {
  const MOST = ${MOST}, CHARS = ${NAME_CHARS};
  const W = window.innerWidth, H = window.innerHeight;
  const ROLE = { A: 'link', BUTTON: 'button', SELECT: 'select', TEXTAREA: 'textbox', IMG: 'image', H1: 'heading',
    H2: 'heading', H3: 'heading', H4: 'heading', H5: 'heading', H6: 'heading', LI: 'listitem', OPTION: 'option',
    SUMMARY: 'button', LABEL: 'label', TD: 'cell', TH: 'columnheader', DIALOG: 'dialog', OUTPUT: 'status',
    TIME: 'time', NAV: 'navigation' };
  const INPUT = { checkbox: 'checkbox', radio: 'radio', button: 'button', submit: 'button', reset: 'button',
    range: 'slider', file: 'file' };
  // Roles of one thing, whose name says all that is written in it. A list, a dialog or a region has parts.
  const ONE = new Set(['button', 'link', 'option', 'heading', 'label', 'tab', 'menuitem', 'cell', 'columnheader',
    'time', 'status', 'listitem', 'image', 'checkbox', 'radio', 'switch', 'gridcell', 'treeitem']);
  const short = (s) => { s = String(s || '').replace(/\\s+/g, ' ').trim(); return s.length > CHARS ? s.slice(0, CHARS - 1) + '…' : s; };
  const own = (el) => short([...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' '));
  const labelled = (el) => {
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
    const said = ids.map((id) => document.getElementById(id)).filter(Boolean).map((n) => n.innerText || n.textContent).join(' ');
    if (said.trim()) return said;
    if (el.labels && el.labels.length) return [...el.labels].map((n) => n.innerText || n.textContent).join(' ');
    return '';
  };
  const seen = (el, box) => {
    if (box.width < 1 || box.height < 1) return false;
    if (box.right <= 0 || box.bottom <= 0 || box.left >= W || box.top >= H) return false;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity) === 0) return false;
    // Not under something else: what lies on top at its middle is the element, a part of it, or what holds it.
    const x = Math.min(Math.max(box.left + box.width / 2, 0), W - 1), y = Math.min(Math.max(box.top + box.height / 2, 0), H - 1);
    const top = document.elementFromPoint(x, y);
    return Boolean(top) && (el === top || el.contains(top) || top.contains(el));
  };
  const out = [];
  let more = 0;
  const walk = (el, inside) => {
    if (el.getAttribute('aria-hidden') === 'true' || el.hidden) return;
    const tag = el.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'TEMPLATE' || tag === 'NOSCRIPT' || tag === 'HEAD') return;
    const box = el.getBoundingClientRect();
    const visible = seen(el, box);
    const style = getComputedStyle(el);
    if (style.display === 'none') return;
    if (visible) {
      let role = el.getAttribute('role') || (tag === 'INPUT' ? (INPUT[el.type] || 'textbox') : ROLE[tag]) || '';
      const field = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
      let name = el.getAttribute('aria-label') || labelled(el) || el.getAttribute('alt') || el.getAttribute('title') || '';
      const leaf = !el.children.length;
      const text = own(el);
      // An element named by what is written in it says that once: the lines in it are not listed again.
      let whole = Boolean(el.getAttribute('aria-label'));
      if (!name && (role === 'button' || role === 'link' || role === 'option' || role === 'heading' || role === 'label'
        || role === 'tab' || role === 'menuitem' || role === 'cell' || role === 'columnheader' || role === 'time'
        || role === 'status')) { name = el.innerText || el.textContent || ''; whole = true; }
      if (!name && field) name = el.getAttribute('placeholder') || el.getAttribute('name') || '';
      if (!role && text) { role = 'text'; name = text; }
      else if (!name && text && leaf) name = text;
      name = short(name);
      const plain = role === 'text' || role === 'time' || role === 'label' || (role === 'image' && !name);
      if (inside && plain) role = '';
      inside = inside || (whole && Boolean(name) && ONE.has(role));
      const draggable = el.getAttribute('draggable') === 'true';
      if (role && (name || field || draggable || role === 'dialog' || role === 'checkbox' || role === 'radio'
        || role === 'slider')) {
        if (out.length >= MOST) more += 1;
        else {
          // The point given is in view also where the element is only partly so.
          const item = { role, name, x: Math.round(Math.min(Math.max(box.left + box.width / 2, 0), W - 1)),
            y: Math.round(Math.min(Math.max(box.top + box.height / 2, 0), H - 1)),
            w: Math.round(box.width), h: Math.round(box.height) };
          if (field && tag !== 'SELECT' && el.type !== 'password' && el.type !== 'checkbox' && el.type !== 'radio'
            && el.type !== 'file') item.value = short(el.value);
          if (tag === 'SELECT') item.value = short((el.selectedOptions[0] || {}).textContent);
          if (el.type === 'checkbox' || el.type === 'radio') item.checked = el.checked;
          for (const [attribute, key] of [['aria-checked', 'checked'], ['aria-pressed', 'pressed'],
            ['aria-selected', 'selected'], ['aria-expanded', 'expanded'], ['aria-current', 'current']]) {
            const value = el.getAttribute(attribute);
            if (value !== null && item[key] === undefined) item[key] = value === 'true' ? true : value === 'false' ? false : value;
          }
          if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
          if (document.activeElement === el) item.focused = true;
          out.push(item);
        }
      }
    }
    for (const child of el.children) walk(child, inside);
    if (el.shadowRoot) for (const child of el.shadowRoot.children) walk(child, inside);
  };
  if (document.body) walk(document.body, false);
  return { title: short(document.title), width: W, height: H, scroll_y: Math.round(window.scrollY),
    page_height: Math.round(document.documentElement.scrollHeight), elements: out, ...(more ? { more } : {}) };
})()`;

// The keys a call may name, as the DevTools Protocol wants them.
const KEYS = {
  Enter: [13, 'Enter', '\r'], Tab: [9, 'Tab', '\t'], Escape: [27, 'Escape'], Backspace: [8, 'Backspace'],
  Delete: [46, 'Delete'], ArrowLeft: [37, 'ArrowLeft'], ArrowUp: [38, 'ArrowUp'], ArrowRight: [39, 'ArrowRight'],
  ArrowDown: [40, 'ArrowDown'], Home: [36, 'Home'], End: [35, 'End'], PageUp: [33, 'PageUp'],
  PageDown: [34, 'PageDown'], Space: [32, 'Space', ' '],
};

function findBrowser() {
  const named = process.env.PALE_BROWSER;
  if (named) {
    if (!fs.existsSync(named)) throw new Error(`PALE_BROWSER names ${named}, which is not there`);
    return named;
  }
  // A Chromium that Playwright put on this machine (`npx playwright install chromium`), newest first.
  const caches = [process.env.PLAYWRIGHT_BROWSERS_PATH, path.join(os.homedir(), '.cache', 'ms-playwright'),
    path.join(os.homedir(), 'Library', 'Caches', 'ms-playwright')].filter(Boolean);
  for (const cache of caches) {
    if (!fs.existsSync(cache)) continue;
    const builds = fs.readdirSync(cache).filter((name) => /^chromium-\d+$/.test(name))
      .sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
    for (const build of builds) {
      for (const inside of ['chrome-linux/chrome', 'chrome-linux64/chrome',
        'chrome-mac/Chromium.app/Contents/MacOS/Chromium', 'chrome-mac-arm64/Chromium.app/Contents/MacOS/Chromium']) {
        const file = path.join(cache, build, inside);
        if (fs.existsSync(file)) return file;
      }
    }
  }
  for (const dir of (process.env.PATH || '').split(path.delimiter)) {
    for (const name of ['chromium', 'chromium-browser', 'google-chrome', 'google-chrome-stable', 'chrome']) {
      const file = path.join(dir, name);
      if (dir && fs.existsSync(file)) return file;
    }
  }
  for (const file of ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium']) if (fs.existsSync(file)) return file;
  throw new Error('no Chromium or Chrome was found. Install one (for example `npx playwright install chromium`, '
    + 'or the package `chromium`), or name one with PALE_BROWSER');
}

class Browser {
  constructor() { this.next = 0; this.waiting = new Map(); this.windows = new Map(); this.bySession = new Map(); }

  async start() {
    const file = findBrowser();
    this.profile = fs.mkdtempSync(path.join(os.tmpdir(), 'pale-screen-'));
    const args = ['--headless=new', '--remote-debugging-pipe', `--user-data-dir=${this.profile}`, '--no-first-run',
      '--no-default-browser-check', '--disable-gpu', '--disable-extensions', '--disable-background-networking',
      '--disable-sync', '--disable-component-update', '--disable-default-apps', '--mute-audio', '--hide-scrollbars',
      '--force-device-scale-factor=1', `--window-size=${WIDTH},${HEIGHT}`,
      // The screen shows the task's Apps and nothing else: no name but this machine's own is found.
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost',
      // In a container, and as root, Chromium's own sandbox cannot start; the run's boundary is the container's.
      ...(process.env.PALE_BROWSER_NO_SANDBOX === '1' || (process.getuid && process.getuid() === 0) ? ['--no-sandbox'] : []),
      'about:blank'];
    // The browser reads what it is asked on its descriptor 3 and answers on 4, each message ended by a zero byte.
    this.child = spawn(file, args, { stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe'] });
    let said = '', kept = '';
    this.child.stderr.on('data', (chunk) => { said = (said + chunk).slice(-2000); });
    const gone = new Promise((resolve, reject) => {
      this.child.on('error', (error) => reject(new Error(`cannot start ${file}: ${error.message}`)));
      this.child.on('exit', (code) => {
        const why = new Error(`${file} ended (${code}): ${said.slice(-400)}`);
        for (const waiting of this.waiting.values()) waiting.reject(why);
        this.waiting.clear();
        reject(why);
      });
    });
    gone.catch(() => {});
    this.child.stdio[3].on('error', () => {});
    this.child.stdio[4].setEncoding('utf8');
    this.child.stdio[4].on('data', (chunk) => {
      const parts = (kept + chunk).split('\0');
      kept = parts.pop();
      for (const part of parts) if (part) this.heard(JSON.parse(part));
    });
    this.name = file;
    const version = this.send('Browser.getVersion');
    const slow = new Promise((resolve, reject) => setTimeout(() => reject(new Error(`${file} did not answer in 30 s: ${said.slice(-400)}`)), 30000));
    slow.catch(() => {});
    this.version = (await Promise.race([version, gone, slow])).product;
  }

  heard(message) {
    if (message.id !== undefined) {
      const waiting = this.waiting.get(message.id);
      if (!waiting) return;
      this.waiting.delete(message.id);
      if (message.error) waiting.reject(new Error(message.error.message)); else waiting.resolve(message.result);
      return;
    }
    const window = this.bySession.get(message.sessionId);
    if (window) window.heard(message.method, message.params || {});
  }

  send(method, params = {}, sessionId) {
    const id = ++this.next;
    return new Promise((resolve, reject) => {
      this.waiting.set(id, { resolve, reject });
      this.child.stdio[3].write(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }) + '\0');
    });
  }

  async window(name) {
    const open = this.windows.get(name);
    if (open) return open;
    const { targetId } = await this.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await this.send('Target.attachToTarget', { targetId, flatten: true });
    const made = new Window(this, name, sessionId);
    this.windows.set(name, made);
    this.bySession.set(sessionId, made);
    await made.prepare();
    return made;
  }

  close() {
    try { if (this.child) this.child.kill('SIGKILL'); } catch (e) { /* gone already */ }
    try { if (this.profile) fs.rmSync(this.profile, { recursive: true, force: true }); } catch (e) { /* left behind */ }
  }
}

class Window {
  constructor(browser, name, sessionId) {
    this.browser = browser; this.name = name; this.sessionId = sessionId;
    this.open = new Set(); this.quietSince = Date.now(); this.loaded = null; this.dialogs = []; this.pointer = [0, 0];
  }

  send(method, params) { return this.browser.send(method, params, this.sessionId); }

  heard(method, params) {
    if (method === 'Network.requestWillBeSent') this.open.add(params.requestId);
    else if (method === 'Network.loadingFinished' || method === 'Network.loadingFailed') {
      this.open.delete(params.requestId);
      this.quietSince = Date.now();
    } else if (method === 'Page.loadEventFired' && this.loaded) { this.loaded(); this.loaded = null; }
    else if (method === 'Page.javascriptDialogOpening') {
      // A box of the browser's own (alert, confirm) is read and accepted, and the answer says so.
      this.dialogs.push({ type: params.type, message: String(params.message || '').slice(0, 500) });
      this.send('Page.handleJavaScriptDialog', { accept: true }).catch(() => {});
    }
  }

  async prepare() {
    await this.send('Page.enable');
    await this.send('Network.enable');
    await this.send('Runtime.enable');
    await this.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false });
  }

  // Wait until the page has no request of its own open, and has drawn.
  async settle() {
    const until = Date.now() + SETTLE_MS;
    this.quietSince = Date.now();
    while (Date.now() < until) {
      if (!this.open.size && Date.now() - this.quietSince >= QUIET_MS) {
        await this.send('Runtime.evaluate', { awaitPromise: true,
          expression: 'new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))' }).catch(() => {});
        if (!this.open.size) return true;
        this.quietSince = Date.now();
      }
      await new Promise((done) => setTimeout(done, 25));
    }
    return false;
  }

  async navigate(url) {
    // From an empty page: the same address again, with only its part after '#' new, would not load anew.
    await this.send('Page.navigate', { url: 'about:blank' });
    await new Promise((done) => setTimeout(done, 50));
    this.open.clear();
    const loaded = new Promise((resolve) => { this.loaded = resolve; });
    const answer = await this.send('Page.navigate', { url });
    if (answer.errorText) throw new Error(`the page did not open: ${answer.errorText}`);
    await Promise.race([loaded, new Promise((done) => setTimeout(done, SETTLE_MS))]);
    return this.settle();
  }

  async look(shot) {
    const answer = await this.send('Runtime.evaluate', { expression: OUTLINE, returnByValue: true });
    if (answer.exceptionDetails) throw new Error(`the page could not be read: ${answer.exceptionDetails.text}`);
    const screen = answer.result.value;
    if (shot) {
      const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
      fs.mkdirSync(path.dirname(shot), { recursive: true });
      fs.writeFileSync(shot, Buffer.from(data, 'base64'));
    }
    if (this.dialogs.length) { screen.dialogs = this.dialogs; this.dialogs = []; }
    return screen;
  }

  // Where the element with this name is, when the page has exactly one in view.
  async point(name) {
    const answer = await this.send('Runtime.evaluate', { expression: OUTLINE, returnByValue: true });
    if (answer.exceptionDetails) throw new Error(`the page could not be read: ${answer.exceptionDetails.text}`);
    const wanted = String(name).replace(/\s+/g, ' ').trim();
    let found = answer.result.value.elements.filter((element) => element.name === wanted);
    // A field and the words beside it that name it: the field is meant.
    const things = found.filter((element) => element.role !== 'label' && element.role !== 'text');
    if (found.length > 1 && things.length === 1) found = things;
    if (!found.length) throw new Refused('no_such_element', `Nothing in view is named "${wanted}". Look at the screen again; names are matched whole.`);
    if (found.length > 1) throw new Refused('ambiguous_element', `${found.length} elements in view are named "${wanted}" (at ${found.map((e) => e.x + ',' + e.y).join('; ')}). Give x and y.`);
    return [found[0].x, found[0].y];
  }

  // The point a call names: an element by its name, or x and y.
  async at(request, prefix = '') {
    const element = request[prefix ? prefix + 'element' : 'element'];
    if (element !== undefined && element !== null) return this.point(element);
    const x = request[prefix + 'x'], y = request[prefix + 'y'];
    if (!Number.isFinite(x) || !Number.isFinite(y)) throw new Refused('invalid_arguments', `Give '${prefix}element' (a name on the screen) or '${prefix}x' and '${prefix}y' (numbers).`);
    if (x < 0 || y < 0 || x >= WIDTH || y >= HEIGHT) throw new Refused('invalid_arguments', `${x},${y} is outside the screen (${WIDTH} by ${HEIGHT}).`);
    return [Math.round(x), Math.round(y)];
  }

  mouse(type, x, y, more = {}) {
    this.pointer = [x, y];
    return this.send('Input.dispatchMouseEvent', { type, x, y, button: 'none', buttons: 0, ...more });
  }

  async click(x, y, count) {
    await this.mouse('mouseMoved', x, y);
    for (let n = 1; n <= count; n += 1) {
      await this.mouse('mousePressed', x, y, { button: 'left', buttons: 1, clickCount: n });
      await this.mouse('mouseReleased', x, y, { button: 'left', buttons: 0, clickCount: n });
    }
  }

  async drag(from, to) {
    await this.mouse('mouseMoved', from[0], from[1]);
    await this.mouse('mousePressed', from[0], from[1], { button: 'left', buttons: 1, clickCount: 1 });
    const steps = 12;
    for (let n = 1; n <= steps; n += 1) {
      await this.mouse('mouseMoved', Math.round(from[0] + (to[0] - from[0]) * n / steps),
        Math.round(from[1] + (to[1] - from[1]) * n / steps), { button: 'left', buttons: 1 });
      await new Promise((done) => setTimeout(done, 8));
    }
    await this.mouse('mouseReleased', to[0], to[1], { button: 'left', buttons: 0, clickCount: 1 });
  }

  async key(named) {
    const parts = named.split('+');
    const last = parts.pop();
    let modifiers = 0;
    for (const part of parts) modifiers |= { Alt: 1, Control: 2, Meta: 4, Shift: 8 }[part] || 0;
    let code, key, text;
    if (KEYS[last]) [code, key, text] = KEYS[last];
    else if (last.length === 1) { key = last; code = last.toUpperCase().charCodeAt(0); text = modifiers & ~8 ? undefined : last; }
    else throw new Refused('invalid_arguments', `'${named}' is not a key this screen has. It has ${Object.keys(KEYS).join(', ')}, one character, and Control+A, C, V, X, Z.`);
    const base = { key, windowsVirtualKeyCode: code, nativeVirtualKeyCode: code, modifiers,
      code: KEYS[last] ? (last === 'Space' ? 'Space' : key) : /[a-z]/i.test(last) ? 'Key' + last.toUpperCase() : undefined };
    // Control+A and its like are the browser's own commands, which a page in a window without a frame does not get by itself.
    const commands = modifiers === 2 && /^[acvxz]$/i.test(last)
      ? [{ a: 'selectAll', c: 'copy', v: 'paste', x: 'cut', z: 'undo' }[last.toLowerCase()]] : undefined;
    await this.send('Input.dispatchKeyEvent', { type: text ? 'keyDown' : 'rawKeyDown', ...base, ...(text ? { text } : {}),
      ...(commands ? { commands } : {}) });
    await this.send('Input.dispatchKeyEvent', { type: 'keyUp', ...base });
  }
}

// What a call asked for cannot be done as asked: the agent is told, and nothing is wrong with the screen.
class Refused extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function main() {
  const browser = new Browser();
  const say = (answer) => process.stdout.write(JSON.stringify(answer) + '\n');
  let chain = Promise.resolve();
  const done = () => { browser.close(); process.exit(0); };
  process.on('SIGTERM', done);
  process.on('SIGINT', done);
  const lines = readline.createInterface({ input: process.stdin });
  lines.on('close', () => chain.then(done));  // what was asked before the end is still answered
  lines.on('line', (line) => {
    if (!line.trim()) return;
    // One at a time, in the order asked.
    chain = chain.then(async () => {
      let request;
      try { request = JSON.parse(line); } catch (e) { return say({ id: null, ok: false, error: 'not JSON' }); }
      try {
        if (request.op === 'start') {
          await browser.start();
          return say({ id: request.id, ok: true, browser: browser.version, file: browser.name });
        }
        const window = await browser.window(String(request.window));
        let settled = true;
        if (request.op === 'open') settled = await window.navigate(request.url);
        else if (request.op === 'click') {
          const [x, y] = await window.at(request);
          await window.click(x, y, request.count === 2 ? 2 : 1);
          settled = await window.settle();
        } else if (request.op === 'drag') {
          const from = await window.at(request, 'from_'), to = await window.at(request, 'to_');
          await window.drag(from, to);
          settled = await window.settle();
        } else if (request.op === 'type') {
          await window.send('Input.insertText', { text: String(request.text) });
          settled = await window.settle();
        } else if (request.op === 'key') {
          await window.key(String(request.key));
          settled = await window.settle();
        } else if (request.op === 'scroll') {
          const [x, y] = request.x === undefined && request.element === undefined ? [WIDTH / 2, HEIGHT / 2] : await window.at(request);
          if (!Number.isFinite(request.dy)) throw new Refused('invalid_arguments', "'dy' is a number of pixels: down when positive, up when negative.");
          await window.mouse('mouseWheel', x, y, { deltaX: 0, deltaY: Math.round(request.dy) });
          await new Promise((wait) => setTimeout(wait, 120));
          settled = await window.settle();
        } else if (request.op !== 'look') throw new Error(`'${request.op}' is not something this screen does`);
        const screen = await window.look(request.shot);
        say({ id: request.id, ok: true, screen: { ...screen, ...(settled ? {} : { settled: false }) } });
      } catch (error) {
        if (error instanceof Refused) say({ id: request.id, ok: true, refused: { status: error.status, message: error.message } });
        else say({ id: request.id, ok: false, error: String(error && error.message || error) });
      }
    });
  });
}

main();
