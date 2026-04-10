"""
Agents of the Round Table — TUI

Layout (all toggleable except Round Table):
┌─ Arthur ────────────────┐  Ctrl+A
├─ Human Chat ────────────┤  Ctrl+H
├─ Round Table ───────────┤  always visible
├─ Canvas ────────────────┤  Ctrl+K / Ctrl+D for diff
├─ Whisper History ───────┤  Ctrl+W
├─ Participants ──────────┤  Ctrl+U
├─ [Approval] ────────────┤  King only
├─ > _  [KNIGHT|HUMAN] ───┤  Ctrl+T to toggle mode
└─────────────────────────┘

Input modes:
  KNIGHT (default) — knight_name: message (whisper) | plain text (knight_message)
  HUMAN            — @name: message (DM) | plain text (group chat)
"""

import asyncio
import json
from typing import Callable

import websockets
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Header, Input, Label, RichLog, Rule, Static

from client.tui.widgets import (
    ApprovalPanel, ArthurPanel, CanvasPanel, ChatPanel,
    HumanChatPanel, ParticipantsPanel, WhisperPanel,
)


def _fmt_time(s: int) -> str:
    if s < 60:
        return f"{s}s"
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{m}m{sec}s" if sec else f"{m}m"
    h, rem = divmod(s, 3600)
    m = rem // 60
    return f"{h}h{m}m" if m else f"{h}h"


