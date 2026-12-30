import json
import re
from datetime import date, timedelta

from . import config, models

MAX_FINDINGS = 600


def _coverage(db, cfg, since):
    kept = cfg["brief"]["findings_name"].capitalize() + " kept"
    rows = db.execute(
        "SELECT i.source, COUNT(*) AS items, COUNT(f.item_id) AS findings FROM items i"
        " LEFT JOIN findings f ON f.item_id = i.id"
        " WHERE COALESCE(i.published, i.collected) >= ? GROUP BY i.source ORDER BY findings DESC, items DESC",
        (since,),
    ).fetchall()
    lines = ["## Coverage", "", f"| Source | Items read | {kept} |", "|---|---|---|"]
    lines += [f"| {r['source']} | {r['items']} | {r['findings']} |" for r in rows]
    return "\n".join(lines) + "\n"


def findings(db, cfg, since):
    rank = cfg["findings"].get("rank")
    order = f"json_extract(f.fields, '$.{rank}') DESC, " if rank else ""
    rows = db.execute(
        "SELECT i.source, i.kind, i.url, i.title, f.fields FROM findings f JOIN items i ON i.id = f.item_id"
        f" WHERE COALESCE(i.published, i.collected) >= ? ORDER BY {order}i.id DESC LIMIT ?",
        (since, MAX_FINDINGS),
    ).fetchall()
    return [{"source": r["source"], "kind": r["kind"], "url": r["url"], "title": r["title"], **json.loads(r["fields"])}
            for r in rows]


def payload(db, cfg, since, end, out_path):
    """The JSON the brief prompt reads."""
    out_dir = out_path.parent
    previous = [p for p in sorted(out_dir.glob("*.md")) if p != out_path][-2:]
    return {
        "period": {"from": since, "to": end},
        cfg["brief"]["findings_name"]: findings(db, cfg, since),
        "previous_briefs": [p.read_text(encoding="utf-8") for p in previous],
    }


def brief(db, cfg, run, days=7, backend=None):
    end = date.today()
    since = (end - timedelta(days=days)).isoformat()
    pending = db.execute("SELECT COUNT(*) FROM items WHERE processed = 0").fetchone()[0]
    if pending:
        print(f"note: {pending} items are not extracted yet and are left out; run `otea extract`")
    out_dir = cfg["root"] / "briefs"
    out_path = out_dir / f"{end.isoformat()}.md"
    out_dir.mkdir(exist_ok=True)
    data = payload(db, cfg, since, end.isoformat(), out_path)
    found = data[cfg["brief"]["findings_name"]]
    run.count(findings=len(found), pending=pending)
    if not found:
        print("brief: no findings in this period, nothing written")
        return None

    backend = backend or models.backend(cfg)
    reply = backend.ask(config.prompt(cfg, "brief"), json.dumps(data, ensure_ascii=False),
                        model=cfg["models"]["brief"])
    run.spend(reply)
    body = reply.answer

    # Every link must come from a collected item; anything else is flagged in the brief.
    known = {r["url"] for r in found if r["url"]}
    unknown = sorted(set(re.findall(r"\]\((https?://[^)\s]+)\)", body)) - known)

    parts = [
        f"# {cfg['brief']['heading']}, {since} to {end.isoformat()}\n",
        body.strip() + "\n",
        _coverage(db, cfg, since),
    ]
    if unknown:
        parts.append("## Links not found in collected items\n\n" + "\n".join(f"- {u}" for u in unknown) + "\n")
    out_path.write_text("\n".join(p for p in parts if p), encoding="utf-8")
    rel = out_path.relative_to(cfg["root"]).as_posix()
    run.output.append(rel)
    run.count(unknown_links=len(unknown))
    print(f"brief: {len(found)} findings, ${reply.cost_usd:.2f}, wrote {rel}")
    if unknown:
        print(f"  warning: {len(unknown)} links are not from collected items; they are listed at the end of the brief")
    return out_path
