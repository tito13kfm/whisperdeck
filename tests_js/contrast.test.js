// Every text token must reach WCAG AA (4.5:1) on every chassis surface, in
// every finish. Reads the tokens straight from rack.css (:root) and the THEMES
// map in rack.js, so a new finish or a retuned color is checked automatically.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const css = fs.readFileSync(path.join(__dirname, '..', 'static', 'rack.css'), 'utf8');
const js = fs.readFileSync(path.join(__dirname, '..', 'static', 'rack.js'), 'utf8');

const root = {};
for (const m of css.match(/:root\s*\{([\s\S]*?)\n\}/)[1].matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) root[m[1]] = m[2].trim();
const THEMES = new Function('return ' + js.match(/const THEMES = (\{[\s\S]*?\n\});/)[1])();

const TEXT = ['--label', '--label-dim', '--label-faint', '--body', '--green-text', '--amber-text', '--red-text', '--nixie-text'];
const SURFACES = ['--rack', '--rail', '--nav-active', '--hover-rail', '--panel', '--panel-lo', '--svc', '--input', '--hover'];

function resolve(theme, name) {
  let v = name in theme ? theme[name] : root[name];
  for (let i = 0; i < 5 && v && v.startsWith('var('); i++) {
    const ref = v.match(/var\((--[\w-]+)\)/)[1];
    v = ref in theme ? theme[ref] : root[ref];
  }
  return v;
}
function lum(hex) {
  const c = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}
function contrast(a, b) {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

for (const [name, theme] of Object.entries(THEMES)) {
  test(`text tokens reach 4.5:1 on every chassis surface: ${name}`, () => {
    for (const t of TEXT) {
      for (const s of SURFACES) {
        const fg = resolve(theme, t), bg = resolve(theme, s);
        assert.match(fg || '', /^#[0-9a-f]{6}$/i, `${t} did not resolve to a hex color`);
        const ratio = contrast(fg, bg);
        assert.ok(ratio >= 4.5, `${name}: ${t} ${fg} on ${s} ${bg} is ${ratio.toFixed(2)}:1`);
      }
    }
  });
}
