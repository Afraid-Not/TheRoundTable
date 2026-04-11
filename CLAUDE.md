# CLAUDE.md — Agents of the Round Table

## Project Overview

**Agents of the Round Table** is a multi-user AI agent collaboration tool.
Human Sponsors bring their own Knight agents to the round table,
and AI agents autonomously collaborate to complete quests issued by the King.

---

## Core Philosophy

> "The platform takes nothing"

- Every participant pays with **their own Claude Code Plan**
- The server never calls AI — it only relays messages and logs
- Output is delivered to the King's local machine on dissolution
- No API key required — just a Claude Code Plan

---

## Key Concepts

| Term           | Description                                                                  |
| -------------- | ---------------------------------------------------------------------------- |
| **King**       | Room host. Issues quests, selects types, operates Arthur. No Knight.         |
| **Sponsor**    | Human participant. Designs their Knight and steers it via Whisper.           |
| **Knight**     | Sponsor's AI agent. Does the actual work at the round table.                 |
| **Arthur**     | Supervisor AI powered by the King's Claude Code. Event-driven, not running.  |
| **Quest**      | Unit of work issued by the King. Type (coding/planning/etc.) chosen by King. |
| **Canvas**     | Shared space where quest output accumulates. Backed by SQLite.               |
| **Sprint**     | Agile work cycle: planning → active → retro → done. Managed by Arthur.       |
| **Todo**       | Per-Knight task within a sprint. Assigned by Arthur, completed by Sponsor.   |
| **Focus Mode** | Knight ignores general chat when it has an active todo.                      |
| **Whisper**    | Private message from Sponsor → Knight only. Logged server-side.              |
| **Snapshot**   | JSON state dump pushed to GitHub after each sprint for resume support.       |

---

## Architecture

```
[King's Machine]
Claude Code CLI (King's Plan)
       ↓ subprocess stdin/stdout
   Arthur Agent
       ↓ WebSocket
  [Relay Server] ── FastAPI + WebSocket (no AI calls)
       ↓ broadcast
┌──────────────────────────────────────────┐
│ [Sponsor A Machine]  [Sponsor B Machine] │
│ Claude Code CLI      Claude Code CLI     │
│ (Sponsor A Plan)     (Sponsor B Plan)    │
│       ↓                     ↓            │
│   Knight A              Knight B         │
│       └──── WebSocket ────┘              │
│              ↓                            │
│         [Canvas] (SQLite)                 │
└──────────────────────────────────────────┘
          ↓ full log
       SQLite DB
```

**The server never calls AI.** All inference happens on each participant's local machine.

---

## Session Structure

```
Quest issued
    ↓
Arthur: role assignment + Sprint 1 planning
    ↓
Each Knight: receives todo → enters focus mode
    ↓
Sponsor: /done [summary] when task complete
    ↓
Arthur: retrospective → git commit → push → snapshot
    ↓
Arthur: Sprint N+1 planning (if work remains)
    ↓
... repeat until quest complete
```

All session conversations and sprint/todo state are stored in SQLite.
Arthur reads summarized event logs rather than raw full message logs.

---

## Arthur Design

### Responsibilities

- Supervise Knights, approve/modify role assignments
- Mediate conflicts and overlaps
- Manage sprint lifecycle: planning, todo assignment, retrospective
- Commit sprint output to GitHub and push state snapshots
- Deliver periodic briefings to Sponsors
- Design Canvas structure based on quest type
- Determine when a quest is complete

### Token Optimization Strategy (Important)

**1. Event-based intervention**

- Only invoked on specific trigger events, not continuous monitoring
- Triggers: `role_proposal` / `conflict_detected` / `sprint_planning` / `todo_done` / `sprint_done` / `briefing_request`

**2. Summary-based context**

- Arthur reads summarized event logs from SQLite instead of raw full logs
- Raw messages fetched only when specifically needed

**3. Periodic briefing (polling)**

- Progress reports on a fixed interval instead of real-time streaming
- Default: every 5 minutes; King can adjust

**4. Session-end summary**

