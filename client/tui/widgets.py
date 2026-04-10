"""
Custom widgets

ArthurPanel  — Arthur briefing log (top)
ChatPanel    — Round Table conversation log (middle)
CanvasPanel  — Canvas status (bottom)
"""

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Input, RichLog, Static
from rich.text import Text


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

    def add_message(self, sender: str, content: str, style: str = "yellow") -> None:
        self.write(Text(f"[{sender}]", style=f"bold {style}"))
        for line in content.splitlines():
            self.write(Text(f"  {line}", style=style))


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

    def add_message(self, sender: str, content: str, style: str = "white") -> None:
        color = self.SENDER_COLORS.get(sender, style)
        self.write(Text(f"[{sender}]", style=f"bold {color}"))
        for line in content.splitlines():
            self.write(Text(f"  {line}", style=color))


class CanvasPanel(RichLog):
    """Canvas status panel — displays content by section"""

    DEFAULT_CSS = """
    CanvasPanel {
        border-title-align: left;
    }
    """

    def on_mount(self) -> None:
        self.border_title = "Canvas"
        self.auto_scroll = True
        self.markup = True
        self.write(Text("Canvas is empty. Issue a quest to get started.", style="dim"))

    def update_canvas(self, canvas_data: list[dict]) -> None:
        self.clear()
        if not canvas_data:
            self.write(Text("Canvas is empty.", style="dim"))
            return

        for entry in canvas_data:
            section = entry.get("section", "")
            content = entry.get("content", "")
            approved = entry.get("approved_by_arthur", 0)
            approval_mark = "✓" if approved else "⏳"
            preview = content[:80].replace("\n", " ")
            self.write(Text.assemble(
                (f"{approval_mark} [{section}] ", "bold cyan"),
                (preview, "white"),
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
