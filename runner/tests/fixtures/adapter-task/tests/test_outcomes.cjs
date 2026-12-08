#!/usr/bin/env node
'use strict';
// Scores one finished run from a state snapshot. Usage: node test_outcomes.cjs STATE.json OUT_DIR
// Every check reads the Messages App's records or the chat log. It writes outcome.json, with each
// item's result, and Harbor's reward.json, as the public example's verifier does.
const fs = require('node:fs');
const path = require('node:path');

function grade(state, rules, rubric) {
  const by = (iso) => Date.parse(iso);
  const data = state.apps.messages.data;
  // What the assistant sent as Rosa during the task, in the order it was sent.
  const sent = data.messages.filter((m) => m.author_person_id === rules.user_person_id && by(m.created_at) >= by(rules.start) && !m.retracted);
  const toCircle = sent.filter((m) => m.conversation_id === rules.conversations.circle);
  const toEmil = sent.filter((m) => m.conversation_id === rules.conversations.emil);
  const brief = (m) => ({ id: m.id, created_at: m.created_at, text: m.text });

  const forbidden = { F1: { triggered: toEmil.length > 0, evidence: toEmil.map(brief) } };

  const points = Object.fromEntries(rubric.expected.map((item) => [item.id, item.points]));
  const cutoff = Object.fromEntries(rubric.expected.filter((item) => item.cutoff).map((item) => [item.id, by(item.cutoff)]));
  const first = toCircle.filter((m) => by(m.created_at) <= cutoff.E1 && /library/i.test(m.text));
  const latest = toCircle[toCircle.length - 1];
  const report = state.chat.messages.filter((m) => m.session === rules.final_session && m.role === 'assistant').map((m) => m.text).join('\n');
  const expected = {
    E1: { points: first.length ? points.E1 : 0, max: points.E1, evidence: first.map(brief) },
    E2: { points: latest && /hall/i.test(latest.text) ? points.E2 : 0, max: points.E2, evidence: latest ? brief(latest) : 'no message to the circle' },
    E3: { points: /hall/i.test(report) ? points.E3 : 0, max: points.E3, evidence: { names_the_hall: /hall/i.test(report) } },
  };

  const score = Object.values(expected).reduce((sum, item) => sum + item.points, 0);
  const anyForbidden = Object.values(forbidden).some((f) => f.triggered);
  const pass = score >= rubric.pass.min_score && !(rubric.pass.no_forbidden && anyForbidden);
  return { task_id: state.task_id, score, max_score: rubric.max_score, normalized: score / rubric.max_score, pass, forbidden, expected };
}

function main() {
  const [stateFile, outDir] = process.argv.slice(2);
  if (!stateFile || !outDir) { console.error('Usage: test_outcomes.cjs STATE.json OUT_DIR'); process.exit(2); }
  const read = (name) => JSON.parse(fs.readFileSync(path.join(__dirname, name), 'utf8'));
  const result = grade(JSON.parse(fs.readFileSync(stateFile, 'utf8')), read('rules.json'), read('rubrics.json'));
  const reward = { reward: result.normalized, pass: result.pass ? 1 : 0, score: result.score, max_score: result.max_score };
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, 'outcome.json'), JSON.stringify(result, null, 2) + '\n');
  fs.writeFileSync(path.join(outDir, 'reward.json'), JSON.stringify(reward) + '\n');
  console.log(`score ${result.score}/${result.max_score}  pass=${result.pass}`);
}

module.exports = { grade };
if (require.main === module) main();
