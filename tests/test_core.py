"""Unit tests. Stdlib unittest, no network, no model."""
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ideascan_core import ConfigError, load_config, max_score  # noqa: E402
from ideascan_core import appstore, card as cardmod, llm, rubric  # noqa: E402
from ideascan_core.scout import finalize, prepare  # noqa: E402

CFG = load_config(ROOT / "config.toml")
AS_OF = date(2026, 11, 27)
SCAN = json.loads((ROOT / "fixtures" / "scan_geofence.json").read_text())
IDEA = "I want an app that tells me when someone carrying an iPhone leaves a geofence"
KW = ["geofence alert", "geofence"]


class ExtractJson(unittest.TestCase):
    def test_plain_fenced_and_prose(self):
        self.assertEqual(llm.extract_json_object('{"a": 1}'), {"a": 1})
        self.assertEqual(llm.extract_json_object('```json\n{"a": {"b": 2}}\n```'), {"a": {"b": 2}})
        self.assertEqual(llm.extract_json_object('Sure! {"a": "x}y"} hope that helps'), {"a": "x}y"})

    def test_rejects_non_objects_and_junk(self):
        self.assertIsNone(llm.extract_json_object("[1, 2]"))
        self.assertIsNone(llm.extract_json_object("no json here"))
        self.assertIsNone(llm.extract_json_object(None))
        self.assertIsNone(llm.extract_json_object('{"a": '))


class Backends(unittest.TestCase):
    def cfg(self, **backends):
        return {"models": {"order": list(backends), "backends": backends, "temperature": 0.1, "timeout_s": 5}}

    def test_chain_falls_through_to_second_backend(self):
        cfg = self.cfg(first={"kind": "command", "argv": ["definitely-not-a-real-command-xyz"]},
                       second={"kind": "command", "argv": [sys.executable, "-c", "print('{\"ok\": true}')"]})
        data, err, used = llm.llm_json(cfg, "sys", "prompt")
        self.assertEqual(data, {"ok": True})
        self.assertEqual(used, "second")
        self.assertIn("first: command not found", err)

    def test_command_reads_stdin_and_substitutes_prompt(self):
        echo = "import sys,json; print(json.dumps({'got': sys.stdin.read().strip()}))"
        cfg = self.cfg(a={"kind": "command", "argv": [sys.executable, "-c", echo]})
        data, _, _ = llm.llm_json(cfg, "SYS", "PROMPT")
        self.assertEqual(data["got"], "SYS\n\nPROMPT")
        sub = "import sys,json; print(json.dumps({'arg': sys.argv[1]}))"
        cfg = self.cfg(a={"kind": "command", "argv": [sys.executable, "-c", sub, "{prompt}"]})
        data, _, _ = llm.llm_json(cfg, "S", "P")
        self.assertEqual(data["arg"], "S\n\nP")

    def test_all_fail_reports_every_error(self):
        cfg = self.cfg(a={"kind": "bogus"}, b={"kind": "command", "argv": [sys.executable, "-c", "print('no json')"]})
        data, err, used = llm.llm_json(cfg, "s", "p")
        self.assertIsNone(data)
        self.assertIsNone(used)
        self.assertIn("unknown kind", err)
        self.assertIn("no JSON object", err)

    def test_model_override_applies_to_first_backend_only(self):
        seen = []

        def fake(b, m, s, p):
            seen.append(b["model"])
            return "{}"
        cfg = self.cfg(a={"kind": "ollama", "model": "m1"}, b={"kind": "ollama", "model": "m2"})
        with mock.patch.dict(llm.CALLERS, {"ollama": fake}):
            llm.llm_json(cfg, "s", "p", model="override")
        self.assertEqual(seen, ["override"])

    def test_ollama_and_openai_and_anthropic_shapes(self):
        def post(url, body, headers, timeout):
            if url.endswith("/api/chat"):
                return {"message": {"content": '{"via": "ollama"}'}}
            if url.endswith("/v1/chat/completions"):
                self.assertEqual(body["response_format"], {"type": "json_object"})
                return {"choices": [{"message": {"content": '{"via": "openai"}'}}]}
            self.assertEqual(headers["x-api-key"], "sekret")
            return {"content": [{"type": "text", "text": '{"via": "anthropic"}'}]}
        cfg = self.cfg(o={"kind": "ollama", "model": "m"}, p={"kind": "openai", "model": "m"},
                       a={"kind": "anthropic", "model": "m", "api_key_keychain": "svc"})
        with mock.patch.object(llm, "_post_json", post), mock.patch.object(llm, "_secret", lambda b: "sekret"):
            for name in ("o", "p", "a"):
                data, _, used = llm.llm_json(cfg, "s", "p", order=[name])
                self.assertEqual(data["via"], {"o": "ollama", "p": "openai", "a": "anthropic"}[name])

    def test_keychain_failure_is_a_model_error_not_a_crash(self):
        with mock.patch.object(llm.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 44, "", "not found")):
            with self.assertRaises(llm.ModelError):
                llm._secret({"api_key_keychain": "svc"})


