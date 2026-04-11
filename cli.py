"""
rdt — Agents of the Round Table CLI

rdt king              Create a room (server + Arthur + King TUI all at once)
rdt join CODE         Join a room (Sponsor + Knight)
"""

import argparse
import os
import random
import re
import sys
import subprocess
import threading
import time
from pathlib import Path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _global_knight_path() -> Path:
    """~/.roundtable/knight.yaml — global default knight config"""
    return Path.home() / ".roundtable" / "knight.yaml"


_RANDOM_KNIGHT_NAMES = [
    "Merlin", "Lancelot", "Galahad", "Percival", "Gawain",
    "Tristan", "Bors", "Bedivere", "Kay", "Gareth",
]
_RANDOM_ROLES = [
    "Backend Developer", "Frontend Developer", "Full-Stack Developer",
    "Systems Architect", "Data Engineer", "DevOps Engineer",
    "Security Engineer", "ML Engineer",
]
_RANDOM_PERSONALITIES = [
    "Concise and logical.",
    "Creative and collaborative.",
    "Methodical and thorough.",
    "Bold and decisive.",
    "Curious and analytical.",
    "Pragmatic and efficient.",
]


def _auto_generate_knight() -> None:
    """Auto-generate global knight config on first run if absent."""
    global_path = _global_knight_path()
    if global_path.exists():
        return
    name = random.choice(_RANDOM_KNIGHT_NAMES)
    role = random.choice(_RANDOM_ROLES)
    personality = random.choice(_RANDOM_PERSONALITIES)
    global_path.parent.mkdir(parents=True, exist_ok=True)
    global_path.write_text(
        f'name: "{name}"\nrole: "{role}"\npersonality: "{personality}"\n',
        encoding="utf-8",
    )
    print(f"  ✦ Auto-created knight profile: {name} ({role})")
    print(f"    Edit with: rdt knight init --force\n")


def _pids_path(code: str) -> Path:
    return Path.home() / ".roundtable" / ".pids" / f"{code}.json"


def _save_pids(code: str, server_pid: int, arthur_pid: int, host: str, port: int) -> None:
    import json as _j
    p = _pids_path(code)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_j.dumps({"server": server_pid, "arthur": arthur_pid, "host": host, "port": port}),
                 encoding="utf-8")


def _load_pids(code: str) -> dict | None:
    import json as _j
    p = _pids_path(code)
    if not p.exists():
        return None
    try:
        return _j.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _server_alive(host: str, port: int) -> bool:
    """Return True if something is listening on host:port."""
    import socket
    try:
        s = socket.create_connection((host, port), timeout=2)
        s.close()
        return True
    except (ConnectionRefusedError, OSError, TimeoutError):
        return False


def _find_knight_yaml() -> str | None:
    """Auto-search for knight.yaml: local → global fallback"""
    for candidate in [Path("knight.yaml"), Path("config/knight_template.yaml"), _global_knight_path()]:
        if candidate.exists():
            return str(candidate)
    return None


def _has_global_role() -> bool:
    """Returns True if ~/.roundtable/knight.yaml exists and has a non-empty role field."""
    global_path = _global_knight_path()
    if not global_path.exists():
        return False
    try:
        import yaml as _yaml
        data = _yaml.safe_load(global_path.read_text(encoding="utf-8"))
        return bool((data or {}).get("role", "").strip())
    except Exception:
        return False


def _drain(proc: subprocess.Popen, log_path: str) -> None:
    """Write subprocess stdout to a log file (silent)."""
    with open(log_path, "a", encoding="utf-8", buffering=1) as f:
        for line in proc.stdout:
            f.write(line)


def _kill(*procs: subprocess.Popen) -> None:
    for p in procs:
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()


# ---------------------------------------------------------------------------
# Onboarding
# ---------------------------------------------------------------------------

_BOLD  = "\033[1m"
_DIM   = "\033[2m"
_CYAN  = "\033[36m"
_YELLOW = "\033[33m"
_GREEN = "\033[32m"
_RESET = "\033[0m"


def _c(text: str, *codes: str) -> str:
    if sys.stdout.isatty():
        return "".join(codes) + text + _RESET
    return text


def _onboard_marker() -> Path:
    return Path.home() / ".roundtable" / ".onboarded"


def _is_first_run() -> bool:
    return not _onboard_marker().exists()


def _mark_onboarded() -> None:
    m = _onboard_marker()
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text("1", encoding="utf-8")


def _pause() -> None:
    input(_c("  [Enter to continue] ", _DIM))
    print()


def _section(title: str) -> None:
    w = 56
    bar = "═" * (w - 2)
    pad = title.center(w - 2)
    print(_c(f"\n╔{bar}╗", _CYAN))
    print(_c(f"║{pad}║", _CYAN, _BOLD))
    print(_c(f"╚{bar}╝\n", _CYAN))


def _cmd(text: str) -> str:
    return _c(text, _YELLOW)


