"""python -m knowledge_graph_explorer [serve|export] ...

    serve   (default) run the dashboard at http://127.0.0.1:8000/
    export  write graph JSON and a standalone dashboard for a log file
"""

import sys

from . import export, server


def main():
    args = sys.argv[1:]
    if args and args[0] == "export":
        return export.main(args[1:])
    if args and args[0] == "serve":
        args = args[1:]
    return server.main(args)


if __name__ == "__main__":
    main()
