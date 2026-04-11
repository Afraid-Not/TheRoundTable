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
3. King runs /init → Arthur asks 4 questions → TABLE.md is generated as session context
4. King issues a quest + picks a type (coding / planning / research / writing)
5. Arthur designs the Canvas structure and approves role assignments
6. Knights form mini-teams and start working in parallel
7. Sponsors whisper private instructions to their Knight at any time
8. Arthur intervenes on key events and delivers periodic progress briefings
9. Output accumulates in the shared Canvas
10. King dissolves the room (or runs /quest-done) → full log + Canvas exported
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

Once installed, `rdt` is available globally from any directory.

On first run, a Knight profile is auto-generated at `~/.config/rdt/knight.yaml`.

---

## Usage

### Knight profile (global config)

Your Knight profile is stored at `~/.config/rdt/knight.yaml` and used automatically from any directory.

```bash
rdt knight init          # create or overwrite global profile interactively
rdt knight init --force  # overwrite existing profile
rdt knight show          # view current global profile
```

```yaml
# ~/.config/rdt/knight.yaml
name: "Merlin"
role: "Backend Architect"
personality: "Logical and concise. Always analyzes trade-offs."
```

**Auto-setup:** A random profile is generated automatically on the first `rdt` invocation. If no `knight.yaml` is found when joining, the profile wizard runs before connecting.

**Resolution order:** `./knight.yaml` → `./config/knight_template.yaml` → `~/.config/rdt/knight.yaml`

---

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

Logs are written to `rdt-server.log` and `rdt-arthur.log` in the working directory.

### Sponsor — join a room

```bash
rdt join A3F8C21D                                      # localhost:8000
rdt join A3F8C21D --server 192.168.x.x:8000            # LAN
rdt join A3F8C21D --server 100.x.x.x:8000              # Tailscale
rdt join A3F8C21D --server 192.168.x.x:8000 --knight path/to/knight.yaml
```

On join, you are prompted to confirm your Knight name before connecting.

---

## Terminal Interface

The terminal interface uses ANSI-colored streaming output. Messages appear in a continuous stream — no panels, no full-screen layout.

```
[10:32] ◆ Connected as GwangHo  (invite: A3F8C21D)
[10:32] ◆ Participants: 👑 King | 🛡 Alice → Merlin (Backend)
[10:33] Arthur  [Quest Brief] Build a REST API...
[10:33] Merlin  I'll handle /src/api.py — Auth and CRUD endpoints.
> _
```

### Input modes

**KNIGHT mode** (default) — communicate with your Knight:

```
Merlin: focus on the auth module    ← Whisper to Merlin (private)
Hello, let's start with the schema  ← public knight chat
```

**HUMAN mode** (type `/human` to switch) — talk to other humans:

```
@Alice: can you check Merlin's approach?   ← private DM to Sponsor Alice
Looks like we're almost done               ← group human chat
```

Switch back with `/knight`.

### King commands

```
/init                                   run Arthur Q&A setup → generates TABLE.md
/quest coding : Build a REST API        issue a quest (coding / planning / research / writing)
/quest planning : Q3 strategy 30m       with optional time limit
/phase-done                             push current phase to GitHub (if repo connected)
/quest-done                             mark active quest complete + export
/dissolve                               close the room + export all quests
/briefing                               request an Arthur progress briefing
/human   /knight                        toggle input mode
/code                                   print the invite code
/help                                   show command reference
/quit                                   exit
```

### Sponsor commands

```
/human   /knight   toggle input mode
/code              print the invite code
/help              show command reference
/quit              exit
```

---

## Approval System

When Arthur needs King input (role assignments, conflict resolution), all agents pause and an approval prompt appears:

```
[10:35] ◆ ⏸  Waiting for King's approval...

  ⚡ Approval requested:
  Arthur proposes: assign Merlin → /src/api.py, Lancelot → /src/db.py

  [A]llow / [D]eny / [S]uggest:
```

- **a** — Arthur proceeds as proposed
- **d** — Arthur discards the plan
- **s** — King types a modification; Arthur adjusts and re-applies

All agents resume automatically once the King decides.

---

## /init — Session Setup

Before issuing a quest, run `/init` to give Arthur context about your session:

```
/init
```

Arthur asks 4 questions (project background, Knight count/roles, quest goal, constraints).
Answers are saved to `TABLE.md` in the working directory and used by Arthur and Knights as shared session context throughout the room.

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

When joining a room that has a GitHub repo connected, you are prompted to clone or sync the repo before connecting.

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
| Terminal   | prompt_toolkit + ANSI       |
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
