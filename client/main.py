"""
Client entry point

King mode:
    python client/main.py --server ws://host:8000 --invite CODE --role king --name GwangHo

Sponsor mode:
    python client/main.py --server ws://host:8000 --invite CODE --knight knight.yaml --sponsor Alice

Both modes run the TUI.
Sponsor mode also runs a KnightAgent in the background.
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import argparse
import asyncio
import random

from client.knight import KnightConfig
from client.tui.app import RoundTableApp

KNIGHT_NAMES = [
    "Lancelot", "Gawain", "Percival", "Galahad", "Tristan",
    "Gareth", "Bedivere", "Kay", "Bors", "Lucan",
    "Lionel", "Ywain", "Palamedes", "Sagramore", "Geraint",
    "Pelleas", "Lamorak", "Dinadan", "Agravain", "Dagonet",
]


def parse_args():
    parser = argparse.ArgumentParser(description="Agents of the Round Table — Client")
    parser.add_argument("--server", required=True, help="ws://host:port")
    parser.add_argument("--invite", required=True, help="Invite code")

    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--knight", metavar="YAML", help="Knight config file (Sponsor mode)")
    group.add_argument("--role", choices=["king"], help="Join as king")

    parser.add_argument("--sponsor", default="Sponsor", help="Sponsor name (Sponsor mode)")
    parser.add_argument("--name", default="King", help="King name (King mode)")
    return parser.parse_args()


def main():
    args = parse_args()

    if args.role == "king":
        # King mode: run TUI only (no Knight)
        join_payload = {
            "type": "join",
            "role": "king",
            "sponsor_name": args.name,
        }
        app = RoundTableApp(
            server_url=args.server,
            invite_code=args.invite,
            knight_name="",
            sponsor_name=args.name,
            role="king",
            join_payload=join_payload,
        )
        app.run()

    else:
        # Sponsor mode: TUI + KnightAgent running in background
        import subprocess, sys

        config = KnightConfig.from_yaml(args.knight)
        knight_name = random.choice(KNIGHT_NAMES)

        # TUI connects as sponsor (observer) only, without registering a Knight
        # Actual Knight registration is handled by the subprocess
        join_payload = {
            "type": "join",
            "role": "sponsor",
            "sponsor_name": args.sponsor,
        }

        knight_proc_holder: list = [None]

        def start_knight(final_name: str, final_role: str, final_personality: str):
            """Start the Knight subprocess after lobby confirmation"""
            knight_proc_holder[0] = subprocess.Popen([
                sys.executable, "-m", "client.knight",
                "--server", args.server,
                "--invite", args.invite,
                "--knight", args.knight,
                "--knight-name", final_name,
                "--knight-role", final_role,
                "--knight-personality", final_personality,
                "--sponsor", args.sponsor,
            ])

        tui_app = RoundTableApp(
            server_url=args.server,
            invite_code=args.invite,
            knight_name=knight_name,
            sponsor_name=args.sponsor,
            role="sponsor",
            join_payload=join_payload,
            on_knight_start=start_knight,
        )

        try:
            tui_app.run()
        finally:
            if knight_proc_holder[0]:
                knight_proc_holder[0].terminate()
                knight_proc_holder[0].wait()


if __name__ == "__main__":
    main()
