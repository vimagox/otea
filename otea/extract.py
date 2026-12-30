import json
from concurrent.futures import ThreadPoolExecutor

from . import config, models, records

BATCH = 40
WORKERS = 4
TEXT_LIMIT = 600


def payload(row):
    """What the model sees of one item."""
    return {"id": row["id"], "source": row["source"], "kind": row["kind"], "title": row["title"],
            "text": row["body"][:TEXT_LIMIT]}


def tag_all(cfg, items, backend=None):
    """Run the extract prompt over items (dicts with id, source, kind, title, body) in batches.

    Yields (batch, kept or None, reply or None, error) per batch, in order. kept maps item ids
    to their fields; answers whose id is not in their batch are dropped.
    """
    backend = backend or models.backend(cfg)
    system, schema, model = config.prompt(cfg, "extract"), config.extract_schema(cfg), cfg["models"]["extract"]
    names = config.field_names(cfg)
    batches = [items[i:i + BATCH] for i in range(0, len(items), BATCH)]

    def tag(batch):
        text = json.dumps([payload(r) for r in batch], ensure_ascii=False)
        return backend.ask(system, text, model=model, schema=schema)

    with ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(tag, batch) for batch in batches]
        for batch, future in zip(batches, futures):
            try:
                reply = future.result()
            except Exception as exc:
                yield batch, None, None, exc
                continue
            ids = {r["id"] for r in batch}
            kept = {s["id"]: {k: s[k] for k in names} for s in reply.answer["items"] if s["id"] in ids}
            yield batch, kept, reply, None


def extract(db, cfg, run, limit=None, backend=None):
    rows = db.execute("SELECT * FROM items WHERE processed = 0 ORDER BY id").fetchall()
    if limit:
        rows = rows[:limit]
    kept, cost, failed, files = 0, 0.0, 0, set()
    for batch, answer, reply, error in tag_all(cfg, rows, backend):
        if error is not None:
            # A failed batch stays unprocessed and is retried on the next run.
            failed += 1
            print(f"  batch failed: {error}")
            continue
        run.spend(reply)
        cost += reply.cost_usd
        by_id = {r["id"]: r for r in batch}
        for item_id, fields in answer.items():
            old = db.execute("SELECT record FROM findings WHERE item_id = ?", (item_id,)).fetchone()
            record = records.finding(cfg, by_id[item_id], fields, replaces=old["record"] if old else None)
            db.execute(
                "INSERT OR REPLACE INTO findings (item_id, fields, record) VALUES (?, ?, ?)",
                (item_id, json.dumps(fields, ensure_ascii=False), record["id"]),
            )
            kept += 1
            files.add(records.path_of(record))
        db.executemany("UPDATE items SET processed = 1 WHERE id = ?", [(i,) for i in by_id])
        db.commit()
    run.count(read=len(rows), kept=kept, batches_failed=failed)
    if failed:
        run.problem(f"extract: {failed} batches failed")
    run.output += sorted(f for f in files if f not in run.output)
    print(f"extract: {len(rows)} items read, {kept} findings kept, {failed} batches failed, ${cost:.2f}")
