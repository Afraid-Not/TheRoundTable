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

| Term             | Description                                                                  |
| ---------------- | ---------------------------------------------------------------------------- |
| **King**         | Room host. Issues quests, selects types, operates Arthur. No Knight.         |
| **Sponsor**      | Human participant. Designs their Knight and steers it via Whisper.           |
| **Knight**       | Sponsor's AI agent. Does the actual work at the round table.                 |
| **Arthur**       | Supervisor AI powered by the King's Claude Code. One instance per session.   |
| **Quest**        | Unit of work issued by the King. Type (coding/planning/etc.) chosen by King. |
| **Canvas**       | Shared space where quest output accumulates. Backed by SQLite.               |
| **Chat Session** | Session where Knights discuss and debate roles.                              |
| **Work Session** | Session where each Knight works independently.                               |
| **Whisper**      | Private message from Sponsor → Knight only. Logged server-side.              |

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
┌──────────────────────────────────────┐
│ [Sponsor A Machine]  [Sponsor B Machine] │
│ Claude Code CLI      Claude Code CLI     │
│ (Sponsor A Plan)     (Sponsor B Plan)    │
│       ↓                     ↓           │
│   Knight A              Knight B         │
│       └──── WebSocket ────┘             │
│              ↓                           │
│         [Canvas] (SQLite)                │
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
[Chat Session]              [Work Session]
Knights discuss roles       Each Knight works independently
Arthur monitors             Arthur monitors
    ↓                            ↓
Chat log → SQLite           Work log → SQLite
    └──────────┬──────────────────┘
               ↓
      injected as context for next session
```

All session conversations are stored in SQLite in full. No separate summary extraction.
Knights and Arthur query the log directly when they need context.

---

## Arthur Design

### Responsibilities

- Supervise Knights, approve/modify role assignments
- Mediate conflicts and overlaps between sessions
- Deliver periodic briefings to Sponsors
- Design Canvas structure based on quest type
- Determine when a quest is complete

### Instance Structure

Arthur creates one independent instance per session.

```
Chat Session 1 → Arthur Instance A
Chat Session 2 → Arthur Instance B
Work Session 1 → Arthur Instance C
```

### Token Optimization Strategy (Important)

Reading all session messages in real time would burn the King's Claude Code Plan.
The following strategies must be applied:

**1. Event-based intervention**

- Only invoked on specific trigger events, not continuous monitoring
- Triggers: role proposal / conflict detected / session closed / briefing requested

**2. Summary-based context**

- Arthur reads summarized event logs from SQLite instead of raw full logs
- Raw messages fetched only when specifically needed

**3. Periodic briefing (polling)**

- Progress reports on a fixed interval instead of real-time streaming
- Default: every 5 minutes; King can adjust

**4. Session-end summary**

- Arthur writes a summary to SQLite when a session closes
- Next session uses the summary as context instead of the full log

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
│       ├── app.py           # Textual App root
│       └── widgets.py       # Custom widgets (ArthurPanel, ChatPanel, CanvasPanel, ApprovalPanel)
├── config/
│   └── knight_template.yaml # Knight definition template (name/role/personality)
├── cli.py                   # rdt / round-table / roundtable CLI entry point
├── pyproject.toml           # Package + entry points
├── requirements.txt
├── README.md
└── CLAUDE.md
```

---

## CLI Usage

### King (host)

```bash
rdt king                              # default room name, port 8000, all interfaces
rdt king --name "My Room"             # custom room name
rdt king --host 100.85.30.48          # bind to specific IP (e.g. Tailscale)
rdt king --host 100.85.30.48 --port 9000
```

On start, the terminal prints:

```
  Room : My Room
  Code : A3F8C21D
  LAN  : ws://192.168.x.x:8000
  Join : rdt join A3F8C21D --server 192.168.x.x:8000
```

The invite code is also saved to `.room` in the working directory.

### Sponsor (participant)

```bash
rdt join CODE                                          # localhost:8000
rdt join CODE --server 192.168.x.x:8000               # LAN
rdt join CODE --server 100.85.30.48:8000               # Tailscale
rdt join CODE --server 100.85.30.48:8000 --knight my_knight.yaml
```