def _onboard_king() -> None:
    _section(" YOUR ROLE — King ")
    print("  You are the " + _c("King", _BOLD) + ".\n")
    print("  • You host the room and set the agenda")
    print("  • You issue quests for AI Knights to complete")
    print("  • You are assisted by " + _c("Arthur", _BOLD) + ", your AI supervisor")
    print("  • You do NOT have a Knight of your own\n")
    print("  Arthur monitors sessions, resolves conflicts,")
    print("  and delivers progress briefings on demand.")
    _pause()

    _section(" Starting a Room ")
    print(_cmd("  $ rdt king"))
    print(_cmd("  $ rdt king --name \"My Project\"") + "          # custom room name")
    print(_cmd("  $ rdt king --host 192.168.x.x") + "            # expose on LAN")
    print(_cmd("  $ rdt king --host 100.x.x.x --port 9000") + "  # port-forwarded public IP\n")
    print("  When the room starts, you will see:\n")
    print(_c("    Invite Code : A3F8C21D", _GREEN))
    print(_c("    Join        : rdt join A3F8C21D\n", _GREEN))
    print("  Share this code with your Sponsors.")
    print("  It is also saved to " + _c("~/.roundtable/.room", _YELLOW) + ".")
    _pause()

    _section(" Arthur Setup — /init ")
    print("  Once Sponsors have joined, run " + _cmd("/init") + ".\n")
    print("  Arthur will ask you four questions:\n")
    print("    1. What is the background of this project / codebase?")
    print("    2. How many Knights are joining and what are their roles?")
    print("    3. What is the quest type and goal?")
    print("    4. Any additional constraints or context?\n")
    print("  When you finish, " + _c("TABLE.md", _YELLOW) + " is generated automatically.")
    print("  TABLE.md is the shared session context used by all Knights and Arthur.")
    _pause()

    _section(" Issuing Quests ")
    print("  " + _cmd("/quest TYPE: description [time limit]") + "\n")
    print("  Quest types:\n")
    print("    " + _c("coding  ", _YELLOW) + "  — write, review, or debug code")
    print("    " + _c("planning", _YELLOW) + "  — strategy, architecture, roadmaps")
    print("    " + _c("research", _YELLOW) + "  — gather information, analyze topics")
    print("    " + _c("writing ", _YELLOW) + "  — documentation, reports, content\n")
    print("  Examples:\n")
    print(_cmd("    /quest coding: Build a REST API for user management"))
    print(_cmd("    /quest planning: Q3 feature roadmap  30m"))
    print(_cmd("    /quest research: Compare database options  1h"))
    _pause()

    _section(" Session Structure ")
    print("  Each quest cycles through two session types:\n")
    print("  " + _c("Chat Session", _BOLD))
    print("    Knights discuss and claim work areas.")
    print("    Arthur approves and mediates role assignments.\n")
    print("  " + _c("Work Session", _BOLD))
    print("    Each Knight works independently in parallel.")
    print("    Arthur monitors progress and handles conflicts.\n")
    print("  All conversations are stored in full in SQLite.")
    print("  The next session receives a summary of the previous one as context.")
    _pause()

    _section(" The Canvas ")
    print("  The Canvas is the shared workspace where quest output accumulates.\n")
    print("  Structure per quest type:\n")
    print("    coding   → file tree + per-module sections + ownership")
    print("    planning → Goals / Strategy / Action plan / Risks")
    print("    research → per-topic findings + sources + synthesis")
    print("    writing  → table of contents + per-chapter sections\n")
    print("  Canvas rules:")
    print("    • " + _c("append-only", _BOLD) + " — existing content cannot be edited directly")
    print("    • section ownership — each section belongs to one Knight")
    print("    • writing to another Knight's section triggers a conflict alert to Arthur")
    _pause()

    _section(" Approval System ")
    print("  When Arthur needs a decision, the entire room pauses.")
    print("  All Knights stop and you see:\n")
    print(_c("    [APPROVAL NEEDED] Arthur proposes...", _YELLOW))
    print(_c("    > a / d / s ?", _YELLOW) + "\n")
    print("    " + _c("a", _GREEN) + "  — Allow   (proceed as proposed)")
    print("    " + _c("d", _CYAN) + "  — Deny    (discard the proposal)")
    print("    " + _c("s", _YELLOW) + "  — Suggest (type your own modification)\n")
    print("  Agents resume automatically after your response.")
    _pause()

    _section(" King Command Reference ")
    cmds = [
        ("/init",               "Arthur Q&A → generates TABLE.md"),
        ("/quest TYPE: ...",    "issue a new quest"),
        ("/briefing",           "request an Arthur progress report"),
        ("/phase-done",         "push current phase to GitHub"),
        ("/quest-done",         "mark quest complete and export"),
        ("/dissolve",           "close the room and export everything"),
        ("/human",              "switch to human chat mode"),
        ("/knight",             "switch back to knight mode"),
        ("/code",               "print current invite code"),
        ("/help",               "full command reference"),
    ]
    for cmd, desc in cmds:
        print(f"  {_cmd(cmd):<34}{desc}")
    _pause()

    _section(" You're Ready! ")
    print("  Quick start:\n")
    print(_c("    1. ", _DIM) + _cmd("rdt king --name \"My Room\""))
    print(_c("    2. ", _DIM) + "Share the invite code with Sponsors")
    print(_c("    3. ", _DIM) + "Run " + _cmd("/init") + " once everyone is in")
    print(_c("    4. ", _DIM) + _cmd("/quest coding: your first quest") + "\n")
    print("  Output: " + _c("./output/", _YELLOW))
    print("  Logs:   " + _c("rdt-server.log", _YELLOW) + " / " + _c("rdt-arthur.log\n", _YELLOW))
    print(_c("  ─" * 28, _DIM))
    print(_c("  Run `rdt --help` for the full CLI reference.\n", _DIM))


def _onboard_sponsor() -> None:
    _section(" YOUR ROLE — Sponsor ")
    print("  You are a " + _c("Sponsor", _BOLD) + ".\n")
    print("  • You bring your " + _c("Knight", _BOLD) + " (an AI agent) to the table")
    print("  • Your Knight does the actual quest work")
    print("  • You can privately steer your Knight via " + _c("Whispers", _BOLD))
    print("  • You can also chat directly with other human participants")
    _pause()

    _section(" Your Knight ")
    print("  A Knight has three attributes:\n")
    print("    " + _c("name       ", _YELLOW) + ' "Merlin"')
    print("    " + _c("role       ", _YELLOW) + ' "Backend Developer"')
    print("    " + _c("personality", _YELLOW) + ' "Methodical and thorough."\n')
    print("  Arthur uses these profiles during the Chat Session to")
    print("  assign work areas to each Knight.\n")
    print("  A specific personality shapes how your Knight reasons and")
    print("  communicates — the more precise, the better the output.")
    _pause()

    _section(" Create Your Knight Profile ")
    print(_cmd("  $ rdt knight init") + "\n")
    print("  You will be prompted for:\n")
    print("    Knight name    (e.g. Merlin)")
    print("    Knight role    (e.g. Backend Dev)")
    print("    Personality    (e.g. Concise and logical)\n")
    print("  Saved to: " + _c("~/.roundtable/knight.yaml", _YELLOW))
    print("  Applies automatically from any directory.\n")
    print("  Related commands:")
    print("    " + _cmd("rdt knight init --force") + "  # overwrite existing profile")
    print("    " + _cmd("rdt knight show") + "           # view current profile")
    _pause()

    _section(" Joining a Room ")
    print(_cmd("  $ rdt join CODE"))
    print(_cmd("  $ rdt join CODE --server 192.168.x.x:8000") + "   # LAN")
    print(_cmd("  $ rdt join CODE --server 100.x.x.x:8000") + "    # Tailscale")
    print(_cmd("  $ rdt join CODE --knight ./my_knight.yaml") + "  # custom profile\n")
    print("  You need from the King:\n")
    print("    • the 8-character invite code (e.g. " + _c("A3F8C21D", _GREEN) + ")")
    print("    • the server address (if not on localhost)")
    _pause()

    _section(" Input Modes ")
    print("  " + _c("KNIGHT mode", _BOLD) + " (default)\n")
    print("  Plain text → sent as your Knight's public message\n")
    print("  Private Whisper to your Knight:")
    print("    " + _c("KnightName: your instruction", _YELLOW) + "\n")
    print("  ─" * 28 + "\n")
    print("  " + _c("HUMAN mode", _BOLD) + "  (switch with " + _cmd("/human") + ")\n")
    print("  Plain text → broadcast to all human participants")
    print("    " + _c("@SponsorName: message", _YELLOW) + "  # DM a specific Sponsor")
    print("    " + _c("@King: message", _YELLOW) + "        # DM the King\n")
    print("  Return to Knight mode with " + _cmd("/knight"))
    _pause()

    _section(" Whispers — Private Steering ")
    print("  Whispers let you privately guide your Knight")
    print("  without other Knights or Sponsors seeing.\n")
    print("  Format:  " + _c("KnightName: your instruction", _YELLOW) + "\n")
    print("  Examples:\n")
    print(_c("    Merlin: skip the ORM, write raw SQL", _DIM))
    print(_c("    Merlin: we only have 20 minutes — skip tests", _DIM))
    print(_c("    Merlin: leave the auth section to me, don't touch it", _DIM) + "\n")
    print("  Whispers are logged server-side and visible only to the King.")
    print("  No other Sponsors or Knights can see them.")
    _pause()

    _section(" The Canvas ")
    print("  The Canvas is the shared workspace where quest output accumulates.\n")
    print("  • " + _c("append-only", _BOLD) + " — existing content cannot be edited directly")
    print("  • section ownership — your Knight writes only to assigned sections")
    print("  • writing to another Knight's section triggers a conflict alert to Arthur\n")
    print("  During the Work Session, your Knight fills their assigned")
    print("  Canvas sections independently.")
    _pause()

    _section(" You're Ready! ")
    print("  Quick start:\n")
    print(_c("    1. ", _DIM) + _cmd("rdt knight init") + "         ← create your profile")
    print(_c("    2. ", _DIM) + _cmd("rdt join CODE") + "           ← join the room")
    print(_c("    3. ", _DIM) + "Wait for the King to run " + _cmd("/init"))
    print(_c("    4. ", _DIM) + "Your Knight enters the Chat Session automatically\n")
    print("  Whisper to steer. Watch the Canvas fill up.\n")
    print(_c("  ─" * 28, _DIM))
    print(_c("  Run `rdt --help` for the full CLI reference.\n", _DIM))


