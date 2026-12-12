"""Name, Icon und Bilder von DubSync an einer Stelle."""
import os
import sys

from .version import VERSION

APP = "DubSync"                    # Name überall im Programm
APP_FULL = "DubSync by MoMoH"      # nur im Fenster „Über DubSync by MoMoH“
DATA_NAME = "DubSync by MoMoH"     # Ordnername für Einstellungen/Lerndaten – bleibt, sonst wären sie weg
APP_ID = "MoMoH.DubSync"           # Windows: eigenes Taskleisten-Symbol statt des Python-Symbols

RES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "res")


def res(name):
    return os.path.join(RES, name)


def title(extra=""):
    return f"{APP} {VERSION}" + (f" – {extra}" if extra else "")


def windows_app_id():
    """Damit Windows das DubSync-Icon in der Taskleiste zeigt (auch beim Start über pythonw)."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:      # noqa: BLE001
            pass


def _log(msg):
    try:
        from . import ff
        ff.dbg(f"[Icon] {msg}")
    except Exception:          # noqa: BLE001
        pass


_native_handles = []           # Windows-Icon-Handles am Leben halten


def set_icon(win):
    """Fenster- und Taskleisten-Icon setzen – auf drei Wegen, damit es sicher klappt:
    1. Tk mit einer ICO-Datei nur aus Bitmaps (default=True: gilt auch für alle späteren Unterfenster)
    2. Tk mit PNG-Bildern (die Bilder hängen am Fenster selbst)
    3. Windows direkt (WM_SETICON) – liest jede ICO-Datei, unabhängig von Tk"""
    if os.name == "nt":
        try:
            win.iconbitmap(default=res("icon_tk.ico"))
        except Exception as e:         # noqa: BLE001
            _log(f"iconbitmap: {e}")
    try:
        import tkinter as tk
        imgs = [tk.PhotoImage(master=win, file=res(f)) for f in
                ("icon_256.png", "icon_48.png", "icon_32.png", "icon_16.png") if os.path.exists(res(f))]
        if imgs:
            win._dubsync_icons = imgs          # am Fenster festhalten (nicht global zwischenspeichern)
            win.iconphoto(True, *imgs)
    except Exception as e:             # noqa: BLE001
        _log(f"iconphoto: {e}")
    if os.name == "nt":
        for ms in (50, 600):           # nach dem Erscheinen des Fensters (und zur Sicherheit noch einmal)
            try:
                win.after(ms, lambda w=win: set_native_icon(w))
            except Exception:          # noqa: BLE001
                pass


def set_native_icon(win):
    """Icon direkt über Windows setzen (Titelleiste: klein, Taskleiste/Alt+Tab: groß)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.LoadImageW.restype = wintypes.HANDLE
        u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                 wintypes.UINT]
        u.SendMessageW.restype = ctypes.c_ssize_t
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        u.GetParent.restype = wintypes.HWND
        u.GetParent.argtypes = [wintypes.HWND]
        try:
            hwnd = int(win.wm_frame(), 16)
        except Exception:              # noqa: BLE001
            hwnd = 0
        if not hwnd:
            hwnd = u.GetParent(win.winfo_id()) or win.winfo_id()
        path = res("icon.ico")
        small = u.LoadImageW(None, path, 1, u.GetSystemMetrics(49), u.GetSystemMetrics(50), 0x10)   # SM_CXSMICON
        big = u.LoadImageW(None, path, 1, max(48, u.GetSystemMetrics(11)), max(48, u.GetSystemMetrics(12)), 0x10)
        if not small and not big:
            _log(f"LoadImageW fehlgeschlagen ({ctypes.GetLastError()}) für {path}")
            return
        _native_handles.extend(h for h in (small, big) if h)
        if small:
            u.SendMessageW(hwnd, 0x80, 0, small)      # WM_SETICON, ICON_SMALL
        if big:
            u.SendMessageW(hwnd, 0x80, 1, big)        # WM_SETICON, ICON_BIG
    except Exception as e:             # noqa: BLE001
        _log(f"WM_SETICON: {e}")


def flash_taskbar(win, times=5):
    """Taskleisten-Knopf orange blinken lassen (Windows), z. B. wenn ein Auftrag fertig ist."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x3 | 0xC, times, 0)   # ALL | TIMERNOFG
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(fi))
    except Exception:          # noqa: BLE001
        pass


def frozen():
    return bool(getattr(sys, "frozen", False))
