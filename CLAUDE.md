# WhisperDeck

Self-hosted transcription app: FastAPI backend (`app.py`, `services/`, `backends/`, `database/`), vanilla-JS frontend in `static/`, SQLite. See `README.md` for the layout and `docs/ROADMAP.md` for what is done, designed, and parked.

## Commands

```
.venv\Scripts\python.exe -m pytest            # Python tests (e2e excluded by default)
.venv\Scripts\python.exe -m pytest tests/e2e -m e2e   # real-browser tests, opt-in
npm test                                      # JS tests
npm run build                                 # rebuild static/rack.min.js and rack.min.css
.\scripts\verify.ps1                          # local gate (CI runs scripts/verify.sh)
```

`static/rack.min.js` and `static/rack.min.css` are committed. After editing `static/rack.js` or `static/rack.css`, run `npm run build` and commit the result. CI rebuilds and fails on any byte difference.

## Git

- Never commit to `master`. Branch, open a PR, merge only after CI is green, delete the branch on merge.
- No AI attribution anywhere in git or GitHub: no `Co-Authored-By` trailers, no "Generated with" footers, no session links.
- Work is done from two machines. Push finished work rather than leaving it on a local branch.

## The Complement Rule

Your diff shows where you looked. Before finishing, enumerate the complement. Whenever a change introduces a guard, a new enum or mode value, a threaded parameter, or a conditional UI affordance:

1. Grep for every entry point that mutates the guarded state, and every caller of the changed signature. Update all of them, not only the ones the feature flowed through.
2. Enforce entity rules server-side. A rule that only lives in the client does not exist.
3. New enum value: check every site that switches on that enum (workers, serializers, whitelists, UI labels, poll predicates). Prefer one registry the other sites derive from over parallel hand-maintained lists.
4. Conditional UI is a two-sided contract: the chrome that offers a control and the renderer that fulfills it must share one predicate, and sticky view state (selected tab, mode) must be reset or re-validated when the entity behind it changes.

A guard is only as strong as its least-guarded entry point.

## Testing tiers

Match test cost to what the change touches.

1. Unit or integration test for the touched path: every change.
2. `e2e-regression-http` skill (scripted Playwright regression): before merging a change to request/response contracts or cross-feature flow (queue and job routing, serializer shape). Without a browser tool, substitute a static contract check and say so.
3. `e2e-ux-audit` and `e2e-ux-audit-deep` skills: pre-release checkpoints only. For a UI change, drive the affected flow, not the whole suite.

Mutation check: a new test must fail when the code it covers is broken. Break it, watch the test go red, restore it.

## Service worker gotchas in browser tests

- `page.route("**/api/...")` silently does nothing, because `static/sw.js` reissues every `/api/*` fetch from its own scope. Use the `page_no_sw` fixture for any test that intercepts network traffic.
- Reusing a port serves a stale bundle from the service worker cache. Use a fresh port when re-verifying a rebuilt bundle.
