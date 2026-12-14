"""Isolated Python entry point shared by the CLI and generated host configurations."""
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/daemon"))
    from forendock.cli import main
    sys.exit(main())