def run_onboarding() -> None:
    """First-run interactive onboarding. Runs before argparse on first invocation."""
    w = 56
    bar = "═" * (w - 2)
    print()
    print(_c(f"╔{bar}╗", _CYAN, _BOLD))
    print(_c(f"║{'AGENTS OF THE ROUND TABLE'.center(w - 2)}║", _CYAN, _BOLD))
    print(_c(f"║{'First time here? Let us walk you through.'.center(w - 2)}║", _CYAN))
    print(_c(f"╚{bar}╝", _CYAN, _BOLD))
    print()
    print("  A platform where AI Knights collaborate to complete quests.")
    print("  This will take about 5 minutes.\n")
    print("  What is your role?\n")
    print("    " + _c("1", _YELLOW) + "  King    — host a room and issue quests")
    print("    " + _c("2", _YELLOW) + "  Sponsor — join a room and bring your Knight")
    print("    " + _c("q", _DIM) + "  skip\n")

    while True:
        choice = input("  Choice (1/2/q): ").strip().lower()
        if choice in ("1", "king"):
            print()
            _onboard_king()
            break
        elif choice in ("2", "sponsor"):
            print()
            _onboard_sponsor()
            break
        elif choice in ("q", "skip", ""):
            print(_c("\n  Skipping onboarding. Run `rdt --help` to see usage.\n", _DIM))
            break
        else:
            print(_c("  Enter 1, 2, or q.", _DIM))

    _mark_onboarded()
    print(_c("  Onboarding complete. Running your command...\n", _GREEN))


# ---------------------------------------------------------------------------
# Setup sessions
# ---------------------------------------------------------------------------

_ARTHURIAN_KNIGHT_NAMES = [
    "Lancelot", "Gawain", "Percival", "Galahad", "Tristan",
    "Gareth", "Bedivere", "Bors", "Lucan", "Lionel",
    "Ywain", "Palamedes", "Sagramore", "Geraint", "Pelleas",
    "Lamorak", "Dinadan", "Agravain", "Dagonet", "Mordred",
]


def _local_ip() -> str:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "0.0.0.0"


def _detect_github_repo() -> str | None:
    try:
        r = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=3,
        )
        if r.returncode == 0 and r.stdout.strip():
            return _normalize_github_url(r.stdout.strip())
    except Exception:
        pass
    return None


def _fetch_taken_knights(server: str, code: str) -> set[str]:
    try:
        import urllib.request, json as _json
        if not server.startswith(("ws://", "wss://")):
            http_base = f"http://{server}"
        else:
            http_base = server.replace("ws://", "http://").replace("wss://", "https://")
        with urllib.request.urlopen(f"{http_base}/rooms/{code}/knights", timeout=5) as resp:
            data = _json.loads(resp.read())
        return set(data.get("knights", []))
    except Exception:
        return set()


def _pick_from_list(title: str, options: list[str]) -> str:
    """Arrow-key interactive picker using prompt_toolkit."""
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.formatted_text import ANSI as _ANSI_FMT

    idx = [0]

    def get_content():
        lines = [f"\n  {title}\n"]
        for i, opt in enumerate(options):
            if i == idx[0]:
                lines.append(f"  \033[36m\033[1m  ▶  {opt}\033[0m")
            else:
                lines.append(f"       {opt}")
        lines.append(f"\n  \033[2m↑↓ navigate   Enter to select\033[0m\n")
        return _ANSI_FMT("\n".join(lines))

    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        idx[0] = (idx[0] - 1) % len(options)

    @kb.add("down")
    def _(event):
        idx[0] = (idx[0] + 1) % len(options)

    @kb.add("enter")
    def _(event):
        event.app.exit(result=options[idx[0]])

    app = Application(
        layout=Layout(Window(FormattedTextControl(get_content, focusable=True))),
        key_bindings=kb,
        mouse_support=False,
        full_screen=False,
        erase_when_done=True,
    )
    result = app.run()
    print(f"  Knight: {_c(result, _CYAN, _BOLD)}\n")
    return result


def _prompt_input(label: str, default: str) -> str:
    val = input(f"  {label:<18}{_c(f'[{default}]', _DIM)}: ").strip()
    return val or default


def _setup_king() -> object:
    """Interactive room setup. Returns a namespace with king config."""
    import argparse as _ap
    lan_ip = _local_ip()

    _section(" Room Setup ")

    name   = _prompt_input("Room name",    "Round Table")
    host   = _prompt_input("Host",         lan_ip)
    port   = 8000
    if ":" in host:
        host, _, p = host.rpartition(":")
        port = int(p) if p.isdigit() else 8000
    else:
        p = _prompt_input("Port",          "8000")
        port = int(p) if p.isdigit() else 8000
    output = _prompt_input("Output path",  "./output")

    # GitHub repo
    repo = None
    detected = _detect_github_repo()
    if detected:
        print(f"\n  GitHub repo detected: {_c(detected, _GREEN)}")
        ans = input("  Use this repo? (Y/N): ").strip().upper()
        if ans == "Y":
            repo = detected
        else:
            custom = input("  Enter repo URL (or Enter to skip): ").strip()
            repo = custom or None
    else:
        custom = input("\n  GitHub repo URL (Enter to skip): ").strip()
        repo = custom or None

    print()

    ns = _ap.Namespace()
    ns.name             = name
    ns.host             = host
    ns.port             = port
    ns.output           = output
    ns.repo             = repo
    ns.briefing_interval = 300
    return ns


