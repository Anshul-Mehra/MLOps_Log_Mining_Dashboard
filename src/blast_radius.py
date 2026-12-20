"""Blast radius graph for Platform Health, drawn with PyVis (vis-network).

Each node is a service, coloured like the dashboard's event cards by its status. An arrow
A -> B means failures in A caused failures in B, following logged causes only; the number is
how many failure events of B were reached. The same figures sit in the grid above.

PyVis is the only third-party dependency and is optional: without it the dashboard still works
and the panel explains how to install it. The page is built once for the first scope and the
browser swaps in the other scopes' nodes and edges when the selector changes, so the
vis-network library appears in the file only once (inlined, so no network access is needed).
"""

import html
import json
import re

try:
    from pyvis.network import Network
except ImportError:  # optional dependency
    Network = None

# Status colours match styles.css (.graph-node.failure / .success, .level.warning).
STATUS = {
    "Failing": {"background": "#fff7f8", "border": "#d45164"},
    "Degraded": {"background": "#fff4dd", "border": "#b77d24"},
    "Healthy": {"background": "#f5fbf9", "border": "#268773"},
}
OPTIONS = {
    "nodes": {
        "borderWidth": 1.5, "borderWidthSelected": 2.5,
        "margin": {"top": 9, "right": 13, "bottom": 9, "left": 13},
        "shapeProperties": {"borderRadius": 9},
        "font": {"face": "Inter, ui-sans-serif, system-ui, sans-serif", "size": 13, "color": "#191c30"},
        "shadow": {"enabled": True, "color": "rgba(39,48,86,0.10)", "size": 6, "x": 0, "y": 2},
    },
    "edges": {
        "smooth": {"type": "curvedCW", "roundness": 0.18},
        "arrows": {"to": {"enabled": True, "scaleFactor": 0.7}},
        "color": {"color": "#6858da", "highlight": "#4839ba", "hover": "#4839ba"},
        "font": {"size": 10, "color": "#586581", "strokeWidth": 3, "strokeColor": "#f8f9fe", "align": "middle"},
        "selectionWidth": 1,
    },
    "physics": {
        "solver": "forceAtlas2Based",
        "forceAtlas2Based": {"gravitationalConstant": -110, "springLength": 190, "springConstant": 0.05, "centralGravity": 0.06, "avoidOverlap": 0.6},
        "stabilization": {"iterations": 200},
    },
    "interaction": {"hover": True, "tooltipDelay": 120},
    "layout": {"randomSeed": 7},
}
# Runs inside the PyVis page: re-draws the graph when the dashboard posts another scope.
LISTENER = """
<style>
  html, body { margin: 0; background: #f8f9fe; overflow: hidden; }
  #mynetwork { border: 0 !important; background-color: #f8f9fe !important; float: none !important;
    background-image: radial-gradient(#d7dced 1px, transparent 1px); background-size: 15px 15px; }
  div.vis-tooltip { font: 11px/1.5 Inter, ui-sans-serif, system-ui, sans-serif; color: #191c30; background: #fff;
    border: 1px solid #e4e7f0; border-radius: 8px; padding: 7px 9px; box-shadow: 0 4px 15px #252b4e2c; }
</style>
<script>
(function () {
  function ready() { return typeof nodes !== "undefined" && typeof network !== "undefined" && nodes && network; }
  function refit() { if (ready()) network.fit({ animation: false }); }
  // Draw the graph, then fit it to the frame while the layout settles and again when it stops.
  function settle() { [500, 1100, 2000].forEach(function (ms) { setTimeout(refit, ms); }); }
  function apply(message, tries) {
    if (!ready()) {
      if (tries < 30) setTimeout(function () { apply(message, tries + 1); }, 120);
      return;
    }
    nodes.clear(); edges.clear();
    nodes.add(message.nodes); edges.add(message.edges);
    settle();
  }
  window.addEventListener("load", settle);
  window.addEventListener("resize", refit);
  window.addEventListener("message", function (event) {
    if (event.data && event.data.type === "blast") apply(event.data, 0);
  });
})();
</script>
"""


def available():
    return Network is not None


def build_network(rows):
    """A PyVis network for one scope's health rows (also the source of the node/edge data)."""
    net = Network(height="380px", width="100%", bgcolor="#f8f9fe", font_color="#191c30",
                  directed=True, cdn_resources="in_line", heading="")
    known = {row["service"] for row in rows}
    for row in rows:
        style = STATUS[row["status"]]
        net.add_node(
            row["service"], label=row["service"], shape="box",
            color={"background": style["background"], "border": style["border"],
                   "highlight": {"background": style["background"], "border": "#7266ea"},
                   "hover": {"background": style["background"], "border": "#7266ea"}},
            title=(f'{row["service"]}\n{row["status"]} · {row["failure_rate"]:.1%} '
                   f'({row["failures"]} of {row["events"]} events)\nBlast radius: {len(row["impacted"])}'))
    for row in rows:
        for other, count in sorted(row.get("impact_counts", {}).items()):
            if other in known:
                net.add_edge(row["service"], other, label=str(count), width=1.4 + min(count, 8) * 0.25,
                             title=f'{row["service"]} failures caused {count} failure events in {other}')
    return net


def blast_graph(scopes):
    """Return {"frame": iframe HTML or None, "data": JSON of every scope's nodes and edges}."""
    if Network is None:
        return {"frame": None, "data": "{}"}
    networks = {item["scope"]: build_network(item["rows"]) for item in scopes}
    data = {name: {"nodes": net.nodes, "edges": net.edges} for name, net in networks.items()}
    page = networks[scopes[0]["scope"]].generate_html(notebook=False)
    # PyVis always adds Bootstrap from a CDN; the graph does not need it, and the page must work offline.
    page = re.sub(r"<link\s[^>]*bootstrap[^>]*/>|<script\s[^>]*bootstrap[^>]*></script>", "", page)
    page = page.replace("</body>", LISTENER + "</body>", 1)
    frame = (f'<iframe id="blast-frame" class="blast-frame" title="Blast radius graph" '
             f'sandbox="allow-scripts" srcdoc="{html.escape(page, quote=True)}"></iframe>')
    # "<" is escaped so event text can never close the <script> element.
    return {"frame": frame, "data": json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")}
