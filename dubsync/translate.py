"""Übersetzung von Untertiteln: DeepL (mit eigenem Schlüssel) oder offline mit Argos-Modellen
(CTranslate2 + SentencePiece, werden bei Bedarf einmalig heruntergeladen)."""
import json
import os
import urllib.parse
import urllib.request
import zipfile

from . import ff

# Anzeigename, ISO 639-1, ISO 639-2 (MKV), DeepL-Code
LANGS = [
    ("Deutsch", "de", "ger", "DE"),
    ("Englisch", "en", "eng", "EN-GB"),
    ("Französisch", "fr", "fre", "FR"),
    ("Spanisch", "es", "spa", "ES"),
    ("Italienisch", "it", "ita", "IT"),
    ("Niederländisch", "nl", "dut", "NL"),
    ("Polnisch", "pl", "pol", "PL"),
    ("Portugiesisch", "pt", "por", "PT-PT"),
    ("Türkisch", "tr", "tur", "TR"),
    ("Russisch", "ru", "rus", "RU"),
    ("Ukrainisch", "uk", "ukr", "UK"),
    ("Tschechisch", "cs", "cze", "CS"),
    ("Slowakisch", "sk", "slo", "SK"),
    ("Ungarisch", "hu", "hun", "HU"),
    ("Rumänisch", "ro", "rum", "RO"),
    ("Bulgarisch", "bg", "bul", "BG"),
    ("Griechisch", "el", "gre", "EL"),
    ("Schwedisch", "sv", "swe", "SV"),
    ("Dänisch", "da", "dan", "DA"),
    ("Norwegisch", "nb", "nor", "NB"),
    ("Finnisch", "fi", "fin", "FI"),
    ("Arabisch", "ar", "ara", "AR"),
    ("Japanisch", "ja", "jpn", "JA"),
    ("Koreanisch", "ko", "kor", "KO"),
    ("Chinesisch", "zh", "chi", "ZH-HANS"),
]
BY_CODE = {l[1]: l for l in LANGS}
ARGOS_INDEX = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"


def lang_name(code):
    return BY_CODE.get(code, (code,))[0].replace(" (Original)", "")


def iso3(code):
    return BY_CODE.get(code, (None, None, "und"))[2]


def lang_from_tag(tag):
    """ISO-639-2/1-Tag einer Spur -> 2-Buchstaben-Code (oder None)."""
    tag = (tag or "").lower()
    alt = {"deu": "de", "ger": "de", "eng": "en", "fra": "fr", "fre": "fr", "nld": "nl", "dut": "nl",
           "ces": "cs", "cze": "cs", "slk": "sk", "slo": "sk", "ron": "ro", "rum": "ro", "ell": "el",
           "gre": "el", "zho": "zh", "chi": "zh", "nob": "nb", "nor": "nb"}
    if tag in alt:
        return alt[tag]
    for name, c2, c3, d in LANGS:
        if tag in (c2, c3):
            return c2
    return None


# ---------------------------------------------------------------------------
# DeepL
# ---------------------------------------------------------------------------
def _deepl(texts, target, key, source="en"):
    code = BY_CODE[target][3]
    if not code:
        raise RuntimeError(f"DeepL kennt {lang_name(target)} nicht")
    host = "api-free.deepl.com" if key.strip().endswith(":fx") else "api.deepl.com"
    out = []
    for i in range(0, len(texts), 40):
        body = json.dumps({"text": texts[i:i + 40], "source_lang": source.upper()[:2], "target_lang": code,
                           "preserve_formatting": True}).encode("utf-8")
        req = urllib.request.Request(f"https://{host}/v2/translate", data=body, method="POST",
                                     headers={"Authorization": f"DeepL-Auth-Key {key.strip()}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8"))
        out += [t["text"] for t in data["translations"]]
    return out


# ---------------------------------------------------------------------------
# Argos (offline)
# ---------------------------------------------------------------------------
_argos_cache = {}


def _argos_dir():
    return os.path.join(ff.app_dir(), "modelle", "uebersetzung")


def _download(url, path, log, progress=None):
    from .download import fetch, status_text
    log(f"Lade Übersetzungsmodell {os.path.basename(path)} …")
    fetch(url, path, os.path.basename(path),
          (lambda d, t, sp, eta: progress(status_text(os.path.basename(path), d, t, sp, eta))) if progress else None)


