import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import bot

NOW = 1_800_000_000


def job(url, days_old=0, source="x"):
    return bot.make_job(url, "Co", "Software Intern", ["New York, NY"], NOW - days_old * bot.DAY, source)


class Filters(unittest.TestCase):
    def test_titles(self):
        good = ["Software Engineer Intern", "IT Internship", "SWE Co-op", "Data Science Intern", "Engineering Intern",
                "2027 Summer Engineering Intern", "Cybersecurity Intern"]
        bad = ["Internal Tools Software Engineer", "International Data Lead", "Marketing Intern", "Mechanical Engineer Intern"]
        match = lambda t: bool(bot.INTERN.search(t) and bot.TECH.search(t))
        self.assertEqual([t for t in good if not match(t)], [])
        self.assertEqual([t for t in bad if match(t)], [])

    def test_locations(self):
        us = ["San Francisco, CA", "Remote", "Albuquerque, New Mexico", "Vancouver, WA", "Dublin, OH", "Paris, TX",
              "US-Remote", "Indianapolis, Indiana", "Cambridge, MA", "New York", "London, KY", "", "Austin, Texas, United States"]
        abroad = ["Toronto, ON, Canada", "London", "Bengaluru, KA, India", "Remote - India", "Toronto, ON, CA",
                  "Singapore", "Munich, DE", "London, UK", "Vancouver, BC", "Bogota, D.C., COL"]
        self.assertEqual([x for x in us if bot.is_foreign(x)], [])
        self.assertEqual([x for x in abroad if not bot.is_foreign(x)], [])
        with mock.patch.object(bot, "LOCAL_ONLY", False):
            self.assertTrue(bot.location_ok(["London, UK", "New York, NY"]))
            self.assertTrue(bot.location_ok([]))

    def test_local(self):
        near = ["NYC", "New York, NY", "New York", "New York City, NY", "Brooklyn, NY", "US-NY-New York", "Newark, NJ",
                "Somerset, New Jersey, United States", "Jersey City", "Durham, NC, New York, NY", "Albany, New York; New York, NY"]
        far = ["Albany, NY", "Rensselaer, New York, United States", "Rochester, New York, United States", "Austin, TX", "Remote", "Manhattan Beach, CA", "",
               "Manhattan, KS", "United States"]
        self.assertEqual([x for x in near if not bot.location_ok([x])], [])
        self.assertEqual([x for x in far if bot.location_ok([x])], [])
        self.assertTrue(bot.location_ok(["Austin, TX", "Newark, NJ"]))
        with mock.patch.object(bot, "INCLUDE_REMOTE", True):
            self.assertTrue(bot.location_ok(["Remote in USA"]))
            self.assertFalse(bot.location_ok(["Remote - India"]))

    def test_unwanted_location_is_remembered(self):
        far = {**job("https://a.com/tx"), "locations": ["Austin, TX"]}
        state = {"seen": {}, "feeds": ["S"]}
        self.assertEqual(bot.select_new({"S": [far]}, [], state, NOW), [])
        with mock.patch.object(bot, "LOCAL_ONLY", False):
            self.assertEqual(bot.select_new({"S": [far]}, [], state, NOW), [])

    def test_same_job_same_key(self):
        u = "6ed76ce8-4156-4b60-b120-403538bd66cd"
        for a, b in [("https://stripe.com/jobs/search?gh_jid=123", "https://job-boards.greenhouse.io/stripe/jobs/123?utm_source=x"),
                     (f"https://jobs.lever.co/a/{u}", f"https://jobs.lever.co/a/{u}/apply"),
                     (f"https://jobs.ashbyhq.com/a/{u}", f"https://jobs.ashbyhq.com/a/{u}/application?embed=true"),
                     ("https://jobs.smartrecruiters.com/V/744000168572679", "https://jobs.smartrecruiters.com/V/744000168572679-intern"),
                     ("https://apply.workable.com/j/D87892FB3B", "https://apply.workable.com/evolv/j/D87892FB3B/apply"),
                     ("https://x.com/job?id=5&utm_source=q", "https://x.com/job?id=5")]:
            self.assertEqual(bot.job_key(a), bot.job_key(b))
        self.assertNotEqual(bot.job_key("https://x.com/job?id=5"), bot.job_key("https://x.com/job?id=6"))


class Selection(unittest.TestCase):
    def test_lifecycle(self):
        state = {"seen": {}, "feeds": []}
        old, fresh = job("https://a.com/old", 30), job("https://a.com/fresh", 1)
        self.assertEqual([j["url"] for j in bot.select_new({"S": [old, fresh]}, [], state, NOW)], [fresh["url"]])
        self.assertNotIn(fresh["key"], state["seen"])  # not remembered until actually sent
        state["seen"][fresh["key"]] = 1
        backdated = job("https://a.com/backdated", 20)  # feeds sometimes add jobs late
        self.assertEqual([j["url"] for j in bot.select_new({"S": [old, fresh, backdated]}, [], state, NOW)], [backdated["url"]])

    def test_board_age_and_cross_source_dedupe(self):
        state = {"seen": {}, "feeds": ["S"]}
        a = job("https://stripe.com/jobs?gh_jid=1")
        b = job("https://job-boards.greenhouse.io/stripe/jobs/1")
        stale = job("https://job-boards.greenhouse.io/stripe/jobs/2", 60)
        self.assertEqual(len(bot.select_new({"S": [b]}, [a, stale], state, NOW)), 1)

    def test_short_link_dedupes(self):
        state = {"seen": {"gh:1": 1}, "feeds": ["V"]}
        with mock.patch.object(bot, "resolve", return_value="https://job-boards.greenhouse.io/s/jobs/1"):
            self.assertEqual(bot.select_new({"V": [job("https://go.vansh.nyc/1")]}, [], state, NOW), [])
        self.assertIn("go.vansh.nyc/1", state["seen"])


class Discord(unittest.TestCase):
    def serve(self, codes):
        got = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(codes.pop(0))
                self.send_header("Retry-After", "0")
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}", got

    def test_retries_rate_limit_and_carries_link(self):
        url, got = self.serve([429, 204])
        bot.post_discord(url, bot.build_message([job("https://a.com/1")]))
        self.assertEqual(len(got), 2)
        self.assertEqual(got[1]["embeds"][0]["url"], "https://a.com/1")

    def test_bad_webhook_raises(self):
        url, _ = self.serve([404])
        with self.assertRaises(RuntimeError):
            bot.post_discord(url, {"content": "x"})


if __name__ == "__main__":
    unittest.main()
