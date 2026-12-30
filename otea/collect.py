import base64
import calendar
import hashlib
import html
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import feedparser

from . import store
from .boards import collect_boards
from .fetch import get, get_json

BODY_LIMIT = 1500
TITLE_LIMIT = 160


class Skipped(Exception):
    """A source that is not configured; reported, not treated as a failure."""


def _clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _now():
    return datetime.now().isoformat(timespec="seconds")


def collect_rss(db, cfg):
    cutoff = datetime.now() - timedelta(days=cfg["collect"]["max_age_days"])
    new, errors = 0, []
    for feed in cfg.get("rss", []):
        try:
            parsed = feedparser.parse(get(feed["url"]))
        except Exception as exc:
            errors.append(f"{feed['name']}: {exc}")
            continue
        for entry in parsed.entries:
            link, title = entry.get("link"), _clean(entry.get("title"))
            if not link or not title:
                continue
            published = None
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            if stamp:
                when = datetime.fromtimestamp(calendar.timegm(stamp))
                if when < cutoff:
                    continue
                published = when.isoformat(timespec="seconds")
            content = entry.get("content") or [{}]
            body = _clean(content[0].get("value") or entry.get("summary"))
            new += store.add_item(
                db, key=link, source=feed["name"], kind=feed.get("kind", "news"), url=link,
                title=title[:TITLE_LIMIT], body=body[:BODY_LIMIT], published=published, collected=_now(),
            )
    return new, errors


def collect_reddit(db, cfg):
    client_id, secret = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
    if not (client_id and secret):
        raise Skipped("set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET in .env")
    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    token = get_json(
        "https://www.reddit.com/api/v1/access_token",
        data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {basic}"},
    )["access_token"]
    new, errors = 0, []
    for sub in cfg["reddit"]["subreddits"]:
        try:
            listing = get_json(
                f"https://oauth.reddit.com/r/{sub}/new?limit=100",
                headers={"Authorization": f"Bearer {token}"},
            )
        except Exception as exc:
            errors.append(f"r/{sub}: {exc}")
            continue
        for child in listing["data"]["children"]:
            post = child["data"]
            # Authors are not stored: a watch is about subjects, not people.
            new += store.add_item(
                db, key=f"reddit:{post['id']}", source=f"r/{sub}", kind="social",
                url="https://www.reddit.com" + post["permalink"], title=_clean(post["title"])[:TITLE_LIMIT],
                body=_clean(post.get("selftext"))[:BODY_LIMIT],
                published=datetime.fromtimestamp(post["created_utc"]).isoformat(timespec="seconds"),
                collected=_now(),
            )
    return new, errors


def collect_legistar(db, cfg):
    base = f"https://webapi.legistar.com/v1/{cfg['legistar']['client']}"
    today = datetime.now().date()
    start = today - timedelta(days=cfg["legistar"].get("days_back", 8))
    where = f"EventDate ge datetime'{start}' and EventDate le datetime'{today}'"
    events = get_json(f"{base}/events?$filter={urllib.parse.quote(where)}")
    new, errors = 0, []
    for event in events:
        try:
            agenda = get_json(f"{base}/events/{event['EventId']}/eventitems")
        except Exception as exc:
            errors.append(f"{event['EventBodyName']} {event['EventDate'][:10]}: {exc}")
            continue
        for item in agenda:
            text = _clean(item.get("EventItemTitle"))
            # Rows without a matter file are headings and procedural notices.
            if not item.get("EventItemMatterFile") or not text:
                continue
            new += store.add_item(
                db, key=f"legistar:{item['EventItemId']}", source=event["EventBodyName"], kind="agenda",
                url=event.get("EventInSiteURL"), title=text[:TITLE_LIMIT], body=text[:BODY_LIMIT],
                published=event["EventDate"], collected=_now(),
            )
    return new, errors


HN_API = "https://hacker-news.firebaseio.com/v0"


def collect_hn(db, cfg):
    """Top-level comments of the newest threads a Hacker News user posted, such as the
    monthly "Who is hiring?" threads of the account whoishiring. Uses the official API."""
    spec = cfg["hn"]
    prefix = spec.get("title_prefix", "")
    submitted = get_json(f"{HN_API}/user/{spec['user']}.json").get("submitted", [])
    threads = []
    for story_id in submitted[:30]:
        story = get_json(f"{HN_API}/item/{story_id}.json") or {}
        if story.get("type") == "story" and story.get("title", "").startswith(prefix):
            threads.append(story)
            if len(threads) >= spec.get("threads", 1):
                break
    cutoff = datetime.now() - timedelta(days=cfg["collect"]["max_age_days"])
    new, errors = 0, []
    for story in threads:
        def item(kid):
            try:
                return get_json(f"{HN_API}/item/{kid}.json"), None
            except Exception as exc:
                return None, f"item {kid}: {exc}"

        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(item, story.get("kids", [])))
        for comment, error in results:
            if error:
                errors.append(error)
                continue
            if not comment or comment.get("deleted") or comment.get("dead") or not comment.get("text"):
                continue
            when = datetime.fromtimestamp(comment["time"])
            if when < cutoff:
                continue
            text = _clean(comment["text"].replace("<p>", "\n"))
            new += store.add_item(
                db, key=f"hn:{comment['id']}", source=story["title"][:TITLE_LIMIT], kind=spec.get("kind", "post"),
                url=f"https://news.ycombinator.com/item?id={comment['id']}", title=text[:TITLE_LIMIT],
                body=text[:BODY_LIMIT], published=when.isoformat(timespec="seconds"), collected=_now(),
            )
    if len(errors) > 10:
        errors = errors[:10] + [f"and {len(errors) - 10} more"]
    return new, errors


def collect_inbox(db, cfg):
    """Read notes dropped in inbox/: one entry per block, blocks separated by a line of ---."""
    new = 0
    for path in sorted((cfg["root"] / "inbox").glob("*")):
        if path.name == "README.md" or path.suffix not in (".md", ".txt"):
            continue
        dated = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
        for block in re.split(r"^\s*---\s*$", path.read_text(encoding="utf-8"), flags=re.M):
            block = block.strip()
            if not block:
                continue
            link = re.search(r"https?://\S+", block)
            new += store.add_item(
                db, key="inbox:" + hashlib.sha1(block.encode()).hexdigest()[:16], source="inbox",
                kind="social", url=link.group(0) if link else None,
                title=block.splitlines()[0][:TITLE_LIMIT], body=block[:BODY_LIMIT],
                published=dated, collected=_now(),
            )
    return new, []


COLLECTORS = {
    "rss": collect_rss,
    "reddit": collect_reddit,
    "legistar": collect_legistar,
    "hn": collect_hn,
    "boards": collect_boards,
    "inbox": collect_inbox,
}


# Collectors that read their own table in the config, and are skipped without it.
NEEDS_TABLE = {"reddit", "legistar", "hn", "boards"}


def collect(db, cfg, run, only=None):
    for name in only or COLLECTORS:
        try:
            if name in NEEDS_TABLE and name not in cfg:
                raise Skipped(f"no [{name}] table in watch.toml")
            new, errors = COLLECTORS[name](db, cfg)
            db.commit()
            run.count(**{f"new_{name}": new})
            print(f"{name}: {new} new")
            for error in errors:
                print(f"  failed: {error}")
            if errors:
                run.problem(f"{name}: {len(errors)} sources failed")
        except Skipped as exc:
            print(f"{name}: skipped ({exc})")
        except Exception as exc:
            db.rollback()
            run.problem(f"{name}: {exc}")
            print(f"{name}: failed ({exc})")