def _find(root, pred):
    for d, dirs, files in os.walk(root):
        for f in files:
            if pred(d, f):
                return os.path.join(d, f)
    return None


def _argos_model(target, log, progress=None, source="en"):
    if (source, target) in _argos_cache:
        return _argos_cache[(source, target)]
    base = _argos_dir()
    mdir = os.path.join(base, f"{source}_{target}")
    have = os.path.isdir(mdir) and _find(mdir, lambda d, f: f == "model.bin")
    if not have:
        os.makedirs(base, exist_ok=True)
        idx_path = os.path.join(base, "index.json")
        with urllib.request.urlopen(urllib.request.Request(ARGOS_INDEX, headers={"User-Agent": "DubSync"}),
                                    timeout=60) as r:
            index = json.loads(r.read().decode("utf-8"))
        with open(idx_path, "w", encoding="utf-8") as f:
            json.dump(index, f)
        pk = [p for p in index if p.get("from_code") == source and p.get("to_code") == target]
        if not pk:
            raise LookupError(f"Kein Offline-Modell für {lang_name(source)} → {lang_name(target)} verfügbar")
        pk.sort(key=lambda p: str(p.get("package_version", "")), reverse=True)
        zpath = os.path.join(base, f"{source}_{target}.argosmodel")
        last = None
        for url in pk[0].get("links", []):
            try:
                _download(url, zpath, log, progress)
                break
            except ff.Cancelled:
                raise
            except Exception as e:
                last = e
        else:
            raise RuntimeError(f"Download des Übersetzungsmodells fehlgeschlagen: {last}")
        with zipfile.ZipFile(zpath) as z:
            z.extractall(mdir)
        os.remove(zpath)
    import ctranslate2
    import sentencepiece as spm
    model_bin = _find(mdir, lambda d, f: f == "model.bin")
    sp_path = _find(mdir, lambda d, f: f == "sentencepiece.model") or \
        _find(mdir, lambda d, f: f.endswith(".model") and "stanza" not in d)
    if not model_bin or not sp_path:
        raise RuntimeError("Übersetzungsmodell unvollständig")
    ff.dbg(f"[Übersetzung] Modell {model_bin}, SentencePiece {sp_path}")
    tr = ctranslate2.Translator(os.path.dirname(model_bin), device="cpu",
                                inter_threads=1, intra_threads=max(1, os.cpu_count() or 4))
    sp = spm.SentencePieceProcessor(model_file=sp_path)
    _argos_cache[(source, target)] = (tr, sp)
    return tr, sp


def _argos(texts, target, log, progress=None, source="en"):
    if source == target:
        return list(texts)
    try:
        tr, sp = _argos_model(target, log, progress, source)
    except LookupError:
        if "en" in (source, target):
            raise
        log(f"Kein direktes Modell {lang_name(source)} → {lang_name(target)}, übersetze über Englisch.")
        return _argos(_argos(texts, "en", log, progress, source), target, log, progress, "en")
    toks = [sp.encode(t, out_type=str) for t in texts]
    res = tr.translate_batch(toks, beam_size=4, max_batch_size=32, max_decoding_length=256,
                             replace_unknowns=True)
    out = []
    for r in res:
        out.append(sp.decode(r.hypotheses[0]).replace("▁", " ").strip())
    return out


# ---------------------------------------------------------------------------
def translate(texts, target, deepl_key, log, progress=None, source="en"):
    """Übersetzt Texte von source nach target. Rückgabe (Liste, verwendeter Dienst)."""
    if target == source or not texts:
        return list(texts), "Original"
    ff.dbg(f"[Übersetzung] {len(texts)} Zeilen nach {target}, Dienst: {'DeepL' if deepl_key else 'Argos offline'}")
    if deepl_key and deepl_key.strip():
        try:
            return _deepl(texts, target, deepl_key, source), "DeepL"
        except ff.Cancelled:
            raise
        except Exception as e:
            log(f"DeepL nicht möglich ({e}) – nehme Offline-Übersetzung.")
    return _argos(texts, target, log, progress, source), "offline (Argos)"