def _setup_sponsor(code_hint: str | None, server_hint: str | None) -> object:
    """Interactive join setup. Returns a namespace with sponsor config."""
    import argparse as _ap

    _section(" Join Setup ")

    server  = server_hint or _prompt_input("Server address", "localhost:8000")
    code    = code_hint   or input("  Invite code:                      : ").strip().upper()
    sponsor = _prompt_input("Your name", "Sponsor")

    taken     = _fetch_taken_knights(server, code)
    available = [n for n in _ARTHURIAN_KNIGHT_NAMES if n not in taken] or _ARTHURIAN_KNIGHT_NAMES[:]

    knight_name = _pick_from_list("Choose your Knight:", available)

    ns = _ap.Namespace()
    ns.code                 = code
    ns.server               = server
    ns.sponsor              = sponsor
    ns.knight               = None
    ns._knight_name_override = knight_name
    return ns


# ---------------------------------------------------------------------------
# rdt king
# ---------------------------------------------------------------------------

def _resolve_github_token(repo: str) -> str:
    """Detect GitHub token: gh CLI → GITHUB_TOKEN env → manual PAT input."""
    import os
    # Try gh CLI
    try:
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            print("  GitHub: authenticated via gh CLI", flush=True)
            return r.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    # Try env var
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        print("  GitHub: using GITHUB_TOKEN env var", flush=True)
        return token
    # Ask user
    print(f"  GitHub repo: {repo}")
    token = input("  GitHub PAT (or set GITHUB_TOKEN env): ").strip()
    return token


