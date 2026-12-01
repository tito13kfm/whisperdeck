// DESIGN.md sets 11px as the floor for any text in the interface. Most sizes
// live in inline styles inside rack.js, so the check reads the sources.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

for (const file of ['rack.js', 'rack.css', 'index.html']) {
  test(`no font-size below 11px in ${file}`, () => {
    const src = fs.readFileSync(path.join(__dirname, '..', 'static', file), 'utf8');
    const small = [...src.matchAll(/font-size:\s*([\d.]+)px/g)].filter(m => parseFloat(m[1]) < 11).map(m => m[0]);
    assert.deepStrictEqual(small, []);
  });
}
