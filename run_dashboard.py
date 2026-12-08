"""Start the dashboard at http://127.0.0.1:8000/ from a checkout, no install needed.

    python run_dashboard.py --open     
    python run_dashboard.py --port 8080 # If you want to bind to a specific port
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from knowledge_graph_explorer.server import main  # noqa: E402

if __name__ == "__main__":
    main()
