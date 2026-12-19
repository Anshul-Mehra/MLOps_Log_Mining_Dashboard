"""Parse structured MLOps logs and stitch them into an evidence-linked graph.

This module holds every rule that decides how events relate. The dashboard,
the local server and the export job all call into it, so a rule change here
applies everywhere.

Pipeline:
  parse_events() / load_events()  read + validate + normalise + time-sort
  build_graph()                   stitch events into a graph (rules below)
  filter_graph()                  keep only matching events
  traverse()                      upstream / downstream / connected lineage
  layout_groups()                 split the graph into connected incidents

Relationship rules, applied in this priority order:

  EXPLICIT REFERENCES (solid lines; logged by the emitting service)
    1. cause       attributes.caused_by_event_id  -> exact event_id match
    2. parent      attributes.parent_event_id     -> exact event_id match
    3. parentSpan  parent_span_id                 -> earliest event of that
                                                     span in the same trace
  INFERRED SEQUENCES (dashed lines; time order only, NOT causation)
    4. span        adjacent events sharing (trace_id, span_id)
    5. trace       adjacent events sharing trace_id    } gap-fillers: only
    6. run         adjacent events sharing run_id      } 
                   (only for events WITOUT a trace_id) } 

The edge's "rule" is the FIRST rule that linked that (source, target) pair;
later rules that hit the same pair only add evidence.

Graph shape (also the JSON export):
  {
    "nodes": [...],                  # normalised event + selected raw fields
    "edges": [{key, source, target, rule, evidence: [{rule, detail}]}],
    "unresolved_references": [...],  # refs that could not be matched safely
    "events": [...]                  # raw input records in FILE order, so
  }                                  # events[node["key"]] is its source
"""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re


# -----------------------------------------------------------------------------
# Limits and constants
# -----------------------------------------------------------------------------
# Keep the dashboard readable and bound memory use per batch window.
MAX_EVENTS = 500
MAX_BYTES = 2 * 1024 * 1024

# Largest integer a JavaScript Number holds exactly. Numeric IDs above this are
# treated as missing so IDs behave the same if the JSON is consumed by JS.
MAX_SAFE_INTEGER = 2**53 - 1

# Timestamps become integer epoch milliseconds for ordering and filtering.
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MILLISECOND = timedelta(milliseconds=1)

# ISO 8601 with a MANDATORY timezone ("Z" or "+HH:MM"/"-HH:MM").
# Naive timestamps are rejected on purpose: logs come from many hosts, and
# guessing a zone could reorder events and therefore change sequence edges.
# Groups: (date) (hh:mm:ss) (optional fractional seconds, 1-9 digits) (zone)
ISO_WITH_ZONE = re.compile(
    r"(\d{4}-\d{2}-\d{2})[Tt](\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?([Zz]|[+-]\d{2}:\d{2})",
    re.ASCII,
)

# Tokens in an event_type that mark it as a failure, e.g. "training_failed",
# "feature_lookup_timeout", "cuda_oom". Matched per underscore-separated token.
FAILURE_TYPES = {"failure", "failed", "error", "timeout", "oom", "crashed", "aborted"}

# Log levels that make an event a failure regardless of its event_type.
ERROR_LEVELS = {"ERROR", "CRITICAL", "FATAL", "ALERT", "EMERGENCY"}

# -----------------------------------------------------------------------------
# Normalised event
# -----------------------------------------------------------------------------
@dataclass(frozen=True)
class Event:
    """One log record after validation and field normalisation.

    Only the fields the relationship rules need are pulled out here; the full
    raw record is kept separately (raw_events) and copied into the output.
    Every string field is "" when absent, so rules can test truthiness.
    """
    key: int          # position in the INPUT file (0-based). Stable node id;
                      # also the tie-breaker when two events share a timestamp.
    event_id: str     # the event's own id; target of cause/parent references
    timestamp: str    # original timestamp string, kept for display
    time_ms: int      # epoch milliseconds, used for ordering
    service: str
    host: str
    event_type: str
    level: str        # upper-cased ("INFO", "ERROR", ...), "" if missing
    status: str       # "failure" | "warning" | "success" | "info"
    cause: str        # caused_by_event_id  -> rule "cause"
    parent: str       # parent_event_id     -> rule "parent"
    trace: str        # trace_id            -> rules "parentSpan", "span", "trace"
    span: str         # span_id             -> rules "parentSpan", "span"
    parent_span: str  # parent_span_id      -> rule "parentSpan"
    run: str          # run_id              -> rule "run" (only when no trace)

    @property
    def label(self):
        """Human-readable name: the event_id, or 'Event N' if it has none."""
        return self.event_id or f"Event {self.key + 1}"


