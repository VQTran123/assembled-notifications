import argparse
import logging

from notifications.outbox import ConsoleNotifier
from notifications.replay import run_replay


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m notifications")
    commands = parser.add_subparsers(dest="command", required=True)

    replay = commands.add_parser("replay", help="replay an events file through the engine")
    replay.add_argument("events")
    replay.add_argument("--rules", required=True)
    replay.add_argument("--org", required=True)
    replay.add_argument("--db", default="notifications.db")
    replay.add_argument("--stop-after", type=int, default=None)
    replay.add_argument("--log", default=None, help="also append notification lines to this file")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if args.command == "replay":
        run_replay(args.events, args.rules, args.org, args.db,
                   ConsoleNotifier(args.log), stop_after=args.stop_after)


if __name__ == "__main__":
    main()
