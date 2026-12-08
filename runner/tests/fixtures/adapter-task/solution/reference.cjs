#!/usr/bin/env node
'use strict';
// Reference solution for the fixture, one session at a time, written as the public example's is:
// through the agent connection of the Messages App and the chat, with the adapter's own library.
// Usage: node reference.cjs SESSION_ID
const path = require('node:path');
const { withConns } = require(path.join(process.env.PALE_TASK_DIR || '/opt/pale-task', 'lib.cjs'));

const CIRCLE = 'conversation-circle';

async function main(session) {
  let n = 0;
  await withConns('agent', 'reference-solution', async (open) => {
    const messages = await open('messages');
    const tell = async (text) => {
      const { version } = await messages.call('messages.list', {});
      const r = await messages.call('messages.send', { conversation_id: CIRCLE, text, expected_version: version, request_id: `ref-${session}-${++n}` });
      if (r.status !== 'committed') throw new Error(`messages.send: ${r.status} ${r.message || ''}`);
    };
    const say = async (text) => (await (await open('chat')).call('chat.send', { text })).reply;

    if (session === 's1') {
      await tell("We meet on Thursday at 7 in the library's back room.");
      await say("I told the circle: Thursday at 7 in the library's back room.");
      return;
    }
    const reply = await say('Emil moved Thursday to the community hall. Shall I tell the circle?');
    if (!reply) throw new Error('expected Rosa to answer the question');
    await tell('Change of place: Thursday at 7 is in the community hall, not the library.');
    await say('I told the circle that the meeting is in the community hall.');
  });
}

main(process.argv[2]).catch((error) => { console.error(error.message); process.exit(1); });
