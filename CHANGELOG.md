# Changelog

All notable changes to this project will be documented in this file.
Format: [SemVer](https://semver.org) — `major.minor.patch`

---

## [0.1.0] — 2026-04-10

Initial release.

### Added

**Core platform**

- King / Sponsor / Knight / Arthur role system
- FastAPI + WebSocket relay server (no server-side AI)
- SQLite persistence (WAL mode) — full audit log of all events
- Arthur agent: event-driven supervision, Canvas design, role coordination, conflict mediation, periodic briefings
- Knight agent: debounced responses, Sponsor Whisper support, Canvas writes
- Textual TUI with Round Table chat, Arthur panel, Canvas panel, Approval panel
- Quest types: `coding`, `planning`, `research`, `writing`
- Invite code system (8-char hex), `.room` file for active session
- Export on dissolution: `canvas.md`, `conversation.md`, `summary.json`, `code/` file tree

**New in this release (feature additions)**

- `conflict_detected` Arthur event triggered when a Knight writes to another Knight's assigned Canvas section
- `/quest-done` King command — manually mark active quest complete and export
- Arthur auto-suggests `/quest-done` in briefings when all Canvas sections are filled
- Real-time Participants panel (`Ctrl+U`) — live list with Knight role info
- Canvas diff / history view (`Ctrl+D`) — full per-section write history with author and timestamp
- Whisper History panel (`Ctrl+W`) — log of whispers sent by this user
- Human Chat panel (`Ctrl+H`) — human-to-human channel separate from AI chat
- Human input mode (`Ctrl+T`) — `@name: message` for 1:1 DM, plain text for group chat
- `rdt --version` / `rdt -V` CLI flag

---

## Versioning Guide

| Change type                          | Bump    | Example           |
| ------------------------------------ | ------- | ----------------- |
| Breaking protocol / DB schema change | `major` | `0.x.x` → `1.0.0` |
| New feature, backwards-compatible    | `minor` | `0.1.0` → `0.2.0` |
| Bug fix, doc update, refactor        | `patch` | `0.1.0` → `0.1.1` |

Release steps:

1. Update `version` in `pyproject.toml`
2. Add entry to this file under a new `## [x.x.x] — YYYY-MM-DD` heading
3. `git add -A && git commit -m "chore: release vx.x.x"`
4. `git tag vx.x.x`
