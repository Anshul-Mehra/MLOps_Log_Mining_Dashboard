"""Render a stitched graph as one self-contained HTML dashboard.

Everything is computed here in Python: node positions, edge paths, the
evidence inspector panels, timeline rows and each event's upstream and
downstream lineage. The page's small script (assets/dashboard.js) only shows
and hides what was rendered; it never derives relationships.

Two modes:
  * static  (server=None) - a standalone file for jobs and notebooks; no
                            import dialog, works from file:// or displayHTML.
  * server  (server=dict) - served by server.py at http://127.0.0.1:8000/;
                            adds the "Import logs" dialog and sample picker.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import html
from importlib import resources
import json
import math
import re

from blast_radius import blast_graph
from health import file_summary, health_scopes
from log_mining.rule_based.correlation_rules import (
    EPOCH, MAX_BYTES, MAX_EVENTS, _adjacency, _reachable, field, layout_groups)

# Display names for each rule: (inspector title, short edge label).
RELATIONS = {
    "cause": ("Logged cause", "Cause"),
    "parent": ("Parent event", "Parent"),
    "parentSpan": ("Parent span", "Span"),
    "span": ("Span sequence", "Span"),
    "trace": ("Trace sequence", "Trace"),
    "run": ("Run sequence", "Run"),
}
# Rules that only express time order; drawn dashed.
SEQUENCE_RULES = {"span", "trace", "run"}


def asset(name):
    """Read a file shipped in the package's assets/ folder."""
    return resources.files("assets").joinpath(name).read_text(encoding="utf-8")


# Node card geometry, in pixels at 100% zoom.
NODE_WIDTH = 155
NODE_HEIGHT = 60
COLUMN_GAP = 192        # horizontal distance between node columns
ROW_GAP = 113           # vertical distance between node rows within a group
SIDE = 26               # left/right padding of the canvas
COLUMNS = 4             # nodes per row before wrapping
LABEL_TO_NODES = 35     # group label to first row of nodes
GROUP_HEIGHT = 142      # height of a one-row group, separator included

esc = html.escape
JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"(?:\s*:)?|\b(?:true|false|null)\b|-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b')


def title_of(event_type):
    """'feature_lookup_timeout' -> 'Feature lookup timeout'."""
    text = re.sub(r"[_-]+", " ", event_type)
    return text[:1].upper() + text[1:]


def plural(amount, singular):
    return f"{amount} {singular if amount == 1 else singular + 's'}"


def utc(ms):
    return EPOCH + timedelta(milliseconds=ms)


def num(value):
    """Compact number for SVG path data (155.0 -> '155', 103.5 -> '103.5')."""
    return f"{value:g}"


def icon(name):
    return f'<svg class="icon" aria-hidden="true"><use href="#i-{name}"/></svg>'