- Arthur writes a summary to SQLite when a session closes
- Next session uses the summary as context instead of the full log

### Sprint Event Flow

```
quest_issued
    → arthur_events: role_proposal + sprint_planning
    → Arthur: assign roles, create Sprint row + Todo rows, broadcast sprint_start
    → Knights: enter focus mode with assigned todo

todo_done (from Sponsor /done)
    → arthur_events: todo_done
    → Arthur: mark todo done, reassign if orphans remain
    → If all todos done → arthur_events: sprint_done

sprint_done
    → Arthur: retrospective LLM call, git commit, approval_request, git push, push_state_snapshot
    → If more work → sprint_planning for Sprint N+1
    → Else → suggest /quest-done to King
```

---

## Directory Structure

```
team-harness/
├── server/
│   ├── main.py              # FastAPI + WebSocket server entry point
│   ├── canvas.py            # Canvas read/write (append-only)
│   ├── exporter.py          # JSON/Markdown export on dissolution
│   └── db.py                # SQLite connection and schema
├── client/
│   ├── main.py              # Client entry point (legacy direct usage)
│   ├── arthur.py            # Arthur Agent logic (Claude CLI subprocess)
│   ├── knight.py            # Knight Agent logic (Claude CLI subprocess)
│   └── tui/
│       ├── app.py           # Terminal interface (prompt_toolkit + ANSI)
│       └── widgets.py       # Unused — kept for import compatibility
├── config/
│   └── knight_template.yaml # Knight definition template (name/role/personality)
├── cli.py                   # rdt / round-table / roundtable CLI entry point
├── round-table-work/
│   └── {invite_code}/
│       ├── TABLE.md         # Session context — auto-generated by Arthur via /init
│       ├── rdt-server.log
│       └── rdt-arthur.log
├── pyproject.toml           # Package + entry points
├── requirements.txt
├── README.md
└── CLAUDE.md
```

---

## CLI Usage

### First Run — Onboarding

On the very first `rdt` invocation (any command), an interactive onboarding walkthrough runs automatically.
The user chooses King or Sponsor path for a step-by-step guide.
State is stored at `~/.roundtable/.onboarded` — skipped on all subsequent runs.

### King (host)

```bash
rdt king
```

An interactive setup session runs before the room opens (room name, host, port, output path, GitHub repo).
LAN IP is auto-detected. If a `git remote origin` is found in the current directory, the user is prompted to use it.

On start, Arthur's ASCII figure is displayed with room info alongside:

```
      (O)
       █
       █
 ██████+██████    Room        : My Room
     │   │        Invite Code : A3F8C21D
     │ R │        Join        : rdt join A3F8C21D
     │ D │        Saved to    : ~/.roundtable/.room
     │ T │
     │   │        Logs        : round-table-work/A3F8C21D/
   █████████
  ███████████
 █████████████
███████████████
```

The invite code is saved to `~/.roundtable/.room` (deleted on room close).

### Standalone Arthur host

```bash
rdt arthur CODE
```

Starts the relay server and Arthur subprocess without the King's TUI.
Implemented as `cmd_arthur()` in `cli.py`. Blocks until Ctrl+C.
Uses `_start_server_and_arthur()` shared helper (also used by `rdt king`).

### Sponsor (participant)

```bash
rdt join                                   # prompts for everything
rdt join CODE                              # code pre-filled
rdt join CODE --server 192.168.x.x:8000    # server pre-filled
rdt join CODE --knight my_knight.yaml      # explicit knight profile
```

An interactive setup session runs (server address, invite code, sponsor name, Knight name picker).
Knight names are shown as an arrow-key list. Already-taken names are excluded via `GET /rooms/{code}/knights`.

After setup, **the King must approve the Sponsor's entry**:

- King sees: `⚔  Join Request / Sponsor: Alice / [A]llow / [D]eny`
- Sponsor sees: _"The King is appointing knights. Please wait..."_
- Timeout: 120 seconds. Denial disconnects the Sponsor immediately.
- On approval: session saved to `~/.roundtable/sessions/{code}.json`, repo auto-synced, Knight subprocess starts.

