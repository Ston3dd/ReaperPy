"""Target-scoped recovery journals with operation leases and atomic updates."""
from contextlib import contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading


class JournalConflict(RuntimeError):
    pass


def entry_key(path):
    file, separator, ordinal = str(path).rpartition("::")
    if not separator or not ordinal.isdigit():
        file, ordinal = str(path), "0"
    file = os.path.normcase(os.path.realpath(file))
    return f"{file}::{int(ordinal)}" if file.lower().endswith(".shnext") else file


def _digest(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _journal_path(directory, target, pid):
    identity = json.dumps({"target": target, "pid": pid}, sort_keys=True, separators=(",", ":"))
    return str(Path(directory) / (hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".json"))


def _compatible_target(saved, target):
    if saved is None:
        return True
    if not isinstance(saved, dict):
        raise JournalConflict("Recovery record has an invalid target")
    return (saved.get("host") == target.get("host") and saved.get("process") == target.get("process")
            and (saved.get("port") is None or saved["port"] == target.get("port")))


def _raw(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _document(raw, path):
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("expected an object")
        if "entries" not in data:
            if "_meta" in data:
                raise ValueError("missing recovery entries")
            data = {"_meta": {}, "entries": data}
        meta, entries = data.get("_meta", {}), data["entries"]
        if not isinstance(meta, dict) or not isinstance(entries, dict):
            raise ValueError("expected metadata and entries objects")
        if not all(isinstance(key, str) and isinstance(value, dict) for key, value in entries.items()):
            raise ValueError("invalid recovery entries")
        if not isinstance(meta.get("wanted", []), list) or not all(isinstance(key, str) for key in meta.get("wanted", [])):
            raise ValueError("invalid wanted entries")
        if not isinstance(meta.get("imported", []), list) or not all(isinstance(key, str) for key in meta.get("imported", [])):
            raise ValueError("invalid legacy import history")
        sources = meta.get("legacy_records", {})
        if not isinstance(sources, dict) or any(not isinstance(records, dict) or
                not all(isinstance(digest, str) for digest in records.values()) for records in sources.values()):
            raise ValueError("invalid legacy record history")
        if type(meta.get("revision", 0)) is not int or meta.get("revision", 0) < 0:
            raise ValueError("invalid journal revision")
        return {"_meta": meta, "entries": entries}
    except (UnicodeError, ValueError, TypeError) as error:
        raise JournalConflict(f"Recovery journal cannot be read: {path}: {error}") from error


def _canonical_entries(entries):
    result = {}
    for key, value in entries.items():
        canonical = entry_key(key)
        if canonical in result and result[canonical] != value:
            raise JournalConflict(f"Recovery entries disagree for {canonical}")
        result[canonical] = value
    return result


class Journal:
    def __init__(self, target, pid, directory=None):
        if directory is None:
            import paths
            directory = paths.sub_dir("trainer_states")
        self.target = copy.deepcopy(target)
        self.pid = pid
        self.path = _journal_path(directory, self.target, pid)
        self._old_target = {key: value for key, value in self.target.items() if key != "port"}
        self._old_path = _journal_path(directory, self._old_target, pid)
        self.signature = None
        self._data = None
        self._lock = threading.RLock()
        self._depth = 0
        self._owner = None

    @contextmanager
    def transaction(self, legacy_paths=()):
        """Hold the same OS lease from memory admission through the final save."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            path = Path(self.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path + ".lock", "a+b") as lock:
                lock.seek(0, os.SEEK_END)
                if lock.tell() == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    raise JournalConflict("Another ReaperPy window is updating this target. Retry after it finishes.") from error
                self._depth = 1
                self._owner = threading.get_ident()
                try:
                    raw = _raw(path)
                    self.signature = _digest(raw)
                    self._data = (_document(raw, path) if raw is not None else
                                  {"_meta": {"target": self.target, "pid": self.pid, "wanted": [], "imported": []}, "entries": {}})
                    meta = self._data["_meta"]
                    if meta.get("target") != self.target or meta.get("pid") != self.pid:
                        raise JournalConflict("Recovery journal belongs to a different target or process")
                    self._data["entries"] = _canonical_entries(self._data["entries"])
                    if self._import_legacy(legacy_paths):
                        self.write(self._data)
                    yield self
                finally:
                    self._owner = None
                    self._depth = 0
                    lock.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _require_transaction(self):
        if not self._depth or self._owner != threading.get_ident():
            raise RuntimeError("Recovery journal access requires an operation lease")

    def read(self):
        self._require_transaction()
        return copy.deepcopy(self._data)

    def write(self, data):
        self._require_transaction()
        path = Path(self.path)
        if _digest(_raw(path)) != self.signature:
            raise JournalConflict("Recovery journal changed outside this operation. Reload before continuing.")
        data = copy.deepcopy(data)
        data["entries"] = _canonical_entries(data["entries"])
        meta = data.setdefault("_meta", {})
        revision = self._data["_meta"].get("revision", 0)
        if meta.get("revision", 0) != revision:
            raise JournalConflict("Recovery journal snapshot is out of date. Reload before continuing.")
        meta.update(target=copy.deepcopy(self.target), pid=self.pid,
                    imported=list(self._data["_meta"].get("imported", [])), revision=revision + 1)
        if "legacy_records" in self._data["_meta"]:
            meta["legacy_records"] = copy.deepcopy(self._data["_meta"]["legacy_records"])
        meta["wanted"] = sorted({entry_key(key) for key in meta.get("wanted", [])})
        raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
        _document(raw, path)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".applied-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if _digest(_raw(path)) != self.signature:
                raise JournalConflict("Recovery journal changed while preparing its update")
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.signature = _digest(raw)
        self._data = data

    def _import_legacy(self, candidates):
        if self.pid is None:
            return False
        data = copy.deepcopy(self._data)
        meta = data["_meta"]
        imported = set(meta.get("imported", []))
        sources = meta.get("legacy_records", {})
        wanted = set(meta.get("wanted", []))
        changed = False
        canonical = os.path.normcase(os.path.realpath(self.path))
        previous = os.path.normcase(os.path.realpath(self._old_path))
        for candidate in dict.fromkeys(os.path.normcase(os.path.realpath(path)) for path in (previous, *candidates)):
            if candidate == canonical:
                continue
            raw = _raw(Path(candidate))
            if raw is None:
                continue
            token = candidate + "|" + _digest(raw)
            if token in imported:
                continue
            old = _document(raw, candidate)
            old_meta = old["_meta"]
            old_target = old_meta.get("target")
            if old_meta.get("pid") != self.pid or not _compatible_target(old_target, self.target):
                continue
            if candidate == previous and old_target == self._old_target:
                # A project sidecar may still contain a patch this older global journal retired.
                imported.update(old_meta.get("imported", []))
            known_source = candidate in sources
            if not known_source and old["entries"] and any(receipt.rpartition("|")[0] == candidate for receipt in imported):
                raise JournalConflict(
                    f"Previously imported recovery journal changed: {candidate}. Its old history cannot identify "
                    "retired patches. Resolve or archive this older journal on its original endpoint before retrying."
                )
            records = sources.setdefault(candidate, {})
            old_entries = _canonical_entries(old["entries"])
            for key, state in old_entries.items():
                state_target = state.get("target")
                if state.get("native_v1") and state.get("pid") != self.pid:
                    continue
                if not _compatible_target(state_target, self.target):
                    continue
                if old_target != self.target and state_target != self.target:
                    raise JournalConflict(
                        f"Older recovery journal has no verified endpoint port: {candidate}. "
                        "Disable its patches on the original endpoint with the ReaperPy version that created it, "
                        "or restart the original game and archive this journal before retrying."
                    )
                if state.get("native_v1") and state_target != self.target:
                    state["target"] = copy.deepcopy(self.target)
                fingerprint = _digest(json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8"))
                if key in records:
                    if records[key] != fingerprint:
                        raise JournalConflict(f"Previously imported recovery entry changed: {key} in {candidate}")
                    continue
                if key in data["entries"] and data["entries"][key] != state:
                    raise JournalConflict(f"Recovery journals disagree for {key}; keep both originals and resolve the conflict")
                data["entries"][key] = state
                records[key] = fingerprint
            if old_target == self.target and not known_source:
                wanted.update(entry_key(key) for key in old_meta.get("wanted", []) if entry_key(key) not in old_entries)
            wanted.update(data["entries"])
            imported.add(token)
            changed = True
        if changed:
            meta.update(imported=sorted(imported), wanted=sorted(wanted), legacy_records=sources)
            self._data = data
        return changed
