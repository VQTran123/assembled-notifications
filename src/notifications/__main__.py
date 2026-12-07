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

    serve = commands.add_parser("serve", help="serve the web page and HTTP API, with replay controls")
    serve.add_argument("--db", default="notifications.db")
    serve.add_argument("--org", default="seed/org.json")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--events", default="events.jsonl", help="events file the web page steps through")
    serve.add_argument("--rules", default="seed/seed_rules.json", help="seed these rules if the database lacks them")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if args.command == "replay":
        run_replay(args.events, args.rules, args.org, args.db,
                   ConsoleNotifier(args.log), stop_after=args.stop_after)
    elif args.command == "serve":
        import uvicorn

        from notifications.api import create_app
        from notifications.rules import load_org
        from notifications.store import SqliteStateStore

        app = create_app(SqliteStateStore(args.db), load_org(args.org), ConsoleNotifier(),
                         events_path=args.events, rules_path=args.rules)
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
