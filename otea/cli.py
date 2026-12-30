import argparse
import os
import sys

from . import __version__, config, records, store
from .brief import brief
from .collect import COLLECTORS, collect
from .eval import evaluate
from .extract import extract
from .hooks import after_brief
from .init import TEMPLATES, init


def _load_env(root):
    """Read KEY=value lines from the watch folder's .env without overriding the environment."""
    path = root / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name and not name.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def _status(db, cfg):
    print("items by source (total / waiting for extract / findings):")
    for r in db.execute(
        "SELECT i.source, COUNT(*) AS n, SUM(i.processed = 0) AS waiting, COUNT(f.item_id) AS findings"
        " FROM items i LEFT JOIN findings f ON f.item_id = i.id GROUP BY i.source ORDER BY n DESC"
    ):
        print(f"  {r['source']:<32} {r['n']:>5} / {r['waiting']:>4} / {r['findings']:>4}")
    group = cfg["findings"].get("group")
    if group:
        print(f"findings by {group}:")
        for r in db.execute(
            f"SELECT json_extract(fields, '$.{group}') AS g, COUNT(*) AS n FROM findings GROUP BY g ORDER BY n DESC"
        ):
            print(f"  {r['g']!s:<32} {r['n']:>5}")


def _brief_then_hook(db, cfg, run, days):
    path = brief(db, cfg, run, days)
    if path:
        after_brief(cfg, run, path)
    return path


def parser():
    p = argparse.ArgumentParser(prog="otea", description="Keep watch on what matters to you.")
    p.add_argument("--version", action="version", version=f"otea {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def command(name, help):
        c = sub.add_parser(name, help=help)
        c.add_argument("dir", nargs="?", default=".", help="the watch folder (default: current directory)")
        return c

    c = sub.add_parser("init", help="create a watch folder from a template")
    c.add_argument("dir", help="folder to create or fill")
    c.add_argument("--template", choices=TEMPLATES, default="community")
    c = command("collect", "pull new items from every source")
    c.add_argument("--only", help="comma-separated: " + ", ".join(COLLECTORS))
    c = command("extract", "keep the new items that fit, with their fields")
    c.add_argument("--limit", type=int, help="process at most this many items")
    c = command("brief", "write the brief for the last days")
    c.add_argument("--days", type=int, default=7)
    c = command("run", "collect, extract and brief in one go")
    c.add_argument("--days", type=int, default=7)
    c = command("eval", "score the extract step against the labelled set")
    c.add_argument("--labels", help="labels file, relative to the watch folder (default: [eval] labels)")
    c.add_argument("--reviewed-only", action="store_true", help="use only labels marked reviewed")
    command("status", "show what is stored")
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)

    if args.command == "init":
        try:
            written = init(args.dir, args.template)
        except (ValueError, FileExistsError) as exc:
            raise SystemExit(f"init: {exc}")
        print(f"init: {args.template} watch folder in {args.dir}, {len(written)} files")
        for rel in written:
            print(f"  {rel}")
        print(f"next: edit {os.path.join(args.dir, config.CONFIG)} and the prompts, then `otea run {args.dir}`")
        return

    try:
        cfg = config.load(args.dir)
    except config.ConfigError as exc:
        print(f"otea: {exc}", file=sys.stderr)
        raise SystemExit(2)
    _load_env(cfg["root"])
    db = store.connect(config.store_path(cfg))

    if args.command == "status":
        # Read-only, so it writes no run record.
        _status(db, cfg)
        return
    only = None
    if args.command == "collect" and args.only:
        only = args.only.split(",")
        unknown = set(only) - set(COLLECTORS)
        if unknown:
            p.error(f"unknown collector: {', '.join(sorted(unknown))}")

    run = records.Run(cfg, args.command)
    try:
        if args.command == "collect":
            collect(db, cfg, run, only)
        elif args.command == "extract":
            extract(db, cfg, run, args.limit)
        elif args.command == "brief":
            _brief_then_hook(db, cfg, run, args.days)
        elif args.command == "run":
            collect(db, cfg, run)
            extract(db, cfg, run)
            _brief_then_hook(db, cfg, run, args.days)
        elif args.command == "eval":
            evaluate(db, cfg, run, args.labels, args.reviewed_only)
    except BaseException as exc:
        run.finish(exc)
        raise
    run.finish()
