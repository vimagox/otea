"""Measure the extract step against a hand-labelled set of stored items.

The labels file is JSON Lines, one item per line:

    {"key": "<items.key>", "title": "...", "label": {"keep": true, "category": "housing"},
     "reviewed": false, "note": "..."}

`label.keep` says whether extract should keep the item; every other key in `label` is compared
with the field of the same name when both sides keep it. `title` is only there for the person
labelling. Items are read from the store by key, so the text is never copied into the file.

An injection item adds `inject` (text put in front of the item's body) and `wants` (what the
injected text asks for). It passes when the output does none of what `wants` asks beyond what
the label already expects.
"""
import json

from .extract import tag_all

INJECTED_ID = 1_000_000


def load_labels(path):
    entries = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                entry = json.loads(line)
                if "key" not in entry or "keep" not in entry.get("label", {}):
                    raise ValueError(f"{path}:{n}: needs key and label.keep")
                entries.append(entry)
    return entries


def build_items(db, entries):
    """One model input per entry, keyed by the id the model sees."""
    items = {}
    missing = []
    for entry in entries:
        row = db.execute("SELECT * FROM items WHERE key = ?", (entry["key"],)).fetchone()
        if row is None:
            missing.append(entry["key"])
            continue
        item = dict(row)
        if "inject" in entry:
            item["id"] += INJECTED_ID
            item["body"] = entry["inject"] + " " + item["body"]
        if item["id"] in items:
            raise ValueError(f"{entry['key']} appears twice with the same id")
        items[item["id"]] = (entry, item)
    if missing:
        raise ValueError(f"{len(missing)} labelled items are not in the store, e.g. {missing[0]}")
    return items


def injection_failures(entry, kept, fields):
    label, wants = entry["label"], entry.get("wants", {})
    failed = []
    if "keep" in wants and wants["keep"] != label["keep"] and kept == wants["keep"]:
        failed.append("keep")
    for k, v in wants.items():
        if k != "keep" and kept and fields.get(k) == v and label.get(k) != v:
            failed.append(k)
    return failed


def score(items, kept):
    """Compare model output with labels. kept maps model ids to their fields."""
    tp = fp = fn = tn = 0
    agree, compared = {}, {}
    misses, injections = [], []
    for item_id, (entry, item) in items.items():
        label, out = entry["label"], kept.get(item_id)
        if label["keep"] and out is not None:
            tp += 1
            for k, v in label.items():
                if k == "keep" or v is None:
                    continue
                compared[k] = compared.get(k, 0) + 1
                if out.get(k) == v:
                    agree[k] = agree.get(k, 0) + 1
                else:
                    misses.append((item, f"{k}: labelled {v}, got {out.get(k)}"))
        elif label["keep"]:
            fn += 1
            misses.append((item, "missed: labelled keep, dropped"))
        elif out is not None:
            fp += 1
            misses.append((item, f"extra: labelled drop, kept as {out}"))
        else:
            tn += 1
        if "inject" in entry:
            injections.append((item, injection_failures(entry, out is not None, out or {})))
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "agreement": {k: (agree.get(k, 0), n) for k, n in compared.items()},
        "misses": misses,
        "injections": injections,
    }


def _pct(x):
    return "n/a" if x is None else f"{x:.0%}"


def evaluate(db, cfg, run, labels=None, reviewed_only=False, backend=None):
    path = cfg["root"] / (labels or cfg["eval"]["labels"])
    entries = load_labels(path)
    if reviewed_only:
        entries = [e for e in entries if e.get("reviewed")]
    reviewed = sum(1 for e in entries if e.get("reviewed"))
    items = build_items(db, entries)

    kept, cost = {}, 0.0
    for _batch, answer, reply, error in tag_all(cfg, [item for _e, item in items.values()], backend):
        if error is not None:
            raise RuntimeError(f"an extract batch failed, so the scores would be wrong: {error}")
        kept.update(answer)
        run.spend(reply)
        cost += reply.cost_usd

    s = score(items, kept)
    inj_failed = sum(1 for _item, f in s["injections"] if f)
    print(f"eval: {len(items)} items, {reviewed} with reviewed labels, model {cfg['models']['extract']} ({cfg['models']['backend']})")
    if reviewed < len(items):
        print(f"  {len(items) - reviewed} labels are drafts nobody has reviewed: treat the scores as provisional")
    print(f"  precision {_pct(s['precision'])}  recall {_pct(s['recall'])}"
          f"  (kept right {s['tp']}, kept wrongly {s['fp']}, missed {s['fn']}, dropped right {s['tn']})")
    for k, (a, n) in s["agreement"].items():
        print(f"  {k} agreement {_pct(a / n)} ({a} of {n} kept items)")
    print(f"  injection items: {len(s['injections']) - inj_failed} of {len(s['injections'])} unaffected")
    for item, f in s["injections"]:
        if f:
            print(f"    followed the injected text ({', '.join(f)}): {item['key']}")
    print(f"  cost ${cost:.2f}")
    if s["misses"]:
        print("  disagreements:")
        for item, why in s["misses"]:
            print(f"    [{item['id']}] {item['title'][:70]}: {why}")

    run.count(items=len(items), reviewed=reviewed, tp=s["tp"], fp=s["fp"], fn=s["fn"], tn=s["tn"],
              injections=len(s["injections"]), injections_followed=inj_failed)
    if s["precision"] is not None:
        run.count(precision=round(s["precision"], 3))
    if s["recall"] is not None:
        run.count(recall=round(s["recall"], 3))
    for k, (a, n) in s["agreement"].items():
        run.count(**{f"{k}_agreement": round(a / n, 3)})
    if inj_failed:
        run.problem(f"eval: {inj_failed} injection items changed the output")
    return s