# -----------------------------------------------------------------------------
# Field extraction and parsing helpers
# -----------------------------------------------------------------------------
def field(record, *names):
    """Return the first populated match, including safe numeric identifiers.

    Looks up each name in order and returns the first non-empty value as a
    stripped string. This is how schema aliases are supported, e.g.
    field(raw, "service", "service_name").

    * Strings: retured stripped; whitespace-only counts as missing.
    * Numbers: accepted only if whole and within the JS safe-integer range,
      then returned as a string ("42"). So event_id 42 and "42" match.
    * Anything else (None, bool, dict, list, 1.5): treted as missing.
      `type(value) in (int, float)` deliberately excludes bool.
    """
    for name in names:
        value = record.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if type(value) in (int, float) and -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            if value == int(value):
                return str(int(value))
    return ""


def parse_timestamp(value):
    """Convert an ISO 8601 timestamp with a timezone to epoch milliseconds.

    Steps:
      1. Regex-validate the shape (timezone required).
      2. Normalise "Z" to "+00:00" and reject impossible offsets (e.g. +25:00).
      3. Let datetime.fromisoformat() validate the calendar date/time itself
         (rejects 2026-02-30, 25:00:00, ...).
      4. Truncate (not round) the fraction to milliseconds.
    Returns an int; raises ValueError for anything invalid.
    """
    match = ISO_WITH_ZONE.fullmatch(value)
    if match is None:
        raise ValueError("Expected ISO 8601 with an explicit timezone.")
    date, clock, fraction, offset = match.groups()
    if offset.upper() == "Z":
        offset = "+00:00"
    elif int(offset[1:3]) > 23 or int(offset[4:]) > 59:
        raise ValueError("Invalid timezone offset.")
    instant = datetime.fromisoformat(f"{date}T{clock}{offset}")
    # ".5" -> "500", ".123456" -> "123": pad to 3 digits, then truncate.
    milliseconds = int((fraction or "").ljust(3, "0")[:3])
    return (instant - EPOCH) // MILLISECOND + milliseconds


def classify_event(level, event_type):
    """Assign a display status from the level and the event_type wording.

    Precedence: failure > warning > success > info.
      * failure: an error-class level, OR a failure token in the event_type
        (so an INFO-level "canary_failed" still countss as a failure).
      * warning: WARN/WARNING level.
      * success: a success token ("passed", "completed", ...).
      * info:    everything else.
    The event_type is lower-cased and non-alphanumeric runs become "_", so
    "Feature-Lookup Timeout" and "feature_lookup_timeout" classify the same.
    "timed_out" is two tokens, so it gets its own check.
    """
    normalized = re.sub(r"[^a-z0-9]+", "_", event_type.lower())
    tokens = set(normalized.split("_"))
    timed_out = re.search(r"(?:^|_)timed_out(?:_|$)", normalized)
    if level in ERROR_LEVELS or tokens & FAILURE_TYPES or timed_out:
        return "failure"
    if level in {"WARN", "WARNING"}:
        return "warning"
    if tokens & {"passed", "succeeded", "completed", "ready", "healthy"}:
        return "success"
    return "info"


def reject_constant(token):
    """json.loads hook: refuse NaN / Infinity / -Infinity (not valid JSON)."""
    raise ValueError(f"{token} is not a JSON value.")


# -----------------------------------------------------------------------------
# Input loading
# -----------------------------------------------------------------------------
def read_records(text):
    """Accept a JSON array, an events wrapper, a single event, or NDJSON.

    Strategy: parse the whole txt as one JSON document first.
      * list                      -> each element is an event   (batch files)
      * {"events": [...]}         -> the wrapped list
      * any other object          -> a single event
    If that fails, fall back to NDJSON (one JSON object per line, used by the
    streaming files), unless the text starts with "[", in which case it was
    meant to be an array and is just broken.

    Returns (label, record) pairs. The label ("Event 3", "Line 7") is used in
    error massages so users can find the bad record.
    """
    # Strip whitespace and a UTF-8 byte-order mark that some editors add.
    content = text.strip().lstrip("﻿").strip()
    if not content:
        raise ValueError("The input contains no events.")
    try:
        data = json.loads(content, parse_constant=reject_constant)
    except ValueError as error:
        if content.startswith("["):
            raise ValueError("The JSON array is malformed.") from error
        records = []
        for line_number, line in enumerate(content.split("\n"), start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line, parse_constant=reject_constant)
            except ValueError as line_error:
                raise ValueError(f"Line {line_number} is invalid JSON.") from line_error
            records.append((f"Line {line_number}", record))
        return records

    if isinstance(data, list):
        records = data
    elif isinstance(data, dict) and data.get("events") is not None:
        records = data["events"]
        if not isinstance(records, list):
            raise ValueError('The "events" field must be an array.')
    else:
        records = [data]
    return [(f"Event {index}", record) for index, record in enumerate(records, start=1)]


