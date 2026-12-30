import json
import unittest
from unittest import mock

from otea import boards, store

ROBOTS = b"User-agent: *\nDisallow: /apply/\n"
SITEMAP = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://jobs.example.com/job/Omaha-Senior-Software-Engineer/1/</loc></url>
<url><loc>https://jobs.example.com/job/Omaha-Conductor-Trainee/2/</loc></url>
<url><loc>https://jobs.example.com/apply/Omaha-Software-Developer/3/</loc></url>
</urlset>"""
LD_PAGE = """<html><script type="application/ld+json">{"@context": "https://schema.org", "@type": "JobPosting",
"title": "Senior Software Engineer", "description": "&lt;p&gt;Build &lt;b&gt;dispatch&lt;/b&gt; systems.&lt;/p&gt;",
"datePosted": "2026-12-20", "jobLocation": {"@type": "Place", "address": {"addressLocality": "Omaha",
"addressRegion": "NE"}}, "baseSalary": {"currency": "USD", "value": {"minValue": 150000, "maxValue": 190000,
"unitText": "YEAR"}}}</script></html>"""
MICRODATA_PAGE = """<div itemscope itemtype="http://schema.org/JobPosting">
<h1><span itemprop="title">Systems Engineer</span></h1>
<meta itemprop="addressLocality" content="FT WORTH"><meta itemprop="addressRegion" content="TX">
<meta itemprop="datePosted" content="Tue Dec 22 08:00:00 UTC 2026">
<span itemprop="description"><span class="a"><p>Java services</p></span><span>for rail yards.</span></span>
<footer>Privacy policy</footer></div>"""


class BoardsTest(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")

    def run_boards(self, boards_cfg, pages):
        def fake_get(url, **kwargs):
            return pages[url] if isinstance(pages[url], bytes) else pages[url].encode()

        def fake_get_json(url, **kwargs):
            return json.loads(fake_get(url))

        with mock.patch.object(boards, "get", fake_get), mock.patch.object(boards, "get_json", fake_get_json), \
                mock.patch.object(boards.time, "sleep"):
            return boards.collect_boards(self.db, {"boards": boards_cfg})

    def items(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM items ORDER BY id")]

    def test_sitemap_reads_job_posting_data_and_respects_robots_and_include(self):
        new, errors = self.run_boards(
            [{"name": "Example Rail", "type": "sitemap", "url": "https://jobs.example.com/sitemap.xml",
              "include": "software|developer"}],
            {"https://jobs.example.com/robots.txt": ROBOTS, "https://jobs.example.com/sitemap.xml": SITEMAP,
             "https://jobs.example.com/job/Omaha-Senior-Software-Engineer/1/": LD_PAGE},
        )
        self.assertEqual((new, errors), (1, []))
        item = self.items()[0]
        self.assertEqual(item["title"], "Senior Software Engineer")
        self.assertIn("Location: Omaha NE", item["body"])
        self.assertIn("Pay: 150000–190000 USD YEAR", item["body"])
        self.assertIn("Build dispatch systems.", item["body"])
        self.assertEqual(item["kind"], "job")

    def test_sitemap_skips_links_already_stored_without_fetching(self):
        cfg = [{"name": "Example Rail", "type": "sitemap", "url": "https://jobs.example.com/sitemap.xml",
                "include": "software"}]
        pages = {"https://jobs.example.com/robots.txt": ROBOTS, "https://jobs.example.com/sitemap.xml": SITEMAP,
                 "https://jobs.example.com/job/Omaha-Senior-Software-Engineer/1/": LD_PAGE}
        self.run_boards(cfg, pages)
        del pages["https://jobs.example.com/job/Omaha-Senior-Software-Engineer/1/"]
        self.assertEqual(self.run_boards(cfg, pages), (0, []))

    def test_sitemap_without_namespace(self):
        plain = SITEMAP.replace(b' xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"', b"")
        new, errors = self.run_boards(
            [{"name": "R", "type": "sitemap", "url": "https://jobs.example.com/sitemap.xml", "include": "software"}],
            {"https://jobs.example.com/robots.txt": ROBOTS, "https://jobs.example.com/sitemap.xml": plain,
             "https://jobs.example.com/job/Omaha-Senior-Software-Engineer/1/": LD_PAGE},
        )
        self.assertEqual((new, errors), (1, []))

    def test_microdata_description_keeps_nested_tags_and_stops_at_its_end(self):
        post = boards._job_posting(MICRODATA_PAGE)
        self.assertEqual(post["title"], "Systems Engineer")
        self.assertEqual(post["location"], "FT WORTH TX")
        self.assertEqual(post["text"], "Java services for rail yards.")

    def test_greenhouse_lever_and_ashby(self):
        new, errors = self.run_boards(
            [{"name": "G", "type": "greenhouse", "company": "g"},
             {"name": "L", "type": "lever", "company": "l", "include": "engineer"},
             {"name": "A", "type": "ashby", "company": "a"}],
            {"https://boards-api.greenhouse.io/v1/boards/g/jobs?content=true": json.dumps({"jobs": [
                {"absolute_url": "https://g/1", "title": "Staff Engineer", "location": {"name": "Remote"},
                 "content": "&lt;p&gt;Go&lt;/p&gt;", "first_published": "2026-12-01"}]}),
             "https://api.lever.co/v0/postings/l?mode=json": json.dumps([
                 {"hostedUrl": "https://l/1", "text": "Backend Engineer", "categories": {"location": "Austin"},
                  "descriptionPlain": "APIs", "createdAt": 1766000000000},
                 {"hostedUrl": "https://l/2", "text": "Account Executive", "descriptionPlain": "Sales"}]),
             "https://api.ashbyhq.com/posting-api/job-board/a?includeCompensation=true": json.dumps({"jobs": [
                 {"jobUrl": "https://a/1", "title": "AI Engineer", "location": "Remote", "isListed": True,
                  "compensation": {"compensationTierSummary": "$200K – $250K"}, "descriptionPlain": "Agents"},
                 {"jobUrl": "https://a/2", "title": "Hidden", "isListed": False}]})},
        )
        self.assertEqual((new, errors), (3, []))
        self.assertEqual([i["source"] for i in self.items()], ["G", "L", "A"])
        self.assertIn("Pay: $200K – $250K", self.items()[2]["body"])

    def test_smartrecruiters_reads_only_the_posting_sections(self):
        base = "https://api.smartrecruiters.com/v1/companies/W/postings"
        new, errors = self.run_boards(
            [{"name": "W", "type": "smartrecruiters", "company": "W", "include": "software"}],
            {f"{base}?limit=100&offset=0": json.dumps({"totalFound": 2, "content": [
                {"id": "1", "name": "Software Engineer", "location": {"fullLocation": "Fort Worth, TX"},
                 "releasedDate": "2026-12-28T00:00:00Z"},
                {"id": "2", "name": "Welder", "location": {}}]}),
             f"{base}/1": json.dumps({"postingUrl": "https://jobs.smartrecruiters.com/W/1-software-engineer",
                                      "creator": {"name": "A Recruiter"},
                                      "jobAd": {"sections": {"jobDescription": {"text": "<p>Embedded C++</p>"},
                                                             "qualifications": {"text": "5 years"}}}})},
        )
        self.assertEqual((new, errors), (1, []))
        item = self.items()[0]
        self.assertEqual(item["url"], "https://jobs.smartrecruiters.com/W/1-software-engineer")
        self.assertIn("Embedded C++ 5 years", item["body"])
        self.assertNotIn("Recruiter", item["body"])

    def test_a_failing_board_is_reported_and_the_rest_still_run(self):
        new, errors = self.run_boards(
            [{"name": "Broken", "type": "greenhouse", "company": "missing"},
             {"name": "A", "type": "ashby", "company": "a"}],
            {"https://api.ashbyhq.com/posting-api/job-board/a?includeCompensation=true":
                json.dumps({"jobs": [{"jobUrl": "https://a/1", "title": "AI Engineer", "descriptionPlain": "x"}]})},
        )
        self.assertEqual(new, 1)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("Broken:"))


if __name__ == "__main__":
    unittest.main()
