# Changelog

All notable changes to this project will be documented in this file.
Format: [SemVer](https://semver.org) — `major.minor.patch`

---

## [1.0.2] — 2026-04-11

### Fixed

- Server: abrupt WebSocket disconnect now caught as `(WebSocketDisconnect, RuntimeError)` — previously a `RuntimeError: WebSocket is not connected` bypassed the disconnect handler, leaving `participants.left_at` unset and the participant stuck as active

### Added

- Tests: comprehensive test suite — 85 tests across 7 files covering REST API, WebSocket whisper routing, King approval gate, resume flow, canvas append-only policy, section ownership, export, KnightAgent message handling, quest lifecycle, dissolve, human chat/DM routing, late join blocking, and room isolation

### Changed

- `.gitignore`: added `round-table-work/`, `debugging-log/`, `*.db-shm`, `*.db-wal`

---

## [1.0.1] — 2026-04-11

### Fixed

**Stability & Concurrency**

- Arthur: `asyncio.gather` now uses `return_exceptions=True` — a single loop crash no longer terminates the entire agent
- Arthur: `_request_approval` now times out after 300 s and auto-allows, preventing infinite hang when King is unresponsive
- Arthur: added `_ws_lock` + `_safe_send` helper — all `self._ws.send` calls are serialized through an `asyncio.Lock`, preventing `RuntimeError: two concurrent sends`
- Arthur: fire-and-forget `asyncio.create_task` calls in `_ws_recv_loop` now store the task reference and attach a `done_callback` that logs exceptions
- Arthur: event handler errors now mark the event `done` instead of resetting to `pending`, preventing infinite retry loops
- Arthur: `_ws_recv_loop` wraps `json.loads` in try/except — a malformed frame no longer crashes the receive loop
- Server: quest timer task is now stored in `_quest_timers` and cancelled on `/quest-done`, preventing duplicate `session_closed` events
- Server: `_broadcast_participants` skips sponsors whose join approval is still pending — unapproved sponsors no longer appear in the participant list
- Server: `_push_arthur_event` logs a warning when dropped due to no active quest (previously silent)
- Knight: `_generate_and_send` wraps `ws.send` calls in try/except — a disconnected socket no longer crashes the agent
- Knight: `_fetch_interface_spec` checks `self._ws` before sending — prevents `AttributeError` on disconnect
- TUI: `_ws_loop` wraps per-message `json.loads` in try/except — a malformed message no longer terminates the WebSocket loop
- DB: migration loop now logs unexpected exceptions instead of silently swallowing all errors

---

## [1.0.0] — 2026-04-11

### Added

**Agile Sprint Workflow**

- Arthur manages full sprint lifecycle: `planning → active → retro → done`
- `sprints` and `todos` tables in SQLite — per-Knight task assignment and tracking
- Knight **focus mode** — ignores unrelated messages when an active todo is assigned
- `/done [summary]` Sponsor command — marks Knight's current todo complete
- Arthur auto-assigns complementary role + personality to each Knight at quest start (respects global `~/.roundtable/knight.yaml` if role is set; saves assignment to `round-table-work/{code}/knights/{name}.yaml` for resume)
- `todo_done` / `sprint_done` event chain — Arthur runs retrospective, commits sprint output, pushes to GitHub
- `arthur_events.event_type` has no CHECK constraint — new event types work without migration
- `GET /rooms/{code}/sprints` and `GET /rooms/{code}/todos` REST endpoints

**Resume System**

- `rdt resume CODE` — auto-detects Arthur mode (SQLite present) vs Knight mode (session JSON)
- **Arthur mode**: reuses existing SQLite, marks old participants as left, starts fresh server + Arthur + King TUI
- **Knight mode**: reconnects if server alive; if server is down, pulls `round-table-work/{code}/session.json` from GitHub, reconstructs `roundtable.db`, starts local server
- State snapshot (`round-table-work/{code}/session.json`) pushed to GitHub after every sprint
- On reconnect, server re-sends `todo_assign` with `resumed: True` for any pending/in-progress todo
- PID management (`~/.roundtable/.pids/{code}.json`) so King TUI exit doesn't kill the server

**Server Lifecycle Decoupling**

- King can exit TUI without terminating the session — server and Arthur keep running
- `rdt resume CODE` reconnects King TUI to a running session
- `/dissolve` broadcasts `room_dissolved` — TUI auto-exits and server is killed cleanly

**Arthur Improvements**

- `rdt arthur CODE` — starts relay server + Arthur only (no King TUI), for headless use
- Arthur sends `king_disconnected` broadcast when King WebSocket drops
- `role_assign` server handler — relays Arthur's Knight role assignments to target clients

**CLI**

- `rdt resume CODE [--server HOST:PORT]` command
- `rdt arthur CODE` command
- Knight name picker uses arrow-key navigation; taken names excluded via `GET /rooms/{code}/knights`

**TUI**

- `room_dissolved` handler — auto-exits TUI on dissolve
- `king_disconnected` handler — notifies Sponsors when King drops
- `role_assigned` handler — shows Sponsors their Knight's Arthur-assigned role
- `/` autocomplete popup with role-specific slash commands

**Session Files**

- `~/.roundtable/sessions/{code}.json` — saved on King approval; used for Knight resume
- `~/.roundtable/.pids/{code}.json` — server + Arthur PIDs for lifetime management
- `~/.roundtable/ARTHUR.md` — optional global system prompt for every Arthur instance
- `~/.roundtable/KNIGHTS.md` — optional global system prompt for every Knight
- `round-table-work/{code}/TABLE.md` — session context generated by Arthur via `/init`
- `round-table-work/{code}/knights/{name}.yaml` — Arthur-assigned Knight profiles

### Changed

- Session state snapshot moved from `.roundtable/session.json` to `round-table-work/{code}/session.json`
- Dissolve broadcast type changed from `system` to `room_dissolved` for client detection
- TUI rebuilt as prompt_toolkit + ANSI streaming (removed Textual panels)

---

## [0.2.0] — 2026-04-10

### Added

**GitHub Integration**

- `rdt king --repo <github-url>` — connect a GitHub repo to the room
- Token auto-detection: `gh auth token` → `GITHUB_TOKEN` env → manual PAT prompt
- Arthur creates and manages a `round-table-{invite_code}` work branch
- `/phase-done` King command — triggers Arthur to push phase output to GitHub; Knights receive `git pull` instruction automatically
- On `/dissolve` or `/quest-done`: Arthur opens a PR from the work branch and merges it
- Sponsors: auto prompted to clone or sync connected repo on `rdt join`

**Arthur Improvements**

- Interface Spec: after role assignment, Arthur drafts shared data models / API endpoint / module boundary agreement and writes it to the `Interface` Canvas section
- Knights auto-fetch the Interface spec before their first work response
- Quest description support: `/quest` now accepts a full description; Arthur summarizes and announces it to Knights

**CLI**

- `rdt king --output DIR` — configure export output directory (default: `./output`)
- Quest command format: `/quest type : title — description` with `:` separator

**Bug Fixes**

- Ctrl+I → Ctrl+E for invite code copy shortcut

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