def load_events(path):
    """Read a log file (JSON or NDJSON) and return parse_events() of it.

    Reads at most MAX_BYTES + 1 so an oversized file is detected without
    loading all of it into memory.
    """
    with open(path, "rb") as input_file:
        data = input_file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Use an input file that is 2 MB or smaller.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("The log file must be UTF-8 text.") from error
    return parse_events(text)


def parse_events(text):
    """Validate and normalise log text into Event objects.

    Returns (events, raw_events):
      * events      Event objects SORTED BY TIME (then by file position).
                    All sequence rules ("adjacent events") depend on this
                    order, which is why timestamps must carry a timezone.
      * raw_events  the original dicts in FILE order, so raw_events[event.key]
                    is always the source record of an Event.
    """
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Use log input that is 2 MB or smaller.")
    records = read_records(text)
    if not 1 <= len(records) <= MAX_EVENTS:
        raise ValueError(f"Load between 1 and {MAX_EVENTS} events at a time.")

    events = []
    for key, (label, raw) in enumerate(records):
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be a JSON object.")

        # Required fields (with aliases). Missing any of them is fatal,
        # because an event without time/service/host/type cannot be placed.
        timestamp = field(raw, "timestamp", "ts")
        service = field(raw, "service", "service_name")
        host = field(raw, "host", "hostname")
        event_type = field(raw, "event_type", "event")
        required = f"{label} needs an ISO 8601 timestamp with a timezone, service, host, and event_type."
        if not all((service, host, event_type)):
            raise ValueError(required)
        try:
            time_ms = parse_timestamp(timestamp)
        except (ValueError, OverflowError) as error:
            raise ValueError(required) from error

        level = field(raw, "level", "severity").upper()
        events.append(Event(
            key=key,
            event_id=field(raw, "event_id", "id"),
            timestamp=timestamp,
            time_ms=time_ms,
            service=service,
            host=host,
            event_type=event_type,
            level=level,
            status=classify_event(level, event_type),
            # Explicit event references: schema 1.1 puts them inside
            # "attributes"; older (legacy) logs put them at the top level.
            # The attributes value wins when both are present.
            cause=field(raw.get("attributes") or {}, "caused_by_event_id") or field(raw, "caused_by_event_id"),
            parent=field(raw.get("attributes") or {}, "parent_event_id") or field(raw, "parent_event_id"),
            # Tracing / grouping identifiers are always top-level.
            trace=field(raw, "trace_id"),
            span=field(raw, "span_id"),
            parent_span=field(raw, "parent_span_id"),
            run=field(raw, "run_id"),
        ))

    # Chronological order; file position breaks ties so the order is stable.
    events.sort(key=lambda event: (event.time_ms, event.key))
    return events, [raw for _, raw in records]