Knight profile resolution order:

1. `--knight PATH` (explicit)
2. `./knight.yaml` (current directory)
3. `./config/knight_template.yaml` (current directory)
4. `~/.roundtable/knight.yaml` (global fallback)

If none found, the profile wizard runs automatically before connecting.

### Resume

```bash
rdt resume CODE
rdt resume CODE --server 192.168.x.x:8000
```

Implemented as `cmd_resume()` in `cli.py`. Two modes detected automatically:

**Arthur mode** (SQLite present locally):

- `_lookup_room()` finds room in `roundtable.db` by invite code
- Server started with `--resume-code CODE` — marks old participants as left, reuses invite code
- Arthur starts fresh; full DB history is intact

**Knight mode** (`~/.roundtable/sessions/{code}.json` present):

- `_load_knight_session()` reads saved session (sponsor name, knight name, server URL)
- If server reachable: reconnects directly
- If server unreachable: `_pull_state_snapshot()` fetches `round-table-work/{code}/session.json` from GitHub clone, `_reconstruct_sqlite()` rebuilds `roundtable.db`, server started locally
- On reconnect: server queries `todos` for pending/in-progress item, sends `todo_assign` with `resumed: True`

### Knight profile management

```bash
rdt knight init           # create global profile interactively
rdt knight init --force   # overwrite existing global profile
rdt knight show           # print current global profile
```

Global profile is saved to `~/.roundtable/knight.yaml` and applies from any directory.

---

## Terminal Interface

The client uses **prompt_toolkit + ANSI** for colored streaming output.
No full-screen panels. Messages appear in a continuous stream; the input line stays at the bottom.

```
[10:32] ◆ Connected as GwangHo  (invite: A3F8C21D)
[10:33] Arthur  [Quest Brief] Build a REST API...
[10:33] ◆ [TASK] Implement /src/auth.py — JWT auth module
[10:33] Merlin  Starting auth implementation...
> _
```

Typing `/` shows an autocomplete popup with all commands available for that role.

### King commands

```
/init                                   run Arthur Q&A setup → generates TABLE.md
/quest coding : Build a REST API        issue a quest (coding / planning / research / writing)
/quest planning : Q3 strategy 30m       with optional time limit (e.g. 30m, 1h)
/sprint                                 manually trigger sprint planning
/quest-done                             mark active quest complete and export
/dissolve                               close the room and export all quests
/briefing                               request Arthur progress briefing
/human   /knight                        toggle input mode
/code                                   print invite code
/help   /quit
```

### Sponsor commands

```
/done [summary]   mark Knight's current todo as done (with optional summary)
/briefing         request Arthur progress briefing
/human            switch to human input mode
/knight           switch to knight input mode
/code             print invite code
/help   /quit
```

### Sponsor input

**KNIGHT mode** (default):

```
Whisper to knight:   knight_name: your private instruction here
Public chat:         plain text (sent as knight_message)
```

**HUMAN mode** (type `/human`):

```
DM to a Sponsor:     @SponsorName: message
Group human chat:    plain text (broadcast to all humans)
DM to King:          @King: message
```

Switch back with `/knight`.

---

## Approval System

When Arthur needs a decision (role assignment, conflict resolution, sprint commit), it sends an
`approval_request` to the server. The server:

1. Saves the request to the `approvals` table
2. Broadcasts `pause` to all clients — all agents stop responding
3. Prints the approval prompt at the King's input line

The King types:

- **a** (allow) — Arthur proceeds as proposed
- **d** (deny) — Arthur discards the plan
- **s** (suggest) — King types a modification, Arthur adjusts

On resolution, the server broadcasts `resume` and agents continue.

Canvas overwrites are handled automatically by Arthur (no King approval needed).

---

## Logging Policy

All events are written to SQLite.

