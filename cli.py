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
    """~/.config/rdt/knight.yaml — global default knight config"""
    return Path.home() / ".config" / "rdt" / "knight.yaml"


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


def _find_knight_yaml() -> str | None:
    """Auto-search for knight.yaml: local → global fallback"""
    for candidate in [Path("knight.yaml"), Path("config/knight_template.yaml"), _global_knight_path()]:
        if candidate.exists():
            return str(candidate)
    return None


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
    # If --host contains a port, split it (e.g. 100.85.30.48:8000 → host + port)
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
    Path(".room").write_text(invite_code, encoding="utf-8")

    print(f"\n  ╔══════════════════════════════════╗")
    print(f"  ║  Invite Code : {invite_code:<18}║")
    print(f"  ║  Join        : rdt join {invite_code:<10}║")
    print(f"  ║  Saved to    : .room              ║")
    print(f"  ╚══════════════════════════════════╝\n")

    # Drain server logs to file (silent)
    threading.Thread(target=_drain, args=(server_proc, "rdt-server.log"), daemon=True).start()
    print(f"  Logs → rdt-server.log / rdt-arthur.log\n")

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
    threading.Thread(target=_drain, args=(arthur_proc, "rdt-arthur.log"), daemon=True).start()
    time.sleep(0.5)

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

    try:
        app.run()
    finally:
        _kill(arthur_proc, server_proc)
        Path(".room").unlink(missing_ok=True)
        print(f"\n  Room '{args.name}' closed. (Code was: {invite_code})")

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


def _check_or_clone_repo(github_repo: str) -> str | None:
    """Check if CWD is synced with github_repo; offer to clone if not. Returns local path or None."""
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
            ans = input("  Pull to sync? (Y/N): ").strip().upper()
            if ans == "Y":
                subprocess.run(["git", "pull"], cwd=repo_root)
            return repo_root

    # Not synced — offer to clone
    print(f"\n  Connected repo: {github_repo}")
    print(f"  Current dir:    {cwd}")
    ans = input("  Clone repo here? (Y/N): ").strip().upper()
    if ans == "Y":
        r = subprocess.run(["git", "clone", github_repo, "."],
                           capture_output=True, text=True, cwd=cwd)
        if r.returncode == 0:
            print("  ✓ Cloned successfully.", flush=True)
            return cwd
        else:
            print(f"  Clone failed: {r.stderr[:200]}", file=sys.stderr)
    return None


def cmd_join(args) -> int:
    # Search for knight.yaml
    knight_yaml = args.knight or _find_knight_yaml()
    if not knight_yaml:
        print("No knight.yaml found. Let's create your global Knight profile.\n")
        # Inline init flow (same as `rdt knight init`)
        class _FakeArgs:
            knight_cmd = "init"
            force = False
        result = cmd_knight(_FakeArgs())
        if result != 0:
            return result
        knight_yaml = str(_global_knight_path())

    # -s HOST:PORT → ws://HOST:PORT
    server = args.server
    if not server.startswith("ws://") and not server.startswith("wss://"):
        server = f"ws://{server}"

    # Fetch room info (including github_repo) before starting TUI
    local_repo_path: str | None = None
    try:
        import urllib.request as _urlreq, json as _json
        http_base = server.replace("ws://", "http://").replace("wss://", "https://")
        with _urlreq.urlopen(f"{http_base}/rooms/{args.code}", timeout=5) as resp:
            room_data = _json.loads(resp.read())
        github_repo = room_data.get("github_repo") or ""
        if github_repo:
            print(f"\n  Room has GitHub repo connected: {github_repo}")
            local_repo_path = _check_or_clone_repo(github_repo)
            print()
    except Exception:
        pass  # server not yet up or no github_repo — proceed normally

    from client.knight import KnightConfig
    from client.tui.app import RoundTableApp
    from client.main import KNIGHT_NAMES
    import random

    config = KnightConfig.from_yaml(knight_yaml)
    knight_name = random.choice(KNIGHT_NAMES)

    join_payload = {
        "type": "join",
        "role": "sponsor",
        "sponsor_name": args.sponsor,
    }

    knight_proc_holder: list[subprocess.Popen | None] = [None]

    def start_knight(final_name: str, final_role: str, final_personality: str) -> None:
        cmd = [
            sys.executable, "-m", "client.knight",
            "--server", server,
            "--invite", args.code,
            "--knight", knight_yaml,
            "--knight-name", final_name,
            "--knight-role", final_role,
            "--knight-personality", final_personality,
            "--sponsor", args.sponsor,
        ]
        if local_repo_path:
            cmd += ["--repo-path", local_repo_path]
        knight_proc_holder[0] = subprocess.Popen(cmd)

    app = RoundTableApp(
        server_url=server,
        invite_code=args.code,
        knight_name=knight_name,
        sponsor_name=args.sponsor,
        role="sponsor",
        join_payload=join_payload,
        on_knight_start=start_knight,
    )

    try:
        app.run()
    finally:
        _kill(knight_proc_holder[0])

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

    # rdt king
    king_p = sub.add_parser("king", help="Create a room (server + Arthur + King TUI)")
    king_p.add_argument("--name", "-n", default="Round Table", help="Room name (default: Round Table)")
    king_p.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    king_p.add_argument("--port", "-p", type=int, default=8000, help="Port (default: 8000)")
    king_p.add_argument(
        "--briefing-interval", type=int, default=300,
        metavar="SEC", help="Arthur periodic briefing interval in seconds (default: 300)",
    )
    king_p.add_argument(
        "--output", "-o", default="./output",
        metavar="DIR", help="Output directory for exported files (default: ./output)",
    )
    king_p.add_argument(
        "--repo", default=None,
        metavar="GITHUB_URL", help="GitHub repo to connect (e.g. https://github.com/owner/repo)",
    )

    # rdt join CODE
    join_p = sub.add_parser("join", help="Join a room (Sponsor + Knight)")
    join_p.add_argument("code", help="Invite code")
    join_p.add_argument(
        "--server", "-s", default="localhost:8000",
        metavar="HOST:PORT", help="Server address (default: localhost:8000)",
    )
    join_p.add_argument("--knight", "-k", default=None, metavar="YAML",
                        help="Path to knight.yaml (default: auto-search ./knight.yaml)")
    join_p.add_argument("--sponsor", default="Sponsor", help="Sponsor name (default: Sponsor)")

    # rdt knight
    knight_p = sub.add_parser("knight", help="Manage global knight config")
    knight_sub = knight_p.add_subparsers(dest="knight_cmd", required=True)
    knight_sub.add_parser("init", help="Create global knight.yaml (~/.config/rdt/knight.yaml)").add_argument(
        "--force", action="store_true", help="Overwrite existing config"
    )
    knight_sub.add_parser("show", help="Show current global knight config")

    args = parser.parse_args()

    if args.command == "king":
        sys.exit(cmd_king(args))
    elif args.command == "join":
        sys.exit(cmd_join(args))
    elif args.command == "knight":
        sys.exit(cmd_knight(args))


if __name__ == "__main__":
    main()
