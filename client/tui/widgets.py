"""
Custom widgets

ArthurPanel      — Arthur briefing log
ChatPanel        — Round Table conversation log
CanvasPanel      — Canvas status (latest or diff/history view)
ParticipantsPanel— Real-time participant list
WhisperPanel     — Sent whisper history
HumanChatPanel   — Human-to-human chat (group + DM)
ApprovalPanel    — King approval request
"""

from datetime import datetime

from rich.text import Text as RichText

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Input, RichLog, Static


class ArthurPanel(RichLog):
    """Arthur briefing panel — RichLog based"""

    DEFAULT_CSS = """
    ArthurPanel {
        border-title-align: left;
    }
    """

    def on_mount(self) -> None:
        self.border_title = "Arthur"
        self.auto_scroll = True
        self.markup = True
        self.highlight = True
        self.wrap = True

    def add_message(self, sender: str, content: str, style: str = "yellow") -> None:
        ts = datetime.now().strftime("%H:%M")
        self.write(RichText.assemble(
            (f"[{ts}] ", "dim"),
            (f"[{sender}] ", f"bold {style}"),
            (content, style),
        ))


class ChatPanel(RichLog):
    """Round Table conversation panel — RichLog based"""

    DEFAULT_CSS = """
    ChatPanel {
        border-title-align: left;
    }
    """

    SENDER_COLORS = {
        "Arthur": "yellow",
        "SYSTEM": "dim",
        "◆": "dim",
    }

    def on_mount(self) -> None:
        self.border_title = "Round Table"
        self.auto_scroll = True
        self.markup = True
        self.wrap = True

    def add_message(self, sender: str, content: str, style: str = "white") -> None:
        color = self.SENDER_COLORS.get(sender, style)
        ts = datetime.now().strftime("%H:%M")
        self.write(RichText.assemble(
            (f"[{ts}] ", "dim"),
            (f"[{sender}] ", f"bold {color}"),
            (content, color),
        ))