def compute_layout(graph):
    """Place every node: returns (canvas width, list of group layouts).

    Groups are stacked vertically. Inside a group, nodes fill rows of COLUMNS
    left to right in time order. Each group gets a label: its shared trace_id,
    else its shared run_id, else "Standalone event" / "Connected group N".
    Positions are relative to the group's own box, so the browser can hide a
    whole group (when filters empty it) and the rest close up.
    """
    groups = layout_groups(graph)
    by_key = {node["key"]: node for node in graph["nodes"]}
    widest = max((min(COLUMNS, len(keys)) for keys in groups), default=1)
    width = SIDE * 2 + (widest - 1) * COLUMN_GAP + NODE_WIDTH
    layouts = []
    for index, keys in enumerate(groups):
        members = [by_key[key] for key in keys]
        trace = field(members[0], "trace_id")
        run = field(members[0], "run_id")
        if trace and all(field(member, "trace_id") == trace for member in members):
            label = trace
        elif run and all(field(member, "run_id") == run for member in members):
            label = run
        else:
            label = "Standalone event" if len(keys) == 1 else f"Connected group {index + 1}"
        positions = {key: (SIDE + offset % COLUMNS * COLUMN_GAP, LABEL_TO_NODES + offset // COLUMNS * ROW_GAP)
                     for offset, key in enumerate(keys)}
        height = GROUP_HEIGHT + (math.ceil(len(keys) / COLUMNS) - 1) * ROW_GAP
        layouts.append({"index": index, "keys": keys, "label": label, "positions": positions, "height": height})
    return width, layouts


def edge_geometry(start, end):
    """SVG path and label position for an edge between two node positions.

    * Different rows: an S-curve from the bottom of one card to the top of
      the other (or the reverse when the edge points back up).
    * Same row, next column: a straight horizontal arrow.
    * Same row, further away or pointing left: an arch over the cards in
      between, so the line never runs through another node.
    """
    (fx, fy), (tx, ty) = start, end
    if fy != ty:
        x1, x2 = fx + NODE_WIDTH / 2, tx + NODE_WIDTH / 2
        forward = fy < ty
        y1 = fy + (NODE_HEIGHT + 2 if forward else -2)
        y2 = ty + (-7 if forward else NODE_HEIGHT + 7)
        mid = (y1 + y2) / 2
        return f"M{num(x1)} {num(y1)} C{num(x1)} {num(mid)} {num(x2)} {num(mid)} {num(x2)} {num(y2)}", (x1 + x2) / 2, mid - 6
    forward = fx < tx
    x1 = fx + (NODE_WIDTH + 2 if forward else -2)
    x2 = tx + (-7 if forward else NODE_WIDTH + 7)
    y = fy + NODE_HEIGHT / 2
    if abs(fx - tx) <= COLUMN_GAP and forward:
        return f"M{num(x1)} {num(y)} H{num(x2)}", (x1 + x2) / 2, y - 8
    step = 13 if forward else -13
    arch = fy - (11 if forward else 21)
    path = (f"M{num(x1)} {num(y)} Q{num(x1 + step)} {num(y)} {num(x1 + step)} {num(arch)} "
            f"H{num(x2 - step)} Q{num(x2 - step)} {num(y)} {num(x2)} {num(y)}")
    return path, (x1 + x2) / 2, arch - 4


def highlight_json(value):
    """Pretty-print a raw event as syntax-highlighted, HTML-escaped JSON."""
    try:
        text = json.dumps(value, indent=2, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        return esc("This event cannot be shown as JSON.")
    if len(text) > 50000:
        return esc(text)
    parts, end = [], 0
    for match in JSON_TOKEN.finditer(text):
        token = match.group()
        css = ("json-key" if token.endswith(":") else "json-string") if token[0] == '"' else "json-literal"
        parts.append(esc(text[end:match.start()]))
        parts.append(f'<span class="{css}">{esc(token)}</span>')
        end = match.end()
    parts.append(esc(text[end:]))
    return "".join(parts)


def render_node(node, position, group_index, order):
    """A clickable node card. data-* attributes drive the in-page filters."""
    title = title_of(node["event_type"])
    status = esc(node["status"])
    x, y = position
    return (
        f'<button type="button" class="graph-node {status}" data-key="{node["key"]}" data-order="{order}" '
        f'data-group="{group_index}" data-service="{esc(node["service"])}" data-host="{esc(node["host"])}" '
        f'data-type="{esc(node["event_type"])}" data-time="{node["time_ms"]}" data-status="{status}" '
        f'data-title="{esc(title)}" aria-pressed="false" '
        f'style="left:{x}px;top:{y}px;width:{NODE_WIDTH}px;height:{NODE_HEIGHT}px" '
        f'title="{esc(title)} · {esc(node["service"])} · {esc(node["label"])}" '
        f'aria-label="{esc(title)}, {esc(node["service"])}, {esc(node["label"])}">'
        f'<span class="node-event"><i class="status-dot {status}"></i><span class="node-title">{esc(title)}</span></span>'
        f'<span class="node-service">{esc(node["service"])}</span></button>'
    )


def render_edge(edge, positions, by_key, order):
    """A clickable SVG edge: visible line, wide invisible hit area, label."""
    path, label_x, label_y = edge_geometry(positions[edge["source"]], positions[edge["target"]])
    title, short = RELATIONS[edge["rule"]]
    sequence = " sequence" if edge["rule"] in SEQUENCE_RULES else ""
    source, target = by_key[edge["source"]], by_key[edge["target"]]
    aria = f"{title} from {title_of(source['event_type'])} to {title_of(target['event_type'])}"
    return (
        f'<g class="edge {esc(edge["rule"])}{sequence}" role="button" tabindex="0" aria-pressed="false" '
        f'aria-label="{esc(aria)}" data-key="{esc(edge["key"])}" data-order="{order}" '
        f'data-source="{edge["source"]}" data-target="{edge["target"]}" data-rule="{esc(edge["rule"])}">'
        f'<title>{esc(edge["evidence"][0]["detail"])}</title>'
        f'<path d="{path}" class="edge-line" marker-end="url(#edge-arrow)"/>'
        f'<path d="{path}" class="edge-hit"/>'
        f'<text x="{num(label_x)}" y="{num(label_y)}" class="edge-label">{short}</text></g>'
    )


def render_graph(graph, width, layouts):
    """All groups: label, SVG edge layer, node cards and separator."""
    by_key = {node["key"]: node for node in graph["nodes"]}
    node_order = {node["key"]: index for index, node in enumerate(graph["nodes"])}
    edges_by_group = defaultdict(list)
    group_of = {key: layout["index"] for layout in layouts for key in layout["keys"]}
    for order, edge in enumerate(graph["edges"]):
        edges_by_group[group_of[edge["source"]]].append((order, edge))

    parts = []
    for layout in layouts:
        height, index = layout["height"], layout["index"]
        edges = "".join(render_edge(edge, layout["positions"], by_key, order) for order, edge in edges_by_group[index])
        nodes = "".join(render_node(by_key[key], layout["positions"][key], index, node_order[key]) for key in layout["keys"])
        parts.append(
            f'<div class="graph-group" data-group="{index}" style="width:{width}px;height:{height}px">'
            f'<div class="graph-group-label" style="left:{SIDE}px;top:0;max-width:{width - SIDE * 2}px" title="{esc(layout["label"])}">'
            f'{icon("route")}<strong>{esc(layout["label"])}</strong>'
            f'<span class="graph-group-count">{plural(len(layout["keys"]), "event")}</span></div>'
            f'<svg class="graph-layer" width="{width}" height="{height}" aria-label="Relationships">{edges}</svg>'
            f'{nodes}'
            f'<hr class="group-rule" style="left:{SIDE}px;top:{height - 21}px;width:{width - SIDE * 2}px"></div>'
        )
    return "".join(parts)


def render_node_panel(node, graph, by_key):
    """Inspector content for one event: summary, relationships, raw JSON."""
    key = node["key"]
    time = utc(node["time_ms"]).strftime("%H:%M:%S")
    message = field(node, "message")
    lines = [
        f'<div class="evidence-item" id="ev-node-{key}" hidden>',
        f'<div class="evidence-top"><h3 class="event-inspect-title">{esc(title_of(node["event_type"]))}</h3>'
        f'<button type="button" class="text-button" data-trace-from="{key}">{icon("route")}Trace from event</button></div>',
        f'<p class="event-metadata">{esc(node["label"])} · {esc(node["service"])} · {esc(node["host"])} · {time} UTC</p>',
    ]
    if message:
        lines.append(f'<p class="event-message">{esc(message)}</p>')
    for item in graph["unresolved_references"]:
        if item["key"] == key:
            lines.append(f'<p class="notice-inline">Unresolved {esc(item["field"])}: {esc(item["reference"])}</p>')
    nearby = [edge for edge in graph["edges"] if key in (edge["source"], edge["target"])]
    if nearby:
        buttons = []
        for edge in nearby:
            incoming = edge["target"] == key
            other = by_key[edge["source"] if incoming else edge["target"]]
            buttons.append(
                f'<button type="button" class="neighbor" data-neighbor data-select-edge="{esc(edge["key"])}">'
                f'<span>{"←" if incoming else "→"} {RELATIONS[edge["rule"]][0]}</span> · {esc(title_of(other["event_type"]))}</button>')
        lines.append(f'<details class="neighbors" open><summary>{plural(len(nearby), "relationship")}</summary>'
                     f'<div class="neighbor-list">{"".join(buttons)}</div></details>')
    lines.append('<div class="evidence-codebar"><h3>Raw event</h3></div>')
    lines.append(f'<pre class="raw" tabindex="0" aria-label="Raw JSON for {esc(node["label"])}">'
                 f'<code id="raw-{key}">{highlight_json(graph["events"][key])}</code></pre></div>')
    return "".join(lines)


def render_edge_panel(edge, by_key):
    """Inspector content for one relationship: endpoints, evidence, raw JSON.

    The raw JSON blocks are filled in the browser from the node panels'
    copies, so each event's JSON appears in the file only once.
    """
    source, target = by_key[edge["source"]], by_key[edge["target"]]
    kind = "kind sequence" if edge["rule"] in SEQUENCE_RULES else "kind"
    endpoints = "".join(
        f'<button type="button" class="endpoint" data-select-node="{node["key"]}" title="Inspect {esc(node["label"])}">'
        f'<small>{side}</small><strong>{esc(title_of(node["event_type"]))}</strong>{icon("right")}</button>'
        for side, node in (("Source", source), ("Target", target)))
    evidence = "".join(f'<p>{esc(item["detail"])}</p>' for item in edge["evidence"])
    return (
        f'<div class="evidence-item" id="ev-edge-{esc(edge["key"])}" hidden>'
        f'<div class="evidence-top"><span class="{kind}">{RELATIONS[edge["rule"]][0]}</span>'
        f'<span class="evidence-id">{esc(source["label"])} → {esc(target["label"])}</span></div>'
        f'<div class="endpoint-list">{endpoints}</div>'
        f'<div class="evidence-rules">{evidence}</div>'
        f'<div class="evidence-codebar"><h3>Raw event</h3><div class="raw-tabs">'
        f'<button type="button" data-raw-tab="source" aria-pressed="false">Source JSON</button>'
        f'<button type="button" data-raw-tab="target" aria-pressed="true">Target JSON</button></div></div>'
        f'<pre class="raw" tabindex="0" data-raw="source" data-raw-of="{source["key"]}" hidden></pre>'
        f'<pre class="raw" tabindex="0" data-raw="target" data-raw-of="{target["key"]}"></pre></div>'
    )


def render_timeline(graph):
    """Every event as a table row in time order; the page hides filtered rows."""
    rows = []
    for node in graph["nodes"]:
        moment = utc(node["time_ms"])
        millis = node["time_ms"] % 1000
        shown = moment.strftime("%Y-%m-%d %H:%M:%S") + (f".{millis:03d}" if millis else "")
        iso = moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{millis:03d}Z"
        level = node["level"] or ("FAILURE" if node["status"] == "failure" else "—")
        rows.append(
            f'<tr data-key="{node["key"]}"><td class="mono"><time datetime="{iso}">{shown}</time></td>'
            f'<td><button type="button" class="table-event" data-select-node="{node["key"]}" aria-pressed="false">'
            f'{esc(title_of(node["event_type"]))}</button></td>'
            f'<td>{esc(node["service"])}</td><td class="mono">{esc(node["host"])}</td>'
            f'<td><span class="level {esc(node["status"])}">{esc(level)}</span></td></tr>')
    rows.append('<tr id="timeline-empty" hidden><td colspan="5">No events match the current filters.</td></tr>')
    return "".join(rows)


def date_range(graph):
    """Header text such as 'Nov 17, 2026 · 14:08:00–14:12:20 UTC'."""
    if not graph["nodes"]:
        return ""
    first, last = utc(graph["nodes"][0]["time_ms"]), utc(graph["nodes"][-1]["time_ms"])
    day = lambda moment: f"{moment:%b} {moment.day}, {moment.year}"
    if day(first) == day(last):
        return f"{day(first)} · {first:%H:%M:%S}–{last:%H:%M:%S} UTC"
    return f"{day(first)} – {day(last)} · UTC"


def options(values, label):
    return f'<option value="">{label}</option>' + "".join(
        f'<option value="{esc(value)}">{esc(value)}</option>' for value in sorted(set(values)))


def sample_options(samples, current):
    """<select> options for bundled logs, grouped by folder (batch / streaming)."""
    groups = defaultdict(list)
    for key in samples:
        folder, _, name = key.rpartition("/")
        groups[folder or "logs"].append((key, name))
    parts = []
    for folder in sorted(groups):
        items = "".join(
            f'<option value="{esc(key)}"{" selected" if key == current else ""}>{esc(name)}</option>'
            for key, name in sorted(groups[folder], key=lambda item: item[1]))
        parts.append(f'<optgroup label="{esc(folder.title())}">{items}</optgroup>')
    return "".join(parts) or '<option value="">No bundled logs found</option>'


def render_files(files, current, errors, static):
    """The Log files view: one card per input, grouped by folder."""
    groups = defaultdict(list)
    for item in files:
        groups[item["folder"]].append(item)
    order = {"batch": 0, "streaming": 1}
    buttons = "".join(
        f'<button type="button" class="segment" data-folder="{esc(folder)}" aria-pressed="false">'
        f'{esc(folder.title())} <span>{len(groups[folder])}</span></button>'
        for folder in sorted(groups, key=lambda name: (order.get(name, 2), name)))
    parts = [
        '<div class="page-heading"><div><h1>Log files</h1><h2>sourced from <b>AWS S3</b></h2>'
        '<p>Every batch and streaming input. Open any of them as a <b>Knowledge graph</b>.</p></div></div>',
        f'<div class="segments" role="group" aria-label="Show files"><button type="button" class="segment" '
        f'data-folder="" aria-pressed="true">All <span>{len(files)}</span></button>{buttons}</div>',
    ]
    parts += [f'<p class="form-error" role="alert">Skipped {esc(name)}: {esc(message)}</p>' for name, message in errors]
    for folder in sorted(groups, key=lambda name: (order.get(name, 2), name)):
        cards = []
        for item in groups[folder]:
            when = f'{utc(item["first_ms"]):%Y-%m-%d %H:%M} UTC' if item["first_ms"] is not None else "—"
            active = item["key"] == current
            href = "#graph" if static or active else f'/?{item["key"]}#graph'
            failed = "failure" if item["failures"] else "success"
            cards.append(
                f'<article class="surface file-card{" is-current" if active else ""}">'
                f'<div class="file-head"><span class="metric-icon violet">{icon("file")}</span>'
                f'<div><h3>{esc(item["name"])}</h3><p>{when}</p></div></div>'
                f'<div class="file-stats"><span>{plural(item["events"], "event")}</span>'
                f'<span>{plural(item["services"], "service")}</span>'
                f'<span class="level {failed}">{plural(item["failures"], "failure")}</span></div>'
                f'<a class="button {"primary" if active else "secondary"}" href="{esc(href)}">'
                f'{icon("graph")}Open Knowledge graph</a></article>')
        parts.append(f'<section class="file-group" data-folder="{esc(folder)}"><h2>{esc(folder.title())}</h2>'
                     f'<div class="file-grid">{"".join(cards)}</div></section>')
    if not files:
        parts.append('<p class="surface empty">No log files found.</p>')
    return "".join(parts)


def render_health_grid(rows):
    """Summary tiles and the service grid for one set of rows."""
    tiles = "".join(
        f'<div class="metric"><span class="metric-icon {tone}">{icon(name)}</span><div>'
        f'<div class="metric-label">{label}</div><strong>{value}</strong></div></div>'
        for label, value, tone, name in (
            ("Services", len(rows), "blue", "services"),
            ("Failing", sum(row["status"] == "Failing" for row in rows), "rose", "alert"),
            ("Degraded", sum(row["status"] == "Degraded" for row in rows), "amber", "events"),
            ("Healthy", sum(row["status"] == "Healthy" for row in rows), "teal", "services")))
    tones = {"Failing": "failure", "Degraded": "warning", "Healthy": "success"}
    body = []
    for row in rows:
        common = row["common_failure"]
        common = f'{esc(title_of(common[0]).lower())} ({common[1]})' if common else "—"
        last = row["last_failure_ms"]
        last = f"{utc(last):%Y-%m-%d %H:%M:%S}" if last is not None else "—"
        tone = tones[row["status"]]
        body.append(
            f'<tr><th scope="row">{esc(row["service"])}</th>'
            f'<td><span class="level {tone}"><i class="status-dot {tone}"></i>{row["status"]}</span></td>'
            f'<td class="number">{row["failures"]}</td>'
            f'<td class="number" title="{row["failures"]} of {plural(row["events"], "event")}">{row["failure_rate"]:.1%}</td>'
            f'<td class="number">{len(row["impacted"])}</td>'
            f'<td>{esc(", ".join(row["impacted"])) or "—"}</td>'
            f'<td>{common}</td><td class="mono">{last}</td>'
            f'<td>{esc(", ".join(row["depends_on"])) or "—"}</td></tr>')
    if not body:
        body.append('<tr><td colspan="9">No events loaded.</td></tr>')
    headings = ("Service", "Status", "Failures", "Failure rate", "Blast radius", "Impacted services",
                "Most common failure", "Last failure (UTC)", "Depends on")
    head = "".join(f'<th scope="col">{text}</th>' for text in headings)
    return (
        f'<div class="metrics">{tiles}</div>'
        f'<section class="surface health-panel"><div class="table-scroll" tabindex="0" aria-label="Service health">'
        f'<table class="health-table"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div></section>')


def render_blast(scopes):
    """The Blast radius panel (PyVis graph in a sandboxed frame) plus every scope's graph data."""
    graph = blast_graph(scopes)
    if graph["frame"] is None:
        body = ('<p class="notice-inline blast-missing">Install PyVis to draw this graph: '
                '<code>pip install pyvis</code></p>')
    else:
        body = graph["frame"] + f'<script type="application/json" id="blast-data">{graph["data"]}</script>'
    return (
        '<section class="surface blast-panel" aria-labelledby="blast-title">'
        '<div class="panel-heading"><div class="panel-title"><div class="title-line">'
        f'{icon("route")}<h2 id="blast-title">Blast radius</h2></div>'
        '<p>An arrow means failures in the first service caused failures in the second, following logged causes only. '
        'The number is how many failure events were reached. Drag nodes to rearrange.</p></div></div>'
        f'{body}'
        '<div class="graph-footer"><div class="legend" aria-label="Blast radius legend">'
        '<span><i class="status-dot failure"></i> Failing</span>'
        '<span><i class="status-dot warning"></i> Degraded</span>'
        '<span><i class="status-dot success"></i> Healthy</span>'
        '<span><i class="legend-line"></i> Caused failures in</span></div></div></section>')


def render_health(scopes, scope_text):
    """The Platform Health view: scope selector, one grid per scope (the page shows one), blast radius."""
    scopes = scopes or [{"scope": "all", "label": "All", "files": 0, "rows": []}]
    parts = [f'<div class="page-heading"><div><h1>Platform Health</h1><p>{esc(scope_text)}</p></div></div>']
    if len(scopes) > 1:
        buttons = "".join(
            f'<button type="button" class="segment" data-scope-button="{esc(item["scope"])}" '
            f'aria-pressed="{"true" if index == 0 else "false"}">{esc(item["label"])} <span>{item["files"]}</span></button>'
            for index, item in enumerate(scopes))
        parts.append(f'<div class="segments" role="group" aria-label="Show services from">{buttons}</div>')
    for index, item in enumerate(scopes):
        parts.append(f'<div class="health-scope" data-scope="{esc(item["scope"])}"{"" if index == 0 else " hidden"}>'
                     f'{render_health_grid(item["rows"])}</div>')
    parts.append(render_blast(scopes))
    parts.append(
        '<p class="health-note"><b>Status:</b> Failing above a 50% failure rate, Degraded with any failure, '
        'otherwise Healthy. <b>Blast radius:</b> other services that failed because of this one, following '
        'logged causes only. <b>Depends on:</b> the declared service map.</p>')
    return "".join(parts)


def render_dashboard(graph, dataset_name, *, server=None, css=None):
    """Render the whole dashboard as one self-contained HTML string.

    server: None for a standalone file. When served by server.py, a dict:
        {"samples": [keys like "batch/x.json"], "current": key or None,
         "query": query string identifying this dataset, e.g. "sample=..."}
        plus optional "overview": {"files", "health", "errors"} covering every
        input (without it, both views describe just this graph). This mode
    also adds the Import logs dialog, sample picker and JSON download.
    """
    by_key = {node["key"]: node for node in graph["nodes"]}
    width, layouts = compute_layout(graph)
    down = _adjacency(graph, "downstream")
    up = _adjacency(graph, "upstream")
    lineage = {
        "up": {str(key): sorted(_reachable(up, key) - {key}) for key in by_key},
        "down": {str(key): sorted(_reachable(down, key) - {key}) for key in by_key},
    }
    # "<" is escaped so event text can never close the <script> element.
    data = json.dumps(lineage, separators=(",", ":")).replace("<", "\\u003c")
    panels = ("".join(render_node_panel(node, graph, by_key) for node in graph["nodes"]) +
              "".join(render_edge_panel(edge, by_key) for edge in graph["edges"]))
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if server is not None:
        top_actions = (
            f'<a class="text-button" href="/graph.json?{esc(server["query"])}" title="Download the stitched graph as JSON">'
            f'{icon("download")} Graph JSON</a>'
            f'<button type="button" class="button primary" id="open-import">{icon("upload")} Import logs</button>')
        dialog = re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: {
            "MAX_BYTES": str(MAX_BYTES), "MAX_EVENTS": str(MAX_EVENTS),
            "SAMPLE_OPTIONS": sample_options(server["samples"], server.get("current")),
        }[match.group(1)], asset("import_dialog.html"))
        footer = f"Served locally at {generated}. Imported logs are processed by the Python server on this machine."
    else:
        top_actions = dialog = ""
        footer = f"Generated {generated} from {esc(dataset_name)}. Self-contained; no network access needed."

    overview = (server or {}).get("overview")
    if overview:
        current = server.get("query")
        inputs = sum(not item["key"].startswith("upload=") for item in overview["files"])
        scope = f"Cumulative across {plural(inputs, 'input file')} in the dataset folder."
    else:
        current = "static"
        files = [file_summary(current, dataset_name, "logs", graph)] if graph["nodes"] else []
        overview = {"files": files, "health": health_scopes({"logs": [graph]}), "errors": []}
        scope = f"Computed from {dataset_name}."

    if graph["nodes"]:
        empty = ('<div id="graph-empty" class="empty graph-empty" hidden><span class="empty-icon">' + icon("filter") +
                 '</span><strong>No matching events</strong><p>Adjust the filters to see more events and relationships.</p>'
                 '<button type="button" class="button secondary" id="empty-reset">Reset filters</button></div>')
    else:
        action = ('<button type="button" class="button primary" data-open-import>Import logs</button>'
                  if server is not None else "")
        empty = ('<div id="graph-empty" class="empty graph-empty" hidden><span class="empty-icon">' + icon("upload") +
                 '</span><strong>No logs loaded</strong><p>Open a bundled scenario or import a JSON or NDJSON log file.</p>'
                 f'{action}</div>')

    replacements = {
        "CSS": css if css is not None else asset("styles.css"),
        "DATASET": esc(dataset_name),
        "VIEW_FILES": render_files(overview["files"], current, overview["errors"], server is None),
        "VIEW_HEALTH": render_health(overview["health"], scope),
        "TOP_ACTIONS": top_actions,
        "RANGE": esc(date_range(graph)),
        "EVENTS": str(len(graph["nodes"])),
        "SERVICES": str(len({node["service"] for node in graph["nodes"]})),
        "EDGES": str(len(graph["edges"])),
        "FAILURES": str(sum(node["status"] == "failure" for node in graph["nodes"])),
        "SERVICE_OPTIONS": options((node["service"] for node in graph["nodes"]), "All services"),
        "HOST_OPTIONS": options((node["host"] for node in graph["nodes"]), "All hosts"),
        "TYPE_OPTIONS": options((node["event_type"] for node in graph["nodes"]), "All event types"),
        "WIDTH": str(width),
        "GRAPH": render_graph(graph, width, layouts),
        "EMPTY_STATE": empty,
        "PANELS": panels,
        "TIMELINE": render_timeline(graph),
        "TIMELINE_COUNT": plural(len(graph["nodes"]), "event"),
        "FOOTER": footer,
        "IMPORT_DIALOG": dialog,
        "DATA": data,
        "JS": asset("dashboard.js"),
    }
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: replacements[match.group(1)], asset("dashboard.html"))
