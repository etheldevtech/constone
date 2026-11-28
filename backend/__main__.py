"""
Command line. Run from the project folder:

    python -m backend serve                     start the API on http://127.0.0.1:5000
    python -m backend serve --with-scheduler    ... and fetch + process mail every few minutes
    python -m backend fetch                     fetch + process once (e.g. from Windows Task Scheduler)
    python -m backend seed [--reset]            create the default forms and categories
    python -m backend evaluate [--methods ...]  run the evaluation (see backend/evaluation.py)
"""

import argparse
import logging
import sys

from backend import config


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m backend", description="AI email-to-ticket backend")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="start the REST API")
    serve.add_argument("--with-scheduler", action="store_true", help="also fetch + process mail every few minutes")
    serve.add_argument("--host", default=config.API_HOST)
    serve.add_argument("--port", type=int, default=config.API_PORT)

    commands.add_parser("fetch", help="fetch new mail and run the AI once")

    seed = commands.add_parser("seed", help="create the default forms and categories")
    seed.add_argument("--reset", action="store_true", help="wipe ALL data first (.bak copies are kept)")

    evaluate = commands.add_parser("evaluate", help="compare keyword / tfidf / ai on the labelled dataset")
    evaluate.add_argument("--methods", default="keyword,tfidf,ai", help="comma list of keyword,tfidf,ai,ai_finetuned")
    evaluate.add_argument("--limit", type=int, help="only the first N test emails")
    evaluate.add_argument("--ids", help="only these email ids, e.g. T01,T13")
    evaluate.add_argument("--tags", help="only emails with these tags, e.g. hard,zh")

    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")       # Chinese in the Windows console
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.command == "serve":
        from backend.app import create_app
        app = create_app()
        if args.with_scheduler:
            from backend.services.emails import start_scheduler
            start_scheduler()
        app.run(host=args.host, port=args.port, debug=False, threaded=True)

    elif args.command == "fetch":
        from backend.seed import seed as run_seed
        from backend.services.emails import run_cycle
        run_seed()                       # a fresh install has no categories yet
        print(run_cycle())

    elif args.command == "seed":
        from backend.seed import reset, seed as run_seed
        if args.reset:
            reset()
        print(run_seed())

    elif args.command == "evaluate":
        from backend import evaluation
        from backend.seed import seed as run_seed
        run_seed()                       # a fresh install has no categories yet
        report = evaluation.run(methods=args.methods.split(","), limit=args.limit,
                                ids=args.ids.split(",") if args.ids else None,
                                tags=args.tags.split(",") if args.tags else None)
        print()
        print("## " + evaluation.to_markdown(report).split("\n## ")[1])     # the comparison table


if __name__ == "__main__":
    main()