def cmd_king(args) -> int:
    args = _setup_king()

    host = args.host
    port = args.port
    if ":" in host:
        host, _, maybe_port = host.rpartition(":")
        if maybe_port.isdigit():
            port = int(maybe_port)

    # Resolve GitHub auth if --repo given
    github_token = ""
    if args.repo:
        github_token = _resolve_github_token(args.repo)
        if not github_token:
            print("Warning: no GitHub token found — repo integration disabled.", file=sys.stderr)
            args.repo = None

    # 1) Start server — read invite code from stdout
    server_cmd = [sys.executable, "-u", "-m", "server.main",
                  "--name", args.name, "--host", host, "--port", str(port), "--output", args.output]
    if args.repo:
        server_cmd += ["--github-repo", args.repo, "--github-token", github_token]
    server_proc = subprocess.Popen(
        server_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )

    invite_code: str | None = None
    deadline = time.time() + 15
    for line in server_proc.stdout:
        if not re.search(r"^\s*(Room|Code)\s*:", line):
            sys.stdout.write(line)
            sys.stdout.flush()
        m = re.search(r"Code\s*:\s*(\S+)", line)
        if m:
            invite_code = m.group(1)
            break
        if time.time() > deadline:
            break

    if not invite_code:
        print("Failed to receive invite code from server.", file=sys.stderr)
        _kill(server_proc)
        return 1

    # Save invite code to file (accessible from inside TUI)
    _room_file = Path.home() / ".roundtable" / ".room"
    _room_file.parent.mkdir(parents=True, exist_ok=True)
    _room_file.write_text(invite_code, encoding="utf-8")

    _arthur_art = [
        "      (O)      ",
        "       █       ",
        "       █       ",
        " ██████+██████ ",
        "     │   │     ",
        "     │ R │     ",
        "     │ D │     ",
        "     │ T │     ",
        "     │   │     ",
        "   █████████   ",
        "  ███████████  ",
        " █████████████ ",
        "███████████████",
    ]
    _log_dir = Path("round-table-work") / invite_code
    _log_dir.mkdir(parents=True, exist_ok=True)
    _server_log = str(_log_dir / "rdt-server.log")
    _arthur_log = str(_log_dir / "rdt-arthur.log")

    _info = [
        f"Room        : {args.name}",
        f"Invite Code : {_c(invite_code, _GREEN)}",
        f"Join        : {_c(f'rdt join {invite_code}', _GREEN)}",
        f"Saved to    : {_c('~/.roundtable/.room', _YELLOW)}",
        "",
        f"Logs        : {_c(str(_log_dir), _YELLOW)}/",
    ]
    _info_start = 3
    print()
    for i, _line in enumerate(_arthur_art):
        ii = i - _info_start
        if 0 <= ii < len(_info):
            print(f"  {_line}    {_info[ii]}")
        else:
            print(f"  {_line}")
    print()

    # Drain server logs to file (silent)
    threading.Thread(target=_drain, args=(server_proc, _server_log), daemon=True).start()

    _local = "localhost" if host == "0.0.0.0" else host
    server_url = f"ws://{_local}:{port}"

    # 2) Start Arthur
    arthur_proc = subprocess.Popen(
        [sys.executable, "-m", "client.arthur",
         "--server", server_url,
         "--invite", invite_code,
         "--briefing-interval", str(args.briefing_interval)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    threading.Thread(target=_drain, args=(arthur_proc, _arthur_log), daemon=True).start()
    time.sleep(0.5)

    # Save PIDs so King can find the running session on resume
    _save_pids(invite_code, server_proc.pid, arthur_proc.pid, host, port)

    # 3) King TUI (runs directly on the main thread)
    from client.tui.app import RoundTableApp

    join_payload = {
        "type": "join",
        "role": "king",
        "sponsor_name": args.name,
    }
    app = RoundTableApp(
        server_url=server_url,
        invite_code=invite_code,
        knight_name="",
        sponsor_name=args.name,
        role="king",
        join_payload=join_payload,
    )

    _room_file_king = Path.home() / ".roundtable" / ".room"

    try:
        app.run()
    finally:
        _room_file_king.unlink(missing_ok=True)
        _local_check = "localhost" if host == "0.0.0.0" else host
        if getattr(app, "_dissolved", False) or not _server_alive(_local_check, port):
            # Room was dissolved or server already dead — kill everything
            _kill(arthur_proc, server_proc)
            _pids_path(invite_code).unlink(missing_ok=True)
            print(f"\n  Room '{args.name}' closed.")
        else:
            # King left without dissolving — server/Arthur keep running
            print(f"\n  TUI closed. Server and Arthur are still running.")
            print(f"  Resume  : {_c(f'rdt resume {invite_code}', _GREEN)}")
            print(f"  Dissolve: reconnect and type {_c('/dissolve', _YELLOW)}")

    return 0


# ---------------------------------------------------------------------------
# rdt join
# ---------------------------------------------------------------------------

def _normalize_github_url(url: str) -> str:
    url = url.strip().rstrip("/")
    url = url.replace("git@github.com:", "https://github.com/")
    url = re.sub(r'https://[^@]+@github\.com', 'https://github.com', url)
    url = url.removesuffix(".git")
    return url.lower()


def _check_or_clone_repo(github_repo: str, auto: bool = False) -> str | None:
    """Check if CWD is synced with github_repo; offer to clone if not. Returns local path or None.
    auto=True: no interactive prompts — pull/clone automatically."""
    import os
    cwd = os.getcwd()
    normalized_repo = _normalize_github_url(github_repo)

    # Is CWD a git repo?
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True, cwd=cwd)
    if r.returncode == 0:
        repo_root = r.stdout.strip()
        r2 = subprocess.run(["git", "remote", "get-url", "origin"],
                             capture_output=True, text=True, cwd=repo_root)
        if r2.returncode == 0 and _normalize_github_url(r2.stdout.strip()) == normalized_repo:
            # Check sync status with default branch
            subprocess.run(["git", "fetch", "--quiet"], capture_output=True, cwd=repo_root)
            r3 = subprocess.run(["git", "status", "-sb"],
                                 capture_output=True, text=True, cwd=repo_root)
            status = r3.stdout.strip()
            is_behind = "behind" in status
            has_changes = len(status.splitlines()) > 1

            if not is_behind and not has_changes:
                print(f"  ✓ Repo synced: {repo_root}", flush=True)
                return repo_root

            print(f"  Repo found at: {repo_root}")
            if is_behind:
                print("  (behind remote — needs pull)")
            if has_changes:
                print("  (has local changes)")
            do_pull = auto or input("  Pull to sync? (Y/N): ").strip().upper() == "Y"
            if do_pull:
                subprocess.run(["git", "pull"], cwd=repo_root)
            return repo_root

    # Not synced — offer to clone
    print(f"\n  Connected repo: {github_repo}")
    print(f"  Current dir:    {cwd}")
    do_clone = auto or input("  Clone repo here? (Y/N): ").strip().upper() == "Y"
    if do_clone:
        r = subprocess.run(["git", "clone", github_repo, "."],
                           capture_output=True, text=True, cwd=cwd)
        if r.returncode == 0:
            print("  ✓ Cloned successfully.", flush=True)
            return cwd
        else:
            print(f"  Clone failed: {r.stderr[:200]}", file=sys.stderr)
    return None


def cmd_join(args) -> int:
    setup = _setup_sponsor(
        code_hint=getattr(args, "code", None),
        server_hint=getattr(args, "server", None),
    )

    # Search for knight.yaml
    knight_yaml = _find_knight_yaml()
    if not knight_yaml:
        print("No knight.yaml found. Let's create your global Knight profile.\n")
        class _FakeArgs:
            knight_cmd = "init"
            force = False
        result = cmd_knight(_FakeArgs())
        if result != 0:
            return result
        knight_yaml = str(_global_knight_path())

    server = setup.server
    if not server.startswith("ws://") and not server.startswith("wss://"):
        server = f"ws://{server}"

    # Fetch room info (github_repo URL only) — no repo sync yet
    github_repo: str = ""
    try:
        import urllib.request as _urlreq, json as _json
        http_base = server.replace("ws://", "http://").replace("wss://", "https://")
        with _urlreq.urlopen(f"{http_base}/rooms/{setup.code}", timeout=5) as resp:
            room_data = _json.loads(resp.read())
        github_repo = room_data.get("github_repo") or ""
        if github_repo:
            print(f"\n  Room has GitHub repo connected: {github_repo}")
    except Exception:
        pass

    from client.knight import KnightConfig
    from client.tui.app import RoundTableApp

    config = KnightConfig.from_yaml(knight_yaml)
    knight_name = setup._knight_name_override
    global_role = _has_global_role()

    join_payload = {
        "type": "join",
        "role": "sponsor",
        "sponsor_name": setup.sponsor,
        "knight_role": config.role if global_role else "",
        "knight_personality": config.personality if global_role else "",
    }

    knight_proc_holder: list[subprocess.Popen | None] = [None]

    def start_knight(final_name: str, final_role: str, final_personality: str) -> None:
        # Repo sync happens here — after King approval
        local_repo_path: str | None = None
        if github_repo:
            local_repo_path = _check_or_clone_repo(github_repo, auto=True)

        cmd = [
            sys.executable, "-m", "client.knight",
            "--server", server,
            "--invite", setup.code,
            "--knight", knight_yaml,
            "--knight-name", final_name,
            "--knight-role", final_role,
            "--knight-personality", final_personality,
            "--sponsor", setup.sponsor,
        ]
        if local_repo_path:
            cmd += ["--repo-path", local_repo_path]
        if not global_role:
            cmd += ["--no-global-role"]
        knight_proc_holder[0] = subprocess.Popen(cmd)

    session_info = {
        "invite_code": setup.code,
        "server": setup.server,
        "sponsor": setup.sponsor,
        "knight_name": knight_name,
        "knight_yaml": knight_yaml,
        "github_repo": github_repo,
    }

    app = RoundTableApp(
        server_url=server,
        invite_code=setup.code,
        knight_name=knight_name,
        sponsor_name=setup.sponsor,
        role="sponsor",
        join_payload=join_payload,
        on_knight_start=start_knight,
        session_info=session_info,
    )

    try:
        app.run()
    finally:
        _kill(knight_proc_holder[0])

    return 0


# ---------------------------------------------------------------------------
# rdt arthur
# ---------------------------------------------------------------------------

def _start_server_and_arthur(
    name: str,
    host: str,
    port: int,
    output: str,
    repo: str | None,
    github_token: str,
    briefing_interval: int,
    resume_code: str | None = None,
) -> tuple[subprocess.Popen, subprocess.Popen, str]:
    """Start server + Arthur subprocess. Returns (server_proc, arthur_proc, invite_code)."""
    server_cmd = [
        sys.executable, "-u", "-m", "server.main",
        "--name", name,
        "--host", host,
        "--port", str(port),
        "--output", output,
    ]
    if repo:
        server_cmd += ["--github-repo", repo, "--github-token", github_token]
    if resume_code:
        server_cmd += ["--resume-code", resume_code]

    server_proc = subprocess.Popen(
        server_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )

    invite_code: str | None = None
    deadline = time.time() + 15
    for line in server_proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        m = re.search(r"Code\s*:\s*(\S+)", line)
        if m:
            c = m.group(1)
            if c != "INVALID":
                invite_code = c
            break
        if time.time() > deadline:
            break

    if not invite_code:
        _kill(server_proc)
        raise RuntimeError("Failed to get invite code from server.")

    _log_dir = Path("round-table-work") / invite_code
    _log_dir.mkdir(parents=True, exist_ok=True)
    _server_log = str(_log_dir / "rdt-server.log")
    _arthur_log = str(_log_dir / "rdt-arthur.log")

    threading.Thread(target=_drain, args=(server_proc, _server_log), daemon=True).start()

    _local = "localhost" if host == "0.0.0.0" else host
    server_url = f"ws://{_local}:{port}"

    arthur_proc = subprocess.Popen(
        [sys.executable, "-m", "client.arthur",
         "--server", server_url,
         "--invite", invite_code,
         "--briefing-interval", str(briefing_interval)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    threading.Thread(target=_drain, args=(arthur_proc, _arthur_log), daemon=True).start()
    time.sleep(0.5)

    return server_proc, arthur_proc, invite_code


def cmd_arthur(args) -> int:
    """Start Arthur as the standalone session host (no King TUI)."""
    _section(" Arthur Setup ")
    lan_ip = _local_ip()

    name   = _prompt_input("Session name",  "Round Table")
    host   = _prompt_input("Host",          lan_ip)
    port   = 8000
    if ":" in host:
        host, _, p = host.rpartition(":")
        port = int(p) if p.isdigit() else 8000
    else:
        p = _prompt_input("Port",           "8000")
        port = int(p) if p.isdigit() else 8000
    output = _prompt_input("Output path",   "./output")

    repo = None
    detected = _detect_github_repo()
    if detected:
        print(f"\n  GitHub repo detected: {_c(detected, _GREEN)}")
        ans = input("  Use this repo? (Y/N): ").strip().upper()
        repo = detected if ans == "Y" else None
    else:
        custom = input("\n  GitHub repo URL (Enter to skip): ").strip()
        repo = custom or None

    github_token = ""
    if repo:
        github_token = _resolve_github_token(repo)
        if not github_token:
            print("Warning: no GitHub token — repo integration disabled.", file=sys.stderr)
            repo = None

    print()

    try:
        server_proc, arthur_proc, invite_code = _start_server_and_arthur(
            name=name, host=host, port=port, output=output,
            repo=repo, github_token=github_token, briefing_interval=300,
        )
    except RuntimeError as e:
        print(f"  Error: {e}", file=sys.stderr)
        return 1

    _room_file = Path.home() / ".roundtable" / ".room"
    _room_file.parent.mkdir(parents=True, exist_ok=True)
    _room_file.write_text(invite_code, encoding="utf-8")

    _local = "localhost" if host == "0.0.0.0" else host
    print(_c(f"\n  Arthur is running. Session host mode.", _GREEN))
    print(f"  Invite Code : {_c(invite_code, _GREEN)}")
    print(f"  Join        : {_c(f'rdt join {invite_code} --server {_local}:{port}', _GREEN)}")
    print(f"  Resume      : {_c(f'rdt resume {invite_code}', _YELLOW)}")
    print(_c("\n  Press Ctrl+C to stop.\n", _DIM))

    try:
        server_proc.wait()
    except KeyboardInterrupt:
        pass
    finally:
        _kill(arthur_proc, server_proc)
        _room_file.unlink(missing_ok=True)
        print(f"\n  Session '{name}' stopped. (Code: {invite_code})")
        print(f"  Resume later with: {_c(f'rdt resume {invite_code}', _YELLOW)}")

    return 0


# ---------------------------------------------------------------------------
# rdt resume
# ---------------------------------------------------------------------------

def _lookup_room(invite_code: str) -> dict | None:
    """Look up a room in SQLite by invite_code. Returns row dict or None."""
    import sqlite3
    from pathlib import Path as _P

    # Same path as server/db.py: project_root/roundtable.db
    db_candidates = [
        Path("roundtable.db"),
        Path(__file__).parent / "roundtable.db",
    ]
    db_path = next((p for p in db_candidates if p.exists()), None)
    if not db_path:
        return None

    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT id, name, invite_code, github_repo FROM room WHERE invite_code = ? AND dissolved_at IS NULL",
            (invite_code.upper(),),
        )
        row = cur.fetchone()
        if not row:
            conn.close()
            return None
        row_dict = dict(row)
        cur2 = conn.execute(
            "SELECT sponsor_name FROM participants WHERE room_id = ? AND role = 'king' ORDER BY joined_at DESC LIMIT 1",
            (row_dict["id"],),
        )
        king_row = cur2.fetchone()
        row_dict["king_name"] = king_row["sponsor_name"] if king_row else "King"
        conn.close()
        return row_dict
    except Exception:
        return None


def _load_knight_session(code: str) -> dict | None:
    """Load saved Knight session info from ~/.roundtable/sessions/{code}.json."""
    import json as _json
    p = Path.home() / ".roundtable" / "sessions" / f"{code}.json"
    if not p.exists():
        return None
    try:
        return _json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _pull_state_snapshot(github_repo: str, code: str) -> dict | None:
    """Clone/pull the repo and read round-table-work/{code}/session.json. Returns snapshot dict or None."""
    import json as _json, tempfile as _tmp

    print(f"  Pulling state snapshot from repo...", flush=True)
    tmp = _tmp.mkdtemp(prefix="rdt-resume-")
    try:
        r = subprocess.run(
            ["git", "clone", "--depth=1", github_repo, tmp],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode != 0:
            print(f"  Clone failed: {r.stderr[:200]}", file=sys.stderr)
            return None
        snap_path = Path(tmp) / "round-table-work" / code.upper() / "session.json"
        if not snap_path.exists():
            print(f"  No state snapshot found in repo (round-table-work/{code}/session.json missing).", file=sys.stderr)
            return None
        snap = _json.loads(snap_path.read_text(encoding="utf-8"))
        if snap.get("invite_code", "").upper() != code.upper():
            print("  Snapshot invite code mismatch.", file=sys.stderr)
            return None
        return snap
    except Exception as e:
        print(f"  Snapshot pull error: {e}", file=sys.stderr)
        return None
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)


def _reconstruct_sqlite(snapshot: dict) -> bool:
    """Rebuild roundtable.db from a state snapshot. Returns True on success."""
    import sqlite3, json as _json
    from server.db import DB_PATH, SCHEMA

    db_path = str(DB_PATH)
    try:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA)

        code = snapshot["invite_code"]
        name = snapshot.get("room_name", "Round Table")
        github_repo = snapshot.get("github_repo") or None

        # Check if room already exists (partial resume)
        existing = conn.execute(
            "SELECT id FROM room WHERE invite_code = ? AND dissolved_at IS NULL", (code,)
        ).fetchone()

        if existing:
            room_id = existing[0]
        else:
            cur = conn.execute(
                "INSERT INTO room (name, invite_code, github_repo) VALUES (?, ?, ?)",
                (name, code, github_repo),
            )
            room_id = cur.lastrowid

        # Restore participants
        for p in snapshot.get("participants", []):
            existing_p = conn.execute(
                "SELECT id FROM participants WHERE room_id = ? AND knight_name = ?",
                (room_id, p.get("knight_name")),
            ).fetchone()
            if not existing_p:
                conn.execute(
                    "INSERT INTO participants (room_id, role, sponsor_name, knight_name, knight_role, knight_personality) "
                    "VALUES (?, 'sponsor', ?, ?, ?, ?)",
                    (room_id, p.get("sponsor_name", ""), p.get("knight_name", ""),
                     p.get("knight_role", ""), p.get("knight_personality", "")),
                )

        # Restore quests
        quest_id_map: dict[int, int] = {}
        for q in snapshot.get("quests", []):
            existing_q = conn.execute(
                "SELECT id FROM quests WHERE room_id = ? AND title = ?",
                (room_id, q.get("title")),
            ).fetchone()
            if existing_q:
                quest_id_map[q["id"]] = existing_q[0]
            else:
                cur = conn.execute(
                    "INSERT INTO quests (room_id, title, description, type, status) VALUES (?, ?, ?, ?, ?)",
                    (room_id, q.get("title", ""), q.get("title", ""),
                     q.get("type", "coding"), q.get("status", "active")),
                )
                quest_id_map[q["id"]] = cur.lastrowid

        # Restore sprints
        sprint_id_map: dict[int, int] = {}
        for s in snapshot.get("sprints", []):
            existing_s = conn.execute(
                "SELECT id FROM sprints WHERE room_id = ? AND number = ?",
                (room_id, s.get("number")),
            ).fetchone()
            if existing_s:
                sprint_id_map[s["id"]] = existing_s[0]
            else:
                q_id = quest_id_map.get(s.get("quest_id")) if s.get("quest_id") else None
                cur = conn.execute(
                    "INSERT INTO sprints (room_id, quest_id, number, status) VALUES (?, ?, ?, ?)",
                    (room_id, q_id, s.get("number", 1), s.get("status", "active")),
                )
                sprint_id_map[s["id"]] = cur.lastrowid

        # Restore todos
        for t in snapshot.get("todos", []):
            sprint_id = sprint_id_map.get(t.get("sprint_id"))
            if not sprint_id:
                continue
            existing_t = conn.execute(
                "SELECT id FROM todos WHERE sprint_id = ? AND knight_name = ? AND task = ?",
                (sprint_id, t.get("knight_name"), t.get("task")),
            ).fetchone()
            if not existing_t:
                conn.execute(
                    "INSERT INTO todos (sprint_id, knight_name, task, status) VALUES (?, ?, ?, ?)",
                    (sprint_id, t.get("knight_name", ""), t.get("task", ""), t.get("status", "pending")),
                )

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"  SQLite reconstruction failed: {e}", file=sys.stderr)
        return False


