const test = require('node:test');
const assert = require('node:assert');
const { counterSeconds, counterDigits, WRAP_SECONDS } = require('../static/tape_counter.js');

test('counterDigits shows minutes and seconds on four wheels', () => {
  assert.deepStrictEqual(counterDigits(0), [0, 0, 0, 0]);
  assert.deepStrictEqual(counterDigits(59), [0, 0, 5, 9]);
  assert.deepStrictEqual(counterDigits(60), [0, 1, 0, 0]);
  assert.deepStrictEqual(counterDigits(12 * 60 + 34.9), [1, 2, 3, 4]);
});

test('counterDigits rolls over at 100 minutes instead of growing a fifth wheel', () => {
  assert.deepStrictEqual(counterDigits(WRAP_SECONDS - 1), [9, 9, 5, 9]);
  assert.deepStrictEqual(counterDigits(WRAP_SECONDS), [0, 0, 0, 0]);
  assert.deepStrictEqual(counterDigits(WRAP_SECONDS + 61), [0, 1, 0, 1]);
});

test('an idle counter holds what it last showed', () => {
  assert.strictEqual(counterSeconds(50_000, null, 0, 17), 17);
});

test('a running counter counts from the start of the run', () => {
  assert.strictEqual(counterSeconds(75_500, 0, 0, 999), 75);
  // a clock that reads earlier than the start must not go negative
  assert.strictEqual(counterSeconds(1_000, 5_000, 0, 0), 0);
});

test('Reset during a run restarts the count from the press', () => {
  assert.strictEqual(counterSeconds(100_000, 10_000, 90_000, 0), 10);
});

test('a Reset from before the run does not shorten the next run', () => {
  assert.strictEqual(counterSeconds(100_000, 40_000, 20_000, 0), 60);
});
