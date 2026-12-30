"""Append-only JSON Lines records, format version 0.1."""
import hashlib
import json
import os
from datetime import datetime

VERSION = "0.1"
TOOL = "otea"


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def make_id(instance, kind, seed, at):
    short = hashlib.sha1(seed.encode()).hexdigest()[:6]
    return f"{instance}:{kind}:{at[:10]}-{short}"


def path_of(record):
    """Where a record is stored, relative to the watch folder."""
    return f"records/{record['kind']}/{record['at'][:7]}.jsonl"


def append(cfg, kind, *, title, data, seed, tags=None, links=None, replaces=None):
    """Write one record to records/<kind>/YYYY-MM.jsonl and return it."""
    instance = cfg["instance"]["name"]
    at = now()
    record = {
        "v": VERSION,
        "id": make_id(instance, kind, seed, at),
        "kind": kind,
        "at": at,
        "by": f"{TOOL}/{instance}",
        "title": " ".join(str(title).split()),
    }
    if links:
        record["links"] = links
    if tags:
        record["tags"] = tags
    if replaces:
        record["replaces"] = replaces
    record["data"] = data
    path = cfg["root"] / path_of(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def finding(cfg, item, fields, replaces=None):
    """The finding record for one kept item. Only the quote field holds source text."""
    names = cfg["findings"]
    summary, quote, group = names["summary"], names["quote"], names.get("group")
    data = {
        "source": item["source"],
        "url": item["url"],
        "seen": item["published"],
        "summary": fields[summary],
        "quote": fields[quote],
        "fields": {k: v for k, v in fields.items() if k not in (summary, quote)},
    }
    tags = [str(fields[group]).lower()] if group and group in fields else None
    return append(cfg, "finding", title=fields[summary], data=data, seed=item["key"] + now(),
                  tags=tags, replaces=replaces)


class Run:
    """Collects what one command did, and writes it as a run record when it ends."""

    def __init__(self, cfg, command):
        self.cfg, self.command = cfg, command
        self.started = now()
        self.cost = 0.0
        self.tokens = {}
        self.counts = {}
        self.output = []
        self.problems = []

    def count(self, **counts):
        self.counts.update(counts)

    def spend(self, reply):
        """Add what one model call cost."""
        self.cost += reply.cost_usd
        for k, v in reply.usage.items():
            self.tokens[k] = self.tokens.get(k, 0) + v

    def problem(self, text):
        self.problems.append(text)

    def finish(self, error=None):
        if error is not None:
            status, message = "failed", f"{type(error).__name__}: {error}"
        elif self.problems:
            status, message = "partial", "; ".join(self.problems)
        else:
            status, message = "ok", None
        counts = dict(self.counts)
        counts.update({k: v for k, v in self.tokens.items() if v})
        data = {
            "started": self.started,
            "ended": now(),
            "status": status,
            "cost_usd": round(self.cost, 4),
            "counts": counts,
            "output": self.output,
        }
        if message:
            data["error"] = " ".join(message.split())[:300]
        return append(self.cfg, "run", title=f"{self.command} run", data=data,
                      seed=f"{self.command}:{self.started}:{os.getpid()}")
