"""Local dashboard server: http://127.0.0.1:8000/

Standard library only. All parsing and stitching happens here in Python; the
browser only displays the HTML this server renders.

Routes
  GET  /                      dashboard for the default bundled scenario
  GET  /?sample=batch/x.json  dashboard for a bundled log file under dataset/
  GET  /?upload=<id>          dashboard for logs imported in this session
  GET  /graph.json?...        the stitched graph for the same dataset, as JSON
  GET  /dataset/<folder>/<file>  download a bundled log file
  GET  /healthz               liveness check
  POST /api/upload            body = JSON or NDJSON log text; header
                              X-Filename = display name. Returns
                              {"url": "/?upload=<id>"} or {"error": "..."}.

Imported logs are kept in memory only (the most recent MAX_UPLOADS) and are
lost when the server stops. The server binds to 127.0.0.1 by default so it is
not reachable from other machines.
"""

import argparse
from collections import OrderedDict, defaultdict
import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser

from dashboard import render_dashboard
from health import file_summary, health_scopes
from log_mining.rule_based.correlation_rules import MAX_BYTES, build_graph, load_events, parse_events

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET_DIR = PROJECT_ROOT / "dataset"
DEFAULT_SAMPLE = "batch/batch_ingest_training_and_deploy_2026-11-17.json"
LOG_SUFFIXES = {".json", ".ndjson", ".jsonl"}
MAX_UPLOADS = 20
EMPTY_GRAPH = {"nodes": [], "edges": [], "unresolved_references": [], "events": []}


