"""Startdatei für das Fenster (Doppelklick oder pythonw DubSync.pyw)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":       # nötig für Hilfsprozesse (mehrere Prozessorkerne): sie laden diese Datei erneut
    import multiprocessing
    multiprocessing.freeze_support()
    from dubsync.launcher import main
    main()
