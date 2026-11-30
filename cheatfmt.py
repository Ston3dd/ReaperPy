"""cheatfmt.py - Import der Cheat-Dateiformate: GoldHEN/etaHEN .json, .shn und .mc4.

Alle Formate beschreiben dasselbe: "schreibe diese Bytes an diesen Offset des Spiel-Executables,
wenn der Cheat an ist - und diese Bytes, wenn er aus ist".  Intern arbeitet ReaperPy mit dem
GoldHEN-Dokument (dict), die anderen Formate werden darauf abgebildet:

    {"name", "id", "version", "process", "credits": [..],
     "mods": [{"name", "type": "checkbox"|"button", "memory": [{"offset": "HEX", "on": "HEX",
                                                                  "off": "HEX", "section": 0}]}]}

  .shn   XML   <Trainer Game Moder Cusa Version Process><Cheat Text><Cheatline>
                 <Offset/><Section/><ValueOn/><ValueOff/></Cheatline></Cheat></Trainer>
  .mc4   dasselbe SHN, PKCS#7-aufgefuellt, AES-256-CBC, base64
  .json  GoldHEN / etaHEN (nur Import)

Formatwissen (SHN-Aufbau, mc4-Schluessel/IV, Dateinamen TITELID_VERSION.ext) nach PS5Debug-studio
von alfizari (Apache-2.0, https://github.com/alfizari/PS5Debug-studio); der Code hier ist eine
eigene Umsetzung.  Der mc4-Schluessel ist der oeffentlich bekannte, den alle mc4-Werkzeuge nutzen.
"""
import base64
import json
import os
import re
import xml.etree.ElementTree as ET

from aes_cbc import cbc_decrypt, pkcs7_unpad

MC4_KEY = b"304c6528f659c766110239a51cl5dd9c"      # 32 Byte -> AES-256
MC4_IV = b"u@}kzW2u[u(8DWar"                          # 16 Byte


class FormatError(ValueError):
    pass


# ------------------------------------------------------------------ Hilfen
def _hex_clean(text):
    h = re.sub(r"[^0-9A-Fa-f]", "", str(text or "").replace("0x", "").replace("0X", ""))
    if len(h) % 2:
        raise FormatError(f"ungerade Anzahl Hex-Ziffern in '{text}'")
    return h.upper()


def _int_hex(text):
    t = str(text or "0").strip()
    try:
        return int(t, 16)
    except ValueError:
        raise FormatError(f"ungueltiger Offset '{text}'") from None


def new_doc(name="", title_id="", version="", process="eboot.bin", credits=None, mods=None):
    return {"name": name or title_id, "id": title_id, "version": version,
            "process": process or "eboot.bin", "mods": list(mods or []), "credits": list(credits or [])}


# ------------------------------------------------------------------ SHN
def parse_shn(text):
    """SHN-Text -> GoldHEN-Dokument."""
    m = re.search(r"<Trainer\b.*</Trainer>", text, flags=re.DOTALL)
    body = (m.group(0) if m else text).strip().lstrip("\ufeff")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        # alte mc4-Werkzeuge schreiben die Entities doppelt maskiert -> nur im Notfall aufloesen
        fixed = (body.replace("&lt;", "<").replace("&gt;", ">").replace("\\&quot;", '"')
                 .replace("\\&apos;", "'").replace("&quot;", '"').replace("&apos;", "'"))
        try:
            root = ET.fromstring(fixed)
        except ET.ParseError as e:
            raise FormatError(f"kein gueltiges SHN-XML: {e}") from None
    if root.tag != "Trainer":
        raise FormatError("kein SHN-Trainer (Wurzelelement <Trainer> fehlt)")
    mods = []
    for ch in root.findall("Cheat"):
        memory = []
        for cl in ch.findall("Cheatline"):
            memory.append({"offset": f"{_int_hex(cl.findtext('Offset')):X}",
                           "section": int((cl.findtext("Section") or "0").strip() or 0),
                           "on": _hex_clean(cl.findtext("ValueOn")),
                           "off": _hex_clean(cl.findtext("ValueOff"))})
        if memory:
            mods.append({"name": ch.get("Text") or "Cheat", "type": "checkbox", "memory": memory})
    tid = (root.get("Cusa") or "").strip().upper()
    moder = (root.get("Moder") or "").strip()
    return new_doc(root.get("Game") or tid, tid, (root.get("Version") or "").strip(),
                   root.get("Process") or "eboot.bin",
                   [c.strip() for c in moder.split(",") if c.strip()], mods)


# ------------------------------------------------------------------ MC4
def decrypt_mc4(data):
    """.mc4-Bytes -> SHN-Text."""
    try:
        raw = base64.b64decode(re.sub(rb"\s+", b"", bytes(data)), validate=False)
    except Exception as e:
        raise FormatError(f"keine mc4-Datei (base64): {e}") from None
    if not raw or len(raw) % 16:
        raise FormatError("keine mc4-Datei (Laenge passt nicht zu AES)")
    text = pkcs7_unpad(cbc_decrypt(MC4_KEY, MC4_IV, raw)).decode("utf-8", "ignore")
    if "<Trainer" not in text:
        raise FormatError("mc4 laesst sich nicht entschluesseln (falsche Datei?)")
    return text


# ------------------------------------------------------------------ JSON
def parse_json(text):
    d = json.loads(text.lstrip("\ufeff"))
    if not isinstance(d, dict) or not isinstance(d.get("mods"), list):
        raise FormatError("keine GoldHEN/etaHEN-Cheat-JSON (Feld 'mods' fehlt)")
    mods = []
    for m in d["mods"]:
        mem = [{"offset": f"{_int_hex(e['offset']):X}", "section": 0,
                "on": _hex_clean(e.get("on", "")), "off": _hex_clean(e.get("off", ""))}
               for e in (m.get("memory") or [])]
        mods.append({"name": str(m.get("name") or "Mod"), "type": str(m.get("type") or "checkbox").lower(),
                     "memory": mem})
    return new_doc(str(d.get("name") or d.get("id") or ""), str(d.get("id") or "").upper(),
                   str(d.get("version") or ""), str(d.get("process") or "eboot.bin"),
                   [str(c) for c in d.get("credits", [])], mods)


# ------------------------------------------------------------------ Dateien
def detect(path, data=None):
    """'json' | 'shn' | 'mc4' nach Endung, sonst nach Inhalt."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in ("json", "shn", "mc4"):
        return ext
    if data is None:
        with open(path, "rb") as f:
            data = f.read(4096)
    head = bytes(data).lstrip(b"\xef\xbb\xbf \r\n\t")
    if head.startswith((b"<?xml", b"<Trainer")):
        return "shn"
    if head.startswith(b"{"):
        return "json"
    return "mc4"


def load_file(path):
    """Beliebige Cheat-Datei (.json/.shn/.mc4) -> GoldHEN-Dokument."""
    with open(path, "rb") as f:
        data = f.read()
    fmt = detect(path, data)
    if fmt == "json":
        return parse_json(data.decode("utf-8-sig"))
    if fmt == "shn":
        return parse_shn(data.decode("utf-8-sig", "replace"))
    return parse_shn(decrypt_mc4(data))