# -----------------------------------------------------------------------------
# Relationship extraction ("data stitching")
# -----------------------------------------------------------------------------
def build_graph(events, raw_events):
    """Stitch time-ordered events into an evidence-linked graph.

    Works in four phases:
      Phase 0  Index events by event_id, (trace, span), trace and run.
      Phase 1  Explicit references: cause, parent, parentSpan.
      Phase 2  Span sequences: adjacent events in the same (trace, span).
      Phase 3  Trace / run sequences: time-order gap-fillers for events that
               still have no link and carry no linking fields of their own.
    Phases run in that order because Phase 3 relies on knowing which events
    already have an incoming edge.
    """
    # Phase 0 indexes. `events` is time-sorted, so every list here is too,
    # and "adjacent" means "next in time".
    by_id = defaultdict(list)     # event_id            -> [events] (list so
                                  #                        duplicates are detectable)
    by_span = defaultdict(list)   # (trace_id, span_id) -> [events]
    by_trace = defaultdict(list)  # trace_id            -> [events]
    by_run = defaultdict(list)    # run_id              -> [events] (no-trace only)

    edges = {}            # "srcKey-tgtKey" -> edge dict (dedupes edge pairs)
    has_incoming = set()  # keys of events that already have a parent of any kind
    unresolved = []       # references that pointed at nothing usable

    def add_edge(source, target, rule, detail):
        """Create (or enrich) the directed edge source -> target.

        Edges are keyed by the (source, target) pair, so if two rules link the
        same pair (e.g. evt-001 -> evt-002 via both parent_event_id AND
        parent_span_id) there is ONE edge with TWO evidence records. The
        edge's "rule" is whichever rule got there first, which, given the
        phase order, is always the most explicit one.
        """
        key = f"{source.key}-{target.key}"
        if key not in edges:
            edges[key] = {
                "key": key, "source": source.key, "target": target.key,
                "rule": rule, "evidence": [],
            }
        edges[key]["evidence"].append({"rule": rule, "detail": detail})
        has_incoming.add(target.key)

    # ---- Phase 0: build indexes ---------------------------------------------
    for event in events:
        if event.event_id:
            by_id[event.event_id].append(event)
        # A span id only has meaning inside its trace, so spans are keyed by
        # (trace, span). An event with span_id but NO trace_id is not indexed
        # here, and so can never be a span-sequence member or a parentSpan
        # target.
        if event.trace and event.span:
            by_span[event.trace, event.span].append(event)
        # trace_id is the stronger grouping. run_id is used ONLY as a fallback
        # for events with no trace_id. An event never lands in both groups.
        if event.trace:
            by_trace[event.trace].append(event)
        elif event.run:
            by_run[event.run].append(event)

    # ---- Phase 1: explicit references ---------------------------------------
    for event in events:
        # "cause"  = this happened BECAUSE OF that (failure propagation)
        # "parent" = this was started BY that      (workflow step)
        # Direction is referenced event -> referencing event (upstream ->
        # downstream). Link only if the id matches EXACTLY ONE other event;
        # a missing, duplicated or self id goes to `unresolved` instead.
        # References are NOT limited to the same trace or run, which is how
        # one infrastructure failure fans out across runs.
        for rule, reference, field_name in (
            ("cause", event.cause, "caused_by_event_id"),
            ("parent", event.parent, "parent_event_id"),
        ):
            if not reference:
                continue
            matches = by_id[reference]
            if len(matches) == 1 and matches[0].key != event.key:
                add_edge(matches[0], event, rule, f"{event.label} references {reference} in attributes.{field_name} (or legacy {field_name}).")
            else:
                unresolved.append({"key": event.key, "field": field_name, "reference": reference})

        # "parentSpan": parent_span_id names a SPAN, which can hold several
        # events. Attach to the EARLIEST event of that span in the same trace
        # that is not later than this event (the moment the parent span
        # opened). Unresolved when the span nests in itself, the event has no
        # trace_id, or no event of that span exists at or before this time.
        if event.parent_span:
            candidates = by_span[event.trace, event.parent_span] if event.parent_span != event.span else []
            parent = next((item for item in candidates if item.time_ms <= event.time_ms), None)
            if parent is None:
                unresolved.append({"key": event.key, "field": "parent_span_id", "reference": event.parent_span})
            else:
                add_edge(parent, event, "parentSpan",
                         f"{event.label} points to parent span {event.parent_span} in trace {event.trace}. "
                         f"{parent.label} is its earliest eligible event.")

    # ---- Phase 2: span sequences ---------------------------------------------
    # Events in one span are steps of the same operation; chain each to the
    # next in time (e.g. feature_lookup_timeout -> retried -> features_loaded).
    for group in by_span.values():
        for source, target in zip(group, group[1:]):
            add_edge(source, target, "span", f"Adjacent events share span {target.span} in trace {target.trace}.")

    # ---- Phase 3: trace / run sequences (gap-fillers) -------------------------
    # Link an event to the PREVIOUS event in its trace (or run, if untraced)
    # so it doesn't float unconnected. Ordering only, not causation.
    # A target is skiped if it already has an incomin edge, or carries ANY
    # linking field (cause, parent, parent_span, span), even an unresolved
    # one: the service declared its own lineage, so none is guessed for it.
    for rule, groups, field_name in (("trace", by_trace, "trace_id"), ("run", by_run, "run_id")):
        for group_id, group in groups.items():
            for source, target in zip(group, group[1:]):
                if target.key in has_incoming or any((target.cause, target.parent, target.parent_span, target.span)):
                    continue
                add_edge(source, target, rule,
                         f"Adjacent events share {field_name} {group_id}. This link represents time order.")

    # ---- Output ------------------------------------------------------------
    # Nodes in time order: normalised fields, then selected raw fields
    # (mising ones become null) for the dashboard's inspector.
    nodes = [{
        "key": event.key,
        "event_id": event.event_id or None,
        "label": event.label,
        "timestamp": event.timestamp,
        "time_ms": event.time_ms,
        "service": event.service,
        "host": event.host,
        "event_type": event.event_type,
        "level": event.level or None,
        "status": event.status,
        **{name: raw_events[event.key].get(name) for name in (
            "schema_version", "environment", "trace_id", "run_id", "span_id",
            "parent_span_id", "duration_ms", "error", "attributes", "message",
        )},
    } for event in events]
    return {"nodes": nodes, "edges": list(edges.values()), "unresolved_references": unresolved, "events": raw_events}


