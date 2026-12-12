"""Symbol im Infobereich (neben der Uhr) – über das Paket „pystray“.

pystray läuft in einem eigenen Thread. Klicks kommen über eine Warteschlange in den Fenster-Thread,
weil tkinter nur aus seinem eigenen Thread bedient werden darf.
"""
import queue
import threading

from . import branding as B

try:
    import pystray
    from PIL import Image
except Exception:          # noqa: BLE001
    pystray = None


def available():
    return pystray is not None


class Tray:
    def __init__(self, on_open, on_quit):
        self.on_open, self.on_quit = on_open, on_quit
        self.q = queue.Queue()
        self.icon = None
        self._title = B.title()

    @property
    def visible(self):
        return self.icon is not None

    def show(self):
        if not available() or self.icon is not None:
            return self.icon is not None
        try:
            img = Image.open(B.res("icon_256.png"))
            menu = pystray.Menu(
                pystray.MenuItem("DubSync öffnen", lambda *_: self.q.put("open"), default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Beenden", lambda *_: self.q.put("quit")))
            self.icon = pystray.Icon("DubSync", img, self._title, menu)
            threading.Thread(target=self.icon.run, daemon=True).start()
            return True
        except Exception:      # noqa: BLE001 – kein Infobereich möglich -> Aufrufer nimmt die Taskleiste
            self.icon = None
            return False

    def ok(self):
        """Ist das Symbol wirklich im Infobereich angekommen?"""
        try:
            return self.icon is not None and bool(self.icon.visible)
        except Exception:      # noqa: BLE001
            return False

    def hide(self):
        ic, self.icon = self.icon, None
        if ic is not None:
            try:
                ic.stop()
            except Exception:  # noqa: BLE001
                pass

    def set_title(self, text):
        """Tooltip, z. B. mit dem Fortschritt."""
        text = text[:120]
        if text == self._title:
            return
        self._title = text
        if self.icon is not None:
            try:
                self.icon.title = text
            except Exception:  # noqa: BLE001
                pass

    def notify(self, title, msg):
        if self.icon is None:
            return False
        try:
            self.icon.notify(msg, title)
            return True
        except Exception:      # noqa: BLE001
            return False

    def poll(self):
        """Im Fenster-Thread regelmäßig aufrufen."""
        try:
            while True:
                what = self.q.get_nowait()
                (self.on_open if what == "open" else self.on_quit)()
        except queue.Empty:
            pass
