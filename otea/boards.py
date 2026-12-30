"""Company job boards: one [[boards]] entry per company.

Each entry names a type:
- greenhouse, lever, ashby, smartrecruiters: the job board's official public API, read by company id;
- sitemap: a career site's sitemap, then each new job page's schema.org JobPosting data
  (JSON-LD or microdata), as search engines read it. The site's robots.txt is respected.

`include` is an optional regular expression matched against a post's title (and, for sitemaps,
its link, before the page is fetched), to keep only roles worth screening.
"""
import html
import json
import re
import time
import urllib.parse
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import datetime

from . import store
from .fetch import USER_AGENT, get, get_json

BODY_LIMIT = 1500
TITLE_LIMIT = 160


def _clean(text):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _iso_ms(ms):
    return datetime.fromtimestamp(ms / 1000).isoformat(timespec="seconds") if ms else None


def _post(title, company, location, pay, text):
    """The body every board type stores: what the screening prompt needs, in a fixed order."""
    parts = [f"{title}, {company}", f"Location: {location or 'not stated'}"]
    if pay:
        parts.append(f"Pay: {pay}")
    parts.append(text)
    return "\n".join(parts)


def _greenhouse(spec):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{spec['company']}/jobs?content=true")
    for job in data.get("jobs", []):
        yield {
            "key": job["absolute_url"], "url": job["absolute_url"], "title": job["title"],
            "location": (job.get("location") or {}).get("name"), "pay": None,
            "text": _clean(job.get("content")), "published": job.get("first_published") or job.get("updated_at"),
        }


def _lever(spec):
    for job in get_json(f"https://api.lever.co/v0/postings/{spec['company']}?mode=json"):
        pay = job.get("salaryRange") or {}
        yield {
            "key": job["hostedUrl"], "url": job["hostedUrl"], "title": job["text"],
            "location": (job.get("categories") or {}).get("location"),
            "pay": f"{pay.get('min')}–{pay.get('max')} {pay.get('currency', '')} {pay.get('interval', '')}".strip()
            if pay else None,
            "text": _clean(job.get("descriptionPlain") or job.get("description")), "published": _iso_ms(job.get("createdAt")),
        }


def _ashby(spec):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{spec['company']}?includeCompensation=true")
    for job in data.get("jobs", []):
        if job.get("isListed") is False:
            continue
        yield {
            "key": job["jobUrl"], "url": job["jobUrl"], "title": job["title"], "location": job.get("location"),
            "pay": (job.get("compensation") or {}).get("compensationTierSummary"),
            "text": _clean(job.get("descriptionPlain") or job.get("descriptionHtml")), "published": job.get("publishedAt"),
        }


def _smartrecruiters(spec, include, seen, limit):
    base = f"https://api.smartrecruiters.com/v1/companies/{spec['company']}/postings"
    offset, fetched = 0, 0
    while True:
        page = get_json(f"{base}?limit=100&offset={offset}")
        for job in page.get("content", []):
            if include and not include.search(job.get("name", "")):
                continue
            if f"smartrecruiters:{job['id']}" in seen or fetched >= limit:
                continue
            # Only the posting's own sections are kept; the API also names the recruiter, never stored.
            detail = get_json(f"{base}/{job['id']}")
            fetched += 1
            sections = (detail.get("jobAd") or {}).get("sections") or {}
            text = " ".join(_clean((sections.get(s) or {}).get("text"))
                            for s in ("jobDescription", "qualifications", "additionalInformation"))
            yield {
                "key": f"smartrecruiters:{job['id']}", "title": job["name"],
                "url": detail.get("postingUrl") or f"https://jobs.smartrecruiters.com/{spec['company']}/{job['id']}",
                "location": (job.get("location") or {}).get("fullLocation"), "pay": None,
                "text": text, "published": job.get("releasedDate"),
            }
        offset += 100
        if offset >= page.get("totalFound", 0):
            return


def _sitemap_links(url, depth=0):
    # Tags are matched by local name: some sites leave out the sitemap namespace.
    root = ET.fromstring(get(url, timeout=60))
    locs = [el.text.strip() for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "loc" and el.text]
    if root.tag.rsplit("}", 1)[-1] == "sitemapindex" and depth < 2:
        for loc in locs:
            yield from _sitemap_links(loc, depth + 1)
    else:
        yield from locs