class CanvasPanel(RichLog):
    """Canvas status panel — supports latest view and full history (diff) view"""

    DEFAULT_CSS = """
    CanvasPanel {
        border-title-align: left;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._diff_mode = False
        self._latest_data: list[dict] = []

    def on_mount(self) -> None:
        self.border_title = "Canvas"
        self.auto_scroll = True
        self.markup = True
        self.wrap = True
        self.write(RichText("Canvas is empty. Issue a quest to get started.", style="dim"))

    def update_canvas(self, canvas_data: list[dict]) -> None:
        self._latest_data = canvas_data
        if not self._diff_mode:
            self._render_latest(canvas_data)

    def _render_latest(self, canvas_data: list[dict]) -> None:
        self.clear()
        if not canvas_data:
            self.write(RichText("Canvas is empty.", style="dim"))
            return
        for entry in canvas_data:
            section = entry.get("section", "")
            content = entry.get("content", "")
            approved = entry.get("approved_by_arthur", 0)
            mark = "✓" if approved else "⏳"
            preview = content[:80].replace("\n", " ")
            self.write(RichText.assemble(
                (f"{mark} [{section}] ", "bold cyan"),
                (preview, "white"),
            ))

    def toggle_diff(self) -> bool:
        """Toggle diff/history mode. Returns True when entering diff mode."""
        self._diff_mode = not self._diff_mode
        if not self._diff_mode:
            self.border_title = "Canvas"
            self._render_latest(self._latest_data)
        else:
            self.border_title = "Canvas [DIFF — Ctrl+D to exit]"
            self.clear()
            self.write(RichText("Loading history...", style="dim"))
        return self._diff_mode

    def update_history(self, history: list[dict]) -> None:
        """Render full canvas history in diff mode."""
        self.clear()
        if not history:
            self.write(RichText("No canvas history.", style="dim"))
            return
        current_section = None
        for entry in history:
            section = entry.get("section", "")
            content = entry.get("content", "")
            author = entry.get("author_name", "Unknown")
            ts = (entry.get("created_at") or "")[:16]
            approved = entry.get("approved_by_arthur", 0)
            mark = "✓" if approved else "⏳"
            if section != current_section:
                current_section = section
                self.write(RichText(f"\n── {section} ──", style="bold cyan"))
            preview = content[:120].replace("\n", " ↵ ")
            self.write(RichText.assemble(
                (f"  {mark} ", "dim"),
                (f"[{ts}] ", "dim"),
                (f"{author}: ", "bold white"),
                (preview, "white"),
            ))


class ParticipantsPanel(RichLog):
    """Real-time participants list panel"""

    DEFAULT_CSS = """
    ParticipantsPanel {
        border-title-align: left;
    }
    """

    def on_mount(self) -> None:
        self.border_title = "Participants"
        self.auto_scroll = False
        self.markup = True
        self.wrap = True
        self.write(RichText("Waiting for participants...", style="dim"))

    def update_participants(self, participants: list[dict]) -> None:
        self.clear()
        if not participants:
            self.write(RichText("No participants.", style="dim"))
            return
        self.write(RichText(f"  {len(participants)} online", style="dim"))
        for p in participants:
            role = p.get("role", "")
            if role == "king":
                self.write(RichText("  👑 King", style="bold yellow"))
            else:
                name = p.get("display", "?")
                knight = p.get("knight", "")
                knight_role = p.get("knight_role", "")
                if knight:
                    self.write(RichText.assemble(
                        ("  🛡 ", "white"),
                        (name, "bold green"),
                        (" → ", "dim"),
                        (knight, "cyan"),
                        (f" ({knight_role})" if knight_role else "", "dim"),
                    ))
                else:
                    self.write(RichText.assemble(
                        ("  🛡 ", "white"),
                        (name, "bold green"),
                        (" (connecting...)", "dim"),
                    ))


class WhisperPanel(RichLog):
    """Whisper history panel — shows whispers this user has sent"""

    DEFAULT_CSS = """
    WhisperPanel {
        border-title-align: left;
    }
    """

    def on_mount(self) -> None:
        self.border_title = "Whisper History"
        self.auto_scroll = True
        self.markup = True
        self.wrap = True
        self.write(RichText("No whispers yet. (knight_name: message)", style="dim"))

    def add_sent(self, target: str, content: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.write(RichText.assemble(
            (f"[{ts}] ", "dim"),
            (f"→ {target}  ", "bold magenta"),
            (content, "white"),
        ))


class HumanChatPanel(RichLog):
    """Human-to-human chat panel (group + 1:1 DM)"""

    DEFAULT_CSS = """
    HumanChatPanel {
        border-title-align: left;
    }
    """

    def on_mount(self) -> None:
        self.border_title = "Human Chat  [Ctrl+T: toggle mode | @name: DM]"
        self.auto_scroll = True
        self.markup = True
        self.wrap = True
        self.write(RichText("Human chat — press Ctrl+T to switch to human mode.", style="dim"))

    def add_message(self, sender: str, content: str, dm_to: str | None = None) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        if dm_to:
            label = f"[DM] {sender} → {dm_to}"
            self.write(RichText.assemble(
                (f"[{ts}] ", "dim"),
                (f"{label}: ", "bold blue"),
                (content, "white"),
            ))
        else:
            self.write(RichText.assemble(
                (f"[{ts}] ", "dim"),
                (f"{sender}: ", "bold green"),
                (content, "white"),
            ))


class ApprovalPanel(Widget):
    """King approval request panel — displayed at the bottom"""

    DEFAULT_CSS = """
    ApprovalPanel {
        height: auto;
        max-height: 14;
        border: solid $error;
        border-title-color: $error;
        padding: 0 1;
        display: none;
        background: transparent;
    }
    #approval-desc {
        height: auto;
        padding: 1 0;
        color: $text;
    }
    #approval-buttons {
        height: 3;
        layout: horizontal;
    }
    #approval-buttons Button {
        margin-right: 1;
    }
    #approval-suggest-row {
        height: 3;
        layout: horizontal;
        display: none;
    }
    #suggest-input {
        width: 1fr;
        margin-right: 1;
    }
    """

    class Approved(Message):
        def __init__(self, approval_id: int) -> None:
            super().__init__()
            self.approval_id = approval_id

    class Denied(Message):
        def __init__(self, approval_id: int) -> None:
            super().__init__()
            self.approval_id = approval_id

    class Suggested(Message):
        def __init__(self, approval_id: int, suggestion: str) -> None:
            super().__init__()
            self.approval_id = approval_id
            self.suggestion = suggestion

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._approval_id: int | None = None

    def compose(self) -> ComposeResult:
        yield Static("", id="approval-desc")
        with Horizontal(id="approval-buttons"):
            yield Button("✓  Allow", variant="success", id="btn-allow")
            yield Button("✗  Deny",  variant="error",   id="btn-deny")
            yield Button("◎  Suggest", variant="warning", id="btn-suggest")
        with Horizontal(id="approval-suggest-row"):
            yield Input(placeholder="Enter revision...", id="suggest-input")
            yield Button("Send", variant="warning", id="btn-send-suggest")

    def on_mount(self) -> None:
        self.border_title = "⚡ Approval Required — King's Decision"

    def show_request(self, approval_id: int, content: str, context: str = "") -> None:
        self._approval_id = approval_id
        text = content
        if context:
            text += f"\n[dim]{context}[/dim]"
        self.query_one("#approval-desc", Static).update(text)
        self.query_one("#approval-suggest-row").display = False
        self.display = True
        self.query_one("#btn-allow", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if self._approval_id is None:
            return
        if event.button.id == "btn-allow":
            self.post_message(self.Approved(self._approval_id))
            self._reset()
        elif event.button.id == "btn-deny":
            self.post_message(self.Denied(self._approval_id))
            self._reset()
        elif event.button.id == "btn-suggest":
            self.query_one("#approval-suggest-row").display = True
            self.query_one("#suggest-input", Input).focus()
        elif event.button.id == "btn-send-suggest":
            self._submit_suggestion()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "suggest-input":
            self._submit_suggestion()

    def _submit_suggestion(self) -> None:
        suggestion = self.query_one("#suggest-input", Input).value.strip()
        if suggestion and self._approval_id is not None:
            self.post_message(self.Suggested(self._approval_id, suggestion))
            self._reset()

    def _reset(self) -> None:
        self._approval_id = None
        self.display = False
