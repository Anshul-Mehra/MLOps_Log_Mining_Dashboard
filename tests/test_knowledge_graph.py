"""Tests for correlation rules, scenario data, rendering and the local server.

Run from the project root (standard library only):

    python -m unittest discover -s tests -v
"""

import json
from pathlib import Path
import sys
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dashboard import render_dashboard  # noqa: E402
import blast_radius  # noqa: E402
from health import health_scopes, service_health  # noqa: E402
from log_mining.rule_based.correlation_rules import (  # noqa: E402
    build_graph, field, filter_graph, layout_groups, load_events, parse_events, traverse)
from server import DashboardServer  # noqa: E402

DATA = ROOT / "dataset"
LOG_FILES = sorted(p for p in DATA.rglob("*") if p.suffix in {".json", ".ndjson"})
CATALOG = json.loads((ROOT / "schemas" / "event_catalog.json").read_text())["events"]


def graph_of(name):
    path = next(p for p in LOG_FILES if p.name == name)
    return build_graph(*load_events(path))


def edges_by_id(graph):
    """{(source event_id, target event_id): rule} for readable assertions."""
    ids = {node["key"]: node["label"] for node in graph["nodes"]}
    return {(ids[e["source"]], ids[e["target"]]): e["rule"] for e in graph["edges"]}


class ScenarioData(unittest.TestCase):
    def test_every_file_loads_within_limits(self):
        self.assertGreaterEqual(len(LOG_FILES), 12)
        for path in LOG_FILES:
            with self.subTest(file=path.name):
                events, raw = load_events(path)
                self.assertTrue(1 <= len(events) <= 500)

    def test_events_match_the_catalog(self):
        types = {"string": str, "int": int, "number": (int, float)}
        for path in LOG_FILES:
            for raw in load_events(path)[1]:
                event_type = field(raw, "event_type", "event")
                with self.subTest(file=path.name, event=field(raw, "event_id", "id"), type=event_type):
                    self.assertIn(event_type, CATALOG)
                    attributes = raw.get("attributes") or {}
                    for name, kind in CATALOG[event_type]["required"].items():
                        self.assertIn(name, attributes)
                        self.assertIsInstance(attributes[name], types[kind])
                        self.assertNotIsInstance(attributes[name], bool)

    def test_scenarios_cover_every_catalog_event_type(self):
        seen = {field(raw, "event_type", "event") for path in LOG_FILES for raw in load_events(path)[1]}
        self.assertEqual(set(CATALOG) - seen, set())

    def test_scenarios_exercise_every_rule(self):
        rules = {edge["rule"] for path in LOG_FILES for edge in build_graph(*load_events(path))["edges"]}
        self.assertEqual(rules, {"cause", "parent", "parentSpan", "span", "trace", "run"})


