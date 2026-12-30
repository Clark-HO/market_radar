"""Offline regression tests; no external network, real stock data, or GitHub writes."""
import datetime
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import event_scraper as scraper

# Only mocked market-data helpers are used; allow the offline suite to run without
# fetching third-party packages or importing their network clients.
with patch.dict(sys.modules, {"yfinance": types.ModuleType("yfinance"),
                              "requests": types.ModuleType("requests")}):
    global_updater = importlib.import_module("global_updater")


class FixedDateTime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 30, 9, 0, tzinfo=tz)


class CalendarTests(unittest.TestCase):
    def test_parser_selects_target_year_and_valid_range(self):
        first = "January 7-10, 2026. Jan. 6–9, 2027"
        self.assertEqual(scraper._extract_dates_from_text(first, 2027),
                         (datetime.date(2027, 1, 6), datetime.date(2027, 1, 9)))
        self.assertEqual(scraper._extract_dates_from_text("1 - 4 March, 2027", 2027),
                         (datetime.date(2027, 3, 1), datetime.date(2027, 3, 4)))
        self.assertIsNone(scraper._extract_dates_from_text("March 18–15, 2027", 2027))
        self.assertIsNone(scraper._extract_dates_from_text("2027-12-31 - 2028-01-02", 2027))
        self.assertIsNone(scraper._extract_dates_from_text("March 14–18, 2027; March 15–18, 2027", 2027))
        self.assertIsNone(scraper._extract_dates_from_text("February 30–31, 2027", 2027))

    def test_prior_sourced_date_survives_failed_scrape(self):
        conf = next(c for c in scraper.CONFERENCE_TEMPLATES if c["id"] == "wwdc")
        previous = {"date": "2027-06-07", "end_date": "2027-06-11",
                    "date_status": "scraped", "date_source": conf["scrape_url"]}
        with patch.object(scraper, "scrape_conference_dates", return_value=None):
            result = scraper.select_dates(conf, 2027, previous)
            self.assertEqual(result, (datetime.date(2027, 6, 7), datetime.date(2027, 6, 11),
                                      "scraped", conf["scrape_url"]))
            previous["date_status"] = "unverified"
            self.assertEqual(scraper.select_dates(conf, 2027, previous)[2:], ("estimated", None))

    def test_successful_scrape_adds_provenance(self):
        conf = next(c for c in scraper.CONFERENCE_TEMPLATES if c["id"] == "wwdc")
        pair = (datetime.date(2027, 6, 7), datetime.date(2027, 6, 11))
        with patch.object(scraper, "scrape_conference_dates", return_value=pair):
            self.assertEqual(scraper.select_dates(conf, 2027, None), (*pair, "scraped", conf["scrape_url"]))

    def test_official_dates_survive_failed_scrapes_and_reach_frontend_output(self):
        expected = {"CES": ("2027-01-06", "2027-01-09"),
                    "MWC": ("2027-03-01", "2027-03-04"),
                    "NVIDIA GTC": ("2027-03-15", "2027-03-18")}
        with tempfile.TemporaryDirectory() as tmp:
            events_path = Path(tmp) / "events.json"
            output_path = Path(tmp) / "global_data.json"
            # Exercise the seed for a non-Monday update, then freshly generated Monday data.
            seed = json.loads((ROOT / "backend/events.json").read_text(encoding="utf-8"))
            events_path.write_text(json.dumps(seed), encoding="utf-8")
            with patch.object(scraper, "EVENTS_JSON_PATH", str(events_path)), \
                 patch.object(scraper, "scrape_conference_dates", return_value=None), \
                 patch.object(global_updater, "JSON_PATH", str(output_path)), \
                 patch.object(global_updater, "load_events", side_effect=lambda: json.loads(events_path.read_text(encoding="utf-8"))), \
                 patch.object(global_updater, "fetch_otc_tickers", return_value=set()), \
                 patch.object(global_updater, "fetch_prices", return_value={}), \
                 patch.object(datetime, "datetime", FixedDateTime):
                for weekly in (False, True):
                    if weekly:
                        scraper.generate_events()
                    global_updater.update_global_intelligence()
                    data = json.loads(output_path.read_text(encoding="utf-8"))["events"]
                    for prefix, dates in expected.items():
                        row = next(e for e in data if e["event"].startswith(prefix) and e["event"].endswith("2027"))
                        self.assertEqual((row["date"], row["end_date"]), dates)
                        self.assertEqual(row["date_status"], "official")
                        self.assertTrue(row["date_source"].startswith("https://"))
                    other = next(e for e in data if e["event"].startswith("Google I/O"))
                    self.assertIn(other["date_status"], ("unverified", "estimated"))
                    self.assertEqual(other["status"], "Unconfirmed")

    def test_committed_frontend_snapshot_matches_seed(self):
        seed = {row["event"]: row for row in json.loads((ROOT / "backend/events.json").read_text(encoding="utf-8"))}
        snapshot = json.loads((ROOT / "frontend/public/global_data.json").read_text(encoding="utf-8"))
        for row in snapshot["events"]:
            for key in ("date", "end_date", "date_status", "date_source"):
                self.assertEqual(row[key], seed[row["event"]][key])
            asof = datetime.datetime.strptime(snapshot["last_updated"], "%Y-%m-%d %H:%M").date()
            self.assertEqual(row["days_to_go"], (datetime.date.fromisoformat(row["date"]) - asof).days)

    def test_corrupt_previous_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.json"
            path.write_text("broken", encoding="utf-8")
            with patch.object(scraper, "EVENTS_JSON_PATH", str(path)):
                with self.assertRaises(json.JSONDecodeError):
                    scraper.generate_events(2027)
                self.assertEqual(path.read_text(), "broken")


class GitCommitTests(unittest.TestCase):
    paths = ("backend/events.json", "frontend/public/stock_data.json",
             "frontend/public/macro_data.json", "frontend/public/global_data.json")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.repo = base / "checkout"
        self.remote = base / "local-remote.git"
        home = base / "home"
        home.mkdir()
        self.env = dict(os.environ, HOME=str(home), GIT_CONFIG_GLOBAL=str(home / ".gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1")
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], env=self.env, check=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        for name in (*self.paths, "other.txt"):
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("old", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "main")
        workflow = (ROOT / ".github/workflows/daily_update.yml").read_text(encoding="utf-8")
        self.script = textwrap.dedent(workflow.split("- name: Commit and Push Changes\n        run: |\n", 1)[1])
        self.assertIn("if: github.ref == 'refs/heads/main'", workflow)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True,
                              text=True, capture_output=True).stdout.strip()

    def run_script(self):
        return subprocess.run(["bash", "-e", "-c", self.script], cwd=self.repo,
                              env=self.env, text=True, capture_output=True)

    def test_monday_all_generated_files_survive_rebase_and_push(self):
        for name in self.paths:
            (self.repo / name).write_text("new", encoding="utf-8")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()), set(self.paths))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))

    def test_monday_only_backend_changed(self):
        (self.repo / self.paths[0]).write_text("new", encoding="utf-8")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"), self.paths[0])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_normal_day_and_no_change(self):
        (self.repo / self.paths[1]).write_text("new", encoding="utf-8")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"), self.paths[1])
        before = self.git("rev-parse", "HEAD")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def test_unexpected_tracked_file_fails_before_commit(self):
        before = self.git("rev-parse", "HEAD")
        (self.repo / self.paths[0]).write_text("new", encoding="utf-8")
        (self.repo / "other.txt").write_text("unexpected", encoding="utf-8")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("other.txt", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.git("rev-parse", "origin/main"), before)


if __name__ == "__main__":
    unittest.main()
