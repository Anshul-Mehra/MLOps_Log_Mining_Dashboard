"""Platform health: cumulative per-service figures across many stitched graphs.

Each log file is stitched on its own (event ids are only unique within a
file) and the results are added together here.

  Failures           events of the service classified as "failure"
  Failure rate       failures / all events of the service
  Impacted services  OTHER services with a failure reached from this service's
                     failures by following logged-cause links downstream.
                     Parent and time-order links are ignored: they do not say
                     that one failure caused another.
  Blast radius       number of impacted services
  Status             Failing  - failure rate above FAILING_RATE
                     Degraded - at least one failure
                     Healthy  - no failures
  Depends on         declared in assets/service_dependencies.json, not inferred

The Platform Health view can show All files, only Batch or only Streaming; see health_scopes().
  Impact counts      per impacted service, how many of its failure events were reached (blast radius graph).
"""

from collections import defaultdict
from importlib import resources
import json

from log_mining.rule_based.correlation_rules import _reachable

FAILING_RATE = 0.5
SEVERITY = {"Failing": 0, "Degraded": 1, "Healthy": 2}


def load_dependencies():
    path = resources.files("assets").joinpath("service_dependencies.json")
    return json.loads(path.read_text(encoding="utf-8"))


def service_health(graphs, dependencies=None):
    """One row per service seen in any graph, worst first."""
    dependencies = load_dependencies() if dependencies is None else dependencies
    events = defaultdict(int)
    failures = defaultdict(list)  # service -> [(time_ms, event_type)]
    impacted = defaultdict(set)
    reached = defaultdict(set)  # (service, other service) -> {(graph number, event key)}

    for number, graph in enumerate(graphs):
        by_key = {node["key"]: node for node in graph["nodes"]}
        caused = {key: [] for key in by_key}
        for edge in graph["edges"]:
            # An edge keeps its most explicit rule first, so "cause" is reliable.
            if edge["rule"] == "cause":
                caused[edge["source"]].append(edge["target"])
        for key, node in by_key.items():
            service = node["service"]
            events[service] += 1
            if node["status"] != "failure":
                continue
            failures[service].append((node["time_ms"], node["event_type"]))
            for other in _reachable(caused, key):
                target = by_key[other]
                if target["status"] == "failure" and target["service"] != service:
                    impacted[service].add(target["service"])
                    reached[service, target["service"]].add((number, other))

    rows = []
    for service, total in events.items():
        failed = failures.get(service, [])
        rate = len(failed) / total
        common = None
        if failed:
            seen = defaultdict(lambda: [0, 0])  # type -> [count, latest time]
            for time_ms, event_type in failed:
                seen[event_type][0] += 1
                seen[event_type][1] = max(seen[event_type][1], time_ms)
            # Ties go to the type that failed most recently.
            event_type = max(seen, key=lambda name: tuple(seen[name]))
            common = (event_type, seen[event_type][0])
        rows.append({
            "service": service,
            "status": "Failing" if rate > FAILING_RATE else "Degraded" if failed else "Healthy",
            "events": total,
            "failures": len(failed),
            "failure_rate": rate,
            "impacted": sorted(impacted.get(service, ())),
            "impact_counts": {other: len(keys) for (name, other), keys in sorted(reached.items()) if name == service},
            "common_failure": common,
            "last_failure_ms": max((time_ms for time_ms, _ in failed), default=None),
            "depends_on": dependencies.get(service, []),
        })
    rows.sort(key=lambda row: (SEVERITY[row["status"]], -row["failures"], row["service"]))
    return rows


FOLDER_ORDER = {"batch": 0, "streaming": 1}
SCOPE_LABELS = {"batch": "Batch", "streaming": "Streaming"}


def health_scopes(graphs_by_folder, dependencies=None):
    """What the Platform Health selector offers: All first, then one scope per folder.

    Returns [{"scope", "label", "files", "rows"}]. With a single folder there is only "All".
    """
    folders = sorted(graphs_by_folder, key=lambda name: (FOLDER_ORDER.get(name, 2), name))
    everything = [graph for folder in folders for graph in graphs_by_folder[folder]]
    scopes = [{"scope": "all", "label": "All", "files": len(everything),
               "rows": service_health(everything, dependencies)}]
    if len(folders) > 1:
        scopes += [{"scope": folder, "label": SCOPE_LABELS.get(folder, folder.title()),
                    "files": len(graphs_by_folder[folder]),
                    "rows": service_health(graphs_by_folder[folder], dependencies)} for folder in folders]
    return scopes


def file_summary(key, name, folder, graph):
    """What the Log files view shows about one input."""
    nodes = graph["nodes"]
    return {
        "key": key, "name": name, "folder": folder,
        "events": len(nodes),
        "services": len({node["service"] for node in nodes}),
        "failures": sum(node["status"] == "failure" for node in nodes),
        "first_ms": nodes[0]["time_ms"] if nodes else None,
    }