class CardTests(unittest.TestCase):
    def test_heuristic_card_from_text(self):
        c = cardmod.build_card(IDEA, CFG, use_llm=False)
        self.assertEqual(c["source"], "heuristic")
        self.assertEqual(c["keywords"][0], "geofence")
        self.assertIn("location", c["capabilities"])
        self.assertTrue(c["needs_background"])      # "leaves"
        self.assertIn("location", c["sensitive_topics"])

    def test_model_output_is_cleaned_not_trusted(self):
        bad = {"job": "x" * 500, "keywords": ["geofence alert", 5, "", "a", "one two three four", "Geofence Alert"],
               "capabilities": ["location", "teleportation"], "needs_background": "yes",
               "sensitive_topics": ["health", "astrology"], "pricing_model": "pay-what-you-like"}
        with mock.patch.object(cardmod, "llm_json", return_value=(bad, None, "fake")):
            c = cardmod.build_card("track my sleep", CFG)
        self.assertEqual(c["source"], "model:fake")
        self.assertEqual(len(c["job"]), 200)
        self.assertEqual(c["keywords"], ["geofence alert"])
        self.assertIn("location", c["capabilities"])
        self.assertNotIn("teleportation", c["capabilities"])
        self.assertFalse(c["needs_background"])      # "yes" is not True
        self.assertIn("health", c["sensitive_topics"])   # also in the text ("sleep")
        self.assertNotIn("astrology", c["sensitive_topics"])
        self.assertEqual(c["pricing_model"], "unknown")

    def test_text_hits_cannot_be_removed_by_the_model(self):
        with mock.patch.object(cardmod, "llm_json", return_value=({"keywords": ["x y"], "capabilities": []}, None, "fake")):
            c = cardmod.build_card(IDEA, CFG)
        self.assertIn("location", c["capabilities"])

    def test_model_failure_falls_back_and_says_so(self):
        with mock.patch.object(cardmod, "llm_json", return_value=(None, "ollama: cannot reach", None)):
            c = cardmod.build_card(IDEA, CFG)
        self.assertEqual(c["source"], "heuristic")
        self.assertTrue(any("cannot reach" in n for n in c["notes"]))
        self.assertTrue(c["keywords"])

    def test_command_line_keywords_override(self):
        c = cardmod.build_card(IDEA, CFG, use_llm=False, keywords=["Fence Alert", "geofence"])
        self.assertEqual(c["keywords"], ["fence alert", "geofence"])