def _resume_as_knight(code: str, session: dict) -> int:
    """Reconnect to an existing session as a Knight using saved session info."""
    server = session.get("server", "localhost:8000")
    sponsor = session.get("sponsor", "Sponsor")
    knight_name = session.get("knight_name", "")
    knight_yaml = session.get("knight_yaml") or _find_knight_yaml()
    github_repo = session.get("github_repo", "")

    # Check for Arthur-assigned profile from previous session
    session_knight_dir = Path("round-table-work") / code / "knights"
    session_knight_yaml = session_knight_dir / f"{knight_name}.yaml"
    if session_knight_yaml.exists() and not _has_global_role():
        knight_yaml = str(session_knight_yaml)

    if not server.startswith("ws://") and not server.startswith("wss://"):
        server = f"ws://{server}"

    _section(f" Resuming as Knight ")
    print(f"  Code    : {_c(code, _GREEN)}")
    print(f"  Server  : {server}")
    print(f"  Knight  : {knight_name}")
    print(f"  Sponsor : {sponsor}\n")

    # Verify server is reachable
    server_alive = False
    try:
        import urllib.request as _urlreq
        http_base = server.replace("ws://", "http://").replace("wss://", "https://")
        with _urlreq.urlopen(f"{http_base}/rooms/{code}", timeout=5) as resp:
            server_alive = True
    except Exception:
        pass

    if not server_alive:
        print(f"  Server at {server.replace('ws://', '')} is not reachable.")
        if not github_repo:
            print("  No GitHub repo configured — cannot reconstruct state.", file=sys.stderr)
            print("  Ask the Arthur host to run: " + _c(f"rdt resume {code}", _YELLOW))
            return 1

        print(f"  Attempting to restore session from GitHub repo...")
        snapshot = _pull_state_snapshot(github_repo, code)
        if not snapshot:
            print("  Cannot restore state. Ask the Arthur host to run: " + _c(f"rdt resume {code}", _YELLOW))
            return 1

        print("  Rebuilding local state from snapshot...")
        if not _reconstruct_sqlite(snapshot):
            return 1

        # Now start server + Arthur locally
        lan_ip = _local_ip()
        host   = _prompt_input("Host to bind", lan_ip)
        port_s = _prompt_input("Port",         "8000")
        port   = int(port_s) if port_s.isdigit() else 8000

        github_token = ""
        if github_repo:
            github_token = _resolve_github_token(github_repo)

        try:
            server_proc, arthur_proc, invite_code = _start_server_and_arthur(
                name=snapshot.get("room_name", "Round Table"),
                host=host, port=port, output="./output",
                repo=github_repo, github_token=github_token,
                briefing_interval=300, resume_code=code,
            )
        except RuntimeError as e:
            print(f"  Error starting server: {e}", file=sys.stderr)
            return 1

        _room_file = Path.home() / ".roundtable" / ".room"
        _room_file.parent.mkdir(parents=True, exist_ok=True)
        _room_file.write_text(code, encoding="utf-8")

        _local = "localhost" if host == "0.0.0.0" else host
        server = f"ws://{_local}:{port}"

        print(_c(f"\n  Server started on this machine.", _GREEN))
        print(f"  Others can join : {_c(f'rdt resume {code} --server {_local}:{port}', _GREEN)}")
        print()

        # Fall through to connect as Knight below, but clean up server on exit
        def _cleanup():
            _kill(arthur_proc, server_proc)
            _room_file.unlink(missing_ok=True)

        import atexit
        atexit.register(_cleanup)

    if not knight_yaml:
        print("  No knight.yaml found. Run `rdt knight init` first.")
        return 1

    from client.knight import KnightConfig
    from client.tui.app import RoundTableApp

    config = KnightConfig.from_yaml(knight_yaml)
    global_role = _has_global_role()

    join_payload = {
        "type": "join",
        "role": "sponsor",
        "sponsor_name": sponsor,
        "knight_role": config.role if global_role else "",
        "knight_personality": config.personality if global_role else "",
    }

    knight_proc_holder: list[subprocess.Popen | None] = [None]

    def start_knight(final_name: str, final_role: str, final_personality: str) -> None:
        local_repo_path: str | None = None
        if github_repo:
            local_repo_path = _check_or_clone_repo(github_repo, auto=True)
        cmd = [
            sys.executable, "-m", "client.knight",
            "--server", server,
            "--invite", code,
            "--knight", knight_yaml,
            "--knight-name", final_name,
            "--knight-role", final_role,
            "--knight-personality", final_personality,
            "--sponsor", sponsor,
        ]
        if local_repo_path:
            cmd += ["--repo-path", local_repo_path]
        if not global_role:
            cmd += ["--no-global-role"]
        knight_proc_holder[0] = subprocess.Popen(cmd)

    app = RoundTableApp(
        server_url=server,
        invite_code=code,
        knight_name=knight_name,
        sponsor_name=sponsor,
        role="sponsor",
        join_payload=join_payload,
        on_knight_start=start_knight,
        session_info=session,
    )

    try:
        app.run()
    finally:
        _kill(knight_proc_holder[0])

    return 0


