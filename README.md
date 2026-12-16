# MLOps Data Platform Log Mining System

This is a structured MLOps logs mining dashboard that turns logs accross
various ML Ops components into an evidence-linked Knowledge graph,
so you can trace a failure back to its cause across services, runs and hosts.
Every link shows the field or rule that produced it.

All logic is in Python, with no third-party dependencies (Python 3.9+). The same code serves
the interactive dashboard on your machine.

## Launch Project - Quick start

```bash
python run_dashboard.py --open   # Opens your browser
```

## Project layout
```
failure-graph-explorer/
├── run_dashboard.py                                # start the dashboard at http://127.0.0.1:8000/
├── pyproject.toml                                  
├── src/knowledge_graph_explorer/
│   ├── stitching.py                                # parsing, validation, relationship rules, filter/traverse/layout
│   ├── dashboard.py                                # graph → self-contained HTML (positions, edges, inspector, timeline)
│   ├── server.py                                   # local web server: dashboard, log import, downloads
│   ├── export.py                                   # batch export: graph JSON + standalone HTML (jobs, notebooks)
│   ├── __main__.py                                 # python -m failure_graph_explorer [serve|export]
│   └── assets/                                     # dashboard.html, dashboard.js (view only), import_dialog.html, styles.css
├── tools/mlops_platform_monitoring_dashboard.py    # export entry point kept at its 
├── schemas/event_catalog.json                      # event types and their required/optional attributes
├── data/
│   ├── batch/                                      # JSON arrays (or {"events": [...]}), one file per window
│   └── streaming/                                  # NDJSON, one event per line as emitted by services
├── tests/test_knowledge_graph.py                     # rules, scenario data, rendering, server (python -m unittest)
└── output/                                         # generated files (git-ignored)
```



## Scenarios
Input File naming: `<batch|stream>_ingest_<scenario>_<YYYY-MM-DD>.<json|ndjson>`
Together the files contain every event type in `schemas/event_catalog.json` and every
relationship rule. All events conform to the catalog's required attributes and types.

