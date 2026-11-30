"""Native Reaper/Phoenix project files and lossless, durable authoring saves."""
import copy
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid

_SAVE_LOCK = threading.RLock()


def _read(path):
    data = path.read_bytes()
    value = json.loads(data.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name}: expected a JSON object")
    return value, data


def _filename(name):
    name = str(name).strip()
    if not name or name in (".", "..") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith((".", " ")):
        raise ValueError("Enter a valid Windows file name without path separators")
    if name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError("This name is reserved by Windows")
    return name


def new_variable(label, typ=2):
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", label):
        raise ValueError("Variable labels must be assembler identifiers")
    if not isinstance(typ, int) or not 0 <= typ <= 12:
        raise ValueError("Original Reaper v1 variable type must be between 0 and 12")
    default = "" if typ in (9, 10, 11, 12) else 0
    return {"index": 0, "defaultValue": default, "newValue": None, "type": typ,
            "editor": None, "isAlwaysEnabled": False, "isStatic": False,
            "offsetFinder": None, "offsetFinderPtr": None, "option": None,
            "label": label, "DisplayName": None, "comment": None, "baseId": "", "offset": 0}


def _import_filename(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .") or "Untitled"
    try:
        return _filename(name)
    except ValueError:
        return "_" + name


def _bounded_integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")


def validate_variable(variable):
    if not isinstance(variable, dict):
        raise ValueError("Each variable must be an object")
    label = variable.get("label")
    if not isinstance(label, str) or not label:
        raise ValueError("Each variable needs a label")
    _bounded_integer(variable.get("offset", 0), label + ".offset", 0, 2 ** 64 - 1)
    _bounded_integer(variable.get("index", 0), label + ".index", -(2 ** 31), 2 ** 31 - 1)
    _bounded_integer(variable.get("type", 6), label + ".type", 0, 12)
    editor = variable.get("editor")
    if isinstance(editor, dict):
        _bounded_integer(editor.get("editType", 0), label + ".editType", 0, 2)
        _bounded_integer(editor.get("varType", 0), label + ".varType", 0, 12)
    finder = variable.get("offsetFinder")
    if isinstance(finder, dict):
        for key in ("sectionId", "ptr"):
            _bounded_integer(finder.get(key, 0), label + "." + key, -(2 ** 31), 2 ** 31 - 1)


def _validate_patch(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("Variables"), list):
        raise ValueError("Patch must contain a Variables list")
    _bounded_integer(doc.get("index", 0), "Patch.index", -(2 ** 31), 2 ** 31 - 1)
    labels = []
    for variable in doc["Variables"]:
        validate_variable(variable)
        labels.append(variable["label"])
    if len(labels) != len(set(labels)):
        raise ValueError("Variable labels must be unique within a patch")


def _validate_dictionary(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("Label"), str) or not isinstance(doc.get("items"), dict):
        raise ValueError("Dictionary must contain a Label and an items object")
    if not all(isinstance(key, str) and isinstance(value, str) for key, value in doc["items"].items()):
        raise ValueError("Dictionary names and values must be strings")


def _asm_identifiers(text):
    tokens = re.finditer(r"""[;#][^\r\n]*|//[^\r\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[A-Za-z_][A-Za-z0-9_]*""", text)
    return {match.group() for match in tokens if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", match.group())}


def symbol_owner(patches, patch_index, label):
    """Resolve names with the original client's preceding-master precedence."""
    target = patches[patch_index]
    for index, patch in enumerate(patches):
        if not patch.get("isMasterCode") or patch.get("isIgnored"):
            continue
        if target.get("isMasterCode") and index >= patch_index:
            continue
        if any(variable["label"] == label for variable in patch["Variables"]):
            return index
    if any(variable["label"] == label for variable in target["Variables"]):
        return patch_index
    return None


class Project:
    def __init__(self, path, metadata, patches=None, dictionaries=None, patch_paths=None, dictionary_paths=None):
        self.path = Path(path).absolute()
        self.root = self.path.parent
        self.metadata = copy.deepcopy(metadata)
        self.patches = list(patches or [])
        self.dictionaries = list(dictionaries or [])
        self.patch_paths = [Path(p).absolute() for p in (patch_paths or [])]
        self.dictionary_paths = [Path(p).absolute() for p in (dictionary_paths or [])]
        self._snapshots = {}

    @classmethod
    def open(cls, path):
        path = Path(path).absolute()
        if path.is_dir():
            if path.name.lower() in ("patches", "dictionary"):
                path = path.parent
            manifests = sorted(f for f in path.iterdir() if f.is_file() and f.suffix.lower() == ".projreap")
            if len(manifests) != 1:
                raise ValueError("Select the exact .ProjReap file when the folder does not contain one project")
            path = manifests[0]
        if path.suffix.lower() != ".projreap":
            raise ValueError("Select a .ProjReap project")
        metadata, data = _read(path)
        project = cls(path, metadata)
        project._snapshots[path] = data
        for folder, suffix, docs, paths in (
            (project.root / "Patches", ".reappatch", project.patches, project.patch_paths),
            (project.root / "Dictionary", ".dico", project.dictionaries, project.dictionary_paths),
        ):
            if not folder.is_dir():
                continue
            for file in sorted(folder.iterdir(), key=lambda f: f.name.lower()):
                if file.is_file() and file.suffix.lower() == suffix:
                    doc, raw = _read(file)
                    (_validate_patch if suffix == ".reappatch" else _validate_dictionary)(doc)
                    docs.append(doc)
                    paths.append(file)
                    project._snapshots[file] = raw
        order = sorted(range(len(project.patches)), key=lambda i: project.patches[i].get("index", 0))
        project.patches = [project.patches[i] for i in order]
        project.patch_paths = [project.patch_paths[i] for i in order]
        return project

    @classmethod
    def create(cls, folder, name, game="", title_id="", version="", author=""):
        root = Path(folder).absolute()
        name = _filename(name)
        if root.exists() and any(f.is_file() and f.suffix.lower() == ".projreap" for f in root.iterdir()):
            raise FileExistsError("The folder already contains a project")
        root.mkdir(parents=True, exist_ok=True)
        for sub in ("Patches", "Dictionary", "Functions", "Resources"):
            (root / sub).mkdir(exist_ok=True)
        metadata = {"bookmarks": {}, "name": name, "comment": "", "processName": "eboot.bin",
                    "game": game or name, "cusa": title_id, "version": version, "coverPath": ""}
        project = cls(root / (name + ".ProjReap"), metadata)
        project.save()
        return project

    @classmethod
    def from_trainer(cls, profile, folder, name=None):
        """Materialize a decoded v1 trainer as editable native source files."""
        import shnext_fmt
        shnext_fmt.validate_profile(profile)
        root = Path(folder).absolute()
        if root.exists() and any(f.is_file() and f.suffix.lower() == ".projreap" for f in root.iterdir()):
            raise FileExistsError("The folder already contains a project")
        stem = _filename(name) if name is not None else _import_filename(profile["Game"])
        metadata = {"bookmarks": {}, "name": name or profile["Game"], "comment": profile["Comment"],
                    "processName": profile["ProcessName"], "game": profile["Game"],
                    "cusa": profile["Cusa"], "version": profile["Version"], "coverPath": profile["Cover"],
                    "label": profile["label"], "credits": copy.deepcopy(profile["Modder"])}
        project = cls(root / (stem + ".ProjReap"), metadata)
        entries = profile["patchEntries"]
        # Phoenix source projects execute index order; trainer files execute list order.
        preserve_indices = all(left["index"] <= right["index"] for left, right in zip(entries, entries[1:]))
        for number, doc in enumerate(entries, 1):
            document = copy.deepcopy(doc)
            # Source clients sort by index; wire clients execute the stored list.
            if not preserve_indices:
                document["index"] = number - 1
            project.patches.append(document)
            filename = f"{number:04d}_{_import_filename(doc['name'])}.ReapPatch"
            project.patch_paths.append(root / "Patches" / filename)
        for number, doc in enumerate(profile["dictionarys"], 1):
            project.dictionaries.append(dict(copy.deepcopy(doc), id=str(uuid.uuid4())))
            filename = f"{number:04d}_{_import_filename(doc['Label'])}.Dico"
            project.dictionary_paths.append(root / "Dictionary" / filename)
        for patch in project.patches:
            for variable in patch["Variables"]:
                option = variable.get("option")
                matches = [dictionary for dictionary, original in zip(project.dictionaries, profile["dictionarys"])
                           if option is not None and option == original]
                if len(matches) == 1:
                    variable["dicoId"] = matches[0]["id"]
                    variable["option"] = None
        project.save()
        (root / "Patches").mkdir(exist_ok=True)
        (root / "Dictionary").mkdir(exist_ok=True)
        return project

    def _new_path(self, folder, name, suffix, current):
        name = _filename(name)
        path = self.root / folder / (name + suffix)
        taken = {str(p).casefold() for p in current}
        if str(path).casefold() in taken or path.exists():
            raise FileExistsError(f"{path.name} already exists")
        return path

    def add_patch(self, name, author=""):
        path = self._new_path("Patches", name, ".ReapPatch", self.patch_paths)
        doc = {"info": "", "name": name, "index": max((p.get("index", 0) for p in self.patches), default=-1) + 1,
               "author": author, "isMasterCode": False, "isIgnored": False, "Variables": []}
        self.patches.append(doc)
        self.patch_paths.append(path)
        return doc

    def add_dictionary(self, label):
        path = self._new_path("Dictionary", label, ".Dico", self.dictionary_paths)
        doc = {"Label": label, "items": {}, "id": str(uuid.uuid4())}
        self.dictionaries.append(doc)
        self.dictionary_paths.append(path)
        return doc

    def dictionary_for(self, variable):
        identity = variable.get("dicoId")
        if identity:
            matches = [d for d in self.dictionaries if str(d.get("id", "")).lower() == str(identity).lower()]
            if len(matches) != 1:
                raise ValueError(f"Dictionary reference {identity} is unresolved or ambiguous")
            return matches[0]
        return variable.get("option")

    def remove_patch(self, index, persist=True):
        target = self.patches[index]
        labels = {v["label"] for v in target["Variables"]} if target.get("isMasterCode") else set()
        for i, patch in enumerate(self.patches):
            if i == index:
                continue
            visible_labels = {label for label in labels if symbol_owner(self.patches, i, label) == index}
            for variable in patch["Variables"]:
                referenced = variable.get("baseId") in visible_labels
                for key in ("defaultValue", "newValue"):
                    value = variable.get(key)
                    if variable.get("type") == 11 and isinstance(value, str):
                        referenced |= bool(visible_labels.intersection(_asm_identifiers(value)))
                if referenced:
                    raise ValueError(f"{patch['name']} references a variable in this patch")
        self._remove(index, self.patches, self.patch_paths, persist)

    def remove_dictionary(self, index, persist=True):
        identity = self.dictionaries[index].get("id")
        if identity and any(str(v.get("dicoId", "")).lower() == str(identity).lower()
                            for patch in self.patches for v in patch["Variables"]):
            raise ValueError("This dictionary is referenced by a patch")
        self._remove(index, self.dictionaries, self.dictionary_paths, persist)

    def _remove(self, index, documents, paths, persist):
        with _SAVE_LOCK:
            path, document = paths[index], documents[index]
            previous = self._snapshots.get(path)
            if (path.read_bytes() if path.exists() else None) != previous:
                raise RuntimeError(f"{path.name} changed outside this editor")
            paths.pop(index)
            documents.pop(index)
            if not persist:
                return
            try:
                self.save()
            except Exception:
                paths.insert(index, path)
                documents.insert(index, document)
                raise

    def save_patch(self, index, document):
        _validate_patch(document)
        previous = self.patches[index]
        self.patches[index] = copy.deepcopy(document)
        try:
            self.save()
        except Exception:
            self.patches[index] = previous
            raise

    def save_dictionary(self, index, document):
        _validate_dictionary(document)
        previous = self.dictionaries[index]
        self.dictionaries[index] = copy.deepcopy(document)
        try:
            self.save()
        except Exception:
            self.dictionaries[index] = previous
            raise

    def save(self):
        if not isinstance(self.metadata, dict):
            raise ValueError("Project metadata must be an object")
        if len(self.patch_paths) != len(self.patches) or len(self.dictionary_paths) != len(self.dictionaries):
            raise ValueError("Project documents and paths are inconsistent")
        for doc in self.patches:
            _validate_patch(doc)
        for doc in self.dictionaries:
            _validate_dictionary(doc)
        documents = [(self.path, self.metadata), *zip(self.patch_paths, self.patches),
                     *zip(self.dictionary_paths, self.dictionaries)]
        paths = [str(path).casefold() for path, _ in documents]
        if len(paths) != len(set(paths)):
            raise ValueError("Project file paths must be unique")
        for path, _ in documents:
            if not path.resolve().is_relative_to(self.root.resolve()):
                raise ValueError("Project files must remain inside the project folder")
        changes = []
        for path, doc in documents:
            previous = self._snapshots.get(path)
            if previous is not None and doc == json.loads(previous.decode("utf-8-sig")):
                continue
            payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            changes.append((path, payload, previous))
        retained = {path for path, _ in documents}
        changes.extend((path, None, previous) for path, previous in self._snapshots.items()
                       if path not in retained)
        with _SAVE_LOCK:
            self._write_changes(changes)

    def _write_changes(self, changes):
        staged, committed = [], []
        try:
            for path, payload, previous in changes:
                current = path.read_bytes() if path.exists() else None
                if current != previous:
                    raise RuntimeError(f"{path.name} changed outside this editor; reopen the project before saving")
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".reaperpy-", suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    staged.append((path, temporary, payload, previous))
                    if payload is not None:
                        stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
            for path, temporary, payload, previous in staged:
                current = path.read_bytes() if path.exists() else None
                if current != previous:
                    raise RuntimeError(f"{path.name} changed while saving")
                if payload is None:
                    os.replace(path, temporary)
                elif previous is None:
                    os.link(temporary, path)
                    temporary.unlink()
                else:
                    os.replace(temporary, path)
                committed.append((path, payload, previous))
        except Exception as error:
            failures = []
            for path, payload, previous in reversed(committed):
                try:
                    current = path.read_bytes() if path.exists() else None
                    if current != payload:
                        raise RuntimeError("another writer changed the file")
                    if previous is None:
                        path.unlink()
                    else:
                        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".reaperpy-", suffix=".tmp", delete=False) as stream:
                            rollback = Path(stream.name)
                            stream.write(previous)
                            stream.flush()
                            os.fsync(stream.fileno())
                        try:
                            os.replace(rollback, path)
                        finally:
                            rollback.unlink(missing_ok=True)
                except Exception as restore_error:
                    failures.append(f"{path.name}: {restore_error}")
            if failures:
                raise RuntimeError(f"Save failed and rollback needs attention: {'; '.join(failures)}") from error
            raise
        finally:
            for _, temporary, _, _ in staged:
                temporary.unlink(missing_ok=True)
        for path, payload, _ in committed:
            if payload is None:
                self._snapshots.pop(path, None)
            else:
                self._snapshots[path] = payload
