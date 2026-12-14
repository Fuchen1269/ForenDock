"""Isolated daemon entry point. Resolve code from the shipped runtime, never from the case."""
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/daemon"))
    from forendock.server import main
    sys.exit(main())
