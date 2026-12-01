# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One primary user: the owner, running their own instance to keep a record of their own meetings. (Confirmed 2026-11-30.)

The app is multi-user (register and login, per-user transcripts, settings, and API keys, first account is admin) and is published as open source, so other people can run it. Their needs do not steer design decisions. When a tradeoff appears, the owner's meeting workflow wins.

## Product Purpose

Turn recorded meetings into a trustworthy record: a speaker-labelled transcript, a corrected version, a summary, and the decisions and action items that came out of it. (Confirmed 2026-11-30 as the core job.)

Transcription of arbitrary audio or video, voice dump, and provider comparison all exist and stay, but they are supporting capabilities, not the center.

Success is a meeting record the owner can rely on later without replaying the audio: who said what, what was decided, what is owed and by whom.

## Positioning

Self-hosted and local by default. It works with no API key (Moonshine transcribes on CPU), and audio only leaves the machine when the user deliberately picks a cloud provider. Source: README.

## Operating Context

- Runs as a local server (default port 9781) opened in a browser.
- Desktop browser only. Phone-width layout is out of scope. (Confirmed 2026-12-01.)
- Inputs: uploaded audio or video files, and live capture (microphone, optionally with system audio).
- Typical flow: transcribe, diarize, identify speakers against the voice roster, correct with the hotword glossary, summarize, then review the result on the transcript detail page.
- Long-running work goes through a background job queue with live progress, cancel, resume, and retry. Long recordings are split into chunks.
- Pipeline quality depends on optional local extras (pyannote for diarization, speechbrain for voice ID) and on which LLM provider is configured. Some installs have none of them.

## Capabilities and Constraints

Built:

- Eight transcription providers, local and cloud, behind one interface (`PROVIDER_REGISTRY` in `backends/__init__.py`).
- Speaker diarization (heuristic or pyannote), re-diarization, per-line speaker confidence, undo for bulk relabels.
- Voice roster and voice matching across transcripts.
- Hotword glossary feeding an LLM correction pass. Summarization.
- Run history with word-level diffs, and linked transcription versions for comparing providers on the same audio.
- Voice dump: one dictation split into separate bugs, ideas, and todos through a review step.
- Job queue screen, accounts, admin API.

In progress and designed (see `docs/ROADMAP.md`): post-meeting follow-up session (#253), meeting knowledge layer with entity pages (#241).

Constraints:

- Frontend is vanilla JS and HTML in `static/`, no framework. `rack.min.js` and `rack.min.css` are committed build output.
- SQLite, single process, single writer.
- A service worker caches the bundle and reissues `/api/*` fetches.
- Admin user management has an API but no UI.
- Faceplate, phosphor, and motion preferences are stored in `localStorage` only and do not follow the user across browsers.

Navigation labels, in rail order (`static/index.html`): Monitor (dashboard), Transcribe, Tape library (transcript list), Voice notes, Dump notes, Bulk, Queue, Costs, Voice roster, Files, Assistant, Service panel (settings). Other UI terms: faceplate (theme), phosphor (accent color).

Undecided: the "Studio framing" idea (#264), which would replace the upfront mode picker with record or import as the front door.

## Brand Commitments

- Name: WhisperDeck. Tagline: "Transcribe · Diarize · Summarize · Identify".
- The "Signal Rack" hardware-chassis identity is binding. (Confirmed 2026-11-30.) Future design work builds inside it: rack faceplates, LED bargraphs, the oscilloscope, the reel-to-reel deck.
- Four faceplate finishes (Charcoal default, Silverface, Champagne, Blue-Glass) and three phosphor colors (Green, Cyan, Amber). Hardware behavior is identical across finishes. Only chassis colors change.

## Evidence on Hand

- 19 screenshots in `screenshots/`: Monitor, Transcribe, Tape library, transcript detail, corrected view, Queue, Voice roster, Service panel, Hotwords, the four finishes, login, file inventory, enroll speaker, video panel, version compare. No screenshots of Voice notes, Dump notes, Bulk, Costs, or Assistant.
- `README.md`, `INSTALL.md`, `docs/USER-MANUAL.md`, `docs/ROADMAP.md`.
- License: Hippocratic License 3.0.

There are no testimonials, user counts, benchmarks, or customer names. Do not invent any.

## Product Principles

1. The meeting record comes first. When features compete for space or attention, the path from recording to a reliable transcript, summary, and action items wins.
2. Trust over polish. Show where the record is uncertain (speaker confidence, what a correction pass changed, which run produced what) and keep every automated change reviewable and undoable.
3. Local by default. Nothing is sent to a cloud provider unless the user chose it, and the app stays useful with no keys and no optional extras.
4. Long work never blocks. Anything slow is a visible job that can be cancelled, resumed, or retried.
5. Built for one owner. Do not add complexity for hypothetical other users.