class LobbyScreen(Screen):
    """Pre-join screen for Sponsors to set knight name/role/personality."""

    CSS = """
    LobbyScreen {
        align: center middle;
        background: transparent;
    }
    #lobby-box {
        width: 60;
        height: auto;
        border: solid $accent;
        padding: 1 3;
    }
    #lobby-title {
        text-align: center;
        color: $accent;
        text-style: bold;
        margin-bottom: 1;
    }
    #lobby-subtitle {
        text-align: center;
        color: $text-muted;
        margin-bottom: 1;
    }
    .field-label {
        color: $text-muted;
        margin-top: 1;
    }
    #join-btn {
        margin-top: 2;
        width: 100%;
    }
    """

    def __init__(self, default_name: str, default_role: str, default_personality: str, invite_code: str):
        super().__init__()
        self._default_name = default_name
        self._default_role = default_role
        self._default_personality = default_personality
        self._invite_code = invite_code

    def compose(self) -> ComposeResult:
        with Vertical(id="lobby-box"):
            yield Label("Agents of the Round Table", id="lobby-title")
            yield Label(f"Room: {self._invite_code}", id="lobby-subtitle")
            yield Label("Your Knight Name", classes="field-label")
            yield Input(value=self._default_name, id="name-input", placeholder="e.g. Lancelot")
            yield Label("Role will be assigned by Arthur when the quest begins.", classes="field-label")
            yield Button("Join the Round Table", variant="primary", id="join-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "join-btn":
            self._submit()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def _submit(self) -> None:
        name = self.query_one("#name-input", Input).value.strip() or self._default_name
        self.app.apply_knight_info(name, self._default_role, self._default_personality)
        self.app.pop_screen()


class RoundTableApp(App):
    """Agents of the Round Table TUI"""

    CSS = """
    Screen {
        layout: vertical;
        background: transparent;
    }

    /* section containers */
    #arthur-section {
        height: 22%;
        display: none;
        background: transparent;
    }
    #human-chat-section {
        height: 20%;
        display: none;
        background: transparent;
    }
    #chat-section {
        height: 1fr;
        background: transparent;
    }
    #canvas-section {
        height: 30%;
        display: none;
        background: transparent;
    }
    #whisper-section {
        height: 18%;
        display: none;
        background: transparent;
    }
    #participants-section {
        height: 12%;
        display: none;
        background: transparent;
    }

    /* section labels */
    .section-label {
        height: 1;
        padding: 0 1;
        text-style: bold;
        background: transparent;
    }
    #lbl-arthur       { color: $accent; }
    #lbl-chat         { color: $primary; }
    #lbl-canvas       { color: $success; }
    #lbl-human-chat   { color: $secondary; }
    #lbl-whisper      { color: $warning; }
    #lbl-participants { color: $primary; }

    /* panels — no border, no scrollbar */
    #arthur-panel, #chat-panel, #canvas-panel,
    #human-chat-panel, #whisper-panel, #participants-panel {
        border: none;
        padding: 0 1;
        height: 1fr;
        background: transparent;
        scrollbar-size: 0 0;
    }

    /* divider */
    Rule {
        color: $surface-lighten-2;
        margin: 0;
        background: transparent;
    }

    /* input field */
    #input-row {
        height: 3;
        padding: 0 1;
        background: transparent;
        layout: horizontal;
        align-vertical: middle;
    }
    #input-prompt {
        width: auto;
        color: $warning;
        text-style: bold;
        background: transparent;
    }
    #whisper-input {
        width: 1fr;
        background: transparent;
        border: none;
    }

    /* status bar */
    #status-bar {
        height: 1;
        background: transparent;
        color: $text-muted;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("ctrl+c", "maybe_quit", "Quit", priority=True, show=False),
        Binding("ctrl+q", "quit", "Quit", priority=True, show=False),
        Binding("ctrl+a", "toggle_arthur", "Arthur", priority=True, show=False),
        Binding("ctrl+k", "toggle_canvas", "Canvas", priority=True, show=False),
        Binding("ctrl+d", "toggle_canvas_diff", "Diff", priority=True, show=False),
        Binding("ctrl+h", "toggle_human_chat", "HChat", priority=True, show=False),
        Binding("ctrl+w", "toggle_whisper", "Whisper", priority=True, show=False),
        Binding("ctrl+u", "toggle_participants", "Users", priority=True, show=False),
        Binding("ctrl+t", "toggle_input_mode", "Mode", priority=True, show=False),
        Binding("ctrl+b", "request_briefing", "Briefing", priority=True, show=False),
        Binding("ctrl+e", "copy_invite", "Copy Code", priority=True, show=False),
        Binding("ctrl+p", "paste_clipboard", "Paste", priority=True, show=False),
        Binding("f1", "help", "Help", priority=True, show=False),
    ]

    def __init__(
        self,
        server_url: str,
        invite_code: str,
        knight_name: str,
        sponsor_name: str,
        role: str,
        join_payload: dict,
        on_knight_start: Callable | None = None,
    ):
        super().__init__()
        self.server_url = server_url
        self.invite_code = invite_code
        self.knight_name = knight_name
        self.sponsor_name = sponsor_name
        self.role = role
        self.join_payload = join_payload
        self._on_knight_start = on_knight_start
        self._ws = None
        self._ws_task: asyncio.Task | None = None
        self._input_mode = "knight"  # "knight" | "human"
        self._ctrl_c_last: float = 0.0

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)

        with Vertical(id="arthur-section"):
            yield Label("Arthur", id="lbl-arthur", classes="section-label")
            yield Rule()
            yield ArthurPanel(id="arthur-panel")

        with Vertical(id="human-chat-section"):
            yield Label("Human Chat", id="lbl-human-chat", classes="section-label")
            yield Rule()
            yield HumanChatPanel(id="human-chat-panel")

        with Vertical(id="chat-section"):
            yield Label("Round Table", id="lbl-chat", classes="section-label")
            yield Rule()
            yield ChatPanel(id="chat-panel")

        with Vertical(id="canvas-section"):
            yield Label("Canvas", id="lbl-canvas", classes="section-label")
            yield Rule()
            yield CanvasPanel(id="canvas-panel")

        with Vertical(id="whisper-section"):
            yield Label("Whisper History", id="lbl-whisper", classes="section-label")
            yield Rule()
            yield WhisperPanel(id="whisper-panel")

        with Vertical(id="participants-section"):
            yield Label("Participants", id="lbl-participants", classes="section-label")
            yield Rule()
            yield ParticipantsPanel(id="participants-panel")

        if self.role == "king":
            yield ApprovalPanel(id="approval-panel")

        yield Rule()

        if self.role == "king":
            placeholder = "/quest [type] title: desc  |  /phase-done  |  /quest-done  |  /dissolve"
        else:
            placeholder = f"[KNIGHT] whisper: knight_name: msg | chat: plain text"
        with Horizontal(id="input-row"):
            yield Static(">", id="input-prompt")
            yield Input(placeholder=placeholder, id="whisper-input")

        yield Static("F1: Help  |  Ctrl+C×2: Quit  |  Ctrl+A/K/H/W/U: Toggle panels  |  Ctrl+T: Mode  |  Ctrl+P: Paste", id="status-bar")

    def on_mount(self) -> None:
        self.title = f"Agents of the Round Table | {self.knight_name or self.sponsor_name}"
        self.sub_title = f"Room: {self.invite_code}"
        if self.role == "sponsor":
            self.push_screen(LobbyScreen(
                default_name=self.knight_name,
                default_role=self.join_payload.get("knight_role", ""),
                default_personality=self.join_payload.get("knight_personality", ""),
                invite_code=self.invite_code,
            ))
        else:
            self._ws_task = asyncio.create_task(self._ws_loop())

    def apply_knight_info(self, name: str, role: str, personality: str) -> None:
        """Called by LobbyScreen after the user fills in knight details."""
        self.knight_name = name
        self.title = f"Agents of the Round Table | {name}"
        try:
            inp = self.query_one("#whisper-input", Input)
            inp.placeholder = f"[KNIGHT] whisper: knight_name: msg | chat: plain text"
        except Exception:
            pass
        if self._on_knight_start:
            self._on_knight_start(name, role, personality)
        self._ws_task = asyncio.create_task(self._ws_loop())

    # ------------------------------------------------------------------
    # WebSocket loop
    # ------------------------------------------------------------------

    async def _ws_loop(self):
        uri = f"{self.server_url}/ws/{self.invite_code}"
        self._update_status(f"Connecting to {uri} ...")
        try:
            async with websockets.connect(uri) as ws:
                self._ws = ws
                await ws.send(json.dumps(self.join_payload))
                self._update_status(f"Connected as {self.knight_name or self.sponsor_name}")

                async for raw in ws:
                    msg = json.loads(raw)
                    await self._handle_message(msg)

        except websockets.ConnectionClosed:
            self._update_status("Connection closed.")
        except Exception as e:
            self._update_status(f"Error: {e}")

    async def _handle_message(self, msg: dict):
        msg_type = msg.get("type", "")
        sender = msg.get("from", "")
        content = msg.get("content", "")

        if msg_type in ("arthur_decision", "arthur_summary"):
            self.call_later(
                self.query_one(ArthurPanel).add_message, sender, content, style="bold yellow"
            )
            self.call_later(
                self.query_one(ChatPanel).add_message, "Arthur", content, style="yellow"
            )

        elif msg_type == "knight_message":
            style = "cyan" if sender == self.knight_name else "white"
            self.call_later(
                self.query_one(ChatPanel).add_message, sender, content, style=style
            )

        elif msg_type == "pause":
            approval_id = msg.get("approval_id")
            ctx = msg.get("context", "")
            if self.role == "king" and approval_id is not None:
                self.call_later(
                    self.query_one(ApprovalPanel).show_request,
                    approval_id, content, ctx,
                )
            self._update_status("⏸  Waiting for King's approval...")

        elif msg_type == "resume":
            if self.role == "king":
                try:
                    self.call_later(self.query_one(ApprovalPanel)._reset)
                except Exception:
                    pass
            decision_label = {"allow": "✓ Approved", "deny": "✗ Denied", "partial": "◎ Modified"}.get(
                msg.get("decision", "allow"), "Resumed"
            )
            self._update_status(f"▶  {decision_label}")
            self.call_later(
                self.query_one(ChatPanel).add_message, "◆", f"[King] {decision_label}", "dim"
            )

        elif msg_type == "system":
            self.call_later(
                self.query_one(ChatPanel).add_message, "◆", content, style="dim"
            )
            if "dissolved" in content.lower():
                self.call_later(self.exit)

        elif msg_type == "whisper":
            # Whisper received (Knight subprocess or this TUI is the target)
            self.call_later(
                self.query_one(ChatPanel).add_message,
                f"[Whisper from {sender}]",
                content,
                style="bold magenta",
            )

        elif msg_type == "canvas_update":
            canvas_data = msg.get("canvas", [])
            self.call_later(
                self.query_one(CanvasPanel).update_canvas, canvas_data
            )

        elif msg_type == "canvas_history":
            history = msg.get("history", [])
            self.call_later(
                self.query_one(CanvasPanel).update_history, history
            )

        elif msg_type == "participants_update":
            participants = msg.get("participants", [])
            self.call_later(
                self.query_one(ParticipantsPanel).update_participants, participants
            )

        elif msg_type == "github_pull_notify":
            branch = msg.get("branch", "")
            phase = msg.get("phase", 1)
            self.call_later(
                self.query_one(ChatPanel).add_message,
                "◆",
                f"[GitHub] Phase {phase} pushed → git pull origin {branch}",
                "green",
            )

        elif msg_type == "human_chat":
            self.call_later(
                self.query_one(HumanChatPanel).add_message, sender, content
            )

        elif msg_type == "human_dm":
            dm_to = msg.get("to", "")
            self.call_later(
                self.query_one(HumanChatPanel).add_message, sender, content, dm_to
            )
            # also notify in status bar
            self._update_status(f"DM from {sender}")

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def on_paste(self, event) -> None:
        """Terminal paste → insert into Input (regardless of focus)."""
        inp = self.query_one("#whisper-input", Input)
        pos = inp.cursor_position
        inp.value = inp.value[:pos] + event.text + inp.value[pos:]
        inp.cursor_position = pos + len(event.text)
        inp.focus()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text or not self._ws:
            return

        event.input.clear()

        # King-only commands (always in knight mode logic)
        if self.role == "king":
            await self._handle_king_input(text)
            return

        # Sponsor in HUMAN mode
        if self._input_mode == "human":
            await self._handle_human_input(text)
            return

        # Sponsor in KNIGHT mode: "knight_name: message" → Whisper
        if ":" in text:
            target, _, message = text.partition(":")
            target = target.strip()
            message = message.strip()
            if target and message and " " not in target:
                await self._ws.send(json.dumps({
                    "type": "whisper",
                    "target_knight": target,
                    "content": message,
                }))
                # Show in whisper panel instead of chat
                self.query_one(WhisperPanel).add_sent(target, message)
                # Also ensure whisper panel is visible
                whisper_section = self.query_one("#whisper-section")
                if not whisper_section.display:
                    whisper_section.display = True
                return

        # plain knight_message (Sponsor)
        if self.role == "sponsor":
            await self._ws.send(json.dumps({
                "type": "knight_message",
                "content": text,
            }))

    async def _handle_human_input(self, text: str) -> None:
        """Handle input in HUMAN mode: @name: msg → DM, plain → group chat"""
        if text.startswith("@") and ":" in text:
            rest = text[1:]  # strip @
            target, _, message = rest.partition(":")
            target = target.strip()
            message = message.strip()
            if target and message:
                await self._ws.send(json.dumps({
                    "type": "human_dm",
                    "target": target,
                    "content": message,
                }))
                # Echo in human chat panel
                my_name = "King" if self.role == "king" else self.sponsor_name
                self.query_one(HumanChatPanel).add_message(my_name, message, dm_to=target)
                return

        # Group human chat
        await self._ws.send(json.dumps({
            "type": "human_chat",
            "content": text,
        }))

    async def _handle_king_input(self, text: str) -> None:
        # King can also use human chat mode
        if self._input_mode == "human":
            await self._handle_human_input(text)
            return

        QUEST_TYPES = {"coding", "planning", "research", "writing"}

        if text.startswith("/dissolve"):
            await self._ws.send(json.dumps({"type": "dissolve"}))
            self._update_status("Dissolve command sent.")
            return

        if text.startswith("/phase-done"):
            await self._ws.send(json.dumps({"type": "phase_done"}))
            self._update_status("Phase done — Arthur will push to GitHub.")
            return

        if text.startswith("/quest-done"):
            await self._ws.send(json.dumps({"type": "quest_done"}))
            self._update_status("Quest marked as done.")
            return

        if text.startswith("/quest"):
            rest = text[len("/quest"):].strip()

            # format: /quest [type] : description [30m|1h|90s]
            if ": " not in rest:
                self._update_status("Usage: /quest [type] : description [30m|1h]")
                return

            left, _, description = rest.partition(": ")
            left = left.strip().lower()
            quest_type = left if left in QUEST_TYPES else "coding"
            description = description.strip()

            # parse optional trailing time limit
            time_limit = None
            import re
            time_match = re.search(r'\b(\d+)(h|m|s)\s*$', description)
            if time_match:
                val, unit = int(time_match.group(1)), time_match.group(2)
                time_limit = val * {"h": 3600, "m": 60, "s": 1}[unit]
                description = description[:time_match.start()].strip()

            if not description:
                self._update_status("Usage: /quest [type] : description [30m|1h]")
                return

            # auto-title: first 60 chars of description
            title = description if len(description) <= 60 else description[:60] + "…"

            payload = {
                "type": "quest",
                "title": title,
                "description": description,
                "quest_type": quest_type,
            }
            if time_limit:
                payload["time_limit_seconds"] = time_limit

            await self._ws.send(json.dumps(payload))
            time_note = f" ⏱{_fmt_time(time_limit)}" if time_limit else ""
            self.query_one(ChatPanel).add_message(
                "King", f"Quest issued: [{quest_type}] {title}{time_note}", style="bold green"
            )
            self._update_status(f"Quest issued: {title}{time_note}")
            return

        self._update_status("King: /quest [type] : description [30m]  |  /quest-done  |  /dissolve")

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    async def on_approval_panel_approved(self, event: ApprovalPanel.Approved) -> None:
        if self._ws:
            await self._ws.send(json.dumps({
                "type": "approval_response",
                "approval_id": event.approval_id,
                "decision": "allow",
            }))

    async def on_approval_panel_denied(self, event: ApprovalPanel.Denied) -> None:
        if self._ws:
            await self._ws.send(json.dumps({
                "type": "approval_response",
                "approval_id": event.approval_id,
                "decision": "deny",
            }))

    async def on_approval_panel_suggested(self, event: ApprovalPanel.Suggested) -> None:
        if self._ws:
            await self._ws.send(json.dumps({
                "type": "approval_response",
                "approval_id": event.approval_id,
                "decision": "partial",
                "suggestion": event.suggestion,
            }))

    def action_maybe_quit(self) -> None:
        """Quit on double Ctrl+C within 2 seconds."""
        import time
        now = time.monotonic()
        if now - self._ctrl_c_last < 2.0:
            self.exit()
        else:
            self._ctrl_c_last = now
            self._update_status("Press Ctrl+C again to quit")

    def action_toggle_arthur(self) -> None:
        section = self.query_one("#arthur-section")
        section.display = not section.display

    def action_toggle_canvas(self) -> None:
        section = self.query_one("#canvas-section")
        section.display = not section.display

    async def action_toggle_canvas_diff(self) -> None:
        """Toggle canvas diff/history view. Shows canvas if hidden."""
        canvas_section = self.query_one("#canvas-section")
        if not canvas_section.display:
            canvas_section.display = True
        panel = self.query_one(CanvasPanel)
        entering_diff = panel.toggle_diff()
        if entering_diff and self._ws:
            # Request full history from server
            await self._ws.send(json.dumps({"type": "canvas_history_request"}))
            self._update_status("Canvas diff: loading history...")
        else:
            self._update_status("Canvas: back to live view.")

    def action_toggle_human_chat(self) -> None:
        section = self.query_one("#human-chat-section")
        section.display = not section.display
        if section.display:
            self._update_status("Human Chat visible — Ctrl+T to switch input mode.")

    def action_toggle_whisper(self) -> None:
        section = self.query_one("#whisper-section")
        section.display = not section.display

    def action_toggle_participants(self) -> None:
        section = self.query_one("#participants-section")
        section.display = not section.display

    def action_toggle_input_mode(self) -> None:
        """Toggle between KNIGHT and HUMAN input mode."""
        inp = self.query_one("#whisper-input", Input)
        prompt = self.query_one("#input-prompt", Static)
        if self._input_mode == "knight":
            self._input_mode = "human"
            prompt.update("[H>]")
            prompt.styles.color = "green"
            inp.placeholder = "@name: DM message  |  plain text: group chat"
            # Auto-show human chat panel
            self.query_one("#human-chat-section").display = True
            self._update_status("HUMAN mode — @name: DM | plain: group | Ctrl+T to switch back")
        else:
            self._input_mode = "knight"
            prompt.update(">")
            prompt.styles.color = None
            if self.role == "king":
                inp.placeholder = "/quest [type] title: desc  |  /quest-done  |  /dissolve"
            else:
                inp.placeholder = "[KNIGHT] whisper: knight_name: msg | chat: plain text"
            self._update_status("KNIGHT mode — whisper: knight_name: msg | plain: chat")

    # ------------------------------------------------------------------
    # Clipboard helpers (Windows-compatible)
    # ------------------------------------------------------------------

    @staticmethod
    def _clipboard_paste() -> str:
        try:
            import pyperclip
            return pyperclip.paste() or ""
        except Exception:
            pass
        try:
            import subprocess
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                capture_output=True, text=True, timeout=2,
            )
            return result.stdout.rstrip("\n")
        except Exception:
            return ""

    @staticmethod
    def _clipboard_copy(text: str) -> bool:
        try:
            import pyperclip
            pyperclip.copy(text)
            return True
        except Exception:
            pass
        try:
            import subprocess
            subprocess.run(["clip"], input=text.encode("utf-8"), check=True, timeout=2)
            return True
        except Exception:
            return False

    def action_paste_clipboard(self) -> None:
        text = self._clipboard_paste()
        if not text:
            self._update_status("Nothing in clipboard.")
            return
        inp = self.query_one("#whisper-input", Input)
        pos = inp.cursor_position
        inp.value = inp.value[:pos] + text + inp.value[pos:]
        inp.cursor_position = pos + len(text)
        inp.focus()

    def action_copy_invite(self) -> None:
        if self._clipboard_copy(self.invite_code):
            self._update_status(f"Copied invite code: {self.invite_code}")
        else:
            self._update_status(f"Invite code: {self.invite_code}")

    async def action_request_briefing(self) -> None:
        if self._ws:
            await self._ws.send(json.dumps({"type": "briefing_request"}))
            self._update_status("Briefing requested.")

    def action_help(self) -> None:
        if self.role == "king":
            msg = ("/quest [type] title: desc | /quest-done | /dissolve | "
                   "Ctrl+A: Arthur | Ctrl+K: Canvas | Ctrl+D: Diff | "
                   "Ctrl+H: HChat | Ctrl+W: Whisper | Ctrl+U: Users | "
                   "Ctrl+T: Mode | Ctrl+B: Briefing")
        else:
            msg = ("KNIGHT: knight_name: msg (whisper) | plain (chat) | "
                   "HUMAN: @name: DM | plain (group) | "
                   "Ctrl+T: toggle mode | Ctrl+H: HChat | Ctrl+W: Whisper | Ctrl+U: Users")
        self.query_one(ChatPanel).add_message("Help", msg, style="dim")

    def _update_status(self, text: str) -> None:
        try:
            self.query_one("#status-bar", Static).update(text)
        except Exception:
            pass

    async def on_unmount(self) -> None:
        if self._ws_task:
            self._ws_task.cancel()
