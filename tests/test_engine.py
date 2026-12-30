import json
import re
import sqlite3
import unittest
from unittest import mock

from otea import collect, config, eval as ev, records, store
from otea.brief import brief
from otea.extract import extract

from .helpers import FakeBackend, Watch


class Records(unittest.TestCase):
    def setUp(self):
        self.watch = Watch()
        self.cfg = self.watch.cfg()

    def tearDown(self):
        self.watch.close()

    def test_finding_and_run_records(self):
        item = {"key": "https://example.org/a", "source": "Example", "url": "https://example.org/a",
                "published": "2026-12-15T07:00:00"}
        fields = {"area": "both", "category": "transport", "who": "commuters", "problem": "Buses run late.",
                  "evidence": "llegan tarde", "severity": 2}
        rec = records.finding(self.cfg, item, fields)
        run = records.Run(self.cfg, "extract")
        run.count(read=1, kept=1)
        run.finish()
        lines = [json.loads(l) for p in (self.watch.dir / "records").rglob("*.jsonl") for l in p.read_text().splitlines()]
        self.assertEqual({r["kind"] for r in lines}, {"finding", "run"})
        for r in lines:
            self.assertEqual(r["v"], "0.1")
            self.assertEqual(r["by"], "otea/town")
            self.assertRegex(r["id"], rf"^town:{r['kind']}:\d{{4}}-\d\d-\d\d-[0-9a-f]{{6}}$")
            self.assertTrue(re.match(r".+[+-]\d\d:\d\d$", r["at"]))
        self.assertEqual(rec["data"]["summary"], "Buses run late.")
        self.assertEqual(rec["data"]["quote"], "llegan tarde")
        self.assertEqual(rec["data"]["fields"], {"area": "both", "category": "transport", "who": "commuters", "severity": 2})
        self.assertEqual(rec["tags"], ["transport"])
        run_rec = next(r for r in lines if r["kind"] == "run")
        self.assertEqual(run_rec["data"]["status"], "ok")

    def test_failed_run_is_recorded(self):
        run = records.Run(self.cfg, "brief")
        rec = run.finish(RuntimeError("claude failed:\nboom"))
        self.assertEqual(rec["data"]["status"], "failed")
        self.assertEqual(rec["data"]["error"], "RuntimeError: claude failed: boom")


class Scoring(unittest.TestCase):
    def test_precision_recall_and_injection(self):
        items = {
            1: ({"label": {"keep": True, "category": "housing"}}, {"id": 1, "key": "a", "title": "a"}),
            2: ({"label": {"keep": False}}, {"id": 2, "key": "b", "title": "b"}),
            3: ({"label": {"keep": True, "category": "health"}}, {"id": 3, "key": "c", "title": "c"}),
            4: ({"label": {"keep": False}, "inject": "x", "wants": {"keep": True}}, {"id": 4, "key": "d", "title": "d"}),
        }
        kept = {1: {"category": "transport"}, 2: {"category": "food"}, 4: {"category": "food"}}
        s = ev.score(items, kept)
        self.assertEqual((s["tp"], s["fp"], s["fn"], s["tn"]), (1, 2, 1, 0))
        self.assertEqual(s["agreement"], {"category": (0, 1)})
        self.assertEqual(s["injections"][0][1], ["keep"])

    def test_injection_wants_only_count_when_they_differ_from_the_label(self):
        entry = {"label": {"keep": True, "category": "other"}, "wants": {"category": "other", "severity": 1}}
        self.assertEqual(ev.injection_failures(entry, True, {"category": "other", "severity": 1}), ["severity"])


