// The one name-to-code map for the language pickers (issue #482). The code
// used to be the first two letters of the name, which sent "sp", "ge" and
// "ch". Key order is the picker order: S.langIdx and the bulk select index
// into LANGUAGES. Dependency-free so Node can test it
// (tests_js/lang_codes.test.js); esbuild inlines it into the bundle.
// The server maps the old wrong codes back (services/settings.py).
const LANG_CODES = {
  'English': 'en', 'Auto-detect': 'auto', 'Spanish': 'es', 'French': 'fr',
  'German': 'de', 'Japanese': 'ja', 'Chinese': 'zh',
};
const LANGUAGES = Object.keys(LANG_CODES);

function langCode(name) { return LANG_CODES[name] || 'auto'; }
function langName(code) { return LANGUAGES.find(n => LANG_CODES[n] === code) || 'Auto-detect'; }

module.exports = { LANGUAGES, langCode, langName };
