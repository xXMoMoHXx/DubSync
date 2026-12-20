import sys

if __name__ == "__main__":       # nötig für Hilfsprozesse (mehrere Prozessorkerne)
    import multiprocessing
    multiprocessing.freeze_support()
    if len(sys.argv) > 1:
        from .cli import main
    else:
        from .gui import main
    main()
