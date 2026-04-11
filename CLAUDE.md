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
│       ├── app.py           # Terminal interface (prompt_toolkit + ANSI)
│       └── widgets.py       # Unused — kept for import compatibility
├── config/
│   └── knight_template.yaml # Knight definition template (name/role/personality)
├── cli.py                   # rdt / round-table / roundtable CLI entry point
├── TABLE.md                 # Session context file — auto-generated by Arthur via /init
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

Knight profile resolution order:

1. `--knight PATH` (explicit)
2. `./knight.yaml` (current directory)
3. `./config/knight_template.yaml` (current directory)
4. `~/.config/rdt/knight.yaml` (global fallback)

If none found, the profile wizard runs automatically before connecting.

### Knight profile management

```bash
rdt knight init           # create global profile interactively
rdt knight init --force   # overwrite existing global profile
rdt knight show           # print current global profile
```

Global profile is saved to `~/.config/rdt/knight.yaml` and applies from any directory.

---

## Terminal Interface

The client uses **prompt_toolkit + ANSI** for colored streaming output.
No full-screen panels. Messages appear in a continuous stream; the input line stays at the bottom.

```
[10:32] ◆ Connected as GwangHo  (invite: A3F8C21D)
[10:33] Arthur  [Quest Brief] Build a REST API...
[10:33] Merlin  I'll handle /src/api.py
> _
```

### King commands

```
/init                                   run Arthur Q&A setup → generates TABLE.md
/quest coding : Build a REST API        issue a quest (coding / planning / research / writing)
/quest planning : Q3 strategy 30m       with optional time limit (e.g. 30m, 1h)
/phase-done                             push current phase to GitHub (if repo connected)
/quest-done                             mark active quest complete and export
/dissolve                               close the room and export all quests
/briefing                               request Arthur progress briefing
/human   /knight                        toggle input mode
/code                                   print invite code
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

When Arthur needs a decision (role assignment, conflict resolution), it sends an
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
- Human chat (`human_chat` / `human_dm`) is routed only to terminal connections, not Knight subprocesses.
- Whispers are delivered only to the target Knight client but are logged server-side.
- Arthur **must** write a summary to SQLite when a session closes.
- Invite codes are 8-character hex (`token_hex(4).upper()`) — alphanumeric only, no special chars.
- The `.room` file in the working directory holds the active invite code during a session.
- Global knight profile lives at `~/.config/rdt/knight.yaml` — auto-generated on first `rdt` invocation. If absent on `rdt join`, the wizard runs automatically before connecting.
- Server logs go to `rdt-server.log`, Arthur logs to `rdt-arthur.log` in the working directory.
- `TABLE.md` in the working directory is auto-generated by Arthur via `/init` — provides shared session context for Knights and Arthur.
- `client/tui/widgets.py` is empty and kept only for import compatibility.