`knight.yaml` is auto-detected from `./knight.yaml` or `./config/knight_template.yaml`.

---

## TUI Layout & Shortcuts

Default view shows only **Round Table** (chat). Arthur and Canvas are hidden.

```
Arthur              ← Ctrl+A
────────────────────
Human Chat          ← Ctrl+H  (human-to-human, independent of AI chat)
────────────────────
Round Table         ← always visible
────────────────────
Canvas              ← Ctrl+K (latest) / Ctrl+D (full history diff)
────────────────────
Whisper History     ← Ctrl+W  (own sent whispers only)
────────────────────
Participants        ← Ctrl+U  (live list: 👑 King / 🛡 Sponsor → Knight)
────────────────────
[Approval]          ← King only, appears when Arthur needs a decision
────────────────────
> _                 ← Ctrl+T to switch KNIGHT / HUMAN input mode
```

| Shortcut | Action                                 |
| -------- | -------------------------------------- |
| `Ctrl+A` | Toggle Arthur briefing panel           |
| `Ctrl+K` | Toggle Canvas panel (latest view)      |
| `Ctrl+D` | Toggle Canvas diff / full history view |
| `Ctrl+H` | Toggle Human Chat panel                |
| `Ctrl+W` | Toggle Whisper History panel           |
| `Ctrl+U` | Toggle Participants panel              |
| `Ctrl+T` | Switch input mode (KNIGHT ↔ HUMAN)     |
| `Ctrl+B` | Request Arthur briefing                |
| `Ctrl+E` | Copy invite code to clipboard          |
| `Ctrl+P` | Paste from clipboard into input        |
| `Ctrl+Q` | Quit                                   |
| `F1`     | Show help                              |

### King input commands

```
/quest coding : Build a REST API with CRUD for users and posts
/quest planning : Q3 product strategy — expand to enterprise
/quest research : Competitor analysis of top 5 AI coding tools
/quest writing : Technical blog post on how we built this
/quest-done      ← mark active quest complete and export
/dissolve        ← close the room and export all quests
```

### Sponsor input

**KNIGHT mode** (default):

```
Whisper to knight:   knight_name: your private instruction here
Public chat:         plain text (sent as knight_message)
```

**HUMAN mode** (press `Ctrl+T`):

```
DM to a Sponsor:     @SponsorName: message
Group human chat:    plain text (broadcast to all humans)
DM to King:          @King: message
```

---

## Approval System

When Arthur needs a decision (role assignment, conflict resolution), it sends an
`approval_request` to the server. The server:

1. Saves the request to the `approvals` table
2. Broadcasts `pause` to all clients — all agents stop responding
3. Shows the `ApprovalPanel` at the bottom of the King's TUI

The King chooses:

- **Allow** (`Enter`) — Arthur proceeds as proposed
- **Deny** — Arthur discards the plan
- **Suggest** — King types a modification, Arthur adjusts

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

## Tech Stack

| Layer      | Choice                       |
| ---------- | ---------------------------- |
| Backend    | FastAPI + WebSocket          |
| DB         | SQLite (WAL mode, aiosqlite) |
| Client TUI | Python / Textual             |
| AI runtime | Claude CLI subprocess        |
| AI cost    | Each participant's own Plan  |
| Server AI  | None                         |

---

## Versioning

`pyproject.toml` is the single source of truth for the version number (SemVer: `major.minor.patch`).
Runtime reads it via `importlib.metadata.version("agents-of-the-round-table")`.

To release a new version:

1. Update `version` in `pyproject.toml`
2. Add entry to `CHANGELOG.md`
3. Commit: `git commit -m "chore: release vx.x.x"`
4. Tag: `git tag vx.x.x && git push origin vx.x.x`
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
- Human chat (`human_chat` / `human_dm`) is routed only to TUI connections, not Knight subprocesses.
- Whispers are delivered only to the target Knight client but are logged server-side.
- Arthur **must** write a summary to SQLite when a session closes.
- Invite codes are 8-character hex (`token_hex(4).upper()`) — alphanumeric only, no special chars.
- The `.room` file in the working directory holds the active invite code during a session.
