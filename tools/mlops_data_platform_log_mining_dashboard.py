"""Export graph JSON and a standalone dashboard for one log file.

   All logic lives in src/.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from export import main

if __name__ == "__main__":
    main()
