(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const LINEAGE = JSON.parse($("dashboard-data").textContent);
  const byOrder = (a, b) => a.dataset.order - b.dataset.order;
  const nodes = [...document.querySelectorAll(".graph-node")].sort(byOrder);
  const edges = [...document.querySelectorAll(".graph-layer .edge")].sort(byOrder);
  const groups = [...document.querySelectorAll(".graph-group")];
  const rows = [...document.querySelectorAll("#timeline tr[data-key]")];
  const nodeOf = new Map(nodes.map(node => [node.dataset.key, node]));
  const edgeOf = new Map(edges.map(edge => [edge.dataset.key, edge]));
  const isShown = element => element && !element.hasAttribute("hidden");
  const plural = (n, word) => `${n} ${n === 1 ? word : word + "s"}`;
  let selected = null, path = null, zoom = 1, autoFit = true;

  function readTime(id) {
    const value = $(id).value;
    return value ? Date.parse(value + "Z") : null;
  }

  // Trace path sets come from Python; "both" is the event's connected group.
  function lineage(anchor, direction) {
    if (direction === "both") {
      const group = nodeOf.get(anchor).dataset.group;
      return new Set(nodes.filter(n => n.dataset.group === group).map(n => n.dataset.key));
    }
    const list = LINEAGE[direction === "upstream" ? "up" : "down"][anchor];
    return new Set([anchor, ...list.map(String)]);
  }

  function render() {
    const from = readTime("from-filter"), to = readTime("to-filter");
    const invalid = from !== null && to !== null && from > to;
    $("filter-error").hidden = !invalid;
    if (invalid) { $("filter-error").textContent = "The start time must be at or before the end time."; return; }
    const service = $("service-filter").value, host = $("host-filter").value, type = $("type-filter").value;
    const matched = new Set(nodes.filter(n => {
      const d = n.dataset;
      return (!service || d.service === service) && (!host || d.host === host) && (!type || d.type === type) &&
        (from === null || +d.time >= from) && (to === null || +d.time <= to);
    }).map(n => n.dataset.key));
    if (path && !matched.has(path.anchor)) path = null;
    const visible = path ? new Set([...lineage(path.anchor, path.direction)].filter(k => matched.has(k))) : matched;

    // Metrics describe the filtered dataset (not the traced path).
    const inFilter = nodes.filter(n => matched.has(n.dataset.key));
    $("metric-events").textContent = inFilter.length;
    $("metric-services").textContent = new Set(inFilter.map(n => n.dataset.service)).size;
    $("metric-edges").textContent = edges.filter(e => matched.has(e.dataset.source) && matched.has(e.dataset.target)).length;
    $("metric-failures").textContent = inFilter.filter(n => n.dataset.status === "failure").length;

    for (const n of nodes) n.toggleAttribute("hidden", !visible.has(n.dataset.key));
    for (const e of edges) e.toggleAttribute("hidden", !(visible.has(e.dataset.source) && visible.has(e.dataset.target)));
    let last = null;
    for (const g of groups) {
      const count = nodes.filter(n => n.dataset.group === g.dataset.group && isShown(n)).length;
      g.toggleAttribute("hidden", count === 0);
      g.querySelector(".graph-group-count").textContent = plural(count, "event");
      g.classList.remove("is-last");
      if (count) last = g;
    }
    last?.classList.add("is-last");
    const empty = visible.size === 0;
    $("graph-empty").hidden = !empty;
    $("graph-scale").hidden = empty;
    for (const id of ["zoom-out", "zoom-in", "zoom-fit"]) $(id).disabled = empty;

    for (const r of rows) r.toggleAttribute("hidden", !visible.has(r.dataset.key));
    $("timeline-empty").hidden = !empty;
    $("timeline-count").textContent = plural(visible.size, "event");

    for (const b of document.querySelectorAll("[data-neighbor]")) b.toggleAttribute("hidden", !isShown(edgeOf.get(b.dataset.selectEdge)));
    for (const d of document.querySelectorAll("details.neighbors")) {
      const count = d.querySelectorAll("[data-neighbor]:not([hidden])").length;
      d.hidden = count === 0;
      d.querySelector("summary").textContent = plural(count, "relationship");
    }

    $("trace-path").setAttribute("aria-pressed", String(Boolean(path)));
    $("trace-path").querySelector("span").textContent = path ? "Show all" : "Trace path";
    $("path-direction").hidden = !path;
    const anchor = path && nodeOf.get(path.anchor);
    $("graph-hint").textContent = anchor ? `${plural(visible.size, "event")} connected to ${anchor.dataset.title}`
      : "Select a node or an edge to see its evidence.";

    const current = selected && (selected.kind === "edge" ? edgeOf : nodeOf).get(selected.key);
    if (!isShown(current)) selected = defaultSelection();
    showSelection();
    fit();
    $("graph-viewport").scrollTo(0, 0);
  }

  // Same preference as before: first logged cause, else first failure, else first event.
  function defaultSelection() {
    const cause = edges.find(e => e.dataset.rule === "cause" && isShown(e));
    if (cause) return { kind: "edge", key: cause.dataset.key };
    const shown = nodes.filter(isShown);
    const node = shown.find(n => n.dataset.status === "failure") ?? shown[0];
    return node ? { kind: "node", key: node.dataset.key } : null;
  }

  function showSelection() {
    const edge = selected?.kind === "edge" ? edgeOf.get(selected.key) : null;
    const nodeKey = selected?.kind === "node" ? selected.key : null;
    for (const n of nodes) {
      const active = n.dataset.key === nodeKey;
      n.classList.toggle("is-selected", active);
      n.classList.toggle("is-endpoint", !!edge && (edge.dataset.source === n.dataset.key || edge.dataset.target === n.dataset.key));
      n.setAttribute("aria-pressed", String(active));
    }
    for (const e of edges) {
      e.classList.toggle("selected", e === edge);
      e.setAttribute("aria-pressed", String(e === edge));
    }
    for (const r of rows) {
      const active = r.dataset.key === nodeKey;
      r.classList.toggle("is-selected", active);
      r.querySelector("button").setAttribute("aria-pressed", String(active));
    }
    for (const p of document.querySelectorAll(".evidence-item")) p.hidden = true;
    const panel = selected && $(`ev-${selected.kind}-${selected.key}`);
    $("evidence-none").hidden = Boolean(panel);
    if (panel) {
      panel.hidden = false;
      for (const pre of panel.querySelectorAll("pre[data-raw-of]")) {
        if (!pre.childElementCount) pre.innerHTML = `<code>${$("raw-" + pre.dataset.rawOf).innerHTML}</code>`;
      }
    }
    const badge = $("evidence-count");
    badge.hidden = !panel;
    badge.textContent = plural(selected?.kind === "edge" ? 2 : 1, "event");
    $("trace-path").disabled = !selected;
    $("evidence").scrollTop = 0;
  }

  function select(kind, key) {
    const hadFocus = $("evidence").contains(document.activeElement);
    selected = { kind, key: String(key) };
    showSelection();
    if (hadFocus) $("inspector-title").focus({ preventScroll: true });
  }

  function startPath(anchor) {
    if (anchor === undefined || anchor === null) return;
    path = { anchor: String(anchor), direction: "both" };
    $("path-direction").value = "both";
    render();
  }

  function fit() {
    if ($("graph-scale").hidden) return;
    const viewport = $("graph-viewport"), stage = $("graph-stage"), scale = $("graph-scale");
    const width = +stage.dataset.width;
    if (autoFit) zoom = Math.min(1, Math.max(.65, (viewport.clientWidth - 8) / width));
    stage.style.transform = `scale(${zoom})`;
    stage.style.transformOrigin = "top left";
    scale.style.width = Math.ceil(width * zoom) + "px";
    scale.style.height = Math.ceil(stage.offsetHeight * zoom) + "px";
    scale.style.marginInline = scale.offsetWidth < viewport.clientWidth ? "auto" : "0";
    $("zoom-value").textContent = Math.round(zoom * 100) + "%";
    $("zoom-out").disabled = zoom <= .55;
    $("zoom-in").disabled = zoom >= 1.6;
  }

  function setZoom(change) {
    autoFit = false;
    zoom = Math.max(.55, Math.min(1.6, zoom + change));
    fit();
  }

  document.addEventListener("click", event => {
    const target = event.target.closest("[data-select-node], [data-select-edge], [data-trace-from], [data-raw-tab], .graph-node, .edge");
    if (!target) return;
    if (target.dataset.traceFrom !== undefined) {
      startPath(target.dataset.traceFrom);
      $("trace-path").focus({ preventScroll: true });
    } else if (target.dataset.rawTab) {
      const panel = target.closest(".evidence-item");
      for (const tab of panel.querySelectorAll("[data-raw-tab]")) tab.setAttribute("aria-pressed", String(tab === target));
      for (const pre of panel.querySelectorAll("pre[data-raw]")) pre.hidden = pre.dataset.raw !== target.dataset.rawTab;
    } else if (target.dataset.selectEdge) {
      select("edge", target.dataset.selectEdge);
    } else if (target.dataset.selectNode) {
      select("node", target.dataset.selectNode);
      if (target.classList.contains("table-event") && window.matchMedia("(max-width: 820px)").matches) {
        $("inspector-title").scrollIntoView({ block: "start" });
      }
    } else if (target.classList.contains("graph-node")) {
      select("node", target.dataset.key);
    } else {
      select("edge", target.dataset.key);
    }
  });
  for (const e of edges) {
    e.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select("edge", e.dataset.key); }
    });
  }

  $("filters-form").addEventListener("submit", event => event.preventDefault());
  $("filters-form").addEventListener("change", render);
  const reset = () => { $("filters-form").reset(); render(); };
  $("reset-filters").addEventListener("click", reset);
  $("empty-reset")?.addEventListener("click", reset);
  $("trace-path").addEventListener("click", () => {
    if (path) { path = null; render(); return; }
    startPath(selected?.kind === "node" ? selected.key : edgeOf.get(selected?.key)?.dataset.target);
  });
  $("path-direction").addEventListener("change", event => {
    if (!path) return;
    path.direction = event.target.value;
    render();
  });
  $("zoom-out").addEventListener("click", () => setZoom(-.15));
  $("zoom-in").addEventListener("click", () => setZoom(.15));
  $("zoom-fit").addEventListener("click", () => { autoFit = true; fit(); $("graph-viewport").scrollTo(0, 0); });
  new ResizeObserver(fit).observe($("graph-viewport"));
  render();
  setupPane();
  setupHealth();
  setupImport();

  // ---- Side pane and its three views ------------------------------------
  function setupPane() {
    const root = document.documentElement, pane = $("side-pane");
    const narrow = window.matchMedia("(max-width: 820px)");
    const views = ["files", "graph", "health"];
    // Storage can be unavailable (file://, private windows); the pane still works.
    const stored = () => { try { return localStorage.getItem("pane") === "collapsed"; } catch { return false; } };
    let collapsed = stored(), open = false;

    const paint = () => {
      root.classList.toggle("pane-collapsed", collapsed && !narrow.matches);
      root.classList.toggle("pane-visible", open && narrow.matches);
      pane.inert = narrow.matches && !open;
      $("pane-backdrop").hidden = !(open && narrow.matches);
      $("pane-open").setAttribute("aria-expanded", String(open));
      const label = narrow.matches ? "Close pane" : collapsed ? "Expand pane" : "Collapse pane";
      $("pane-toggle").setAttribute("aria-label", label);
      $("pane-toggle").title = label;
      $("pane-toggle").setAttribute("aria-expanded", String(narrow.matches ? open : !collapsed));
    };

    // The server's home page starts on the file list; a chosen log starts on its graph.
    const show = () => {
      const home = "graph";
      const hash = location.hash.slice(1);
      const view = views.includes(hash) ? hash : home;
      for (const name of views) $(`view-${name}`).hidden = name !== view;
      for (const link of document.querySelectorAll(".pane-button")) {
        if (link.dataset.view === view) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
      }
      open = false;
      paint();
      window.scrollTo(0, 0);
    };

    $("pane-toggle").addEventListener("click", () => {
      if (narrow.matches) { open = false; paint(); $("pane-open").focus(); return; }
      collapsed = !collapsed;
      try { localStorage.setItem("pane", collapsed ? "collapsed" : "open"); } catch { /* not saved */ }
      paint();
    });
    $("pane-open").addEventListener("click", () => { open = true; paint(); $("pane-toggle").focus(); });
    $("pane-backdrop").addEventListener("click", () => { open = false; paint(); });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && open) { open = false; paint(); $("pane-open").focus(); }
    });
    // Clicking the current section does not change the hash, so close the drawer here.
    for (const link of document.querySelectorAll(".pane-button")) {
      link.addEventListener("click", () => { open = false; paint(); });
    }
    for (const button of document.querySelectorAll("#view-files .segment")) {
      button.addEventListener("click", () => {
        const folder = button.dataset.folder;
        for (const other of document.querySelectorAll("#view-files .segment")) other.setAttribute("aria-pressed", String(other === button));
        for (const group of document.querySelectorAll(".file-group")) group.hidden = Boolean(folder) && group.dataset.folder !== folder;
      });
    }
    narrow.addEventListener("change", () => { open = false; paint(); });
    window.addEventListener("hashchange", show);
    show();
    // Animate only later changes, not the saved state being restored on load.
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.add("pane-ready")));
  }

  // ---- Platform Health: All / Batch / Streaming selector ------------------
  // Python renders one grid per scope and the graph data for each; this only shows one and
  // tells the blast radius frame (a PyVis page) which nodes and edges to draw.
  function setupHealth() {
    const buttons = [...document.querySelectorAll("[data-scope-button]")];
    if (!buttons.length) return;
    const frame = $("blast-frame"), source = $("blast-data");
    const graphs = source ? JSON.parse(source.textContent) : {};
    const show = scope => {
      for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.scopeButton === scope));
      for (const panel of document.querySelectorAll(".health-scope")) panel.hidden = panel.dataset.scope !== scope;
      if (frame && graphs[scope]) frame.contentWindow.postMessage({ type: "blast", ...graphs[scope] }, "*");
    };
    for (const b of buttons) b.addEventListener("click", () => show(b.dataset.scopeButton));
  }

  // ---- Import dialog (only present when served by server.py) -------------
  // The page never parses logs itself: it sends the text to the Python server,
  // which validates and stitches it, then navigates to the new dashboard URL.
  function setupImport() {
    const dialog = $("import-dialog");
    if (!dialog) return;
    const maxBytes = Number(dialog.dataset.maxBytes);
    const error = $("import-error");
    const fail = message => { error.textContent = message; error.hidden = false; };
    const syncDownload = () => {
      const key = $("sample-select").value;
      $("download-sample").hidden = !key;
      if (key) $("download-sample").href = "/dataset/" + key.split("/").map(encodeURIComponent).join("/");
    };
    const open = () => {
      $("log-file").value = "";
      $("log-text").value = "";
      error.hidden = true;
      $("import-events").disabled = false;
      syncDownload();
      dialog.showModal();
    };
    $("open-import").addEventListener("click", open);
    for (const control of document.querySelectorAll("[data-open-import]")) control.addEventListener("click", open);
    $("close-import").addEventListener("click", () => dialog.close());
    $("sample-select").addEventListener("change", syncDownload);
    $("load-sample").addEventListener("click", () => {
      const key = $("sample-select").value;
      if (key) location.href = "/?sample=" + encodeURIComponent(key);
    });
    $("log-text").addEventListener("input", () => {
      if ($("log-text").value.trim()) $("log-file").value = "";
      error.hidden = true;
    });
    $("log-file").addEventListener("change", () => {
      if ($("log-file").files.length) $("log-text").value = "";
      error.hidden = true;
    });
    $("import-events").addEventListener("click", async () => {
      const file = $("log-file").files[0];
      if (file && file.size > maxBytes) return fail("Use a log file that is 2 MB or smaller.");
      const text = file ? await file.text() : $("log-text").value;
      if (!text.trim()) return fail("Choose a log file or paste some events first.");
      $("import-events").disabled = true;
      error.hidden = true;
      try {
        const response = await fetch("/api/upload", {
          method: "POST",
          headers: { "Content-Type": "text/plain; charset=utf-8", "X-Filename": encodeURIComponent(file?.name ?? "Pasted logs") },
          body: text,
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(result.error || `The server returned HTTP ${response.status}.`);
        location.href = result.url;
      } catch (failure) {
        fail(failure.message === "Failed to fetch" ? "The dashboard server is not running. Start it with: python run_dashboard.py" : failure.message);
        $("import-events").disabled = false;
      }
    });
    if (!nodes.length) open();
    if (/[?&]upload=/.test(location.search)) {
      const unresolved = document.querySelectorAll(".notice-inline").length;
      const notice = $("notice");
      notice.textContent = `Loaded ${plural(nodes.length, "event")}.` + (unresolved ? ` ${plural(unresolved, "unresolved reference")}.` : "");
      notice.hidden = false;
      setTimeout(() => { notice.hidden = true; }, 4200);
    }
  }
})();