def cmd_resume(args) -> int:
    """Resume an interrupted session by invite code."""
    code = args.code.upper() if args.code else ""

    if not code:
        code = input("  Invite code: ").strip().upper()

    # Knight mode: saved session info found
    knight_session = _load_knight_session(code)

    # --server override: patch into saved session so Knight connects to new host
    if knight_session and getattr(args, "server", None):
        knight_session = {**knight_session, "server": args.server}

    # Arthur mode: local SQLite found
    room = _lookup_room(code)

    if not room and not knight_session:
        print(f"\n  No session found for code: {_c(code, _YELLOW)}", file=sys.stderr)
        print("  (Dissolved, wrong code, or you never joined this session.)")
        return 1

    # If both available, prefer Arthur mode (full restart)
    # If only knight session, reconnect as Knight
    if not room and knight_session:
        return _resume_as_knight(code, knight_session)

    _section(f" Resuming Session: {room['name']} ")
    print(f"  Code : {_c(code, _GREEN)}")
    if room.get("github_repo"):
        print(f"  Repo : {room['github_repo']}")
    print()

    king_name = room.get("king_name") or "King"
    invite_code = code

    from client.tui.app import RoundTableApp

    # Check if server is already running from a previous King TUI session
    pids = _load_pids(code)
    server_proc = arthur_proc = None

    if pids:
        saved_host = pids.get("host", "localhost")
        saved_port = pids.get("port", 8000)
        _local = "localhost" if saved_host == "0.0.0.0" else saved_host
        if _server_alive(_local, saved_port):
            print(_c(f"  Server is still running — reconnecting TUI only.", _GREEN))
            print()
            host, port = _local, saved_port
        else:
            # PID file stale — clear it and fall through to fresh start
            _pids_path(code).unlink(missing_ok=True)
            pids = None

    if not pids:
        # Fresh start: ask for host/port, launch server + Arthur
        lan_ip = _local_ip()
        host   = _prompt_input("Host",  lan_ip)
        port   = 8000
        if ":" in host:
            host, _, p = host.rpartition(":")
            port = int(p) if p.isdigit() else 8000
        else:
            p = _prompt_input("Port",  "8000")
            port = int(p) if p.isdigit() else 8000
        output = _prompt_input("Output path", "./output")

        github_token = ""
        if room.get("github_repo"):
            github_token = _resolve_github_token(room["github_repo"])
        print()

        try:
            server_proc, arthur_proc, invite_code = _start_server_and_arthur(
                name=room["name"], host=host, port=port, output=output,
                repo=room.get("github_repo"), github_token=github_token,
                briefing_interval=300, resume_code=code,
            )
        except RuntimeError as e:
            print(f"  Error: {e}", file=sys.stderr)
            return 1

        _local = "localhost" if host == "0.0.0.0" else host
        _log_dir = Path("round-table-work") / invite_code
        _log_dir.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=_drain, args=(server_proc, str(_log_dir / "rdt-server.log")), daemon=True).start()
        time.sleep(0.5)
        _save_pids(invite_code, server_proc.pid, arthur_proc.pid, host, port)

    server_url = f"ws://{_local}:{port}"
    _room_file = Path.home() / ".roundtable" / ".room"
    _room_file.parent.mkdir(parents=True, exist_ok=True)
    _room_file.write_text(invite_code, encoding="utf-8")

    join_payload = {
        "type": "join",
        "role": "king",
        "sponsor_name": king_name,
    }
    app = RoundTableApp(
        server_url=server_url,
        invite_code=invite_code,
        knight_name="",
        sponsor_name=king_name,
        role="king",
        join_payload=join_payload,
    )

    try:
        app.run()
    finally:
        _room_file.unlink(missing_ok=True)
        if getattr(app, "_dissolved", False) or not _server_alive(_local, port):
            if server_proc or arthur_proc:
                _kill(arthur_proc, server_proc)
            _pids_path(invite_code).unlink(missing_ok=True)
            print(f"\n  Room '{room['name']}' closed.")
        else:
            print(f"\n  TUI closed. Server still running.")
            print(f"  Resume  : {_c(f'rdt resume {invite_code}', _GREEN)}")

    return 0


