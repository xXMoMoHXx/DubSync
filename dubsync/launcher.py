"""Programmstart: erst das Ladefenster (leichte Module), dann das Hauptfenster."""
import os


def main():
    from . import branding
    branding.windows_app_id()
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:      # noqa: BLE001
            pass
    from . import splash

    def make_app():
        from .gui import App
        app = App()
        app.withdraw()                  # erst zeigen, wenn das Ladefenster fertig ist
        return app
    app = splash.start(make_app)
    app.deiconify()
    app.update_idletasks()
    branding.set_native_icon(app)       # Windows-Icon, sobald das Fenster wirklich da ist
    app.lift()
    try:
        app.focus_force()
    except Exception:                   # noqa: BLE001
        pass
    app.mainloop()
