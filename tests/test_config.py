import unittest

from otea import config

from .helpers import Watch


class Templates(unittest.TestCase):
    def test_every_template_loads(self):
        for template in ("community", "jobs", "blank"):
            with self.subTest(template=template):
                watch = Watch(template)
                try:
                    cfg = watch.cfg()
                    self.assertEqual(cfg["instance"]["name"], "town")
                    self.assertEqual(cfg["models"]["backend"], "claude-cli")
                    self.assertTrue(config.prompt(cfg, "extract"))
                    self.assertTrue(config.prompt(cfg, "brief"))
                    item = config.extract_schema(cfg)["properties"]["items"]["items"]
                    self.assertEqual(item["required"], ["id", *cfg["fields"]])
                finally:
                    watch.close()

    def test_jobs_fields(self):
        watch = Watch("jobs")
        try:
            cfg = watch.cfg()
            for name in ("company", "title", "location", "remote", "pay_min", "pay_max", "pay_listed",
                         "seniority", "skills", "fit"):
                self.assertIn(name, cfg["fields"])
            props = config.extract_schema(cfg)["properties"]["items"]["items"]["properties"]
            self.assertEqual(props["pay_listed"], {"type": "boolean"})
            self.assertEqual(cfg["brief"]["findings_name"], "jobs")
            self.assertIn("hn", cfg)
        finally:
            watch.close()


class Loading(unittest.TestCase):
    def setUp(self):
        self.watch = Watch()
        self.path = self.watch.dir / "watch.toml"
        self.text = self.path.read_text()

    def tearDown(self):
        self.watch.close()

    def write(self, text):
        self.path.write_text(text)

    def test_defaults(self):
        self.write(self.text.replace('backend = "claude-cli"', "").replace('[collect]\nmax_age_days = 14', ""))
        cfg = self.watch.cfg()
        self.assertEqual(cfg["models"]["backend"], "claude-cli")
        self.assertEqual(cfg["collect"]["max_age_days"], 14)
        self.assertEqual(cfg["store"]["path"], "data/otea.db")

    def test_store_path_is_configurable(self):
        self.write(self.text + '\n[store]\npath = "data/watch.db"\n')
        self.assertEqual(config.store_path(self.watch.cfg()), self.watch.dir / "data" / "watch.db")

    def test_missing_folder_says_how_to_start(self):
        with self.assertRaisesRegex(config.ConfigError, "otea init"):
            config.load(self.watch.tmp)

    def test_errors(self):
        cases = {
            'backend = "claude-cli"': ('backend = "openai"', "backend must be one of"),
            'summary = "problem"': ('summary = "nope"', "summary must name one of the fields"),
            'rank = "severity"': ('rank = "nope"', "rank must name one of the fields"),
            '[fields.who]\ntype = "string"': ('[fields.who]\ntype = "list"', "fields.who: type"),
            'name = "town"': ('name = "a:b"', "cannot contain"),
        }
        for old, (new, message) in cases.items():
            with self.subTest(new=new):
                self.assertIn(old, self.text)
                self.write(self.text.replace(old, new))
                with self.assertRaisesRegex(config.ConfigError, message):
                    self.watch.cfg()

    def test_hook_must_be_a_list(self):
        self.write(self.text + '\n[after_brief]\ncommand = "python export.py"\n')
        with self.assertRaisesRegex(config.ConfigError, "list of strings"):
            self.watch.cfg()

    def test_bad_toml(self):
        self.write(self.text + "\n[[[")
        with self.assertRaises(config.ConfigError):
            self.watch.cfg()


if __name__ == "__main__":
    unittest.main()