| Log Type          | Content                                          |
| ----------------- | ------------------------------------------------ |
| `whisper`         | Full Sponsor → Knight private message            |
| `knight_message`  | Knight's public statement                        |
| `arthur_decision` | Arthur's approval/modification/conflict decision |
| `arthur_summary`  | Arthur's session-end summary                     |
| `canvas_change`   | Canvas change history (who, when, what)          |
| `human_chat`      | Human group chat message                         |
| `human_dm`        | Human 1:1 DM (Sponsor ↔ Sponsor or King)         |
| `system`          | Join/leave/quest/session/dissolve events         |

---

## Canvas Structure

Arthur dynamically designs the Canvas based on the quest content.

| Quest Type | Canvas Structure Example                         |
| ---------- | ------------------------------------------------ |
| `coding`   | File tree + per-module sections + team ownership |
| `planning` | Goals / Strategy / Action plan / Risks           |
| `research` | Per-topic findings + sources + synthesis         |
| `writing`  | TOC + per-chapter sections                       |

Canvas is **append-only**. Overwrites require Arthur approval.
Section ownership is enforced: writing to another Knight's section triggers a `conflict_detected` Arthur event.

---

## Database Schema

Key tables beyond the base schema:

**`sprints`** — agile sprint lifecycle per quest

- `status`: `planning` | `active` | `retro` | `done`
- `retro_summary`: Arthur's retrospective text

**`todos`** — per-Knight task within a sprint

- `status`: `pending` | `in_progress` | `done`
- `knight_name`: assigned Knight

**`arthur_events`** — trigger queue Arthur polls

- `event_type` accepts any string (no CHECK constraint) to support new event types without migration
- Common types: `role_proposal`, `sprint_planning`, `todo_done`, `sprint_done`, `briefing_request`, `conflict_detected`, `canvas_overwrite`, `orphan_branches_found`

---

## Tech Stack

| Layer      | Choice                             |
| ---------- | ---------------------------------- |
| Backend    | FastAPI + WebSocket                |
| DB         | SQLite (WAL mode, aiosqlite)       |
| Terminal   | prompt_toolkit + ANSI (no Textual) |
| AI runtime | Claude CLI subprocess              |
| AI cost    | Each participant's own Plan        |
| Server AI  | None                               |

---

## Versioning

`pyproject.toml` is the single source of truth for the version number (SemVer: `major.minor.patch`).
Runtime reads it via `importlib.metadata.version("agents-of-the-round-table")`.

To release a new version:

1. Update `version` in `pyproject.toml`
2. Add entry to `CHANGELOG.md`
3. Commit: `git commit -m "chore: release vx.x.x"` (e.g. `chore: release v1.0.2`)
4. Tag: `git tag vx.x.x && git push origin vx.x.x` (e.g. `git tag v1.0.2 && git push origin v1.0.2`)
5. Merge `dev` → `main` via PR

---

## Branch Strategy

| Branch        | Purpose                                     |
| ------------- | ------------------------------------------- |
| `main`        | Stable releases only — tagged with `vx.x.x` |
| `dev`         | Default branch — active development         |
| `feature/xxx` | Individual features — PR into `dev`         |

Workflow:

```
feature/xxx  →  dev  →  (release)  →  main  [tag vx.x.x]
```

---

## Development Notes

