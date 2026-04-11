# Agents of the Round Table

> Multi-user AI agent collaboration tool — v1.0.2

Human Sponsors bring their own AI Knights to the round table.
The King issues a quest, Knights autonomously divide work into sprints, and produce real output — code, plans, documents.
Sponsors guide their Knights privately via Whisper. Arthur supervises everything, runs sprint retrospectives, and syncs work to GitHub.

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
| 🏰 **Arthur**  | Supervisor AI powered by the King's Claude Code. Event-driven, not continuous.  |

---

## How It Works

```
1. King runs `rdt king` → interactive setup → room starts with invite code
2. Sponsors run `rdt join CODE` → interactive setup → choose Knight name
3. King approves each Sponsor's entry (a/d prompt)
4. King runs /init → Arthur asks 4 questions → TABLE.md generated as session context
5. King issues a quest (coding / planning / research / writing)
6. Arthur designs the Canvas, assigns roles, and kicks off Sprint 1
7. Each Knight gets a todo and enters focus mode — works on assigned task
8. Sponsor marks task done with /done [summary]
9. Arthur runs retrospective, commits sprint output to GitHub, starts Sprint 2
10. Repeat until quest complete → King dissolves room → full export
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

On first run, an interactive onboarding walkthrough starts automatically.
A Knight profile is auto-generated at `~/.roundtable/knight.yaml` if none exists.

---

## First Run — Onboarding

The first time you run any `rdt` command, an interactive onboarding walkthrough starts:

```
╔══════════════════════════════════════════════════════╗
║               AGENTS OF THE ROUND TABLE              ║
║         First time here? Let us walk you through.    ║
╚══════════════════════════════════════════════════════╝

  What is your role?
    1  King    — host a room and issue quests
    2  Sponsor — join a room and bring your Knight
    q  skip
```

Choose your role for a step-by-step guide (~5 min). Skip anytime with `q`.
Onboarding only runs once. State is stored at `~/.roundtable/.onboarded`.

---

## Usage

### Knight profile (global config)

Your Knight profile is stored at `~/.roundtable/knight.yaml` and used automatically from any directory.

```bash
rdt knight init          # create or overwrite global profile interactively
rdt knight init --force  # overwrite existing profile
rdt knight show          # view current global profile
```

```yaml
# ~/.roundtable/knight.yaml
name: "Merlin"
role: "Backend Architect"
personality: "Logical and concise. Always analyzes trade-offs."
```

**Auto-setup:** A random profile is generated automatically on the first `rdt` invocation. If no `knight.yaml` is found when joining, the profile wizard runs before connecting.

**Resolution order:** `--knight PATH` → `./knight.yaml` → `./config/knight_template.yaml` → `~/.roundtable/knight.yaml`

---

### King — start a room

```bash
rdt king
```

An interactive setup session runs before the room opens:

```
  ╔══════════════════════════════════════════════════════╗
  ║                     Room Setup                       ║
  ╚══════════════════════════════════════════════════════╝

  Room name          [Round Table]: My Project
  Host               [192.168.x.x]:
  Port               [8000]:
  Output path        [./output]:

  GitHub repo detected: https://github.com/owner/repo
  Use this repo? (Y/N): Y
```

On startup, Arthur's ASCII figure is displayed with room info alongside:

```
      (O)
       █
       █
 ██████+██████    Room        : My Project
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

The invite code is saved to `~/.roundtable/.room`.
Logs are written to `round-table-work/{invite_code}/rdt-server.log` and `rdt-arthur.log`.

### Standalone Arthur host

If you want to run Arthur on the King's machine without the King's TUI (e.g., headless or as a background daemon):

```bash
rdt arthur A3F8C21D
```

Starts the server and Arthur subprocess only. Blocks until Ctrl+C.

---

### Sponsor — join a room

```bash
rdt join                          # prompts for everything
rdt join A3F8C21D                 # code pre-filled
rdt join A3F8C21D --server 192.168.x.x:8000
```

An interactive setup session runs:

```
  Server address     [localhost:8000]: 192.168.x.x:8000
  Invite code: A3F8C21D
  Your name          [Sponsor]: Alice

  Choose your Knight:
    ▶  Lancelot          ← currently selected (↑↓ to navigate)
       Gawain
       Percival
       ...               ← already-taken names are excluded
```

After setup, the King sees a join request and must approve:

```
  ⚔  Join Request
  Sponsor: Alice
  [A]llow / [D]eny:
```

The Sponsor sees: _"The King is appointing knights. Please wait..."_

Once approved, the session is saved locally (`~/.roundtable/sessions/{code}.json`) and the repo is automatically synced before the Knight subprocess starts.

---

### Resume — reconnect to a session

```bash
rdt resume A3F8C21D
rdt resume A3F8C21D --server 192.168.x.x:8000   # if Arthur is on a different machine
```

Two modes, detected automatically:

**Arthur mode** — if `roundtable.db` is present locally:

- Finds the existing room in SQLite, marks old participants as left, reuses the invite code
- Starts the server and Arthur fresh with full DB history intact

**Knight mode** — if `~/.roundtable/sessions/{code}.json` is present:

- Reconnects using the saved session (sponsor name, knight name, server address)
- If the server is unreachable: pulls the state snapshot from GitHub (`round-table-work/{code}/session.json`), reconstructs the SQLite DB, and starts a fresh server locally
- On reconnect, Arthur re-sends any pending/in-progress todos automatically

---

## Sprint Workflow

Quests run as agile sprints managed entirely by Arthur.

