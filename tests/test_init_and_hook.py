import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from otea import cli, config, records
from otea.hooks import after_brief
from otea.init import init, instance_name

from .helpers import FakeBackend, Watch


class Init(unittest.TestCase):
    def test_creates_a_folder_that_loads(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "My Town"
            written = init(target, "community")
            self.assertIn("watch.toml", written)
            self.assertIn(".gitignore", written)
            self.assertTrue((target / "prompts" / "extract.md").exists())
            self.assertEqual(config.load(target)["instance"]["name"], "my-town")

    def test_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            init(d, "blank")
            (Path(d) / "watch.toml").write_text("mine")
            with self.assertRaises(FileExistsError):
                init(d, "jobs")
            self.assertEqual((Path(d) / "watch.toml").read_text(), "mine")

    def test_unknown_template(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(ValueError):
            init(d, "nope")

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out:
            cli.main(["init", str(Path(d) / "jobs"), "--template", "jobs"])
        self.assertIn("init: jobs watch folder", out.getvalue())

    def test_names(self):
        self.assertEqual(instance_name("/x/Las Cruces!"), "las-cruces")
        self.assertEqual(instance_name("/x/___"), "watch")


class AfterBrief(unittest.TestCase):
    def setUp(self):
        self.watch = Watch()
        script = self.watch.dir / "hook.py"
        script.write_text(
            "import json, os, sys\n"
            "open('hook-args.json', 'w').write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}))\n"
            "print('hook ran')\n"
            "sys.exit(int(os.environ.get('HOOK_EXIT', '0')))\n"
        )
        with open(self.watch.dir / "watch.toml", "a") as f:
            f.write('\n[after_brief]\ncommand = ["{python}", "hook.py", "--flag; rm -rf x"]\n')
        self.cfg = self.watch.cfg()

    def tearDown(self):
        self.watch.close()

    def test_runs_with_the_brief_path_and_no_shell(self):
        run = records.Run(self.cfg, "brief")
        brief = self.watch.dir / "briefs" / "2026-12-30.md"
        with redirect_stdout(io.StringIO()) as out:
            code = after_brief(self.cfg, run, brief)
        self.assertEqual(code, 0)
        args = json.loads((self.watch.dir / "hook-args.json").read_text())
        # The shell metacharacters reach the script as one plain argument.
        self.assertEqual(args["argv"], ["--flag; rm -rf x", str(brief)])
        self.assertEqual(Path(args["cwd"]).resolve(), self.watch.dir.resolve())
        self.assertIn("hook ran", out.getvalue())
        self.assertEqual(run.problems, [])

    def test_failure_makes_the_run_partial(self):
        run = records.Run(self.cfg, "brief")
        with mock.patch.dict("os.environ", {"HOOK_EXIT": "3"}), redirect_stdout(io.StringIO()):
            after_brief(self.cfg, run, "b.md")
        self.assertEqual(run.finish()["data"]["status"], "partial")

    def test_no_hook_does_nothing(self):
        cfg = Watch("blank")
        try:
            self.assertIsNone(after_brief(cfg.cfg(), records.Run(cfg.cfg(), "brief"), "b.md"))
        finally:
            cfg.close()

    def test_brief_command_runs_the_hook(self):
        from otea import store
        db = store.connect(config.store_path(self.cfg))
        store.add_item(db, key="a", source="S", kind="news", url="https://example.org/a", title="t", body="b",
                       published="2099-01-01", collected="2099-01-01")
        db.execute("INSERT INTO findings (item_id, fields) VALUES (1, ?)", (json.dumps({"severity": 2}),))
        db.commit()
        db.close()
        backend = FakeBackend("## Top problems\n")
        with mock.patch("otea.models.backend", return_value=backend), redirect_stdout(io.StringIO()):
            cli.main(["brief", str(self.watch.dir)])
        args = json.loads((self.watch.dir / "hook-args.json").read_text())
        self.assertTrue(args["argv"][-1].endswith(".md"))
        run = json.loads(next((self.watch.dir / "records" / "run").glob("*.jsonl")).read_text().splitlines()[-1])
        self.assertEqual(run["data"]["status"], "ok")
        self.assertEqual(run["data"]["counts"]["after_brief_status"], 0)

    def test_status_writes_no_record(self):
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["status", str(self.watch.dir)])
        self.assertIn("items by source", out.getvalue())
        self.assertFalse((self.watch.dir / "records").exists())


if __name__ == "__main__":
    unittest.main()
