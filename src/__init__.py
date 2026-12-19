"""Log Mining (A branch of Information Mining): Stitchiching structured MLOps logs into an evidence-linked
Knowledge graph and explore it in a Log Mining Dashboard with Evidence Inspector.

Public API:
    run(logs, output_json, output_html, ...)   export graph JSON + standalone HTML
    load_events(path) / parse_events(text)     read and normalise log events
    build_graph(events, raw_events)            apply the relationship rules
    filter_graph / traverse / layout_groups    work with a built graph
    render_dashboard(graph, name)              graph -> self-contained HTML

The modules in src/ are top-level modules: put src/ on sys.path (run_dashboard.py and tools/ do
this), or pip install the project, before importing them.
"""

from dashboard import render_dashboard
from export import run
from log_mining.rule_based.correlation_rules import (MAX_BYTES, MAX_EVENTS, build_graph, filter_graph,
                                                layout_groups, load_events, parse_events, traverse)

__all__ = ["MAX_BYTES", "MAX_EVENTS", "build_graph", "filter_graph", "layout_groups", "load_events",
           "parse_events", "render_dashboard", "run", "traverse"]
__version__ = "1.0.0"
