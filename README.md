# MLOps Data Platform Log mining System

![alt text](log_mining_snapshot.png)

This above dashboard Correlates Logs of 7 different ML Ops Services into one cohesive Knowledge Graph

---------------     ----------------      ---------------      ----------------     -----------------      ----------     --------------
 Orchestrator  --->  Data Validator  --->  Feature-Store  --->  Model Training --->  Model Registery  --->  Serving  --->  Monitoring
---------------     ----------------      ---------------      ----------------     -----------------      ----------     --------------
      |                    |                     |                     |                    |                  |               |
    Logs         +       Logs         +         Logs         +       Logs         +        Logs         +     Logs      +     Logs        = Knowledge Graph (Error Graph)
                                                                                                                                            Platform health
                                                                                                                                            Blast Radius
                                                                                                                                            Root Cause Analysis   


This is Log Mining Dashboard that creates evidence-linked Knowledge graph, Shows platform Health, Identifies Blast Radius, Shows Root Cause Analysis < 1 minute
so L1 L2 Support Engineers, higher Management can trace a failure back to its cause across services, runs and hosts. 

All logic is in Python 3.9+ and uses only the standard library, except the Blast radius graph, which
needs [PyVis](https://pyvis.readthedocs.io/) (optional: without it the rest of the dashboard still works). The same code serves
the interactive dashboard on your machine.

## Quick start

You need Python 3.9 or newer. To draw the Blast radius graph, install PyVis once with `pip install pyvis`
(or `pip install -e .`, see below). Nothing else needs installing.

From the project root (the folder that holds `run_dashboard.py`):

```bash
python run_dashboard.py --open          # starts the server and opens your browser
python run_dashboard.py --port 8080     # use another port
```

Use `python3` (macOS, Linux) or `py` (Windows) if `python` is not found. The dashboard is at
http://127.0.0.1:8000/. Press Ctrl+C to stop it.

The code lives directly under `src/`, so the package-style `python -m ...` form is not used.
Run the source folder instead: `python src` (same as `python src serve`) starts the server and
`python src export <logs>` runs the batch export.

## Sections
A sliding pane on the left switches between three views.

* **Log files** lists every file under `dataset/` (plus logs imported in this session), each with an Open Knowledge graph button.
* **Knowledge graph** is the event graph, evidence inspector and timeline.
* **Platform Health** is one row per service. A selector above the grid switches between **All** (the default), **Batch**
  (`dataset/batch/`) and **Streaming** (`dataset/streaming/`); the summary tiles and the Blast radius graph follow it.
  Imported logs are not counted.

### How Platform Health is calculated

Below the grid, a **Blast radius** graph (PyVis) draws the same data: each service is a node coloured by its status, and an
arrow A → B means failures in A caused failures in B, with the number of failure events reached. It is drawn from the
logged-cause links only and follows the selector.

|Column|Meaning|
|-|-|
|Status|Failing above a 50% failure rate, Degraded with any failure, otherwise Healthy|
|Failures / Failure rate|Failure events of the service / all its events|
|Blast radius / Impacted services|Other services with failures caused by this one, following logged causes only|
|Most common failure|Most frequent failing event type, with its count|
|Last failure (UTC)|Time of the latest failure|
|Depends on|Declared in `src/assets/service_dependencies.json`, edit it to match your platform|

## Export without a server

Writes the graph JSON and a standalone HTML dashboard to `output/`.

```bash
python tools/mlops_data_platform_log_mining_dashboard.py dataset/batch/batch_ingest_disk_pressure_2026-11-22.json
```

Without a file name it uses the training and deploy scenario, or the first log in `dataset/` if that
file is absent. In a standalone file, Platform Health covers only the exported log.
Add `-o` and `--html` to choose output paths, and `--help` to see the filters.

## Install as a package (optional)

```bash
pip install -e .
mlops-knowledge-graph --open
```

This also installs PyVis. It installs two commands: `mlops-knowledge-graph` (the dashboard server, formerly
`failure-graph-serve`) and `failure-graph-export` (the batch export).

With a regular `pip install .`, `dataset/` is not part of the package, so pass
`--dataset-dir /path/to/dataset` to the server (`--data-dir` still works as an alias) and a log
path to `failure-graph-export`.

## Troubleshooting

|What you see|Fix|
|-|-|
|`ModuleNotFoundError: No module named 'log_mining…'` (or `dashboard`, `health`, `server`, `export`)|Files are missing from `src/`. Compare it with the project layout below. When copying an update over the project, merge folders; do not replace them.|
|`No module named …` when running `python -m …`|There is no package folder any more. Use `python src`, `python run_dashboard.py` or the installed `mlops-knowledge-graph` command.|
|`can't open file 'run_dashboard.py'`|Change to the project root first.|
|`could not start the server`|The port is in use. Run with `--port 8080`.|
|Page shows `{{...}}` placeholders|You opened `src/assets/dashboard.html` directly. It is a template; start the server instead.|
|Log files view is empty|Put `.json`, `.ndjson` or `.jsonl` logs under `dataset/batch/` or `dataset/streaming/`.|

## Project layout
```
failure-graph-explorer/
├── run_dashboard.py                  # start the dashboard
├── pyproject.toml                    # package metadata; installs mlops-knowledge-graph and failure-graph-export
├── src/                              # all code lives directly here (no package folder)
│   ├── __init__.py                   # public API
│   ├── __main__.py                   # python src [serve|export]
│   ├── health.py                     # Platform Health figures, All/Batch/Streaming scopes, file summaries
│   ├── blast_radius.py               # Blast radius graph (PyVis)
│   ├── dashboard.py                  # graph → self-contained HTML
│   ├── server.py                     # local web server: dashboard, log import, downloads
│   ├── export.py                     # batch export: graph JSON + standalone HTML
│   ├── log_mining/
│   │   ├── __init__.py
│   │   └── rule_based/
│   │       ├── __init__.py
│   │       └── correlation_rules.py  # parsing, validation, relationship rules, filter/traverse/layout
│   └── assets/
│       ├── __init__.py               # makes the folder readable through importlib.resources
│       ├── dashboard.html            # page template
│       ├── dashboard.js              # view behaviour: pane, filters, selection
│       ├── import_dialog.html
│       ├── service_dependencies.json
│       └── styles.css
├── tools/mlops_data_platform_log_mining_dashboard.py   # export entry point
├── schemas/event_catalog.json        # event types and their required/optional attributes
├── dataset/
│   ├── batch/                        # JSON arrays (or {"events": [...]}), one file per window
│   └── streaming/                    # NDJSON, one event per line
├── tests/test_knowledge_graph.py
└── output/                           # generated files (git-ignored)
```

The relationship rules (formerly `stitching.py`) are in
`src/log_mining/rule_based/correlation_rules.py`. The other modules import them with
`from log_mining.rule_based.correlation_rules import ...`, so `src/` must be on `sys.path`.
`run_dashboard.py`, `python src` and `tools/` do this for you; so does `pip install`.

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
|stream\_ingest\_feature\_pipeline\_retries\_2026-11-19|18|Interleaved runs: lookup timeout, retry, trainer-side input validation failure → run failed; parallel healthy run end to end|
|stream\_ingest\_post\_rollout\_regression\_2026-11-21|17|Canary passes, full rollout completes, **then** error rate regresses → automatic rollback + deploy failed; a clean deployment interleaved|
|stream\_ingest\_oom\_retry\_recovery\_2026-11-22|27|GPU memory warning → CUDA OOM → run failed → retry at a smaller batch size succeeds (upstream trace reaches the OOM); an interleaved non-retryable timeout run|
|stream\_ingest\_platform\_day\_2026-11-25|383|A full day with every pattern interleaved: 29 training runs (success, recovered retry, timeout, validation failure, OOM), 11 deployments (clean, canary failure, post-rollout regression), and a midday registry outage that fails two artifact uploads and one deployment, plus monitoring noise. CRLF line endings and blank lines|
|stream\_ingest\_gpu\_driver\_crash\_loop\_2026-11-26|440|110 consecutive training attempts on gpu-worker-02/03: CUDA OOM → training failed → run failed. Gives the `trainer` service a failure rate above 50%, so it shows **Failing** in Platform Health|

Input-validation failures (`data_validation_failed`) are logged by the `trainer` service, so the `data-validator`
service has no failures and shows **Healthy** in Platform Health.

### Known gaps in the rules, kept visible on purpose

* An event with a `caused_by_event_id` gets no trace or run sequence link. When the cause
comes from outside the run (registry outage, disk pressure, node loss), the run's earlier
events show as a separate group from its failure chain.
* An event with `span_id` but no `trace_id` is never linked by span and gets no run sequence
link (`evt-edge-016` in the edge-case file; `canary_passed` in the nightly file).



## Relationship rules of Knowledge Graph

Implemented in `src/log_mining/rule_based/correlation_rules.py`.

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

The scenario tests expect all the files listed under Scenarios. With only some of them in
`dataset/`, those tests fail even though the dashboard runs.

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

1. Introducing comprensive set of 1000's of more Events, per Component\\Service
2. Expanding the Rules Set further to accomodate as per new Events
3. Training Custom Small Language Model to identify errors at Data platform Level
4. Implementing Live Log Ingestion 'Streaming' and Generating Log reports and sending to relevent teams on the fly as the error happens.
5. Databricks AI/BI Dashboards Hosting

