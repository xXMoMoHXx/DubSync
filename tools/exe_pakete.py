"""Gibt die PyInstaller-Schalter für die installierten Zusatzpakete aus (für DubSync_starten.bat)."""
import importlib.util as u

PAKETE = ("faster_whisper", "ctranslate2", "onnxruntime", "sentencepiece", "tokenizers", "_sounddevice_data")
print(" ".join(f"--collect-all {m}" for m in PAKETE if u.find_spec(m)))
