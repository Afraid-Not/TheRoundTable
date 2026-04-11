"""
Agents of the Round Table — Terminal Interface

prompt_toolkit for input, ANSI for colored output.
All messages stream naturally into stdout; no full-screen panels.

Modes
  KNIGHT (default): knight_name: msg → Whisper | plain text → chat
  HUMAN:            @name: msg → DM   | plain text → group chat

Commands
  /quest [type] : description [30m|1h]   King only
  /quest-done  /phase-done  /dissolve    King only
  /human  /knight                        toggle input mode
  /briefing                              request Arthur briefing
  /code                                  print invite code
  /help  /quit
"""

import asyncio
import json
import re
import shutil
from datetime import datetime
from typing import Callable

import websockets
from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import ANSI, FormattedText
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style

_TOOLBAR_STYLE = Style.from_dict({"bottom-toolbar": "noreverse fg:ansidarkgray"})

_KING_COMMANDS: dict[str, str] = {
    "/init":       "setup session (TABLE.md) via Arthur Q&A",
    "/quest":      "issue a quest — /quest [type] : description [30m|1h]",
    "/quest-done": "mark active quest complete",
    "/phase-done": "push current phase to GitHub",
    "/dissolve":   "close the room and export",
    "/briefing":   "request Arthur progress briefing",
    "/sprint":     "trigger sprint planning manually",
    "/human":      "switch to human input mode",
    "/knight":     "switch to knight input mode",
    "/code":       "print invite code",
    "/help":       "show help",
    "/quit":       "quit",
}

_SPONSOR_COMMANDS: dict[str, str] = {
    "/done":     "report current todo complete to Arthur — /done [optional summary]",
    "/human":    "switch to human input mode",
    "/knight":   "switch to knight input mode",
    "/briefing": "request Arthur progress briefing",
    "/code":     "print invite code",
    "/help":     "show help",
    "/quit":     "quit",
}


class _SlashCompleter(Completer):
    def __init__(self, commands: dict[str, str]) -> None:
        self._commands = commands

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        for cmd, desc in self._commands.items():
            if cmd.startswith(text):
                yield Completion(
                    cmd,
                    start_position=-len(text),
                    display=cmd,
                    display_meta=desc,
                )

# ── ANSI ──────────────────────────────────────────────────────────────────────
_R   = "\033[0m"
_DIM = "\033[2m"
_B   = "\033[1m"
_YEL = "\033[33m"
_CYA = "\033[36m"
_MAG = "\033[35m"
_GRN = "\033[32m"
_RED = "\033[31m"
_BLU = "\033[34m"

_SENDER_COLOR = {
    "Arthur": _YEL,
    "◆":      _DIM,
}

def _p(text: str) -> None:
    """Print with ANSI support (works on Windows via prompt_toolkit)."""
    print_formatted_text(ANSI(text))

def _cols() -> int:
    return shutil.get_terminal_size().columns

def _ts() -> str:
    return datetime.now().strftime("%H:%M")

def _msg(sender: str, content: str, color: str = "") -> None:
    c = color or _SENDER_COLOR.get(sender, "")
    _p(f"{_DIM}[{_ts()}]{_R} {c}{_B}{sender}{_R}  {c}{content}{_R}")

def _sys(content: str) -> None:
    _p(f"{_DIM}[{_ts()}] ◆ {content}{_R}")

def _fmt_time(s: int) -> str:
    if s < 60:
        return f"{s}s"
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{m}m{sec}s" if sec else f"{m}m"
    h, rem = divmod(s, 3600)
    m = rem // 60
    return f"{h}h{m}m" if m else f"{h}h"

def _help(role: str) -> None:
    if role == "king":
        _p(f"""
{_DIM}  /init                                   setup session (TABLE.md) via Arthur Q&A
  /quest [type] : description [30m|1h]   issue a quest
  /quest-done                             mark active quest complete
  /phase-done                             push phase to GitHub
  /dissolve                               close the room
  /human   /knight                        toggle input mode
  /briefing                               request Arthur briefing
  /code                                   print invite code{_R}
""")
    else:
        _p(f"""
{_DIM}  knight_name: message   whisper to a specific knight
  plain text             send as public knight chat
  /human   /knight       toggle input mode
  /code                  print invite code{_R}
""")


