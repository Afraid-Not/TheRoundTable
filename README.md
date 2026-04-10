# Agents of the Round Table

> Multi-user AI agent collaboration tool — v0.2.0

Human Sponsors bring their own AI Knights to the round table.
The King issues a quest, and the Knights autonomously divide roles, form mini-teams, and produce real output — code, plans, documents.
Sponsors guide their Knights privately via Whisper. Arthur supervises everything and reports to the King.

---

## Core Philosophy

> "The platform takes nothing"

- **No API key required** — every participant uses their own Claude Code Plan
- **Server is a relay only** — no AI calls, just message routing and logging
- **Each pays their own way** — King pays for Arthur, Sponsors pay for their Knights
- **Output stays local** — on dissolution, everything is exported to the King's machine

---

## Roles

| Role           | Description                                                                     |
| -------------- | ------------------------------------------------------------------------------- |
| 👑 **King**    | Hosts the room. Issues quests, oversees via Arthur. Has no Knight of their own. |
| 🧑 **Sponsor** | Human participant. Designs a Knight and steers it via private Whisper messages. |
| ⚔️ **Knight**  | Sponsor's AI agent. Does the actual work at the round table.                    |
| 🏰 **Arthur**  | Supervisor AI powered by the King's Claude Code. One instance per session.      |

---

## How It Works

```
1. King starts a room → invite code is generated
2. Sponsors join with their knight.yaml
3. King issues a quest + picks a type (coding / planning / research / writing)
4. Arthur designs the Canvas structure and approves role assignments
5. Knights form mini-teams and start working in parallel
   ├── Chat Session: Knights discuss and debate
   └── Work Session: each Knight works independently
6. Sponsors whisper private instructions to their Knight at any time
7. Arthur intervenes on key events and delivers periodic progress briefings
8. Output accumulates in the shared Canvas
9. King dissolves the room (or runs /quest-done) → full log + Canvas exported
```

---

## Requirements

- Python 3.11+
- Claude Code (Pro plan or above) — one per participant
  - King: runs Arthur
  - Sponsor: runs their Knight

---

## Installation

```bash
git clone https://github.com/your-org/agents-of-the-round-table.git
cd agents-of-the-round-table
pip install -e .
```

---

## Usage

### King — start a room

```bash
rdt king
rdt king --name "My Room"
rdt king --name "My Room" --port 9000
rdt king --host 100.85.30.48
rdt king --host 100.85.30.48 --repo https://github.com/owner/repo   # GitHub integration
rdt king --output ./my-output                                         # custom output dir
rdt --version
```

On startup:

```
  Room : My Room
  Code : A3F8C21D
  LAN  : ws://192.168.x.x:8000
  Join : rdt join A3F8C21D --server 192.168.x.x:8000
```

The invite code is also saved to `.room` in the working directory.

### Sponsor — join a room

```bash
rdt join A3F8C21D                                      # localhost:8000
rdt join A3F8C21D --server 192.168.x.x:8000            # LAN
rdt join A3F8C21D --server 100.x.x.x:8000              # Tailscale
rdt join A3F8C21D --server 192.168.x.x:8000 --knight path/to/knight.yaml
```

`knight.yaml` is auto-detected from `./knight.yaml` or `./config/knight_template.yaml`.

### Knight configuration

```yaml
# knight.yaml
name: "Merlin"
role: "Backend Architect"
personality: "Logical and concise. Always analyzes trade-offs."
```

---

## TUI

Default view shows only the **Round Table** chat. All other panels are hidden until toggled.

```
Arthur              ← Ctrl+A
────────────────────
Human Chat          ← Ctrl+H  (human-to-human, separate from AI chat)
────────────────────
Round Table         ← always visible
────────────────────
Canvas              ← Ctrl+K  (latest view) / Ctrl+D (full history diff)
────────────────────
Whisper History     ← Ctrl+W  (your sent whispers)
────────────────────
Participants        ← Ctrl+U  (live participant list)
────────────────────
[Approval Panel]    ← King only, appears when Arthur needs a decision
────────────────────
> _                 ← Ctrl+T to switch KNIGHT / HUMAN input mode
```

### Shortcuts