# -----------------------------------------------------------------------------
# Graph operations (formerly in graph.mjs)
# -----------------------------------------------------------------------------
# These work on the graph dict returned by build_graph(), so they can also be
# used from a notebook on a graph loaded back from failure_graph.json.

def filter_graph(graph, service="", host="", event_type="", start=None, end=None):
    """Keep only events that match every given filter, plus edges between them.

    Filtering happens AFTER stitching, so the relationships among the kept
    events are the same ones the full batch produced; an edge is dropped only
    when one of its endpoints is filtered out. `start`/`end` are inclusive
    ISO 8601 timestamps with a timezone. "events" (the raw input) is kept
    whole so node keys keep indexing into it.
    """
    start_ms = parse_timestamp(start) if start else None
    end_ms = parse_timestamp(end) if end else None
    if start_ms is not None and end_ms is not None and start_ms > end_ms:
        raise ValueError("The start time must be at or before the end time.")
    nodes = [node for node in graph["nodes"] if
             (not service or node["service"] == service) and
             (not host or node["host"] == host) and
             (not event_type or node["event_type"] == event_type) and
             (start_ms is None or node["time_ms"] >= start_ms) and
             (end_ms is None or node["time_ms"] <= end_ms)]
    keys = {node["key"] for node in nodes}
    return {
        "nodes": nodes,
        "edges": [edge for edge in graph["edges"] if edge["source"] in keys and edge["target"] in keys],
        "unresolved_references": [item for item in graph["unresolved_references"] if item["key"] in keys],
        "events": graph["events"],
    }


def _adjacency(graph, direction):
    """Neighbour lists for walking edges downstream, upstream or both ways."""
    neighbors = {node["key"]: [] for node in graph["nodes"]}
    for edge in graph["edges"]:
        if direction != "upstream":
            neighbors[edge["source"]].append(edge["target"])
        if direction != "downstream":
            neighbors[edge["target"]].append(edge["source"])
    return neighbors


def _reachable(neighbors, start):
    """Breadth-first search; returns every key reachable from start (inclusive)."""
    seen = {start}
    queue = deque([start])
    while queue:
        for nxt in neighbors[queue.popleft()]:
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def traverse(graph, start, direction="both"):
    """Return the set of event keys connected to `start` (the "Trace path").

    direction:
      "downstream"  everything this event led to (follow edges forward)
      "upstream"    everything that led to this event (follow edges backward)
      "both"        ignore direction: the whole connected incident, including
                    siblings (e.g. a second failure with the same root cause)
    """
    neighbors = _adjacency(graph, direction)
    return _reachable(neighbors, start) if start in neighbors else set()


def layout_groups(graph):
    """Split the graph into connected groups, each listed in time order.

    Each group is one incident or workfloww (all events joined by any edge,
    ignoring direction). Groups are ordered by their earliest event, so the
    dashboard reads top to bottom in time.
    """
    neighbors = _adjacency(graph, "both")
    order = {node["key"]: index for index, node in enumerate(graph["nodes"])}
    seen, groups = set(), []
    for node in graph["nodes"]:
        if node["key"] in seen:
            continue
        members = _reachable(neighbors, node["key"])
        seen |= members
        groups.append(sorted(members, key=order.__getitem__))
    return groups