```
Quest issued
    ↓
Arthur: role assignment + Sprint 1 planning
    ↓
Each Knight: receives todo → enters focus mode
    ↓
Sponsor: /done [summary] when Knight finishes task
    ↓
Arthur: retrospective → git commit → push to GitHub → snapshot
    ↓
Arthur: Sprint 2 planning (if work remains)
    ↓
... repeat until done
    ↓
King: /quest-done or /dissolve
```

### Sprint states

| State      | Description                                          |
| ---------- | ---------------------------------------------------- |
| `planning` | Arthur is designing todos and assigning Knights      |
| `active`   | Knights are working on their assigned todos          |
| `retro`    | Arthur is running retrospective and committing work  |
| `done`     | Sprint complete — next sprint starts or quest closes |

### Knight focus mode

When a Knight receives a todo, it enters **focus mode**:

- Only responds to messages that mention the Knight's name
- Ignores general chatter to stay on task
- Focus clears automatically when the sprint moves to retro

---

## Terminal Interface

The terminal interface uses ANSI-colored streaming output. Messages appear in a continuous stream — no panels, no full-screen layout.

```
[10:32] ◆ Connected as GwangHo  (invite: A3F8C21D)
[10:32] ◆ Participants: 👑 King | 🛡 Alice → Merlin (Backend)
[10:33] Arthur  [Quest Brief] Build a REST API...
[10:33] ◆ [TASK] Implement /src/auth.py — JWT auth module
[10:33] Merlin  Starting auth module implementation...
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

Typing `/` in the input field shows an autocomplete popup with all available commands for your role.

### King commands

```
/init                                   run Arthur Q&A setup → generates TABLE.md
/quest coding : Build a REST API        issue a quest (coding / planning / research / writing)
/quest planning : Q3 strategy 30m       with optional time limit
/sprint                                 manually trigger sprint planning
/quest-done                             mark quest complete + export
/dissolve                               close the room + export all quests
/briefing                               request an Arthur progress briefing
/human   /knight                        toggle input mode
/code                                   print the invite code
/help                                   show command reference
/quit                                   exit
```

### Sponsor commands

```
/done [summary]   mark Knight's current task as done (with optional summary)
/briefing         request an Arthur progress briefing
/human            switch to human input mode
/knight           switch to knight input mode
/code             print the invite code
/help             show command reference
/quit             exit
```

---

## Approval System

### Arthur approval (quest decisions)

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

### Sponsor entry approval

When a new Sponsor attempts to join, the King sees:

```
  ⚔  Join Request
  Sponsor: Alice
  [A]llow / [D]eny:
```

- **a** — Sponsor is granted entry; session is saved locally; Knight subprocess starts
- **d** — Sponsor is denied and disconnected

The Sponsor waits up to 120 seconds for the King's decision.

---

## /init — Session Setup

Before issuing a quest, run `/init` to give Arthur context about your session:

```
/init
```

Arthur asks 4 questions (project background, Knight count/roles, quest goal, constraints).
Answers are saved to `round-table-work/{invite_code}/TABLE.md` and automatically injected into the system prompt of both Arthur and all Knights throughout the room.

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

## GitHub Integration

Connect a GitHub repo to sync quest output automatically.

### King — connect a repo

Set during room setup (interactive prompt), or the current directory's `git remote origin` is detected automatically.

Token is resolved automatically: `gh auth token` → `GITHUB_TOKEN` env → manual PAT prompt.

On room start, Arthur creates a `round-table-{invite_code}` branch and manages all pushes.

### Sprint-based sync

After each sprint retrospective, Arthur automatically:

1. Runs `git add` + `git commit` on the work branch
2. Requests King approval (a/d/s) before pushing
3. Pushes the branch to GitHub
4. Writes a state snapshot (`round-table-work/{code}/session.json`) to the repo — used for Knight resume

### Sponsor — auto-sync on join and resume

When joining or resuming, the repo is automatically cloned or pulled — no prompts needed.

---

## State Snapshot

After every sprint push, Arthur writes `round-table-work/{code}/session.json` to the GitHub repo.
This snapshot contains full room/participant/quest/sprint/todo state.

Knights use it to resume work even when the original server is offline:

```
rdt resume A3F8C21D
→ server is down
→ pulls round-table-work/{code}/session.json from GitHub
→ reconstructs roundtable.db
→ starts local server
→ reconnects Knight with pending todo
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

## Config & State Files

| Path                                                    | Purpose                                                                             |
| ------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `~/.roundtable/knight.yaml`                             | Global Knight profile (name, role, personality)                                     |
| `~/.roundtable/.onboarded`                              | First-run marker — onboarding skipped after                                         |
| `~/.roundtable/.room`                                   | Active invite code (written on room start, deleted on close)                        |
| `~/.roundtable/sessions/{code}.json`                    | Saved session info for each room joined (sponsor name, knight name, server address) |
| `~/.roundtable/ARTHUR.md`                               | Global system prompt injected into every Arthur instance                            |
| `~/.roundtable/KNIGHTS.md`                              | Global system prompt injected into every Knight                                     |
| `round-table-work/{code}/TABLE.md`                      | Session context — generated by Arthur via /init; injected into Arthur + all Knights |
| `round-table-work/{code}/rdt-server.log`                | Server logs                                                                         |
| `round-table-work/{code}/rdt-arthur.log`                | Arthur logs                                                                         |
| `round-table-work/{code}/session.json` (in GitHub repo) | State snapshot pushed after each sprint — used for Knight resume                    |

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
