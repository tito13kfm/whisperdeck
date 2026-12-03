// Per-account state must not survive into the next account or the next
// transcript (issues #483, #484, #491). rack.js is browser-only, so these
// read the source, the same way kind_labels.test.js does.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const js = fs.readFileSync(path.join(__dirname, '..', 'static', 'rack.js'), 'utf8');
const body = (name) => js.match(new RegExp('function ' + name + '\\([^)]*\\) \\{([\\s\\S]*?)\\n\\}'))[1];

// Not per-account: navigation, login-screen chrome and device preferences.
// bankSearchController only aborts a request, it holds no data.
const KEEP = ['page', 'authMode', 'registrationMode', 'passwordMinLength',
  'bankSort', 'theme', 'phosphor', 'motion', 'bankSearchController'];

test('resetDeckState clears every S key that is not on the keep list', () => {
  const keys = [...js.match(/const S = \{([\s\S]*?)\n\};/)[1].matchAll(/^  (\w+):/gm)].map(m => m[1]);
  assert.ok(keys.length >= 40, 'S literal did not parse');
  const reset = body('resetDeckState');
  assert.deepEqual(keys.filter(k => !KEEP.includes(k) && !reset.includes('S.' + k + ' = ')), []);
});

test('resetDeckState clears the state that lives outside S', () => {
  const reset = body('resetDeckState');
  for (const s of ['delete S._assistantPrefill', 'S._searchJumpQuery = null',
    'selectMode = false', 'selectedSegments.clear()', 'providersLoadGen++']) {
    assert.ok(reset.includes(s), 'missing: ' + s);
  }
});

test('opening another transcript drops the ticked lines', () => {
  assert.ok(body('loadTranscriptDetail').includes(
    'if (prevId !== detailData.id) { selectMode = false; selectedSegments.clear(); }'));
});

test('the deck auto-correct toggle starts from the saved setting', () => {
  assert.ok(body('checkAuth').includes('S.autoCorrect = !!(body.settings && body.settings.auto_correct)'));
});
