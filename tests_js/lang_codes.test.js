// Issue #482: the language code used to be the first two letters of the
// language name, which sent "sp", "ge" and "ch" to the provider.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { LANGUAGES, langCode, langName } = require('../static/lang_codes.js');

const js = fs.readFileSync(path.join(__dirname, '..', 'static', 'rack.js'), 'utf8');

test('every language maps to its ISO 639-1 code', () => {
  assert.deepEqual(LANGUAGES.map(langCode), ['en', 'auto', 'es', 'fr', 'de', 'ja', 'zh']);
});

test('picker order is unchanged (S.langIdx and the bulk select are index based)', () => {
  assert.deepEqual(LANGUAGES, ['English', 'Auto-detect', 'Spanish', 'French', 'German', 'Japanese', 'Chinese']);
});

test('code to name is the exact reverse, unknown codes read as Auto-detect', () => {
  for (const name of LANGUAGES) assert.equal(langName(langCode(name)), name);
  assert.equal(langName('sp'), 'Auto-detect');
  assert.equal(langName(undefined), 'Auto-detect');
});

test('rack.js no longer derives a code from the first two letters', () => {
  assert.equal(/toLowerCase\(\)\.slice\(0, ?2\)/.test(js), false);
});