def _job_posting(page):
    """The schema.org JobPosting in a page, from JSON-LD or microdata, as plain fields."""
    for block in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        nodes = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "JobPosting":
                places = node.get("jobLocation") or []
                places = places if isinstance(places, list) else [places]
                where = ", ".join(
                    " ".join(filter(None, [(p.get("address") or {}).get(k) for k in ("addressLocality", "addressRegion")]))
                    for p in places if isinstance(p, dict)
                )
                if node.get("jobLocationType") == "TELECOMMUTE":
                    where = f"remote{', ' + where if where else ''}"
                salary = node.get("baseSalary") or {}
                value = salary.get("value") if isinstance(salary, dict) else None
                pay = None
                if isinstance(value, dict) and (value.get("minValue") or value.get("value")):
                    pay = (f"{value.get('minValue') or value.get('value')}–{value.get('maxValue') or ''} "
                           f"{salary.get('currency', '')} {value.get('unitText', '')}").strip()
                return {"title": node.get("title"), "location": where, "pay": pay,
                        "text": _clean(node.get("description")), "published": node.get("datePosted")}
    if 'schema.org/JobPosting"' not in page:
        return None

    def prop(name):
        m = re.search(rf'itemprop="{name}"[^>]*?(?:content="([^"]*)"[^>]*)?>(.*?)</', page, re.S)
        return _clean(m.group(1) or m.group(2)) if m else ""

    return {"title": prop("title"), "pay": None,
            "location": " ".join(filter(None, [prop("addressLocality"), prop("addressRegion")])),
            "text": _clean(_element_text(page, 'itemprop="description"')) or prop("description"),
            "published": prop("datePosted") or None}


def _element_text(page, marker):
    """The inner HTML of the element whose opening tag holds marker, nested tags of its kind included."""
    at = page.find(marker)
    if at < 0:
        return ""
    start = page.rfind("<", 0, at)
    tag = re.match(r"<(\w+)", page[start:]).group(1)
    depth, pos = 0, start
    for m in re.finditer(rf"<(/?){tag}\b[^>]*>", page[start:]):
        depth += -1 if m.group(1) else 1
        if depth == 0:
            return page[page.index(">", start) + 1:start + m.start()]
    return page[page.index(">", start) + 1:]


def _sitemap(spec, include, seen, limit):
    robots = urllib.robotparser.RobotFileParser()
    parts = urllib.parse.urlsplit(spec["url"])
    robots.parse(get(f"{parts.scheme}://{parts.netloc}/robots.txt").decode("utf-8", "replace").splitlines())
    pattern = re.compile(spec["job_links"]) if spec.get("job_links") else None
    fetched = 0
    for link in _sitemap_links(spec["url"]):
        if pattern and not pattern.search(link):
            continue
        # The link's slug holds the title on most career sites, so include filters before fetching.
        if include and not include.search(urllib.parse.unquote(link).replace("-", " ")):
            continue
        if link in seen or fetched >= limit or not robots.can_fetch(USER_AGENT, link):
            continue
        time.sleep(spec.get("delay_seconds", 1))
        fetched += 1
        post = _job_posting(get(link, timeout=60).decode("utf-8", "replace"))
        if post and post["title"]:
            yield {"key": link, "url": link, **post}


READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}
PAGED = {"smartrecruiters": _smartrecruiters, "sitemap": _sitemap}


def collect_boards(db, cfg):
    new, errors = 0, []
    seen = {row[0] for row in db.execute("SELECT key FROM items")}
    for spec in cfg.get("boards", []):
        include = re.compile(spec["include"], re.I) if spec.get("include") else None
        limit = spec.get("max_new", 40)  # pages read per run, so a first run on a big site stays polite
        try:
            if spec["type"] in PAGED:
                posts = PAGED[spec["type"]](spec, include, seen, limit)
            else:
                posts = (p for p in READERS[spec["type"]](spec) if not include or include.search(p["title"]))
            for post in posts:
                new += store.add_item(
                    db, key=post["key"], source=spec["name"], kind=spec.get("kind", "job"), url=post["url"],
                    title=_clean(post["title"])[:TITLE_LIMIT],
                    body=_post(_clean(post["title"]), spec["name"], post["location"], post["pay"], post["text"])[:BODY_LIMIT],
                    published=post.get("published"), collected=_now(),
                )
        except Exception as exc:
            errors.append(f"{spec.get('name', spec.get('company'))}: {exc}")
    return new, errors