class RoundTableApp:
    """prompt_toolkit terminal interface — replaces Textual TUI."""

    def __init__(
        self,
        server_url: str,
        invite_code: str,
        knight_name: str,
        sponsor_name: str,
        role: str,
        join_payload: dict,
        on_knight_start: Callable | None = None,
        session_info: dict | None = None,
    ):
        self.server_url = server_url
        self.invite_code = invite_code
        self.knight_name = knight_name
        self.sponsor_name = sponsor_name
        self.role = role
        self.join_payload = join_payload
        self._on_knight_start = on_knight_start
        self._session_info = session_info  # saved to disk on join_approved

        self._ws = None
        self._session: PromptSession | None = None
        self._input_mode = "knight"
        self._approval_id: int | None = None
        self._dissolved = False
        self._awaiting_suggestion = False
        self._init_in_progress = False
        self._pending_join: dict | None = None  # pending sponsor join request (King side)
        self._running = True
        self._knight_name = knight_name  # shorthand alias used in todo reporting
        self._current_todo_id: int = 0   # updated when todo_assign / sprint_start arrives

    # ── session persistence ───────────────────────────────────────────────────

    def _save_session(self) -> None:
        """Save session info to ~/.roundtable/sessions/{code}.json on approval."""
        if self.role != "sponsor" or not self._session_info:
            return
        import json as _json
        from pathlib import Path as _P
        from datetime import datetime as _dt
        sessions_dir = _P.home() / ".roundtable" / "sessions"
        sessions_dir.mkdir(parents=True, exist_ok=True)
        data = {**self._session_info, "joined_at": _dt.now().isoformat()}
        (sessions_dir / f"{self.invite_code}.json").write_text(
            _json.dumps(data, indent=2), encoding="utf-8"
        )

    # ── public entry point ────────────────────────────────────────────────────

    def run(self) -> None:
        if self.role == "sponsor":
            # Show brief connecting info — knight subprocess starts after King approves
            _p(f"\n{_YEL}{_B}  Agents of the Round Table{_R}")
            _p(f"  Joining room {_B}{self.invite_code}{_R} as {_B}{self.sponsor_name}{_R} / Knight: {_B}{self.knight_name}{_R}\n")
        try:
            asyncio.run(self._main())
        except KeyboardInterrupt:
            pass

    # ── lobby ─────────────────────────────────────────────────────────────────

    def _lobby(self) -> None:
        _p(f"\n{_YEL}{_B}  Agents of the Round Table{_R}")
        _p(f"  Room: {self.invite_code}\n")
        name = input(f"  Your Knight name [{self.knight_name}]: ").strip() or self.knight_name
        self.knight_name = name
        role = self.join_payload.get("knight_role", "")
        personality = self.join_payload.get("knight_personality", "")
        if self._on_knight_start:
            self._on_knight_start(name, role, personality)
        print()

    # ── async main ────────────────────────────────────────────────────────────

    async def _main(self) -> None:
        cmds = _KING_COMMANDS if self.role == "king" else _SPONSOR_COMMANDS
        self._session = PromptSession(
            style=_TOOLBAR_STYLE,
            completer=_SlashCompleter(cmds),
            complete_while_typing=True,
        )

        with patch_stdout():
            ws_task = asyncio.create_task(self._ws_loop())

            while self._running:
                try:
                    text = await self._session.prompt_async(
                        self._prompt(),
                        bottom_toolbar=lambda: FormattedText([("class:bottom-toolbar", "─" * _cols())]),
                    )
                    text = text.strip()
                    if text:
                        await self._handle_input(text)
                except EOFError:
                    break
                except KeyboardInterrupt:
                    break
                except Exception:
                    pass

            ws_task.cancel()
            try:
                await ws_task
            except asyncio.CancelledError:
                pass

    def _prompt(self) -> FormattedText:
        sep = ("ansibrightblack", "─" * _cols() + "\n")
        if self._pending_join is not None:
            return FormattedText([sep, ("ansiyellow", "  [A]llow / [D]eny: ")])
        if self._awaiting_suggestion:
            return FormattedText([sep, ("ansiyellow", "  Suggestion: ")])
        if self._approval_id is not None:
            return FormattedText([sep, ("ansiyellow", "  [A]llow / [D]eny / [S]uggest: ")])
        if self._input_mode == "human":
            return FormattedText([sep, ("ansigreen bold", "[H]"), ("", " > ")])
        return FormattedText([sep, ("", "> ")])

    # ── websocket loop ────────────────────────────────────────────────────────

    async def _ws_loop(self) -> None:
        uri = f"{self.server_url}/ws/{self.invite_code}"
        _sys(f"Connecting to {uri} ...")
        try:
            async with websockets.connect(uri) as ws:
                self._ws = ws
                await ws.send(json.dumps(self.join_payload))
                name = self.knight_name or self.sponsor_name
                _sys(f"Connected as {_B}{name}{_R}{_DIM}  (invite: {self.invite_code}){_R}")
                _help(self.role)

                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    await self._dispatch(msg)

        except websockets.ConnectionClosed:
            _sys("Connection closed.")
        except Exception as e:
            _sys(f"Error: {e}")
        finally:
            self._ws = None

    # ── message dispatch ──────────────────────────────────────────────────────

    async def _dispatch(self, msg: dict) -> None:
        t       = msg.get("type", "")
        sender  = msg.get("from", "")
        content = msg.get("content", "")

        if t in ("arthur_decision", "arthur_summary"):
            _msg("Arthur", content, _YEL)
            if "[/init]" in content:
                self._init_in_progress = True
            if "[/init complete]" in content:
                self._init_in_progress = False

        elif t == "knight_message":
            color = _CYA if sender == self.knight_name else ""
            _msg(sender, content, color)

        elif t == "pause":
            approval_id = msg.get("approval_id")
            ctx = msg.get("context", "")
            if self.role == "king" and approval_id is not None:
                self._approval_id = approval_id
                _p(f"\n{_YEL}{_B}  ⚡ Approval requested:{_R}")
                _p(f"  {content}")
                if ctx:
                    _p(f"{_DIM}  {ctx}{_R}")
                _p("")
            _sys("⏸  Waiting for King's approval...")

        elif t == "resume":
            self._approval_id = None
            self._awaiting_suggestion = False
            label = {"allow": "✓ Approved", "deny": "✗ Denied", "partial": "◎ Modified"}.get(
                msg.get("decision", "allow"), "Resumed"
            )
            _sys(f"▶  {label}")

        elif t == "system":
            _sys(content)
            if "dissolved" in content.lower():
                self._running = False
                if self._session and self._session.app.is_running:
                    self._session.app.exit()

        elif t == "pending_join":
            # King receives a sponsor join request
            pid = msg.get("participant_id")
            sponsor = msg.get("sponsor_name", "?")
            self._pending_join = msg
            _p(f"\n{_YEL}{_B}  ⚔  Join Request{_R}")
            _p(f"  Sponsor: {_B}{sponsor}{_R}")
            _p(f"  {_YEL}[A]llow / [D]eny{_R}\n")

        elif t == "room_dissolved":
            _sys(msg.get("content", "The Round Table is dissolved."))
            self._dissolved = True
            self._running = False
            if self._session and self._session.app.is_running:
                self._session.app.exit()

        elif t == "king_disconnected":
            _sys(msg.get("content", "King has disconnected. Session paused."))

        elif t == "join_pending":
            _sys(msg.get("content", "The King is appointing knights. Please wait..."))

        elif t == "join_approved":
            _sys("You have been granted entry to the round table.")
            self._save_session()
            if self._on_knight_start:
                role_val = self.join_payload.get("knight_role", "")
                personality = self.join_payload.get("knight_personality", "")
                self._on_knight_start(self.knight_name, role_val, personality)

        elif t == "join_denied":
            _sys(msg.get("content", "The King has denied your entry."))
            self._running = False
            if self._session and self._session.app.is_running:
                self._session.app.exit()

        elif t == "whisper":
            _msg(f"Whisper from {sender}", content, _MAG)

        elif t == "canvas_update":
            canvas = msg.get("canvas", [])
            if canvas:
                parts = "  ".join(
                    f"{'✓' if e.get('approved_by_arthur') else '⏳'} [{e.get('section', '')}]"
                    for e in canvas
                )
                _sys(f"Canvas → {parts}")

        elif t == "canvas_history":
            history = msg.get("history", [])
            if not history:
                _sys("Canvas: no history.")
                return
            current_section = None
            for entry in history:
                section = entry.get("section", "")
                content = entry.get("content", "")
                author  = entry.get("author_name", "?")
                ts      = (entry.get("created_at") or "")[:16]
                mark    = "✓" if entry.get("approved_by_arthur") else "⏳"
                if section != current_section:
                    current_section = section
                    _p(f"\n{_CYA}{_B}── {section} ──{_R}")
                preview = content[:120].replace("\n", " ↵ ")
                _p(f"  {_DIM}{mark} [{ts}]{_R} {_B}{author}:{_R} {preview}")

        elif t == "participants_update":
            parts = msg.get("participants", [])
            lines = []
            for p in parts:
                if p.get("role") == "king":
                    lines.append("👑 King")
                else:
                    name   = p.get("display", "?")
                    knight = p.get("knight", "")
                    krole  = p.get("knight_role", "")
                    suffix = (f" → {knight}" + (f" ({krole})" if krole else "")) if knight else " (connecting...)"
                    lines.append(f"🛡 {name}{suffix}")
            _sys("Participants: " + " | ".join(lines))

        elif t == "github_pull_notify":
            branch = msg.get("branch", "")
            phase  = msg.get("phase", 1)
            _msg("◆", f"[GitHub] Phase {phase} pushed → git pull origin {branch}", _GRN)

        elif t == "human_chat":
            _msg(sender, content, _GRN)

        elif t == "human_dm":
            dm_to = msg.get("to", "")
            label = f"DM {sender} → {dm_to}" if dm_to else sender
            _msg(label, content, _BLU)

        elif t == "todo_assign":
            if msg.get("knight_name") == self._knight_name:
                self._current_todo_id = msg.get("todo_id", 0)
                task = msg.get("task", "")
                prefix = "◆ [RESUMED TASK]" if msg.get("resumed") else "◆ [TASK]"
                _p(f"{_DIM}[{_ts()}]{_R} {_CYA}{prefix} {task}{_R}")

        elif t == "role_assigned":
            knight_name_ra = msg.get("knight_name", "")
            role_ra        = msg.get("role", "")
            personality_ra = msg.get("personality", "")
            if knight_name_ra == self._knight_name:
                _sys(f"[Role Assigned] Your Knight's role: {role_ra} — {personality_ra}")
            else:
                _sys(f"[Role Assigned] {knight_name_ra}: {role_ra}")

        elif t == "sprint_start":
            number = msg.get("number", 1)
            todos = msg.get("todos", [])
            my_todo = next(
                (td for td in todos if td.get("knight_name") == self._knight_name),
                None,
            )
            if my_todo:
                self._current_todo_id = my_todo.get("todo_id", 0)
            n = len(todos)
            _sys(f"Sprint {number} started — {n} todo{'s' if n != 1 else ''} assigned")

        elif t == "sprint_retro":
            self._current_todo_id = 0
            _sys("Sprint retrospective — all Knights finished")

        elif t == "git_committed":
            commit_hash = msg.get("commit_hash", "")
            _sys(f"Git committed: {commit_hash}")

    # ── input handling ────────────────────────────────────────────────────────

    async def _handle_input(self, text: str) -> None:
        if self._pending_join is not None:
            await self._handle_join_approval(text)
            return

        if self._approval_id is not None:
            await self._handle_approval(text)
            return

        if text.startswith("/"):
            await self._handle_command(text)
            return

        if self._input_mode == "human":
            await self._send_human(text)
            return

        if self.role == "king":
            if self._init_in_progress:
                if self._ws:
                    await self._ws.send(json.dumps({"type": "init_answer", "content": text}))
                return
            _sys("Use /quest, /quest-done, /phase-done, /dissolve, /init — or /help")
            return

        await self._send_knight(text)

    async def _handle_join_approval(self, text: str) -> None:
        t = text.strip().lower()
        pid = self._pending_join.get("participant_id")
        sponsor = self._pending_join.get("sponsor_name", "?")
        if t == "a":
            if self._ws:
                await self._ws.send(json.dumps({
                    "type": "join_approval",
                    "participant_id": pid,
                    "decision": "allow",
                }))
            _sys(f"✓ {sponsor} allowed.")
            self._pending_join = None
        elif t == "d":
            if self._ws:
                await self._ws.send(json.dumps({
                    "type": "join_approval",
                    "participant_id": pid,
                    "decision": "deny",
                }))
            _sys(f"✗ {sponsor} denied.")
            self._pending_join = None
        else:
            _p(f"  {_B}a{_R} allow   {_B}d{_R} deny")

    async def _handle_approval(self, text: str) -> None:
        t = text.strip().lower()
        if self._awaiting_suggestion:
            if self._ws:
                await self._ws.send(json.dumps({
                    "type": "approval_response",
                    "approval_id": self._approval_id,
                    "decision": "partial",
                    "suggestion": text,
                }))
            _sys("Suggestion sent.")
            self._approval_id = None
            self._awaiting_suggestion = False
        elif t == "a":
            if self._ws:
                await self._ws.send(json.dumps({
                    "type": "approval_response",
                    "approval_id": self._approval_id,
                    "decision": "allow",
                }))
            _sys("✓ Approved.")
            self._approval_id = None
        elif t == "d":
            if self._ws:
                await self._ws.send(json.dumps({
                    "type": "approval_response",
                    "approval_id": self._approval_id,
                    "decision": "deny",
                }))
            _sys("✗ Denied.")
            self._approval_id = None
        elif t == "s":
            self._awaiting_suggestion = True
        else:
            _p(f"  {_B}a{_R} allow   {_B}d{_R} deny   {_B}s{_R} suggest")

    async def _handle_command(self, text: str) -> None:
        cmd = text.split()[0].lower()

        if cmd in ("/quit", "/exit", "/q"):
            self._running = False
            return

        if cmd == "/human":
            self._input_mode = "human"
            _sys("Human mode — @name: DM | plain text: group chat")
            return

        if cmd == "/knight":
            self._input_mode = "knight"
            _sys("Knight mode — knight_name: msg (whisper) | plain text: chat")
            return

        if cmd == "/briefing":
            if self._ws:
                await self._ws.send(json.dumps({"type": "briefing_request"}))
                _sys("Briefing requested.")
            return

        if cmd == "/code":
            print(f"  Invite code: {_B}{self.invite_code}{_R}")
            return

        if cmd == "/help":
            _help(self.role)
            return

        if cmd == "/init":
            if self._ws:
                await self._ws.send(json.dumps({"type": "init_request"}))
                _sys("Init started — answer Arthur's questions to set up the session.")
            return

        if cmd == "/dissolve":
            if self._ws:
                await self._ws.send(json.dumps({"type": "dissolve"}))
                _sys("Dissolve command sent.")
            return

        if cmd == "/phase-done":
            if self._ws:
                await self._ws.send(json.dumps({"type": "phase_done"}))
                _sys("Phase done — Arthur will push to GitHub.")
            return

        if cmd == "/quest-done":
            if self._ws:
                await self._ws.send(json.dumps({"type": "quest_done"}))
                _sys("Quest marked as done.")
            return

        if cmd == "/quest":
            await self._send_quest(text)
            return

        if cmd == "/done":
            await self._send_todo_done(text)
            return

        if cmd == "/sprint":
            if self._ws:
                await self._ws.send(json.dumps({"type": "sprint_planning_request"}))
                _sys("Sprint planning requested.")
            return

        _sys(f"Unknown command: {cmd}. Type /help for help.")

    async def _send_quest(self, text: str) -> None:
        QUEST_TYPES = {"coding", "planning", "research", "writing"}
        rest = text[len("/quest"):].strip()
        if ": " not in rest:
            _sys("Usage: /quest [type] : description [30m|1h]")
            return

        left, _, description = rest.partition(": ")
        quest_type  = left.strip().lower()
        quest_type  = quest_type if quest_type in QUEST_TYPES else "coding"
        description = description.strip()

        time_limit = None
        m = re.search(r'\b(\d+)(h|m|s)\s*$', description)
        if m:
            val, unit = int(m.group(1)), m.group(2)
            time_limit  = val * {"h": 3600, "m": 60, "s": 1}[unit]
            description = description[:m.start()].strip()

        if not description:
            _sys("Usage: /quest [type] : description [30m|1h]")
            return

        title   = description if len(description) <= 60 else description[:60] + "…"
        payload = {"type": "quest", "title": title, "description": description, "quest_type": quest_type}
        if time_limit:
            payload["time_limit_seconds"] = time_limit

        if self._ws:
            await self._ws.send(json.dumps(payload))
        time_note = f" ⏱{_fmt_time(time_limit)}" if time_limit else ""
        _msg("King", f"Quest issued: [{quest_type}] {title}{time_note}", _GRN)

    async def _send_todo_done(self, text: str) -> None:
        summary = text[len("/done"):].strip()
        payload = {
            "type": "todo_done",
            "knight_name": self._knight_name,
            "todo_id": self._current_todo_id,
            "summary": summary,
        }
        if self._ws:
            await self._ws.send(json.dumps(payload))
        _sys("Reported to Arthur: todo complete")

    async def _send_knight(self, text: str) -> None:
        if ":" in text:
            target, _, message = text.partition(":")
            target, message = target.strip(), message.strip()
            if target and message and " " not in target:
                if self._ws:
                    await self._ws.send(json.dumps({
                        "type": "whisper",
                        "target_knight": target,
                        "content": message,
                    }))
                _msg(f"→ {target}", message, _MAG)
                return
        if self._ws:
            await self._ws.send(json.dumps({"type": "knight_message", "content": text}))

    async def _send_human(self, text: str) -> None:
        if text.startswith("@") and ":" in text:
            rest = text[1:]
            target, _, message = rest.partition(":")
            target, message = target.strip(), message.strip()
            if target and message:
                if self._ws:
                    await self._ws.send(json.dumps({
                        "type": "human_dm",
                        "target": target,
                        "content": message,
                    }))
                _msg(f"DM → {target}", message, _BLU)
                return
        if self._ws:
            await self._ws.send(json.dumps({"type": "human_chat", "content": text}))