class CorrelationRules(unittest.TestCase):
    def test_cross_run_cause_fans_out(self):
        edges = edges_by_id(graph_of("batch_ingest_registry_outage_2026-11-20.json"))
        self.assertEqual(edges[("evt-reg-004", "evt-reg-005")], "cause")   # training artifact upload
        self.assertEqual(edges[("evt-reg-004", "evt-reg-008")], "cause")   # separate deployment

    def test_one_disk_warning_causes_two_run_failures(self):
        edges = edges_by_id(graph_of("batch_ingest_disk_pressure_2026-11-22.json"))
        caused = {target for (source, target), rule in edges.items() if source == "evt-dsk-006" and rule == "cause"}
        self.assertEqual(len(caused), 2)

    def test_training_hands_off_to_deployment(self):
        graph = graph_of("batch_ingest_end_to_end_release_2026-11-21.json")
        by_type = {node["event_type"]: node["label"] for node in graph["nodes"]}
        self.assertEqual(edges_by_id(graph)[(by_type["run_completed"], by_type["model_registered"])], "parent")
        groups = layout_groups(graph)
        self.assertEqual(sorted(len(group) for group in groups), [1, 19])   # health check + one pipeline

    def test_retry_is_linked_to_the_failed_attempt(self):
        graph = graph_of("stream_ingest_oom_retry_recovery_2026-11-22.ndjson")
        oom = next(n for n in graph["nodes"] if n["event_type"] == "cuda_oom")
        retry_done = next(n for n in graph["nodes"] if n["event_type"] == "run_completed")
        self.assertIn(oom["key"], traverse(graph, retry_done["key"], "upstream"))

    def test_parent_and_parent_span_on_one_pair_merge_evidence(self):
        graph = graph_of("batch_ingest_training_and_deploy_2026-11-17.json")
        edge = next(e for e in graph["edges"] if e["key"] == "0-1")
        self.assertEqual(edge["rule"], "parent")
        self.assertEqual([item["rule"] for item in edge["evidence"]], ["parent", "parentSpan"])

    def test_edge_cases(self):
        graph = graph_of("batch_ingest_schema_edge_cases_2026-11-24.json")
        edges = edges_by_id(graph)
        unresolved = {(item["field"], item["reference"]) for item in graph["unresolved_references"]}
        self.assertEqual(unresolved, {
            ("caused_by_event_id", "evt-from-previous-batch"),   # outside the batch
            ("caused_by_event_id", "evt-edge-dup"),              # ambiguous duplicate id
            ("caused_by_event_id", "evt-edge-013"),              # self reference
            ("parent_span_id", "features-request"),              # span never seen in trace
        })
        self.assertEqual(edges[("evt-edge-001", "evt-edge-002")], "parent")     # legacy top-level ref
        self.assertEqual(edges[("evt-edge-002", "evt-edge-003")], "parent")     # field aliases
        self.assertEqual(edges[("evt-edge-003", "evt-edge-004")], "trace")      # +05:30 sorts by real time
        self.assertEqual(edges[("evt-edge-005", "evt-edge-006")], "cause")      # attributes beat top-level
        self.assertEqual(edges[("9001", "evt-edge-008")], "parent")             # numeric ids
        self.assertEqual(edges[("evt-edge-019", "evt-edge-020")], "run")        # timestamp tie keeps file order
        self.assertFalse([k for k in edges if k[1] == "evt-edge-016"])          # span without trace stays unlinked
        labels = [node["label"] for node in graph["nodes"]]
        self.assertIn("Event 18", labels)                                       # no event_id
        levels = {node["label"]: node for node in graph["nodes"]}
        self.assertEqual(levels["evt-edge-021"]["status"], "failure")           # no level, failure by type

    def test_filter_keeps_edges_between_kept_events(self):
        graph = graph_of("batch_ingest_registry_outage_2026-11-20.json")
        kept = filter_graph(graph, service="model-registry")
        self.assertEqual(len(kept["nodes"]), 3)
        self.assertEqual(len(kept["edges"]), 1)
        with self.assertRaises(ValueError):
            filter_graph(graph, start="2026-11-21T00:00:00Z", end="2026-11-20T00:00:00Z")

    def test_input_validation(self):
        for text, message in (("", "no events"), ("[1,", "malformed"), ('{"timestamp": "2026-11-20T10:00:00"}', "timezone"),
                              ('{"x": NaN}', "Line 1")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                parse_events(text)


class PlatformHealth(unittest.TestCase):
    @staticmethod
    def graph(*rows):
        events = [{"event_id": name, "timestamp": f"2026-11-20T10:00:0{index}Z", "service": service, "host": "h",
                   "event_type": kind, "attributes": {"caused_by_event_id": cause} if cause else {}}
                  for index, (name, service, kind, cause) in enumerate(rows)]
        return build_graph(*parse_events(json.dumps(events)))

    def test_counts_add_up_and_blast_radius_follows_causes(self):
        first = self.graph(("a", "feature-store", "feature_lookup_timeout", None),
                           ("b", "trainer", "training_started", None),
                           ("c", "trainer", "training_failed", "a"))
        second = self.graph(("a", "serving", "canary_started", None))
        rows = {row["service"]: row for row in service_health([first, second])}
        self.assertEqual(list(rows), ["feature-store", "trainer", "serving"])
        self.assertEqual(rows["feature-store"]["status"], "Failing")
        self.assertEqual(rows["feature-store"]["impacted"], ["trainer"])
        self.assertEqual(rows["trainer"]["status"], "Degraded")
        self.assertEqual(rows["trainer"]["failure_rate"], 0.5)
        self.assertEqual(rows["trainer"]["impacted"], [])
        self.assertEqual(rows["serving"]["status"], "Healthy")

    def test_time_order_alone_is_not_blast_radius(self):
        events = [{"timestamp": f"2026-11-20T10:00:0{i}Z", "service": service, "host": "h",
                   "event_type": "step_failed", "trace_id": "t"} for i, service in enumerate(("a", "b"))]
        rows = service_health([build_graph(*parse_events(json.dumps(events)))])
        self.assertEqual([row["impacted"] for row in rows], [[], []])


class HealthScopes(unittest.TestCase):
    @staticmethod
    def two_folders():
        return {"streaming": [graph_of("stream_ingest_serving_canary_rollback_2026-11-18.ndjson")],
                "batch": [graph_of("batch_ingest_registry_outage_2026-11-20.json")]}

    def test_all_batch_and_streaming_scopes(self):
        scopes = health_scopes(self.two_folders())
        self.assertEqual([s["scope"] for s in scopes], ["all", "batch", "streaming"])
        self.assertEqual([s["files"] for s in scopes], [2, 1, 1])
        events = [sum(row["events"] for row in s["rows"]) for s in scopes]
        self.assertEqual(events[0], events[1] + events[2])

    def test_one_folder_offers_only_all(self):
        self.assertEqual([s["scope"] for s in health_scopes({"logs": [graph_of("batch_ingest_registry_outage_2026-11-20.json")]})], ["all"])

    def test_impact_counts_match_blast_radius(self):
        rows = {row["service"]: row for row in health_scopes(self.two_folders())[1]["rows"]}
        registry = rows["model-registry"]
        self.assertEqual(sorted(registry["impact_counts"]), registry["impacted"])
        self.assertEqual(registry["impact_counts"], {"orchestrator": 2, "serving": 1, "trainer": 1})

    def test_dashboard_has_selector_and_one_grid_per_scope(self):
        scopes = health_scopes(self.two_folders())
        server = {"samples": [], "current": None, "query": "", "overview": {"files": [], "errors": [], "health": scopes}}
        page = render_dashboard(graph_of("batch_ingest_registry_outage_2026-11-20.json"), "x.json", server=server)
        self.assertEqual(page.count('class="health-scope" data-scope='), 3)
        self.assertEqual(page.count('class="health-scope" data-scope="all">'), 1)   # All is shown first
        self.assertEqual(page.count('class="health-scope" data-scope="batch" hidden>'), 1)
        self.assertEqual(page.count("data-scope-button="), 3)
        self.assertEqual(page.count('<table class="health-table">'), 3)

    @unittest.skipUnless(blast_radius.available(), "PyVis is not installed")
    def test_blast_radius_frame_and_data(self):
        graph = blast_radius.blast_graph(health_scopes(self.two_folders()))
        self.assertIn('sandbox="allow-scripts"', graph["frame"])
        self.assertNotIn("<", graph["data"])
        data = json.loads(graph["data"])
        self.assertEqual(set(data), {"all", "batch", "streaming"})
        self.assertIn("model-registry", {node["id"] for node in data["batch"]["nodes"]})
        self.assertTrue(data["batch"]["edges"])


class Rendering(unittest.TestCase):
    def test_static_dashboard_is_self_contained(self):
        graph = graph_of("stream_ingest_platform_day_2026-11-25.ndjson")
        page = render_dashboard(graph, "day.ndjson")
        self.assertNotIn("{{", page)
        self.assertNotIn('id="import-dialog"', page)
        self.assertEqual(page.count('class="graph-node '), len(graph["nodes"]))
        self.assertNotIn('src="http', page)

    def test_hostile_text_is_escaped(self):
        events = parse_events(json.dumps({"timestamp": "2026-11-20T10:00:00Z", "service": "<script>x</script>",
                                          "host": "h", "event_type": "e", "message": "</script><b>"}))
        page = render_dashboard(build_graph(*events), "<b>name</b>")
        self.assertNotIn("<script>x</script>", page)
        self.assertNotIn("<b>name</b>", page)


class LocalServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = DashboardServer(("127.0.0.1", 0), DATA, quiet=True)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path):
        with urlopen(self.base + path) as response:
            return response.status, response.read().decode()

    def post(self, body):
        request = Request(self.base + "/api/upload", data=body.encode(), method="POST",
                          headers={"Content-Type": "text/plain", "X-Filename": "mine.ndjson"})
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_root_serves_the_default_dashboard_with_import(self):
        status, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn('id="import-dialog"', page)
        self.assertIn("batch_ingest_training_and_deploy_2026-11-17.json", page)

    def test_every_bundled_sample_opens(self):
        for key in self.httpd.samples:
            with self.subTest(sample=key):
                self.assertEqual(self.get("/?sample=" + key)[0], 200)

    def test_upload_round_trip(self):
        text = (DATA / "streaming" / "stream_ingest_serving_canary_rollback_2026-11-18.ndjson").read_text()
        status, result = self.post(text)
        self.assertEqual(status, 200)
        status, page = self.get(result["url"])
        self.assertIn("mine.ndjson", page)
        status, graph = self.get("/graph.json?" + result["url"].split("?")[1])
        self.assertEqual(len(json.loads(graph)["nodes"]), 10)

    def test_bad_upload_and_unknown_sample(self):
        status, result = self.post("not json")
        self.assertEqual(status, 400)
        self.assertIn("invalid JSON", result["error"])
        with self.assertRaises(HTTPError) as caught:
            self.get("/?sample=../../README.md")
        self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