class DashboardServer(ThreadingHTTPServer):
    """HTTP server that knows the bundled samples and keeps imported logs."""

    daemon_threads = True

    def __init__(self, address, dataset_dir, quiet=False):
        super().__init__(address, DashboardHandler)
        self.quiet = quiet
        self.dataset_dir = Path(dataset_dir).resolve()
        # Only files found here can be opened by name, which also rules out
        # path traversal: a ?sample= value is looked up, never joined to a path.
        self.samples = {
            path.relative_to(self.dataset_dir).as_posix(): path
            for path in sorted(self.dataset_dir.rglob("*"))
            if path.is_file() and path.suffix.lower() in LOG_SUFFIXES
        } if self.dataset_dir.is_dir() else {}
        self.uploads = OrderedDict()  # id -> (display name, parsed events)
        self.lock = threading.Lock()

    def default_sample(self):
        if DEFAULT_SAMPLE in self.samples:
            return DEFAULT_SAMPLE
        return next(iter(self.samples), None)

    def store_upload(self, name, parsed):
        upload_id = secrets.token_urlsafe(9)
        with self.lock:
            self.uploads[upload_id] = (name, parsed)
            while len(self.uploads) > MAX_UPLOADS:
                self.uploads.popitem(last=False)
        return upload_id

    def overview(self):
        """Stitch every bundled file for the Log files and Platform Health views.

        Read on each page load, so edits to the files show on refresh. Health
        (All, Batch, Streaming) counts bundled files only; imports are listed but not added, so that
        importing a copy of a bundled file cannot double its failures.
        """
        files, by_folder, errors = [], defaultdict(list), []
        for key, path in self.samples.items():
            folder = key.rpartition("/")[0] or "logs"
            try:
                graph = build_graph(*load_events(path))
            except (OSError, ValueError, RecursionError) as error:
                errors.append((key, str(error)))
                continue
            by_folder[folder].append(graph)
            files.append(file_summary(f"sample={key}", path.name, folder, graph))
        with self.lock:
            uploads = list(self.uploads.items())
        for upload_id, (name, parsed) in uploads:
            files.append(file_summary(f"upload={upload_id}", name, "imported", build_graph(*parsed)))
        return {"files": files, "health": health_scopes(by_folder), "errors": errors}

    def get_upload(self, upload_id):
        with self.lock:
            return self.uploads.get(upload_id)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "FailureGraphExplorer/1.0"

    # ---- helpers -------------------------------------------------------------
    def send_body(self, status, body, content_type, extra_headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, status, payload):
        self.send_body(status, json.dumps(payload), "application/json; charset=utf-8")

    def send_text(self, status, message):
        self.send_body(status, message + "\n", "text/plain; charset=utf-8")

    def resolve_dataset(self, query):
        """Map the query string to (display name, graph, server-context dict).

        Returns None when the requested sample or upload does not exist.
        """
        server = self.server
        upload_id = query.get("upload", [None])[0]
        sample = query.get("sample", [None])[0]
        if upload_id:
            stored = server.get_upload(upload_id)
            if stored is None:
                return None
            name, (events, raw_events) = stored
            context = {"current": None, "query": f"upload={upload_id}"}
        else:
            sample = sample or server.default_sample()
            if sample is None:
                return "No logs loaded", EMPTY_GRAPH, {"samples": [], "current": None, "query": ""}
            if sample not in server.samples:
                return None
            name = Path(sample).name
            events, raw_events = load_events(server.samples[sample])
            context = {"current": sample, "query": f"sample={sample}"}
        context["samples"] = list(server.samples)
        return name, build_graph(events, raw_events), context

    # ---- routes --------------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        try:
            if url.path in ("/", "/index.html"):
                dataset = self.resolve_dataset(query)
                if dataset is None:
                    return self.send_text(HTTPStatus.NOT_FOUND, "That log set was not found. Imported logs are lost when the server restarts. Open / to start again.")
                name, graph, context = dataset
                context["overview"] = self.server.overview()
                return self.send_body(HTTPStatus.OK, render_dashboard(graph, name, server=context), "text/html; charset=utf-8")
            if url.path == "/graph.json":
                dataset = self.resolve_dataset(query)
                if dataset is None:
                    return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Log set not found."})
                name, graph, _ = dataset
                filename = Path(name).stem + ".graph.json"
                return self.send_body(HTTPStatus.OK, json.dumps(graph, indent=2), "application/json; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{filename}"'})
            if url.path.startswith("/dataset/"):
                key = unquote(url.path[len("/dataset/"):])
                path = self.server.samples.get(key)
                if path is None:
                    return self.send_text(HTTPStatus.NOT_FOUND, "Not found.")
                content_type = mimetypes.guess_type(path.name)[0] or "application/x-ndjson"
                return self.send_body(HTTPStatus.OK, path.read_bytes(), content_type,
                                      {"Content-Disposition": f'attachment; filename="{path.name}"'})
            if url.path == "/healthz":
                return self.send_text(HTTPStatus.OK, "ok")
            return self.send_text(HTTPStatus.NOT_FOUND, "Not found.")
        except (OSError, ValueError) as error:
            return self.send_text(HTTPStatus.INTERNAL_SERVER_ERROR, f"Could not load the logs: {error}")

    def do_POST(self):
        if urlsplit(self.path).path != "/api/upload":
            return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "The upload had no Content-Length."})
        if length > MAX_BYTES:
            self.close_connection = True
            return self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Use a log file that is 2 MB or smaller."})
        body = self.rfile.read(length)
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "The log file must be UTF-8 text."})
        name = unquote(self.headers.get("X-Filename", "")).strip()[:200] or "Imported logs"
        try:
            parsed = parse_events(text)
        except (ValueError, RecursionError) as error:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        upload_id = self.server.store_upload(name, parsed)
        return self.send_json(HTTPStatus.OK, {"url": f"/?upload={upload_id}", "events": len(parsed[0])})

    def log_message(self, format, *args):
        # One concise line per request instead of the default timestamped log.
        if not self.server.quiet:
            print(f"  {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}")


def serve(host="127.0.0.1", port=8000, dataset_dir=DEFAULT_DATASET_DIR, open_browser=False):
    """Start the dashboard server and block until Ctrl+C."""
    httpd = DashboardServer((host, port), dataset_dir)
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"Knowledge Graph Explorer running at {url}")
    print(f"Bundled log files: {len(httpd.samples)} from {httpd.dataset_dir}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="mlops-knowledge-graph", description="Serve the Knowledge Graph Explorer dashboard locally.")
    parser.add_argument("--host", default="127.0.0.1", help="Interface to bind (default 127.0.0.1, this machine only)")
    parser.add_argument("--port", type=int, default=8000, help="Port (default 8000)")
    parser.add_argument("--dataset-dir", "--data-dir", dest="dataset_dir", default=str(DEFAULT_DATASET_DIR), help="Folder of bundled .json/.ndjson logs to offer")
    parser.add_argument("--open", action="store_true", help="Open the dashboard in your browser")
    args = parser.parse_args(argv)
    try:
        serve(args.host, args.port, args.dataset_dir, args.open)
    except OSError as error:
        parser.exit(1, f"Error: could not start the server on {args.host}:{args.port}: {error}\n")
