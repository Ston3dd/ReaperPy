"""reappatch_fmt.py - Patch-Dokument (ReaperPy-JSON) -> .ReapPatch im Format von Reaper.

Reaper macht daraus selbst eine .ShnExt (dort wird exportiert).  Das Format wurde an einer echten Datei abgelesen:

    Kopf:   info, name, index, author, isMasterCode, isIgnored, Variables
    Eintrag: index, defaultValue, newValue, type, editor, isAlwaysEnabled, isStatic, offsetFinder, offsetFinderPtr,
             option, label, DisplayName, comment, baseId, offset (Dezimalzahl)
    OriginReturn: type 6, defaultValue 0, baseId "OriginSource", offset = Rueckkehr-Abstand
    OriginSource: type 11, isStatic true, baseId "0", offset = Adresse (Dezimalzahl)
    Label/OriginTarget: type 11, baseId "", offset 0, Zeilenende CRLF, Code endet mit CRLF
"""
import copy
import json
import os
from pathlib import Path
import tempfile
from uuid import UUID

T_RETURN, T_CODE = 6, 11


def _int(v, default=0):
    if isinstance(v, int):
        return v
    s = str(v if v is not None else "").strip()
    return int(s, 0) if s else default


def _crlf(text):
    return "\r\n".join(str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"))


def _entry(label, default, new, typ, static, base_id, offset):
    return {"index": 0, "defaultValue": default, "newValue": new, "type": typ, "editor": None,
            "isAlwaysEnabled": False, "isStatic": static, "offsetFinder": None, "offsetFinderPtr": None,
            "option": None, "label": label, "DisplayName": None, "comment": None, "baseId": base_id,
            "offset": offset}


def convert(doc):
    """ReaperPy-Dokument (name, author, Variables) -> Reaper-Dokument (dict)."""
    if not isinstance(doc, dict) or not isinstance(doc.get("Variables"), list):
        raise ValueError("Kein Patch-Dokument (Variables fehlt)")
    variables = doc["Variables"]
    native = bool(variables) and all(isinstance(v, dict) and "type" in v for v in variables)
    if native or (not variables and "index" in doc and "isMasterCode" in doc):
        return copy.deepcopy(doc)
    if any(isinstance(v, dict) and "type" in v for v in variables):
        raise ValueError("Typed and simplified variables cannot be mixed")
    out = []
    returns, sources, labels = [], [], []
    for v in doc["Variables"]:
        low = str(v.get("label", "")).lower().replace("_", "")
        if low.startswith("originsource"):
            sources.append(v)
        elif low == "originreturn":
            returns.append(v)
        else:
            labels.append(v)
    if not sources:
        raise ValueError("OriginSource fehlt")
    for v in returns[:1]:
        out.append(_entry("OriginReturn", 0, None, T_RETURN, False, "OriginSource", _int(v.get("offset"), 8)))
    for v in sources:
        e = _entry("OriginSource", _crlf(v.get("defaultValue") or ""), _crlf(v.get("newValue") or ""), T_CODE, True,
                   "0", _int(v.get("offset")))
        for k in ("aob", "aobOffset"):
            if k in v:
                e[k] = v[k]
        out.append(e)
    for v in labels:
        code = _crlf(v.get("defaultValue") or "").rstrip("\r\n")
        out.append(_entry(str(v.get("label") or "OriginTarget"), code + "\r\n", None, T_CODE, False, "", 0))
    return {"info": str(doc.get("info") or ""), "name": str(doc.get("name") or ""), "index": 0,
            "author": str(doc.get("author") or ""), "isMasterCode": False, "isIgnored": False, "Variables": out}


def dumps(doc):
    """-> .ReapPatch-Bytes (UTF-8 ohne BOM, kompaktes JSON wie Reaper)."""
    return json.dumps(convert(doc), separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def doc_from_patch(rp):
    """Geladener Patch (reapatch.ReapPatch, egal welches Quellformat) -> ReaperPy-Dokument fuer convert()."""
    raw = getattr(rp, "raw", None)
    if isinstance(raw, dict) and isinstance(raw.get("Variables"), list):
        variables = raw["Variables"]
        if ((variables and all(isinstance(v, dict) and "type" in v for v in variables))
                or (not variables and "index" in raw and "isMasterCode" in raw)):
            return copy.deepcopy(raw)
    if not rp.origin_source:
        raise ValueError("OriginSource fehlt")
    variables = []
    for i, (off, dv, nv) in enumerate(rp.sites()):
        v = {"label": "OriginSource", "offset": off, "defaultValue": dv, "newValue": nv}
        if i == 0 and getattr(rp, "origin_aob", ""):
            v["aob"], v["aobOffset"] = rp.origin_aob, rp.origin_aob_offset
        variables.append(v)
    if rp.labels:
        variables.append({"label": "OriginReturn", "offset": rp.origin_return_offset})
        variables += [{"label": name, "defaultValue": code} for name, code in rp.labels]
    return {"name": rp.name, "author": rp.author, "Variables": variables}


def _safe_name(name):
    s = "".join(c if c.isalnum() or c in " ._-()+" else "_" for c in str(name)).strip(" .")
    return s or "Patch"


def _publish_new(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".reaperpy-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _dictionary_id(document):
    try:
        return UUID(str(document.get("id")))
    except (ValueError, AttributeError):
        return None


def _copy_dictionaries(rp, document, destination, created):
    from reapatch import resolve_dictionary
    variables = [v for v in document["Variables"] if v.get("dicoId") is not None]
    if not variables:
        return
    dictionaries = list(getattr(rp, "dictionaries", []) or [])
    source = getattr(rp, "path", "")
    if source:
        parent = Path(source).absolute().parent
        for folder in (parent / "Dictionary", parent.parent / "Dictionary"):
            if folder.is_dir():
                dictionaries.extend(json.loads(path.read_text(encoding="utf-8-sig"))
                                    for path in sorted(folder.iterdir())
                                    if path.is_file() and path.suffix.lower() == ".dico")
    folder = destination / "Dictionary"
    folder.mkdir(exist_ok=True)
    existing = [(path, json.loads(path.read_text(encoding="utf-8-sig")))
                for path in folder.iterdir() if path.is_file() and path.suffix.lower() == ".dico"]
    for variable in variables:
        resolve_dictionary(rp, variable)
        identity = UUID(str(variable["dicoId"]))
        dictionary = next(doc for doc in dictionaries if _dictionary_id(doc) == identity)
        matches = [(path, doc) for path, doc in existing
                   if _dictionary_id(doc) == identity]
        if matches:
            if any(doc != dictionary for _, doc in matches):
                raise ValueError(f"Destination dictionary {dictionary['Label']} conflicts with this patch")
            continue
        path = folder / (str(identity) + ".Dico")
        data = json.dumps(dictionary, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            _publish_new(path, data)
        except FileExistsError:
            if json.loads(path.read_text(encoding="utf-8-sig")) != dictionary:
                raise ValueError(f"Destination dictionary {dictionary['Label']} conflicts with this patch") from None
        else:
            created.append((path, data))
        existing.append((path, dictionary))


def export_patches(patches, dest_dir):
    """Jeden Patch als <Name>.ReapPatch in dest_dir schreiben (nie etwas ueberschreiben).
    -> (geschriebene Dateinamen, [(Patch-Name, Fehlertext)])"""
    os.makedirs(dest_dir, exist_ok=True)
    destination = Path(dest_dir)
    written, failed = [], []
    for rp in patches:
        created = []
        try:
            document = doc_from_patch(rp)
            data = dumps(document)
            _copy_dictionaries(rp, document, destination, created)
            base = _safe_name(rp.name)
            fn, i = base + ".ReapPatch", 2
            while True:
                try:
                    _publish_new(destination / fn, data)
                except FileExistsError:
                    fn, i = f"{base} ({i}).ReapPatch", i + 1
                else:
                    break
        except Exception as e:  # noqa: BLE001
            for path, payload in reversed(created):
                if path.exists() and path.read_bytes() == payload:
                    path.unlink()
            failed.append((getattr(rp, "name", "?"), str(e)))
            continue
        written.append(fn)
    return written, failed
