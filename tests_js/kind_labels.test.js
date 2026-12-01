// Every job kind the backend can queue needs a readable Queue label. A kind
// missing from KIND_LABELS falls back to its raw identifier, which is how
// "classify_pipeline" ended up on screen, cut off by the VFD window.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const py = fs.readFileSync(path.join(__dirname, '..', 'services', 'llm_jobs.py'), 'utf8');
const js = fs.readFileSync(path.join(__dirname, '..', 'static', 'rack.js'), 'utf8');
const kinds = [...py.match(/VALID_KINDS = \(([\s\S]*?)\n\)/)[1].matchAll(/"(\w+)"/g)].map(m => m[1]);
const labels = new Function('return ' + js.match(/const KIND_LABELS = (\{[\s\S]*?\n\});/)[1])();

test('every backend job kind has a Queue label', () => {
  assert.ok(kinds.length >= 10, 'VALID_KINDS did not parse');
  assert.deepStrictEqual(kinds.filter(k => !labels[k]), []);
});

test('Queue labels fit the VFD window', () => {
  // 104px window, 11px Share Tech Mono: 13 characters is the most that fits
  assert.deepStrictEqual(Object.values(labels).filter(l => l.length > 13), []);
});
