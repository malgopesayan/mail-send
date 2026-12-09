"""PyInstaller entry point (and `python agent/run_agent.py` for running from source)."""
import os
import sys

if not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.main import entry  # noqa: E402

if __name__ == "__main__":
    entry()