|File|Events|What it shows|
|-|-|-|
|**batch/**|||
|batch\_ingest\_training\_and\_deploy\_2026-11-17|8|Feature lookup timeout → training failure; a clean canary → rollout. Parent + parent-span evidence merged on one edge|
|batch\_ingest\_nightly\_training\_2026-11-01|25|Several runs: timeout failure with no logged cause, CUDA OOM chain, staging deploys, monitoring noise|
|batch\_ingest\_registry\_outage\_2026-11-20|10|Registry heartbeat loss → registry down → artifact upload **and** a separate deployment fail (cross-run cause)|
|batch\_ingest\_end\_to\_end\_release\_2026-11-21|20|Happy path: lookup timeout recovered by retry (span sequence) → validation → 3 epochs → artifact → run completed → **hand-off** to model registration → canary → full rollout|
|batch\_ingest\_disk\_pressure\_2026-11-22|16|One `disk_usage_high` warning on a shared GPU host **fans out** to two runs: checkpoint cleanup → artifact staging → run failed, and a checkpoint-write training failure|
|batch\_ingest\_node\_loss\_and\_noise\_2026-11-23|24|`{"events": [...]}` wrapper. Missed heartbeat → node lost → run failed → **retry** on another node linked to the failed attempt; standalone noise (metrics push, disk, unrelated heartbeat)|
|batch\_ingest\_schema\_edge\_cases\_2026-11-24|21|Stitching edge cases, each explained in its `message`: legacy top-level refs, field aliases, `+05:30`/`-05:00` offsets and out-of-order rows, microsecond truncation, numeric ids, attributes-vs-legacy precedence, missing / duplicate / self references and unknown parent span (4 unresolved), span without trace, no event\_id, timestamp ties, missing level|
|**streaming/**|||
|stream\_ingest\_serving\_canary\_rollback\_2026-11-18|10|Canary error-rate spike → canary failed → rollback + deploy failed|
|stream\_ingest\_feature\_pipeline\_retries\_2026-11-19|18|Interleaved runs: lookup timeout, retry, validation failure → run failed; parallel healthy run end to end|
|stream\_ingest\_post\_rollout\_regression\_2026-11-21|17|Canary passes, full rollout completes, **then** error rate regresses → automatic rollback + deploy failed; a clean deployment interleaved|
|stream\_ingest\_oom\_retry\_recovery\_2026-11-22|27|GPU memory warning → CUDA OOM → run failed → retry at a smaller batch size succeeds (upstream trace reaches the OOM); an interleaved non-retryable timeout run|
|stream\_ingest\_platform\_day\_2026-11-25|383|A full day with every pattern interleaved: 29 training runs (success, recovered retry, timeout, validation failure, OOM), 11 deployments (clean, canary failure, post-rollout regression), and a midday registry outage that fails two artifact uploads and one deployment, plus monitoring noise. CRLF line endings and blank lines|

### Known gaps in the rules, kept visible on purpose

* An event with a `caused_by_event_id` gets no trace or run sequence link. When the cause
comes from outside the run (registry outage, disk pressure, node loss), the run's earlier
events show as a separate group from its failure chain.
* An event with `span_id` but no `trace_id` is never linked by span and gets no run sequence
link (`evt-edge-016` in the edge-case file; `canary_passed` in the nightly file).



## Relationship rules of Knowledge Graph

|Rule|Line|Created when|
|-|-|-|
|Cause|solid|`attributes.caused_by_event_id` (or legacy top-level) matches exactly one other `event_id`|
|Parent|solid|`attributes.parent_event_id` (or legacy top-level) matches exactly one other `event_id`|
|Parent span|solid|`parent_span_id` names a span in the same trace; links to that span's earliest event at or before this one|
|Span sequence|dashed|adjacent events share `(trace_id, span_id)`|
|Trace sequence|dashed|adjacent events share `trace_id`, and the later one has no link or reference of its own|
|Run sequence|dashed|as trace sequence, using `run_id` for events without a `trace_id`|

A reference that matches nothing, matches several events, or points at itself is listed
as unresolved and shown on the event. No link is guessed for it.

NOTE: Inputs and outputs can be local paths, `/Volumes/...` or `dbfs:/...`.

## Tests

```bash
python -m unittest discover -s tests -v
```

## Stitching the fields that decide how one Log event connects to another Log event

`span_id` → rule `span`
Span tells about the failure in next execution with in the same Service Component, Events with the same trace\_id and span\_id are steps of one operation, so each is chained to the next in time.
The typical case is `feature_lookup_timeout` → `feature_lookup_retried` → `features_loaded` inside one lookup span.
NOTE: A span\_id means nothing without a trace\_id

`trace_id` → rule `trace`
A trace is one end-to-end request or workflow across services. Eg a trace id 'trace-train-5202' covers the queue, feature store, validator, trainer and artifact upload. The code links each event to the previous one in the trace, but only to fill gaps. It skips any event that already has a link or that declares its own linking field.

`run_id` → rule `run`
A run is one pipeline execution, such as `train-5201`. It's used only for events with no trace\_id, as a fallback grouping for services that don't do tracing. When a trace exists, it wins.

`caused_by_event_id` → rule `cause`
The event says "this happened because of that event." It's the strongest link and carries the failure's propagation.
In our sample: `heartbeat_missed` (evt-nl-009) → `training_failed` (evt-nl-010) → `run_failed` (evt-nl-011)
NOTE: This is the root-cause chain. It can cross traces and runs. The heartbeat event has no trace at all, yet it still links into the training run.

`parent_event_id` → rule `parent`
The event says "this was started by that event." It records workflow steps rather than blame:

`data_validation_passed` (evt-nl-004) → `training_started` (evt-nl-005): validation passing triggers training.
`run_failed` (evt-nl-011) → `job_queued` (evt-nl-012): the failure triggered a retry as a new run, train-5202.
NOTE: That second example is how a retry stays connected to the failure that caused it.

`parent_span_id` → rule `parentSpan`
This names a span (a unit of work), not a single event. The code attaches the event to the earliest event of that parent span in the same trace. It records nesting, meaning which operation is inside which:

`job_queued` (span training-run) → `features_requested` (span features-request, parent training-run) → `features_loaded` (span `feature-lookup`, parent `features-request`)
Groupings (dashed lines: time order only)



In short:

`cause` answers why something failed.
`parent` and `parentSpan` answer what started it and what it's part of.
`span`, `trace` and `run` only say what happened next.

That's why the dashboard draws the first three solid and the last three dashed: a dashed line never claims one event caused another.

One more role: `trace_id` or `run_id` becomes the group label on the dashboard canvas when every event in a connected group shares it, so each incident gets a readable name such as trace-train-5202.



### Features that can\\ be introduced to enhance Information Mining - Log Retrival System

1. Health Grid - Reports over all health of a Component\\Service at Data Platform level
2. Introducing comprensive set of 1000's of more Events, per Component\\Service
3. Expanding the Rules Set further to accomodate as per new Events
4. Training Custom Small Language Model to identify errors at Data platform Level
5. Implementing Live Log Ingestion 'Streaming' and Generating Log reports and sending to relevent teams on the fly as the error happens.
6. Databricks AI/BI Dashboards Hosting