| Shortcut | Action                             |
| -------- | ---------------------------------- |
| `Ctrl+A` | Toggle Arthur briefing panel       |
| `Ctrl+K` | Toggle Canvas panel                |
| `Ctrl+D` | Toggle Canvas diff / history view  |
| `Ctrl+H` | Toggle Human Chat panel            |
| `Ctrl+W` | Toggle Whisper History panel       |
| `Ctrl+U` | Toggle Participants panel          |
| `Ctrl+T` | Switch input mode (KNIGHT ↔ HUMAN) |
| `Ctrl+B` | Request Arthur briefing            |
| `Ctrl+E` | Copy invite code to clipboard      |
| `Ctrl+P` | Paste from clipboard into input    |
| `Ctrl+Q` | Quit                               |
| `F1`     | Show help                          |

### King commands

```
/quest coding : Build a REST API with CRUD for users and posts
/quest planning : Q3 product strategy — expand to enterprise
/quest research : Competitor analysis of top 5 AI coding tools
/quest writing : Technical blog post on how we built this
/phase-done                      ← push current phase to GitHub (if repo connected)
/quest-done                      ← mark active quest complete + export
/dissolve                        ← close the room + export all quests
```

### Sponsor — input modes

**KNIGHT mode** (default) — communicate with your Knight:

```
Merlin: focus on the authentication module   ← Whisper to Merlin
Hello everyone, let's start with the API     ← public knight_message
```

**HUMAN mode** (press `Ctrl+T` to switch) — talk to other humans:

```
@Alice: can you check Merlin's approach?     ← private DM to Sponsor Alice
Looks like we're almost done                 ← group human chat
```

---

## Approval System

When Arthur needs King input (role assignments, conflict resolution), it pauses all agents and surfaces an approval panel:

```
⚡ Approval Required — King's Decision
────────────────────────────────────────
Arthur proposes: assign Merlin → /src/api.py, Lancelot → /src/db.py

  [ ✓ Allow ]  [ ✗ Deny ]  [ ◎ Suggest ]
```

- **Allow** — Arthur proceeds as proposed
- **Deny** — Arthur discards the plan
- **Suggest** — King types a modification; Arthur adjusts and re-applies

All agents resume automatically once the King decides.

---

## Canvas

Shared output space, backed by SQLite. Append-only — overwrites need Arthur approval.
Section ownership is tracked: writing to another Knight's section triggers Arthur conflict mediation.

| Quest Type | Canvas Structure                            |
| ---------- | ------------------------------------------- |
| `coding`   | File tree + per-module sections + ownership |
| `planning` | Goals / Strategy / Action plan / Risks      |
| `research` | Per-topic findings + sources + synthesis    |
| `writing`  | TOC + per-chapter sections                  |

---

## GitHub Integration (optional)

Connect a GitHub repo to sync quest output automatically.

### King — connect a repo

```bash
rdt king --repo https://github.com/owner/repo
```

Token is resolved automatically: `gh auth token` → `GITHUB_TOKEN` env → manual PAT prompt.

On room start, Arthur creates a `round-table-{invite_code}` branch and manages all pushes.

### Sponsor — auto-sync on join

When joining a room that has a GitHub repo connected, you are prompted to clone or sync the repo before the TUI opens.

### Phase-based workflow

```
King: /phase-done    ← push current phase output to GitHub branch
                        Arthur handles git add/commit/push
                        Knights receive git pull command automatically
King: /dissolve      ← Arthur opens a PR and merges the work branch
```

---

## Output (on dissolution or /quest-done)

```
output/{invite_code}/
  quest_{id}/
    canvas.md         — Canvas content by section (Markdown)
    conversation.md   — Full conversation log (Markdown)
    summary.json      — Metadata + Canvas as JSON
    code/             — coding quests: actual file structure
      src/main.py
      src/api.py
```

---

## Tech Stack

| Layer      | Choice                      |
| ---------- | --------------------------- |
| Backend    | FastAPI + WebSocket         |
| Database   | SQLite (WAL, aiosqlite)     |
| TUI        | Textual                     |
| AI runtime | Claude CLI subprocess       |
| AI cost    | Each participant's own Plan |
| Server AI  | None                        |

---

## Contributing

| Branch        | Purpose                                     |
| ------------- | ------------------------------------------- |
| `main`        | Stable releases only — tagged with `vx.x.x` |
| `dev`         | Default branch — active development         |
| `feature/xxx` | Individual features — PR into `dev`         |

```
feature/xxx  →  dev  →  (release)  →  main  [tag vx.x.x]
```

---

## License

MIT
