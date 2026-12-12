"""Startdatei für das Fenster (Doppelklick oder pythonw DubSync.pyw)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dubsync.launcher import main  # noqa: E402

main()
