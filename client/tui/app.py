"""
Agents of the Round Table — TUI

Layout:
┌─ Arthur Briefing ────────────────────┐
│ Progress / Arthur Decision / Briefing│
├─ Round Table Chat ───────────────────┤
│ [Knight A] ...                       │
│ [Knight B] ...                       │
├─ Canvas ─────────────────────────────┤
│ /src/main.py  ██░░ 40%               │
│ /src/api.py   █░░░ 20%               │
├─ Whisper Input ──────────────────────┤
│ > _                                  │
└──────────────────────────────────────┘
"""

import asyncio
import json
from typing import Callable

import websockets
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, Label, RichLog, Rule, Static

from client.tui.widgets import ApprovalPanel, ArthurPanel, CanvasPanel, ChatPanel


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
    #canvas-section {
        height: 30%;
        display: none;
        background: transparent;
    }
    #chat-section {
        height: 1fr;
        background: transparent;
    }

    /* section labels */
    .section-label {
        height: 1;
        padding: 0 1;
        text-style: bold;
        background: transparent;
    }
    #lbl-arthur  { color: $accent; }
    #lbl-chat    { color: $primary; }
    #lbl-canvas  { color: $success; }

    /* panels — no border */
    #arthur-panel, #chat-panel, #canvas-panel {
        border: none;
        padding: 0 1;
        height: 1fr;
        background: transparent;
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
        Binding("ctrl+q", "quit", "Quit"),
        Binding("ctrl+a", "toggle_arthur", "Arthur"),
        Binding("ctrl+k", "toggle_canvas", "Canvas"),
        Binding("ctrl+b", "request_briefing", "Briefing"),
        Binding("ctrl+i", "copy_invite", "Copy Code"),
        Binding("ctrl+p", "paste_clipboard", "Paste"),
        Binding("f1", "help", "Help"),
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

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)

        with Vertical(id="arthur-section"):
            yield Label("Arthur", id="lbl-arthur", classes="section-label")
            yield Rule()
            yield ArthurPanel(id="arthur-panel")

        with Vertical(id="chat-section"):
            yield Label("Round Table", id="lbl-chat", classes="section-label")
            yield Rule()
            yield ChatPanel(id="chat-panel")

        with Vertical(id="canvas-section"):
            yield Label("Canvas", id="lbl-canvas", classes="section-label")
            yield Rule()
            yield CanvasPanel(id="canvas-panel")

        if self.role == "king":
            yield ApprovalPanel(id="approval-panel")

        yield Rule()

        if self.role == "king":
            placeholder = "/quest [coding|planning|research|writing] title: description  |  /dissolve"
        else:
            placeholder = f"Whisper → {self.knight_name}  (knight_name: message)"
        with Horizontal(id="input-row"):
            yield Static(">", id="input-prompt")
            yield Input(placeholder=placeholder, id="whisper-input")

        yield Static("", id="status-bar")
        yield Footer()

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
        # TUI is a pure observer — connects without knight_name (Knight subprocess registers separately)
        self.title = f"Agents of the Round Table | {name}"
        try:
            inp = self.query_one("#whisper-input", Input)
            inp.placeholder = f"Whisper → {name}  (knight_name: message)"
        except Exception:
            pass
        # Start Knight subprocess (after lobby confirmation)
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
            self.call_from_thread_or_async(
                self.query_one(ArthurPanel).add_message, sender, content, style="bold yellow"
            )
            self.call_from_thread_or_async(
                self.query_one(ChatPanel).add_message, "Arthur", content, style="yellow"
            )

        elif msg_type == "knight_message":
            style = "cyan" if sender == self.knight_name else "white"
            self.call_from_thread_or_async(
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
            self.call_from_thread_or_async(
                self.query_one(ChatPanel).add_message, "◆", content, style="dim"
            )
            if "dissolved" in content.lower():
                self.call_later(self.exit)

        elif msg_type == "whisper":
            # Whisper addressed to me
            self.call_from_thread_or_async(
                self.query_one(ChatPanel).add_message,
                f"[Whisper from {sender}]",
                content,
                style="bold magenta",
            )

        elif msg_type == "canvas_update":
            canvas_data = msg.get("canvas", [])
            self.call_from_thread_or_async(
                self.query_one(CanvasPanel).update_canvas, canvas_data
            )

    def call_from_thread_or_async(self, fn: Callable, *args, **kwargs):
        """Update Textual UI from an asyncio context"""
        self.call_later(fn, *args, **kwargs)

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def on_paste(self, event) -> None:
        """Terminal paste → insert into Input"""
        inp = self.query_one("#whisper-input", Input)
        if inp.has_focus:
            return  # if Input has focus, let it handle itself
        pos = inp.cursor_position
        inp.value = inp.value[:pos] + event.text + inp.value[pos:]
        inp.cursor_position = pos + len(event.text)
        inp.focus()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text or not self._ws:
            return

        event.input.clear()

        # King-only commands
        if self.role == "king":
            await self._handle_king_input(text)
            return

        # Sponsor: "knight_name: message" → Whisper
        if ":" in text:
            target, _, message = text.partition(":")
            target = target.strip()
            message = message.strip()
            if target and message:
                await self._ws.send(json.dumps({
                    "type": "whisper",
                    "target_knight": target,
                    "content": message,
                }))
                self.query_one(ChatPanel).add_message(
                    f"[Whisper → {target}]", message, style="magenta"
                )
                return

        # plain knight_message (Sponsor)
        if self.role == "sponsor":
            await self._ws.send(json.dumps({
                "type": "knight_message",
                "content": text,
            }))

    async def _handle_king_input(self, text: str) -> None:
        QUEST_TYPES = {"coding", "planning", "research", "writing"}

        if text.startswith("/dissolve"):
            await self._ws.send(json.dumps({"type": "dissolve"}))
            self._update_status("Dissolve command sent.")
            return

        if text.startswith("/quest"):
            rest = text[len("/quest"):].strip()
            tokens = rest.split(None, 1)

            if tokens and tokens[0].lower() in QUEST_TYPES:
                quest_type = tokens[0].lower()
                rest = tokens[1] if len(tokens) > 1 else ""
            else:
                quest_type = "coding"

            # parse time limit: trailing format 30m / 1h / 90s
            time_limit = None
            import re
            time_match = re.search(r'\b(\d+)(h|m|s)\s*$', rest)
            if time_match:
                val, unit = int(time_match.group(1)), time_match.group(2)
                time_limit = val * {"h": 3600, "m": 60, "s": 1}[unit]
                rest = rest[:time_match.start()].strip()

            if ":" in rest:
                title, _, description = rest.partition(":")
                title = title.strip()
                description = description.strip()
            else:
                title = rest.strip()
                description = ""

            if not title:
                self._update_status("Usage: /quest [type] title: description [30m|1h]")
                return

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

        self._update_status("King commands: /quest [type] title: description [30m]  |  /dissolve")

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

    def action_toggle_arthur(self) -> None:
        section = self.query_one("#arthur-section")
        section.display = not section.display

    def action_toggle_canvas(self) -> None:
        section = self.query_one("#canvas-section")
        section.display = not section.display

    def action_paste_clipboard(self) -> None:
        try:
            import pyperclip
            text = pyperclip.paste()
            if not text:
                return
            inp = self.query_one("#whisper-input", Input)
            pos = inp.cursor_position
            inp.value = inp.value[:pos] + text + inp.value[pos:]
            inp.cursor_position = pos + len(text)
            inp.focus()
        except Exception:
            pass

    def action_copy_invite(self) -> None:
        try:
            import pyperclip
            pyperclip.copy(self.invite_code)
            self._update_status(f"Copied: {self.invite_code}")
        except Exception:
            self._update_status(f"Invite code: {self.invite_code}")

    async def action_request_briefing(self) -> None:
        if self._ws:
            await self._ws.send(json.dumps({"type": "briefing_request"}))
            self._update_status("Briefing requested.")

    def action_help(self) -> None:
        if self.role == "king":
            msg = "/quest [coding|planning|research|writing] title: desc | /dissolve | Ctrl+B: briefing | Ctrl+C: quit"
        else:
            msg = "Whisper: 'knight_name: message' | plain text: knight_message | Ctrl+B: briefing | Ctrl+C: quit"
        self.query_one(ChatPanel).add_message("Help", msg, style="dim")

    def _update_status(self, text: str) -> None:
        try:
            self.query_one("#status-bar", Static).update(text)
        except Exception:
            pass

    async def on_unmount(self) -> None:
        if self._ws_task:
            self._ws_task.cancel()
