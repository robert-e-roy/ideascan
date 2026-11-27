"""CLI, exit codes and the regression table. Offline: scans come from fixtures/."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import os  # noqa: E402

# Run files hold unreleased ideas; never let a test write into the real [runs] dir.
os.environ["IDEASCAN_RUNS_DIR"] = tempfile.mkdtemp(prefix="ideascan-test-runs-")

import ideascan  # noqa: E402

FIX = ROOT / "fixtures" / "scan_geofence.json"
IDEA = "I want an app that tells me when someone carrying an iPhone leaves a geofence"
BASE = ["--no-llm", "--keywords", "geofence alert, geofence", "--scan-json", str(FIX), "--as-of", "2026-11-27"]


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ideascan.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Regression(unittest.TestCase):
    """Synthetic fixture, clock pinned with --as-of. Expected values were reasoned by hand."""

    def test_geofence_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            j = Path(tmp) / "out.json"
            code, out, _ = run(*BASE, "--json", str(j), IDEA)
            res = json.loads(j.read_text())
        self.assertEqual(code, 0)
        rows = {k: r["score"] for k, r in res["rows"].items()}
        self.assertEqual(rows["open_space"], 1)
        self.assertEqual(rows["pricing_fit"], 3)
        self.assertEqual(rows["sensor"], 2)
        self.assertEqual(rows["privacy"], 2)
        self.assertEqual(res["gates"]["free_competitor"]["value"], False)
        self.assertEqual(res["result"]["decision"], "Park (failed gate)")
        self.assertIn("COMPETITORS", out)

    def test_live_school_geofence_capture(self):
        """Real App Store capture (fixtures/README.md). Expected values are what the live run
        on 2026-11-27 produced; the keywords are the ones the model chose in that run."""
        live = ROOT / "fixtures" / "scan_school_geofence_live.json"
        idea = "An app that alerts parents when a kid's iPhone leaves the school geofence\nParents would pay monthly."
        kw = "school monitoring, kid tracking, parental alert, geofence alert, child safety, school safety"
        with tempfile.TemporaryDirectory() as tmp:
            j = Path(tmp) / "out.json"
            code, out, _ = run("--no-llm", "--keywords", kw, "--scan-json", str(live),
                               "--as-of", "2026-11-27", "--json", str(j), idea)
            res = json.loads(j.read_text())
        self.assertEqual(code, 0)
        rows = {k: r["score"] for k, r in res["rows"].items()}
        self.assertEqual(rows, {"sensor": 2, "repeat_use": None, "privacy": 3, "pricing_fit": 0,
                                "open_space": 3, "typical_user": None, "build_risk": None, "leverage": None})
        self.assertEqual(res["gates"]["chat_test"]["value"], True)
        self.assertEqual(res["gates"]["free_competitor"]["value"], False)
        self.assertIsNone(res["gates"]["paying_audience"]["value"])
        self.assertEqual(res["result"]["decision"], "Park (failed gate)")
        self.assertIn("124 apps seen, 24 relevant (0 paid)", out)
        self.assertIn("Securly Home", out)
        self.assertIn("BusRight", out)

    def test_every_row_is_reported_with_its_weight(self):
        _, out, _ = run(*BASE, IDEA)
        for label in ("Sensor or context need", "Repeat use", "Open space", "Your leverage"):
            self.assertIn(label, out)
        self.assertIn("x3", out)


class Exits(unittest.TestCase):
    def test_no_idea_is_a_config_error(self):
        code, _, err = run("--no-llm")
        self.assertEqual(code, 2)
        self.assertIn("give the idea", err)

    def test_bad_flags_are_exit_2(self):
        for extra in (["--score", "repeat_use"], ["--score", "repeat_use=x"], ["--score", "repeat_use=9"],
                      ["--score", "bogus=1"], ["--gate", "chat_test=maybe"], ["--as-of", "yesterday"]):
            code, _, err = run(*BASE, *extra, IDEA)
            self.assertEqual(code, 2, extra)
            self.assertTrue(err.startswith("ideascan:"))

    def test_missing_config_and_scan_file(self):
        self.assertEqual(run("--config", "/nope.toml", IDEA)[0], 2)
        self.assertEqual(run("--no-llm", "--scan-json", "/nope.json", IDEA)[0], 2)

    def test_scan_with_every_query_failed_is_exit_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dead.json"
            p.write_text(json.dumps({"apps": [], "complete": False,
                                     "queries": [{"term": "a b", "count": 0, "error": "rate limited by Apple"}]}))
            code, out, err = run("--no-llm", "--keywords", "geofence alert", "--scan-json", str(p), IDEA)
        self.assertEqual(code, 3)
        self.assertIn("rate limited", out)

    def test_idea_from_stdin_and_file(self):
        with mock.patch.object(sys, "stdin", io.StringIO(IDEA)):
            self.assertEqual(run(*BASE, "-")[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "idea.txt"
            p.write_text(IDEA)
            self.assertEqual(run(*BASE, str(p))[0], 0)


class Outputs(unittest.TestCase):
    def test_tsv_has_twelve_cells_for_columns_d_to_o(self):
        _, out, _ = run(*BASE, "--tsv", "--audience", "parents", IDEA)
        line = out.strip().splitlines()[-1]
        self.assertEqual(len(line.split("\t")), 12)
        self.assertTrue(line.startswith("Pass\tFail\tPass\t"))      # chat, free-competitor, evidence

    def test_ledger_appends_one_line_per_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            led = Path(tmp) / "ledger.jsonl"
            run(*BASE, "--ledger", str(led), IDEA)
            run(*BASE, "--ledger", str(led), IDEA)
            lines = led.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        rec = json.loads(lines[0])
        self.assertEqual(rec["tool"], "ideascan")
        self.assertEqual(rec["rows"]["open_space"], 1)
        self.assertEqual(rec["sources"]["open_space"], "auto")

    def test_save_scan_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scan.json"
            run(*BASE, "--save-scan", str(p), IDEA)
            self.assertEqual(json.loads(p.read_text())["as_of"], "2026-11-27")

    def test_card_only_prints_json_without_scanning(self):
        code, out, _ = run("--no-llm", "--card-only", IDEA)
        self.assertEqual(code, 0)
        self.assertIn("geofence", json.loads(out)["keywords"])


class Ask(unittest.TestCase):
    def test_closed_stdin_stops_asking_without_crashing(self):
        def eof(prompt=""):
            raise EOFError
        with mock.patch("builtins.input", eof):
            code, out, err = run(*BASE, "--ask", IDEA)
        self.assertEqual(code, 0)
        self.assertIn("end of input", err)
        self.assertIn("Build risk", out)

    def test_ask_with_stdin_idea_is_refused(self):
        with mock.patch.object(sys, "stdin", io.StringIO(IDEA)):
            self.assertEqual(run(*BASE, "--ask", "-")[0], 2)

    def test_ask_fills_open_rows_and_skips_on_enter(self):
        answers = iter(["pass", "parents of teens",        # paying_audience gate
                        "3", "weekly",                      # repeat_use
                        "3", "me",                          # typical_user (capped without outsiders)
                        "", "",                             # build_risk skipped
                        "2", "iOS and location work",      # leverage
                        "0"])                               # outsiders asked because typical_user 3 > 2
        with mock.patch("builtins.input", lambda prompt="": next(answers)):
            code, out, err = run(*BASE, "--ask", IDEA)
        self.assertEqual(code, 0)
        self.assertIn("Repeat use", err)                    # prompts go to stderr, report to stdout
        self.assertRegex(out, r"Repeat use\s+x3\s+3 =  9\s+human")
        self.assertRegex(out, r"Build risk\s+x1\s+-\s+missing")
        self.assertIn("capped at 2", out)


if __name__ == "__main__":
    unittest.main()


class Interactive(unittest.TestCase):
    """`ideascan.py -` at a terminal: prompt, blank line finishes, progress on stderr."""

    def test_read_idea_stops_at_blank_line_and_skips_leading_blanks(self):
        lines = iter(["", "first line", "second line", "", "never read"])
        err = io.StringIO()
        idea = ideascan.read_idea_interactive(lambda p="": next(lines), err)
        self.assertEqual(idea, "first line\nsecond line")
        self.assertIn("blank line", err.getvalue())
        self.assertIn("Ctrl-D", err.getvalue())

    def test_read_idea_stops_at_ctrl_d(self):
        lines = iter(["only line"])
        def fake(p=""):
            try:
                return next(lines)
            except StopIteration:
                raise EOFError
        self.assertEqual(ideascan.read_idea_interactive(fake, io.StringIO()), "only line")

    def test_typed_idea_runs_with_progress_and_allows_ask(self):
        tty = io.StringIO()
        tty.isatty = lambda: True
        answers = iter([IDEA, ""])          # idea, blank line; then --ask gets EOF
        def fake(p=""):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError
        with mock.patch.object(sys, "stdin", tty), mock.patch("builtins.input", fake):
            code, out, err = run(*BASE, "--ask", "-")
        self.assertEqual(code, 0)
        self.assertIn("Got the idea", err)
        self.assertIn("Scoring", err)
        self.assertIn("Build risk", out)

    def test_quiet_suppresses_progress(self):
        code, _, err = run(*BASE, "--quiet", IDEA)
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def test_scan_progress_counts_terms(self):
        from ideascan_core import load_config
        from ideascan_core.appstore import run_scan
        from datetime import date
        cfg = load_config(ROOT / "config.toml")
        class Fake:
            def search(self, term, country, platform, limit):
                return []
        msgs = []
        run_scan({"keywords": ["a b", "c d"]}, cfg, Fake(), date(2026, 11, 27), progress=msgs.append)
        self.assertTrue(any("[1/2]" in m for m in msgs) and any("[2/2]" in m for m in msgs))


class Platforms(unittest.TestCase):
    """--platform ios,mac searches both stores, merges apps, tags each with its store(s)."""

    def _scan(self, platform):
        from ideascan_core import load_config
        from ideascan_core.appstore import run_scan
        from datetime import date
        cfg = load_config(ROOT / "config.toml")
        calls = []
        def app(i, name):
            return {"id": i, "name": name, "seller": "", "genre": "Utilities", "price": 0.0, "rating": 4.0,
                    "ratings": 10, "released": "2025-01-01", "updated": "", "url": "", "description": ""}
        class Fake:
            def search(self, term, country, plat, limit):
                calls.append((plat, term))
                # app 1 is universal (both stores), 2 is iPhone only, 3 is Mac only
                return [app(1, "Both")] + ([app(2, "Phone")] if plat == "ios" else [app(3, "Mac")])
        msgs = []
        scan = run_scan({"keywords": ["a b", "c d"]}, cfg, Fake(), date(2026, 11, 27),
                        platform=platform, progress=msgs.append)
        return scan, calls, msgs

    def test_both_stores_are_searched_and_merged(self):
        scan, calls, msgs = self._scan("ios,mac")
        self.assertEqual(calls, [("ios", "a b"), ("ios", "c d"), ("mac", "a b"), ("mac", "c d")])
        self.assertEqual(scan["platform"], "ios+mac")
        self.assertTrue(scan["complete"])
        by_id = {a["id"]: a for a in scan["apps"]}
        self.assertEqual(by_id[1]["platforms"], ["ios", "mac"])
        self.assertEqual(by_id[1]["found_by"], ["a b", "c d"])   # no duplicates across stores
        self.assertEqual(by_id[2]["platforms"], ["ios"])
        self.assertEqual(by_id[3]["platforms"], ["mac"])
        self.assertTrue(any("[4/4] mac" in m for m in msgs))

    def test_single_store_is_unchanged(self):
        scan, calls, msgs = self._scan(None)
        self.assertEqual({p for p, _ in calls}, {"ios"})
        self.assertEqual(scan["platform"], "ios")
        self.assertTrue(any(m.strip().startswith('[1/2] "a b"') for m in msgs))

    def test_unknown_platform_is_exit_2_before_any_work(self):
        code, _, err = run(*BASE, "--platform", "ios,android", IDEA)
        self.assertEqual(code, 2)
        self.assertIn("unknown platform 'android'", err)

    def test_report_tags_competitors_by_store(self):
        scan, _, _ = self._scan("ios,mac")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scan.json"
            p.write_text(json.dumps(scan))
            code, out, _ = run("--no-llm", "--keywords", "a b, c d", "--scan-json", str(p), "--as-of", "2026-11-27",
                               "an app for a b and c d")
        self.assertEqual(code, 0)
        self.assertIn("us/ios+mac", out)


class CoreJob(unittest.TestCase):
    """The free-competitor gate fails only on strong free apps that also do the core job."""

    SAIL = ("I want to mount my iphone on the mast of my sailboat, and compenste for rolling , watchout for any "
            "nav lights and warn me via my iWatch of any ROW issues")
    SAIL_KW = "sailing, boat navigation, nav lights, right of way, sailboat, marine safety"

    def _run(self, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            j = Path(tmp) / "out.json"
            code, out, _ = run("--no-llm", "--keywords", self.SAIL_KW, "--scan-json",
                               str(ROOT / "fixtures" / "scan_sailboat_live.json"), "--as-of", "2026-11-27",
                               "--json", str(j), *extra, self.SAIL)
            return code, out, json.loads(j.read_text())

    def test_topic_neighbours_do_not_fail_the_gate(self):
        code, out, res = self._run()
        g = res["gates"]["free_competitor"]
        self.assertEqual(code, 0)
        self.assertTrue(g["value"])
        self.assertIn("core job", g["reason"])
        self.assertIn("share the topic only", g["reason"])
        names = " ".join(g["evidence"])
        for app in ("Savvy Navvy", "SailFlow"):
            self.assertIn(app, names)                    # listed so you can check them yourself

    def test_check_off_restores_topic_only_gate(self):
        import copy
        from ideascan_core import load_config
        from ideascan_core.rubric import auto_rows
        from ideascan_core.card import build_card
        cfg = copy.deepcopy(load_config(ROOT / "config.toml"))
        cfg["free_gate"]["core_job_share"] = 0
        card = build_card(self.SAIL, cfg, use_llm=False, keywords=self.SAIL_KW.split(", "))
        scan = json.loads((ROOT / "fixtures" / "scan_sailboat_live.json").read_text())
        _, gates, _ = auto_rows(card, scan, cfg, __import__("datetime").date(2026, 11, 27))
        self.assertFalse(gates["free_competitor"]["value"])

    def test_geofence_still_fails_on_an_app_that_does_the_job(self):
        live = ROOT / "fixtures" / "scan_school_geofence_live.json"
        idea = "An app that alerts parents when a kid's iPhone leaves the school geofence\nParents would pay monthly."
        kw = "school monitoring, kid tracking, parental alert, geofence alert, child safety, school safety"
        with tempfile.TemporaryDirectory() as tmp:
            j = Path(tmp) / "out.json"
            run("--no-llm", "--keywords", kw, "--scan-json", str(live), "--as-of", "2026-11-27", "--json", str(j), idea)
            g = json.loads(j.read_text())["gates"]["free_competitor"]
        self.assertFalse(g["value"])
        self.assertTrue(any("BusRight" in e and "location" in e for e in g["evidence"]))


class Sessions(unittest.TestCase):
    """Saved runs: --resume rescoring offline, --refine, the refine prompt's commands."""

    SAIL = CoreJob.SAIL
    SAIL_KW = CoreJob.SAIL_KW
    FIXTURE = ROOT / "fixtures" / "scan_sailboat_live.json"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_file = Path(self.tmp.name) / "sail.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _first(self, idea=None):
        code, out, err = run("--no-llm", "--keywords", self.SAIL_KW, "--scan-json", str(self.FIXTURE),
                             "--as-of", "2026-11-27", "--json", str(self.run_file), idea or self.SAIL)
        self.assertEqual(code, 0, err)
        return json.loads(self.run_file.read_text())

    def _no_network(self):
        def boom(url):
            raise AssertionError(f"resume must not search the App Store: {url}")
        return mock.patch.object(ideascan.Client, "_fetch_live", staticmethod(boom))

    def test_run_file_carries_the_inputs(self):
        data = self._first()
        s = data["session"]
        self.assertEqual(s["version"], 1)
        self.assertEqual(s["idea"], self.SAIL.strip())
        self.assertEqual(s["as_of"], "2026-11-27")
        self.assertEqual(s["options"]["keywords"], self.SAIL_KW.split(", "))
        self.assertIn("card", data)
        self.assertIn("scan", data)

    def test_resume_gives_the_same_result_without_network(self):
        first = self._first()
        with self._no_network():
            code, _, err = run("--resume", str(self.run_file))
        self.assertEqual(code, 0, err)
        again = json.loads(self.run_file.read_text())
        self.assertEqual({k: r["score"] for k, r in again["rows"].items()},
                         {k: r["score"] for k, r in first["rows"].items()})
        self.assertEqual(again["result"], first["result"])
        self.assertIn("saved scan", err)

    def test_refine_text_reaches_the_vocabulary(self):
        # Start from a version that never says how it sees, then add the gyro and camera.
        first = self._first("Warn me via my iWatch of any right of way issues on my sailboat")
        self.assertLess(first["rows"]["sensor"]["score"], 3)
        with self._no_network():
            code, _, err = run("--resume", str(self.run_file), "--refine",
                               "it uses the camera to spot nav lights and the gyro to compensate for rolling")
        self.assertEqual(code, 0, err)
        again = json.loads(self.run_file.read_text())
        self.assertEqual(again["rows"]["sensor"]["score"], 3)
        self.assertEqual(len(again["session"]["refinements"]), 1)
        self.assertIn("gyro", again["card"]["idea"])

    def test_prompt_commands(self):
        from ideascan_core import load_config
        cfg = load_config(ROOT / "config.toml")
        session = json.loads(json.dumps(self._first()["session"]))
        self.assertEqual(ideascan.apply_command("score repeat_use=3:every passage", session, cfg), "rerun")
        self.assertEqual(session["human"]["scores"]["repeat_use"], [3, "every passage"])
        self.assertEqual(ideascan.apply_command("gate paying_audience=pass:cruising forums", session, cfg), "rerun")
        self.assertEqual(session["human"]["gates"]["paying_audience"], [True, "cruising forums"])
        self.assertEqual(ideascan.apply_command("keywords collision alarm, night watch", session, cfg), "rerun")
        self.assertEqual(session["options"]["keywords"], ["collision alarm", "night watch"])
        self.assertEqual(ideascan.apply_command("platform ios,mac", session, cfg), "rerun")
        self.assertEqual(ideascan.apply_command("also logs every encounter", session, cfg), "rerun")
        self.assertEqual(session["refinements"][-1]["text"], "also logs every encounter")
        for line, want in (("", "done"), ("done", "done"), ("report", "report"), ("help", "help"),
                           ("remodel", "remodel")):
            self.assertEqual(ideascan.apply_command(line, session, cfg), want)
        with self.assertRaises(ideascan.ConfigError):
            ideascan.apply_command("score bogus=2", session, cfg)
        with self.assertRaises(ideascan.ConfigError):
            ideascan.apply_command("platform android", session, cfg)

    def test_refine_loop_rescans_only_new_phrases_and_reports_changes(self):
        from ideascan_core import load_config
        cfg = load_config(ROOT / "config.toml")
        first = self._first()
        session = first["session"]
        prev = {"card": first["card"], "scan": first["scan"], "rows": first["rows"], "gates": first["gates"],
                "result": first["result"]}
        searched = []
        def fake_search(self, term, country, platform, limit):
            searched.append(term)
            return []
        lines = iter(["score repeat_use=3:every passage", "keywords sailing, collision alarm", ""])
        err = io.StringIO()
        with mock.patch.object(ideascan.Client, "search", fake_search):
            out = ideascan.refine_loop(cfg, session, prev, save_to=self.run_file, refresh=False,
                                       say=lambda m: None, input_fn=lambda p="": next(lines), err=err)
        self.assertEqual(searched, ["collision alarm"])              # "sailing" came from the saved scan
        self.assertEqual(out["rows"]["repeat_use"]["score"], 3)
        self.assertIn("Repeat use", err.getvalue())
        self.assertIn("-> 3 (human)", err.getvalue())
        self.assertIn("search phrases: sailing, collision alarm", err.getvalue())
        saved = json.loads(self.run_file.read_text())
        self.assertEqual([h["change"] for h in saved["session"]["history"]][-2:],
                         ["score repeat_use=3:every passage", "keywords sailing, collision alarm"])

    def test_change_summary_shows_card_and_source_changes(self):
        first = self._first()
        before = {k: first[k] for k in ("card", "rows", "gates", "result")}
        after = json.loads(json.dumps(before))
        after["card"]["needs_persistent_data"] = True
        after["gates"]["free_competitor"]["source"] = "human"
        text = "\n".join(ideascan.summarize_change(before, after))
        self.assertIn("card stored data: no -> yes", text)
        self.assertIn("PASS (auto) -> PASS (human)", text)
        after["result"] = dict(before["result"], decision="Something else")
        line = [l for l in ideascan.summarize_change(before, after) if "DECISION" in l][0]
        self.assertNotIn(" -> " + str(before["result"]["known"]), line)   # no "score 6 -> 6"

    def test_no_prompt_without_a_terminal(self):
        def never(prompt=""):
            raise AssertionError("must not prompt when stdin is not a terminal")
        with mock.patch("builtins.input", never):
            code, _, _ = run(*BASE, IDEA)          # test stdin is not a TTY
        self.assertEqual(code, 0)

    def test_newer_run_file_is_refused(self):
        data = self._first()
        data["session"]["version"] = 2
        self.run_file.write_text(json.dumps(data))
        code, _, err = run("--resume", str(self.run_file))
        self.assertEqual(code, 2)
        self.assertIn("newer ideascan", err)

    def test_plain_result_json_is_not_a_run_file(self):
        self.run_file.write_text(json.dumps({"card": {}, "scan": {}}))
        code, _, err = run("--resume", str(self.run_file))
        self.assertEqual(code, 2)
        self.assertIn("not an ideascan run file", err)

    def test_runs_are_saved_by_default_outside_the_repo(self):
        code, _, err = run(*BASE, IDEA)
        self.assertEqual(code, 0)
        saved = [p for p in Path(os.environ["IDEASCAN_RUNS_DIR"]).glob("*.json")]
        self.assertTrue(saved)
        self.assertFalse(any(ROOT in p.parents for p in saved))
        self.assertIn("--resume", err)