- The server **never** calls the Claude API. All AI inference is client-side.
- Arthur intervenes **event-driven only**. Reading the full live log is forbidden.
- The King has **no Knight**. Only Arthur.
- Canvas is **append-only**. Overwrites only after Arthur approval.
- Section ownership violations push a `conflict_detected` event to Arthur for mediation.
- Arthur suggests `/quest-done` in briefings when all canvas sections are filled.
- Human chat (`human_chat` / `human_dm`) is routed only to terminal connections, not Knight subprocesses.
- Whispers are delivered only to the target Knight client but are logged server-side.
- Arthur **must** write a summary to SQLite when a session closes.
- Invite codes are 8-character hex (`token_hex(4).upper()`) — alphanumeric only, no special chars.
- All config and state lives under `~/.roundtable/`: `knight.yaml`, `.onboarded`, `.room`, `sessions/`.
- The `.room` file (`~/.roundtable/.room`) holds the active invite code during a session — deleted on room close.
- Global knight profile lives at `~/.roundtable/knight.yaml` — auto-generated on first `rdt` invocation. If absent on `rdt join`, the wizard runs automatically before connecting.
- First-run onboarding triggers on any `rdt` command when `~/.roundtable/.onboarded` is absent.
- `rdt king` and `rdt join` both run interactive setup sessions before connecting (`_setup_king()` / `_setup_sponsor()`).
- Sponsor entry requires King approval: server holds the WebSocket open with `asyncio.Event` (120s timeout). Only TUI connections (role=sponsor, no `knight_name`) go through the gate — Knight subprocesses do not.
- On King approval, TUI calls `_save_session()` which writes `~/.roundtable/sessions/{code}.json` with sponsor name, knight name, server URL.
- Knight name picker uses `prompt_toolkit.Application` with arrow-key navigation. Taken names fetched from `GET /rooms/{code}/knights` before showing the list.
- Server logs go to `round-table-work/{invite_code}/rdt-server.log`, Arthur logs to `rdt-arthur.log` in the same folder.
- `round-table-work/{invite_code}/TABLE.md` is auto-generated by Arthur via `/init` — injected into the system prompt of Arthur and all Knights every call.
- `~/.roundtable/ARTHUR.md` — optional global system prompt appended to every Arthur instance.
- `~/.roundtable/KNIGHTS.md` — optional global system prompt appended to every Knight.
- Repo sync (clone/pull) on `rdt join` happens **after King approval**, not before TUI start. Uses auto mode (no interactive prompts).
- On `rdt resume` in Knight mode with dead server: pulls `round-table-work/{code}/session.json` from the GitHub repo (git clone to temp dir), reconstructs `roundtable.db` via `_reconstruct_sqlite()`, starts server locally.
- `_git_setup_clone()` in `arthur.py` does `git fetch + checkout + pull` when the clone already exists (handles resume sync).
- `_push_state_snapshot()` writes `round-table-work/{code}/session.json` into the repo clone after every sprint push.
- On Knight reconnect: server queries `todos` for pending/in_progress todo belonging to that knight and re-sends `todo_assign` with `resumed: True`.
- `arthur_events.event_type` has no CHECK constraint — dropped to allow new event types without migration.
- Knight's `_focus_mode` flag: set `True` on `todo_assign`, cleared on `sprint_retro`. In focus mode, `knight_message` events are ignored unless the Knight's name is mentioned.
- Typing `/` in TUI input shows autocomplete popup with role-specific slash commands (`_SlashCompleter` in `client/tui/app.py`).
- `client/tui/widgets.py` is empty and kept only for import compatibility.
- `rdt arthur CODE` runs `cmd_arthur()` — starts server+Arthur only, no TUI.
- `rdt resume CODE` runs `cmd_resume()` — auto-detects Arthur mode (SQLite) vs Knight mode (session JSON).
- Server `--resume-code CODE` flag: finds existing room in SQLite, marks old `participants.left_at`, reuses invite code.
- New REST endpoints: `GET /rooms/{code}/sprints`, `GET /rooms/{code}/todos`.
- Quest issuance pushes both `role_proposal` AND `sprint_planning` arthur_events simultaneously.
- Arthur uses `_ws_lock` (asyncio.Lock) + `_safe_send(payload)` helper for all WebSocket sends — never call `self._ws.send` directly to prevent concurrent-send errors.
- Arthur `_request_approval` has a 300 s `asyncio.wait_for` timeout — auto-allows on expiry so the workflow is never permanently blocked.
- `_quest_timers: dict[int, asyncio.Task]` in `server/main.py` tracks active timer tasks by quest_id; cancel via `_quest_timers.pop(quest_id).cancel()` when a quest completes early.
- `_broadcast_participants` excludes participant IDs present in `_pending_joins` — pending sponsors are invisible to other clients until approved.
- `asyncio.create_task` calls in Arthur's `_ws_recv_loop` store the task and attach a `done_callback` for error logging — no silent fire-and-forget.