class AppStoreClient(unittest.TestCase):
    RAW = {"resultCount": 2, "results": [
        {"wrapperType": "software", "trackId": 7, "trackName": "A", "price": 2.99, "averageUserRating": 4.5,
         "userRatingCount": 10, "releaseDate": "2026-11-01T07:00:00Z", "primaryGenreName": "Utilities",
         "trackViewUrl": "https://x", "description": "d"},
        {"wrapperType": "track", "kind": "song", "trackId": 8, "trackName": "not an app"}]}

    def client(self, fetch, tmp, **kw):
        return appstore.Client(CFG, fetch=fetch, sleep=lambda s: self.slept.append(s),
                               clock=lambda: self.now[0], cache_dir=tmp, **kw)

    def setUp(self):
        self.slept, self.now = [], [100.0]

    def test_normalize_keeps_apps_only_and_tolerates_junk(self):
        with tempfile.TemporaryDirectory() as tmp:
            apps = self.client(lambda u: self.RAW, tmp).search("x", "us", "ios", 5)
        self.assertEqual([a["id"] for a in apps], [7])
        self.assertEqual(apps[0]["released"], "2026-11-01")
        self.assertIsNone(appstore.normalize({"trackId": None}))
        self.assertEqual(appstore.normalize({"trackId": 1, "price": "oops"})["price"], 0.0)

    def test_calls_are_spaced_and_cached(self):
        calls = []

        def fetch(u):
            calls.append(u)
            return self.RAW
        with tempfile.TemporaryDirectory() as tmp:
            c = self.client(fetch, tmp)
            c.search("one", "us", "ios", 5)
            self.now[0] += 1.0                      # only 1s later: must wait the rest of 3.2s
            c.search("two", "us", "ios", 5)
            c.search("one", "us", "ios", 5)         # cache hit: no call, no wait
        self.assertEqual(len(calls), 2)
        self.assertAlmostEqual(self.slept[0], 2.2, places=1)
        self.assertEqual(c.cache_hits, 1)

    def test_refresh_ignores_cache(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            self.client(lambda u: calls.append(u) or self.RAW, tmp).search("a", "us", "ios", 5)
            self.client(lambda u: calls.append(u) or self.RAW, tmp, refresh=True).search("a", "us", "ios", 5)
        self.assertEqual(len(calls), 2)

    def test_rate_limit_stops_the_scan_and_keeps_what_it_has(self):
        n = []

        def fetch(u):
            n.append(u)
            if len(n) == 2:
                raise appstore.ScanError("rate limited by Apple (HTTP 403); retry")
            return self.RAW
        card = {"keywords": ["a one", "b two", "c three"]}
        with tempfile.TemporaryDirectory() as tmp:
            scan = appstore.run_scan(card, CFG, self.client(fetch, tmp), AS_OF)
        self.assertEqual(len(n), 2)                  # third term never tried
        self.assertFalse(scan["complete"])
        self.assertEqual([a["id"] for a in scan["apps"]], [7])
        self.assertIsNotNone(scan["queries"][1]["error"])

    def test_unreadable_response_is_a_scan_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(appstore.ScanError):
                self.client(lambda u: {"nope": 1}, tmp).search("a", "us", "ios", 5)


def ctx(keywords=KW, scan=SCAN, as_of=AS_OF, idea=IDEA):
    return prepare(idea, CFG, use_llm=False, keywords=keywords, scan=scan, as_of=as_of)


class Scoring(unittest.TestCase):
    def test_relevance_filters_games_and_unrelated(self):
        names = {a["name"] for a in ctx()["relevant"]}
        self.assertIn("FenceWatch Pro", names)
        self.assertNotIn("Chess Clock Plus", names)
        self.assertNotIn("Fence Quest", names)       # Games genre is excluded

    def test_exact_match_mode_is_stricter(self):
        strict = json.loads(json.dumps(CFG))
        strict["scan"]["match"] = "exact"
        names = {a["name"] for a in rubric.relevant_apps(SCAN, {"keywords": KW}, strict)}
        self.assertNotIn("GeoAlert Family", names)      # says "geofence and receive an alert", not the phrase
        loose = {a["name"] for a in rubric.relevant_apps(SCAN, {"keywords": KW}, CFG)}
        self.assertIn("GeoAlert Family", loose)

    def test_open_space_counts_paid_and_penalizes_new_entrants(self):
        r = ctx()["rows"]["open_space"]
        # 4 relevant paid -> band 1; 2 released within 60 days, below the penalty threshold of 3
        self.assertEqual(r["score"], 1)
        self.assertIn("4 relevant paid", r["reason"])
        scan = json.loads(json.dumps(SCAN))
        scan["apps"][1]["released"] = "2026-11-10"    # third new entrant
        self.assertEqual(ctx(scan=scan)["rows"]["open_space"]["score"], 0)

    def test_new_entrants_read_the_injected_clock(self):
        later = ctx(as_of=date(2027, 6, 1))["rows"]["open_space"]
        self.assertIn("0 released", later["reason"])
        self.assertEqual(rubric.days_since("2026-11-27T07:00:00Z", AS_OF), 0)
        self.assertIsNone(rubric.days_since("garbage", AS_OF))

    def test_pricing_fit_needs_rated_one_time_anchors(self):
        r = ctx()["rows"]["pricing_fit"]
        self.assertEqual(r["score"], 3)               # three paid anchors with 5+ ratings (Zone Notify has 3)
        self.assertIn("in-app subscriptions", r["reason"])

    def test_pricing_all_free_market_scores_zero(self):
        scan = json.loads(json.dumps(SCAN))
        scan["apps"] = [{**a, "price": 0.0, "id": 100 + i} for i, a in enumerate(scan["apps"][:4] * 2)]
        self.assertEqual(ctx(scan=scan)["rows"]["pricing_fit"]["score"], 0)

    def test_free_competitor_gate_fails_on_a_beloved_free_app(self):
        g = ctx()["gates"]["free_competitor"]
        self.assertIs(g["value"], False)
        self.assertIn("Family Locator Free", g["evidence"][0])
        scan = json.loads(json.dumps(SCAN))
        scan["apps"] = [a for a in scan["apps"] if a["name"] != "Family Locator Free"]
        self.assertIs(ctx(scan=scan)["gates"]["free_competitor"]["value"], True)

    def test_no_relevant_apps_is_unknown_not_open(self):
        c = ctx(keywords=["underwater basket weaving", "kelp"])
        self.assertIsNone(c["rows"]["open_space"]["score"])
        self.assertEqual(c["rows"]["open_space"]["source"], "missing")

    def test_incomplete_scan_with_no_paid_apps_is_unknown(self):
        scan = {"apps": [{**SCAN["apps"][4]}], "complete": False, "queries": []}
        self.assertIsNone(ctx(scan=scan)["rows"]["open_space"]["score"])

    def test_sensor_privacy_and_chat_gate_suggestions(self):
        c = ctx()
        self.assertEqual(c["rows"]["sensor"]["score"], 2)      # location + background
        self.assertEqual(c["rows"]["privacy"]["score"], 2)     # location topic
        self.assertIs(c["gates"]["chat_test"]["value"], True)
        plain = ctx(idea="a calculator for lumber prices", keywords=["lumber price"])
        self.assertIs(plain["gates"]["chat_test"]["value"], False)
        self.assertEqual(plain["rows"]["sensor"]["score"], 0)

    def test_no_row_is_zero_by_default(self):
        c = ctx()
        for k in ("repeat_use", "typical_user", "build_risk", "leverage"):
            self.assertIsNone(c["rows"][k]["score"])


class Decision(unittest.TestCase):
    def full(self, scores, gates=None, **extra):
        human = {"scores": {k: (v, "") for k, v in scores.items()},
                 "gates": {k: (v, "") for k, v in (gates or {}).items()}, **extra}
        return finalize(ctx(), CFG, human)

    def test_max_score_matches_the_sheet(self):
        self.assertEqual(max_score(CFG), 48)

    def test_shed_calibration_row_scores_12_and_parks(self):
        rows = {k: {"key": k, "label": k, "weight": CFG["rubric"]["rows"][k]["weight"], "score": s,
                    "source": "human", "reason": "", "evidence": []}
                for k, s in dict(sensor=0, repeat_use=1, privacy=0, pricing_fit=1, open_space=1,
                                 typical_user=1, build_risk=1, leverage=2).items()}
        gates = {k: {"value": True} for k in CFG["rubric"]["gates"]}
        res = rubric.decide(rows, gates, CFG)
        self.assertEqual(res["known"], 12)
        self.assertEqual(res["decision"], "Park")

    def test_failed_gate_parks_whatever_the_score(self):
        out = self.full(dict(repeat_use=3, typical_user=2, build_risk=3, leverage=3, sensor=3, privacy=3, pricing_fit=3, open_space=3),
                        gates={"paying_audience": True})
        self.assertEqual(out["result"]["decision"], "Park (failed gate)")   # free_competitor fails in the fixture

    def test_open_rows_give_a_range_and_incomplete(self):
        out = ctx()
        res = finalize(out, CFG, {"gates": {"free_competitor": (True, "override"), "paying_audience": (True, "x")}})["result"]
        self.assertEqual(res["decision"], "Incomplete")
        self.assertLess(res["low"], res["high"])
        self.assertEqual(len(res["missing_rows"]), 4)

    def test_decision_is_settled_when_open_rows_cannot_change_it(self):
        # best case with the four open rows at 3: known + 3*(3+2+1+1)
        res = finalize(ctx(), CFG, {"scores": {"repeat_use": (0, ""), "typical_user": (0, "")},
                                    "gates": {"free_competitor": (True, ""), "paying_audience": (True, "")}})["result"]
        self.assertEqual(res["decision"], "Park")
        self.assertIn("settled whatever", res["why"])

    def test_full_score_builds(self):
        out = self.full(dict(repeat_use=3, typical_user=2, build_risk=3, leverage=3, sensor=3, privacy=3,
                             pricing_fit=3, open_space=3),
                        gates={"free_competitor": True, "paying_audience": True})
        self.assertEqual(out["result"]["known"], 3*3 + 3*3 + 3*2 + 3*2 + 3*2 + 2*2 + 3 + 3)
        self.assertEqual(out["result"]["decision"], "Build")

    def test_typical_user_three_needs_outsiders(self):
        out = self.full(dict(typical_user=3))
        self.assertEqual(out["rows"]["typical_user"]["score"], 2)
        self.assertIn("capped at 2", out["rows"]["typical_user"]["reason"])
        out = self.full(dict(typical_user=3), outsiders=3)
        self.assertEqual(out["rows"]["typical_user"]["score"], 3)

    def test_bad_input_is_a_config_error(self):
        with self.assertRaises(ConfigError):
            finalize(ctx(), CFG, {"scores": {"nope": (1, "")}})
        with self.assertRaises(ConfigError):
            finalize(ctx(), CFG, {"scores": {"repeat_use": (4, "")}})
        with self.assertRaises(ConfigError):
            finalize(ctx(), CFG, {"gates": {"nope": (True, "")}})

    def test_human_values_override_auto_ones(self):
        out = self.full(dict(open_space=3))
        self.assertEqual(out["rows"]["open_space"]["score"], 3)
        self.assertEqual(out["rows"]["open_space"]["source"], "human")


class ConfigTests(unittest.TestCase):
    def test_missing_section_and_bad_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.toml"
            p.write_text("[models]\n")
            with self.assertRaises(ConfigError):
                load_config(p)
            text = (ROOT / "config.toml").read_text().replace('order = ["ollama"]', 'order = ["nope"]')
            p.write_text(text)
            with self.assertRaises(ConfigError):
                load_config(p)
            with self.assertRaises(ConfigError):
                load_config(Path(tmp) / "absent.toml")


if __name__ == "__main__":
    unittest.main()


class MacRow(unittest.TestCase):
    """On a Mac-only scan the sensor row becomes 'Desktop context need'; weight, max and bands stay."""

    def setUp(self):
        from ideascan_core import load_config
        from ideascan_core.card import build_card
        self.cfg = load_config(Path(__file__).resolve().parent.parent / "config.toml")
        self.build = lambda idea: build_card(idea, self.cfg, use_llm=False)

    def test_mac_only_scores_desktop_needs_not_sensors(self):
        from ideascan_core.rubric import auto_rows
        card = self.build("A menu bar app that watches my downloads folder and files PDFs automatically")
        rows, gates, _ = auto_rows(card, {"platforms": ["mac"], "apps": [], "queries": []}, self.cfg, date(2026, 11, 27))
        r = rows["sensor"]
        self.assertEqual(r["label"], "Desktop context need")
        self.assertEqual(r["weight"], self.cfg["rubric"]["rows"]["sensor"]["weight"])
        self.assertEqual(r["score"], 3)                     # files + always_running + background, capped at 3
        self.assertIn("always_running", card["desktop_needs"])
        self.assertTrue(gates["chat_test"]["value"])
        self.assertIn("desktop access", gates["chat_test"]["reason"])

    def test_sensor_idea_on_mac_does_not_score_sensors(self):
        from ideascan_core.rubric import auto_rows
        card = self.build("Tell me when someone leaves a geofence")   # location: an iPhone idea
        mac, _, _ = auto_rows(card, {"platforms": ["mac"], "apps": [], "queries": []}, self.cfg, date(2026, 11, 27))
        ios, _, _ = auto_rows(card, {"platform": "ios", "apps": [], "queries": []}, self.cfg, date(2026, 11, 27))
        self.assertEqual(ios["sensor"]["label"], "Sensor or context need")
        self.assertGreater(ios["sensor"]["score"], 0)
        self.assertEqual(mac["sensor"]["label"], "Desktop context need")
        self.assertNotIn("location", mac["sensor"]["reason"])

    def test_mixed_scan_keeps_ios_row_but_chat_counts_desktop(self):
        from ideascan_core.rubric import auto_rows
        card = self.build("A menu bar app for my notes")
        rows, gates, _ = auto_rows(card, {"platforms": ["ios", "mac"], "apps": [], "queries": []}, self.cfg,
                                   date(2026, 11, 27))
        self.assertEqual(rows["sensor"]["label"], "Sensor or context need")
        self.assertTrue(gates["chat_test"]["value"])

    def test_human_override_keeps_mac_label(self):
        from ideascan_core.rubric import apply_human, auto_rows
        card = self.build("A menu bar app")
        rows, gates, _ = auto_rows(card, {"platforms": ["mac"], "apps": [], "queries": []}, self.cfg, date(2026, 11, 27))
        apply_human(rows, gates, {"scores": {"sensor": (1, "only the menu bar")}}, self.cfg)
        self.assertEqual(rows["sensor"]["label"], "Desktop context need")
        self.assertEqual(rows["sensor"]["score"], 1)

    def test_mac_rows_may_not_change_weight(self):
        import copy
        from ideascan_core.config import ConfigError
        cfg = copy.deepcopy(self.cfg)
        cfg["rubric"]["mac_rows"]["sensor"]["weight"] = 1
        import tomllib, tempfile
        # round-trip through load_config's checks
        from ideascan_core import config as c
        with mock.patch.object(c.tomllib, "load", lambda f: cfg):
            with tempfile.NamedTemporaryFile(suffix=".toml") as t:
                with self.assertRaises(ConfigError):
                    c.load_config(Path(t.name))


class ModelClaims(unittest.TestCase):
    """Claims only the model makes are shown but not scored, unless [models] model_claims_score."""

    URL_IDEA = "Take a job listing URL and say how likely it is to be real"
    OVERCLAIM = {"keywords": ["job scam", "fake job"], "capabilities": ["camera", "location", "motion"],
                 "desktop_needs": ["files", "always_running"], "sensitive_topics": ["location", "identity"],
                 "needs_background": True, "needs_persistent_data": True}   # what AFM returned, roughly

    def _rows(self, cfg, platforms):
        with mock.patch.object(cardmod, "llm_json", return_value=(dict(self.OVERCLAIM), None, "fake")):
            card = cardmod.build_card(self.URL_IDEA, cfg)
        rows, gates, _ = rubric.auto_rows(card, {"platforms": platforms, "apps": [], "queries": []}, cfg,
                                          date(2026, 11, 27))
        return card, rows, gates

    def test_model_only_claims_score_nothing_and_fail_chat_test(self):
        for platforms in (["ios"], ["mac"], ["ios", "mac"]):
            card, rows, gates = self._rows(CFG, platforms)
            self.assertEqual(card["capabilities"]["camera"], ["(model)"])      # still shown on the card
            self.assertTrue(card["model_only"]["needs_background"])
            self.assertEqual(rows["sensor"]["score"], 0, platforms)
            self.assertEqual(rows["privacy"]["score"], 0, platforms)
            self.assertIn("not counted", rows["sensor"]["reason"])
            self.assertFalse(gates["chat_test"]["value"], platforms)
            self.assertIn("model suggested", gates["chat_test"]["reason"])

    def test_text_backed_claims_still_count_alongside_model_ones(self):
        with mock.patch.object(cardmod, "llm_json", return_value=(dict(self.OVERCLAIM), None, "fake")):
            card = cardmod.build_card("Alert me when my kid leaves the school geofence", CFG)
        rows, gates, _ = rubric.auto_rows(card, {"platform": "ios", "apps": [], "queries": []}, CFG, date(2026, 11, 27))
        self.assertEqual(rows["sensor"]["score"], 2)          # location (text) + background (text: "leaves", "alert")
        self.assertIn("camera", rows["sensor"]["reason"])     # mentioned as unconfirmed
        self.assertTrue(gates["chat_test"]["value"])
        self.assertFalse(card["model_only"].get("needs_background", False))

    def test_switch_restores_old_behaviour(self):
        import copy
        cfg = copy.deepcopy(CFG)
        cfg["models"]["model_claims_score"] = True
        _, rows, gates = self._rows(cfg, ["ios"])
        self.assertEqual(rows["sensor"]["score"], 3)
        self.assertTrue(gates["chat_test"]["value"])

    def test_prompt_asks_for_short_phrases(self):
        self.assertIn("one or two words", cardmod.CARD_SYSTEM)


class SailboatIdea(unittest.TestCase):
    """Reported 2026-11-27: the text vocabulary missed camera, gyro and the watch, so with model-only
    claims not scored the sensor row came out 0. These words must count from the text alone."""

    IDEA = ("I want to mount my iphone on the mast of my sailboat, and compenste for rolling , watchout for any "
            "nav lights and warn me via my iWatch of any ROW issues")

    def test_text_alone_finds_camera_motion_watch_and_background(self):
        c = cardmod.build_card(self.IDEA, CFG, use_llm=False)
        self.assertEqual(set(c["capabilities"]), {"camera", "motion", "wearable"})
        self.assertTrue(c["needs_background"])                        # "warn"
        rows, gates, _ = rubric.auto_rows(c, {"platform": "ios", "apps": [], "queries": []}, CFG, date(2026, 11, 27))
        self.assertEqual(rows["sensor"]["score"], 3)
        self.assertTrue(gates["chat_test"]["value"])

    def test_watch_out_is_not_a_wearable(self):
        c = cardmod.build_card("watch out for cars when I cross the road", CFG, use_llm=False)
        self.assertNotIn("wearable", c["capabilities"])


class OffPageData(unittest.TestCase):
    """Reading what a chat assistant would not see counts toward the Chat test, from the text only."""

    def _gate(self, idea, model=None):
        if model is not None:
            with mock.patch.object(cardmod, "llm_json", return_value=(model, None, "fake")):
                c = cardmod.build_card(idea, CFG)
        else:
            c = cardmod.build_card(idea, CFG, use_llm=False)
        _, gates, _ = rubric.auto_rows(c, {"platforms": ["mac"], "apps": [], "queries": []}, CFG, date(2026, 11, 27))
        return c, gates["chat_test"]

    def test_hidden_markup_and_employer_site_pass_the_chat_test(self):
        c, g = self._gate("Take a job listing URL; it reads the hidden schema.org JobPosting data and the "
                          "employer's own careers site, which a chat assistant does not check")
        self.assertEqual(c["offpage_data"], ["schema.org", "jobposting", "careers site"])
        self.assertTrue(g["value"])
        self.assertIn("data a chat assistant does not see", g["reason"])

    def test_plain_idea_still_fails(self):
        _, g = self._gate("Take a job listing URL and say how likely it is to be real")
        self.assertFalse(g["value"])

    def test_model_cannot_add_offpage_data(self):
        c, g = self._gate("Take a job listing URL and say how likely it is to be real",
                          model={"keywords": ["job scam"], "offpage_data": ["whois"]})
        self.assertEqual(c["offpage_data"], [])
        self.assertFalse(g["value"])


class AppReview(unittest.TestCase):
    """The model names App Review rules from a short list; they are cleaned, reported, never scored."""

    def _card(self, idea, rules):
        with mock.patch.object(cardmod, "llm_json", return_value=({"keywords": ["x y"], "review_rules": rules},
                                                                   None, "fake")) as m:
            c = cardmod.build_card(idea, CFG)
        return c, m.call_args

    def test_rule_file_loads(self):
        rules = CFG["review"]["rules"]
        self.assertEqual(CFG["review"]["updated"], "2026-10-16")
        self.assertIn("2.5.14", rules)
        self.assertEqual(rules["4.2"]["kind"], "never")
        self.assertTrue(all(r["kind"] == "never" or r.get("condition") for r in rules.values()))

    def test_prompt_lists_the_rules_and_unknown_ids_are_dropped(self):
        c, call = self._card("a prank call app", ["1.1.6", "9.9.9", 4, "1.1.6", " 2.5.14 "])
        self.assertIn("1.1.6: Prank or anonymous calls", call.args[2])
        self.assertEqual(c["review_rules"], ["1.1.6", "2.5.14"])

    def test_report_shows_rules_and_leaves_the_decision_alone(self):
        from ideascan_core.report import render
        idea = "A geofence alert for parents when a kid leaves school"
        scan = {"platform": "ios", "apps": [], "queries": []}
        base, _ = self._card(idea, [])
        flagged, _ = self._card(idea, ["5.1.5", "5.5", "1.1.6"])
        outs = [finalize(prepare(idea, CFG, card=c, scan=scan, as_of=date(2026, 11, 27)), CFG) for c in (base, flagged)]
        self.assertEqual(outs[0]["result"], outs[1]["result"])
        self.assertEqual({k: r["score"] for k, r in outs[0]["rows"].items()},
                         {k: r["score"] for k, r in outs[1]["rows"].items()})
        text = render(outs[1], CFG)
        self.assertIn("APP REVIEW (guidelines updated 2026-10-16", text)
        self.assertIn("NEVER", text)
        self.assertIn("ALLOWED IF  5.1.5", text)
        self.assertIn("(your text)", text)        # location is in the idea text: backstop
        self.assertIn("if: notice and consent first", text)
        self.assertLess(text.index("1.1.6"), text.index("5.1.5"))     # never-allowed listed first
        self.assertIn("5.1.5", render(outs[0], CFG))  # the backstop lists it even when the model names nothing

    def test_mac_only_rule_hidden_on_an_ios_scan(self):
        from ideascan_core.report import review_lines
        c, _ = self._card("a mac app", ["2.4.5"])
        self.assertIn("no rule flagged", "\n".join(review_lines(c, {"platform": "ios"}, CFG)))
        self.assertIn("2.4.5", "\n".join(review_lines(c, {"platforms": ["mac"]}, CFG)))

    def test_heuristic_card_uses_the_text_backstop_only(self):
        from ideascan_core.report import review_lines
        c = cardmod.build_card("a prank call app", CFG, use_llm=False)
        self.assertIn("full check needs the model", "\n".join(review_lines(c, {"platform": "ios"}, CFG)))
        c = cardmod.build_card("record video of the backyard with the camera", CFG, use_llm=False)
        text = "\n".join(review_lines(c, {"platform": "ios"}, CFG))
        self.assertIn("2.5.14", text)
        self.assertIn("model did not run", text)

    def test_sailboat_gets_camera_and_background_rules_from_its_text(self):
        from ideascan_core.report import review_hits
        idea = ("I want to mount my iphone on the mast of my sailboat, and compensate for rolling, watch out for "
                "any nav lights with the camera and warn me via my iWatch of any ROW issues")
        c, _ = self._card(idea, [])                         # what inkling returned: nothing
        got = {r["id"]: src for r, src in review_hits(c, {"platform": "ios"}, CFG)}
        self.assertEqual(got.get("2.5.14"), "your text")
        self.assertEqual(got.get("2.5.4"), "your text")

    def test_model_only_claims_do_not_trigger_the_backstop(self):
        from ideascan_core.report import review_hits
        with mock.patch.object(cardmod, "llm_json", return_value=(
                {"keywords": ["x y"], "capabilities": ["camera"], "review_rules": []}, None, "fake")):
            c = cardmod.build_card("check a job listing URL", CFG)
        self.assertNotIn("2.5.14", [r["id"] for r, _ in review_hits(c, {"platform": "ios"}, CFG)])

    def test_trigger_names_must_exist_in_the_vocabulary(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text((root / "config.toml").read_text())          # rules_file = "review_rules.toml"
            rules = Path(tmp) / "review_rules.toml"
            rules.write_text('[[rules]]\nid = "x"\nkind = "never"\nsummary = "x"\ncapabilities = ["camera"]\n')
            self.assertIn("x", load_config(cfg_path)["review"]["rules"])        # a known name loads
            rules.write_text('[[rules]]\nid = "x"\nkind = "never"\nsummary = "x"\ncapabilities = ["telepathy"]\n')
            with self.assertRaises(ConfigError) as e:
                load_config(cfg_path)
            self.assertIn("telepathy", str(e.exception))

    def test_bad_rule_file_is_refused(self):
        from ideascan_core.config import load_review_rules
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "r.toml"
            f.write_text('[[rules]]\nid = "1"\nkind = "conditional"\nsummary = "x"\n')
            with self.assertRaises(ConfigError):
                load_review_rules(f)
            f.write_text('[[rules]]\nid = "1"\nkind = "never"\nsummary = "x"\n[[rules]]\nid = "1"\nkind = "never"\nsummary = "y"\n')
            with self.assertRaises(ConfigError):
                load_review_rules(f)