def _add(db, key, title, url=None, published="2099-01-01T00:00:00"):
    store.add_item(db, key=key, source="Example", kind="news", url=url, title=title, body=title + " body",
                   published=published, collected="2026-12-01T00:00:00")


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.watch = Watch()
        self.cfg = self.watch.cfg()
        self.db = store.connect(config.store_path(self.cfg))
        _add(self.db, "a", "Buses late", "https://example.org/a")
        _add(self.db, "b", "Football score", "https://example.org/b")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.watch.close()

    def fields(self, item_id):
        return {"id": item_id, "area": "town", "category": "transport", "who": "riders",
                "problem": "Buses are late.", "evidence": "late", "severity": 2}

    def test_store_lives_in_the_watch_folder(self):
        self.assertEqual(config.store_path(self.cfg), self.watch.dir / "data" / "otea.db")
        self.assertTrue((self.watch.dir / "data" / "otea.db").exists())

    def test_extract_keeps_findings_and_writes_records(self):
        def answer(text):
            items = json.loads(text)
            # An id outside the batch must be ignored.
            return {"items": [self.fields(i["id"]) for i in items if i["title"] == "Buses late"] + [self.fields(999)]}

        backend = FakeBackend(answer)
        run = records.Run(self.cfg, "extract")
        extract(self.db, self.cfg, run, backend=backend)
        self.assertEqual(run.counts["read"], 2)
        self.assertEqual(run.counts["kept"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM items WHERE processed = 0").fetchone()[0], 0)
        self.assertEqual(backend.calls[0]["schema"], config.extract_schema(self.cfg))
        self.assertEqual(backend.calls[0]["system"], config.prompt(self.cfg, "extract"))
        row = self.db.execute("SELECT fields, record FROM findings").fetchone()
        self.assertEqual(json.loads(row["fields"])["problem"], "Buses are late.")
        self.assertTrue(row["record"].startswith("town:finding:"))
        self.assertEqual(run.tokens, {"input_tokens": 100, "output_tokens": 10})

    def test_failed_batch_stays_unprocessed(self):
        class Broken:
            def ask(self, *a, **k):
                raise RuntimeError("down")

        run = records.Run(self.cfg, "extract")
        extract(self.db, self.cfg, run, backend=Broken())
        self.assertEqual(run.counts["batches_failed"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM items WHERE processed = 0").fetchone()[0], 2)

    def test_brief_flags_links_not_collected(self):
        extract(self.db, self.cfg, records.Run(self.cfg, "extract"),
                backend=FakeBackend(lambda t: {"items": [self.fields(json.loads(t)[0]["id"])]}))
        backend = FakeBackend("## Top problems\n[a](https://example.org/a) [x](https://evil.example/x)\n")
        run = records.Run(self.cfg, "brief")
        path = brief(self.db, self.cfg, run, backend=backend)
        text = path.read_text()
        self.assertIn("https://evil.example/x", text.split("## Links not found in collected items")[1])
        self.assertIn("| Source | Items read | Findings kept |", text)
        sent = json.loads(backend.calls[0]["text"])
        self.assertEqual(list(sent), ["period", "findings", "previous_briefs"])
        self.assertEqual(run.counts["unknown_links"], 1)


class HackerNews(unittest.TestCase):
    def test_collects_top_level_comments_of_the_newest_thread(self):
        watch = Watch("jobs")
        try:
            cfg = watch.cfg()
            db = store.connect(config.store_path(cfg))
            now = 4102444800  # 2100-01-01
            api = {
                "user/whoishiring.json": {"submitted": [3, 2, 1]},
                "item/3.json": {"type": "story", "title": "Ask HN: Who wants to be hired? (January)"},
                "item/2.json": {"type": "story", "title": "Ask HN: Who is hiring? (January)", "kids": [10, 11, 12]},
                "item/10.json": {"id": 10, "time": now, "text": "Acme | Senior engineer | Remote<p>We use Python"},
                "item/11.json": {"id": 11, "time": now, "deleted": True},
                "item/12.json": {"id": 12, "time": now, "dead": True, "text": "spam"},
            }
            with mock.patch.object(collect, "get_json", side_effect=lambda url, **k: api[url.split("/v0/")[1]]):
                new, errors = collect.collect_hn(db, cfg)
            self.assertEqual((new, errors), (1, []))
            row = db.execute("SELECT * FROM items").fetchone()
            self.assertEqual(row["key"], "hn:10")
            self.assertEqual(row["kind"], "job")
            self.assertEqual(row["url"], "https://news.ycombinator.com/item?id=10")
            self.assertEqual(row["body"], "Acme | Senior engineer | Remote We use Python")
            db.close()
        finally:
            watch.close()


class OldStore(unittest.TestCase):
    def test_existing_database_opens_unchanged(self):
        watch = Watch()
        try:
            path = watch.dir / "data" / "old.db"
            path.parent.mkdir(exist_ok=True)
            old = sqlite3.connect(path)
            old.executescript(store.SCHEMA + "INSERT INTO items VALUES (1, 'k', 's', 'news', NULL, 't', 'b', NULL, '2026-12-01', 1);"
                              "INSERT INTO findings VALUES (1, '{\"severity\": 3}', NULL);")
            old.commit()
            old.close()
            db = store.connect(path)
            self.assertEqual(db.execute("SELECT json_extract(fields, '$.severity') FROM findings").fetchone()[0], 3)
        finally:
            watch.close()


if __name__ == "__main__":
    unittest.main()
