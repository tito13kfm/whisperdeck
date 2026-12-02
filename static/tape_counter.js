// Tape counter on Deck A: elapsed minutes and seconds of the running job or
// recording, on four wheels like a deck's mechanical counter. Kept
// dependency-free (no DOM/global references) so it can be unit-tested in Node
// (tests_js/tape_counter.test.js). esbuild inlines it into the bundle.

// Four wheels show MM SS, so the counter rolls over at 100 minutes, as a real
// one rolls over at 9999. The Deck A status line keeps the unwrapped time.
const WRAP_SECONDS = 100 * 60;

// Seconds to show. `start` is when the running job or recording began (null
// while idle), `zeroAt` is the last press of Reset, `held` is what the wheels
// showed last: an idle counter holds its value until Reset or the next run.
function counterSeconds(now, start, zeroAt, held) {
  if (start == null) return held;
  return Math.max(0, Math.floor((now - Math.max(start, zeroAt)) / 1000));
}

function counterDigits(seconds) {
  const s = Math.max(0, Math.floor(seconds)) % WRAP_SECONDS;
  const mm = Math.floor(s / 60), ss = s % 60;
  return [Math.floor(mm / 10), mm % 10, Math.floor(ss / 10), ss % 10];
}

module.exports = { WRAP_SECONDS, counterSeconds, counterDigits };
