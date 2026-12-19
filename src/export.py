"""Batch export: logs in, graph JSON and a standalone dashboard out.

This is the entry point for scheduled runs, including Databricks jobs:

    python tools/mlops_data_platform_log_mining_dashboard.py <logs> -o graph.json --html dashboard.html
    python src export <logs> ...
    failure-graph-export <logs> ...            (after pip install)

or, from a notebook:

    import sys; sys.path.insert(0, "/path/to/project/src")   # not needed after pip install
    from export import run
    displayHTML(run("/Volumes/ops/logs/raw/x.json", output_json=None, output_html=None)["html"])
"""

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from dashboard import render_dashboard
from log_mining.rule_based.correlation_rules import build_graph, filter_graph, load_events

# Repo root when running from a checkout (src/export.py).
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOGS = PROJECT_ROOT / "dataset" / "batch" / "batch_ingest_training_and_deploy_2026-11-17.json"
if not DEFAULT_LOGS.is_file():
    # Fall back to any bundled log, so a run with no arguments still works.
    DEFAULT_LOGS = next(iter(sorted(PROJECT_ROOT.glob("dataset/*/*.*json"))), DEFAULT_LOGS)
DEFAULT_OUTPUT = PROJECT_ROOT / "output" / "failure_graph.json"
DEFAULT_HTML = PROJECT_ROOT / "output" / "failure_dashboard.html"


def write_text_atomic(path, text):
    """Write so an interrupted run cannot leave a half-written file.

    The text goes to a temp file in the SAME directory, then replace() swaps
    it in atomically. Some FUSE mounts (for example the legacy /dbfs mount)
    do not support that rename; there it falls back to a direct write.
    """
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(text)
        temporary_path.replace(path)
    except OSError:
        path.write_text(text, encoding="utf-8")
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def write_graph(path, graph):
    """Write the graph JSON. allow_nan=False makes a stray NaN fail loudly."""
    write_text_atomic(path, json.dumps(graph, ensure_ascii=True, allow_nan=False, indent=2) + "\n")


def local_path(value):
    """Accept Databricks 'dbfs:/...' URIs as well as ordinary paths.

    Unity Catalog volumes (/Volumes/catalog/schema/volume/...) and workspace
    files are already ordinary paths. A 'dbfs:/x' URI maps to the '/dbfs/x'
    FUSE mount that Python file APIs can read.
    """
    text = str(value)
    if text.startswith("dbfs:/"):
        text = "/dbfs/" + text[len("dbfs:/"):].lstrip("/")
    return Path(text)


# -----------------------------------------------------------------------------
# Entry points
# -----------------------------------------------------------------------------
def run(logs, output_json=DEFAULT_OUTPUT, output_html=DEFAULT_HTML, *, css_path=None,
        service="", host="", event_type="", start=None, end=None):
    """Build the graph and dashboard. Use this from a notebook or another job.
    
    """
    logs = local_path(logs)
    output_json = local_path(output_json) if output_json else None
    output_html = local_path(output_html) if output_html else None
    for output in (output_json, output_html):
        if output is not None and output.resolve() == logs.resolve():
            raise ValueError("Choose a different output path from the input log file.")

    events, raw_events = load_events(logs)
    graph = build_graph(events, raw_events)
    if any((service, host, event_type, start, end)):
        graph = filter_graph(graph, service, host, event_type, start, end)
    css = local_path(css_path).read_text(encoding="utf-8") if css_path else None
    page = render_dashboard(graph, logs.name, css=css)

    for output, text in ((output_json, None), (output_html, page)):
        if output is None:
            continue
        output.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            write_graph(output, graph)
        else:
            write_text_atomic(output, text)
    return {"graph": graph, "html": page}


def main(argv=None):
    """Command-line and Databricks Python-script-task entry point.

    Expected problems (bad input, I/O errors, deeply nested JSON) are reported
    as one "Error: ..." line with exit code 1, so the job run fails cleanly.
    """
    parser = argparse.ArgumentParser(prog="failure-graph-export", description="Stitch a log file into graph JSON and a standalone dashboard.")
    parser.add_argument("logs", nargs="?", default=str(DEFAULT_LOGS),
                        help="UTF-8 JSON or NDJSON log file; local, /Volumes/... or dbfs:/... path")
    parser.add_argument("-o", "--output", default=str(DEFAULT_OUTPUT),
                        help="Path for the graph JSON")
    parser.add_argument("--html", default=str(DEFAULT_HTML),
                        help="Path for the self-contained HTML dashboard")
    parser.add_argument("--no-html", action="store_true", help="Write only the graph JSON")
    parser.add_argument("--css", help="Optional stylesheet to use instead of the bundled one")
    parser.add_argument("--service", default="", help="Keep only events from this service")
    parser.add_argument("--host", default="", help="Keep only events from this host")
    parser.add_argument("--event-type", default="", help="Keep only events of this type")
    parser.add_argument("--from", dest="start", help="Keep events at or after this ISO 8601 time (with timezone)")
    parser.add_argument("--to", dest="end", help="Keep events at or before this ISO 8601 time (with timezone)")
    args = parser.parse_args(argv)

    try:
        result = run(args.logs, args.output, None if args.no_html else args.html, css_path=args.css,
                     service=args.service, host=args.host, event_type=args.event_type,
                     start=args.start, end=args.end)
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(1, f"Error: {error}\n")

    graph = result["graph"]
    written = args.output if args.no_html else f"{args.output} and {args.html}"
    print(f"Wrote {len(graph['nodes'])} nodes and {len(graph['edges'])} relationships to {written}.")
    if graph["unresolved_references"]:
        print(f"Unresolved references: {len(graph['unresolved_references'])}.")

