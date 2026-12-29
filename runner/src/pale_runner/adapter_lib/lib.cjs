// What a reference solution written for the public project's adapter asks of the adapter's library, given
// by this runner. Such a script takes one thing from `lib.cjs`, `withConns`, and through it calls the tools
// of the task's Apps and writes to the user in the chat, as the evaluated agent does:
//
//     const { withConns } = require(path.join(process.env.PALE_TASK_DIR || '/opt/pale-task', 'lib.cjs'));
//     await withConns('agent', 'reference', async (open) => {
//       const found = await (await open('mail')).call('mail.search', { query: '...' });
//       const { reply } = await (await open('chat')).call('chat.send', { text: '...' });
//     });
//
// Here every call goes to the runner that started the script (reference.py, ScriptAgent), over the socket it
// names in PALE_REFERENCE_SOCKET: the runner makes the call as the agent's, records it, and answers. The script
// is the package's own, unchanged; this file stands where the adapter's stands (PALE_TASK_DIR).
'use strict';
const net = require('node:net');
const readline = require('node:readline');

let socket = null;
let next = 0;
const waiting = new Map();

function connect() {
  if (socket) return socket;
  const where = process.env.PALE_REFERENCE_SOCKET;
  if (!where) throw new Error('this lib.cjs is the runner\'s stand-in for the adapter\'s, and is used by `pale-run` when it replays a reference (PALE_REFERENCE_SOCKET is not set)');
  socket = net.connect(where);
  const fail = (why) => { for (const one of waiting.values()) one.reject(new Error(`the runner ${why}`)); waiting.clear(); };
  socket.on('error', (error) => fail(`could not be reached (${error.message})`));
  socket.on('close', () => fail('closed the connection'));
  readline.createInterface({ input: socket }).on('line', (line) => {
    let answer;
    try { answer = JSON.parse(line); } catch (e) { return; }
    const one = waiting.get(answer.id);
    if (!one) return;
    waiting.delete(answer.id);
    if (answer.error) one.reject(new Error(answer.error)); else one.resolve(answer.result);
  });
  return socket;
}

function ask(app, name, args) {
  return new Promise((resolve, reject) => {
    const id = ++next;
    waiting.set(id, { resolve, reject });
    connect().write(JSON.stringify({ id, app, tool: name, arguments: args || {} }) + '\n');
  });
}

// Opens connections on demand and closes them all when fn returns, as the adapter's does.
async function withConns(role, clientName, fn) {
  if (role !== 'agent') throw new Error(`a reference solution has what the agent has: withConns('${role}', ...) is not given here`);
  const open = async (app) => ({ app, call: (name, args = {}) => ask(app, name, args), close: async () => {} });
  try {
    return await fn(open);
  } finally {
    if (socket) { socket.end(); socket = null; }
  }
}

module.exports = { withConns };