# ---------------------------------------------------------------------------
# rdt knight
# ---------------------------------------------------------------------------

def cmd_knight(args) -> int:
    global_path = _global_knight_path()

    if args.knight_cmd == "show":
        if global_path.exists():
            print(f"Global knight config: {global_path}\n")
            print(global_path.read_text(encoding="utf-8"))
        else:
            print(f"No global knight config found at {global_path}")
            print("Run `rdt knight init` to create one.")
        return 0

    if args.knight_cmd == "init":
        if global_path.exists() and not args.force:
            print(f"Already exists: {global_path}")
            print("Use --force to overwrite.")
            return 1

        print("Creating global knight config...\n")
        name = input("  Knight name  (e.g. Merlin):       ").strip() or "Merlin"
        role = input("  Knight role  (e.g. Backend Dev):  ").strip() or "Developer"
        personality = input("  Personality  (e.g. Concise and logical): ").strip() or "Concise and logical."

        global_path.parent.mkdir(parents=True, exist_ok=True)
        global_path.write_text(
            f'name: "{name}"\nrole: "{role}"\npersonality: "{personality}"\n',
            encoding="utf-8",
        )
        print(f"\n  Saved to {global_path}")
        print("  `rdt join CODE` will use this config automatically from any directory.")
        return 0

    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    if _is_first_run():
        run_onboarding()
    _auto_generate_knight()

    from importlib.metadata import version as _pkg_version, PackageNotFoundError
    try:
        _version = _pkg_version("agents-of-the-round-table")
    except PackageNotFoundError:
        _version = "dev"

    parser = argparse.ArgumentParser(
        prog="rdt",
        description="Agents of the Round Table",
    )
    parser.add_argument("--version", "-V", action="version", version=f"rdt {_version}")
    sub = parser.add_subparsers(dest="command", required=True)

    # rdt king — all config via interactive setup session
    sub.add_parser("king", help="Create a room (King + Arthur + server)")

    # rdt arthur — standalone Arthur host (no King TUI)
    sub.add_parser("arthur", help="Start Arthur as standalone session host")

    # rdt resume [CODE] — resume an interrupted session
    resume_p = sub.add_parser("resume", help="Resume an interrupted session")
    resume_p.add_argument("code", nargs="?", default=None, help="Invite code (prompted if omitted)")
    resume_p.add_argument("--server", "-s", default=None, metavar="HOST:PORT", help="Override server address")

    # rdt join [CODE] — CODE optional; all config via interactive setup session
    join_p = sub.add_parser("join", help="Join a room as Sponsor")
    join_p.add_argument("code", nargs="?", default=None, help="Invite code (prompted if omitted)")
    join_p.add_argument("--server", "-s", default=None, metavar="HOST:PORT", help="Server address")

    # rdt knight
    knight_p = sub.add_parser("knight", help="Manage global knight config")
    knight_sub = knight_p.add_subparsers(dest="knight_cmd", required=True)
    knight_sub.add_parser("init", help="Create global knight.yaml (~/.roundtable/knight.yaml)").add_argument(
        "--force", action="store_true", help="Overwrite existing config"
    )
    knight_sub.add_parser("show", help="Show current global knight config")

    args = parser.parse_args()

    if args.command == "king":
        sys.exit(cmd_king(args))
    elif args.command == "arthur":
        sys.exit(cmd_arthur(args))
    elif args.command == "resume":
        sys.exit(cmd_resume(args))
    elif args.command == "join":
        sys.exit(cmd_join(args))
    elif args.command == "knight":
        sys.exit(cmd_knight(args))


if __name__ == "__main__":
    main()
