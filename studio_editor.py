"""Native Reaper project, patch, variable and dictionary authoring."""
import copy
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import theme as T
from tools_common import style_ttk


TYPE_NAMES = ("UInt8 / Bool", "Int16", "Int32", "Int64", "UInt16", "UInt32",
              "UInt64", "Float", "Double", "String", "AOB", "ASM", "Dictionary")
EDITOR_NAMES = ("Hidden", "Value input", "Reader")
INTEGER_RANGES = {0: (0, 255), 1: (-(2 ** 15), 2 ** 15 - 1),
                  2: (-(2 ** 31), 2 ** 31 - 1), 3: (-(2 ** 63), 2 ** 63 - 1),
                  4: (0, 2 ** 16 - 1), 5: (0, 2 ** 32 - 1), 6: (0, 2 ** 64 - 1)}


def parse_integer(text):
    text = str(text).strip()
    return int(text, 16) if text.lower().lstrip("-+").startswith("0x") else int(text, 10)


def value_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def parse_value(text, typ, absent=False):
    if absent:
        return None
    if typ in INTEGER_RANGES:
        value = parse_integer(text)
        lo, hi = INTEGER_RANGES[typ]
        if not lo <= value <= hi:
            raise ValueError(f"{TYPE_NAMES[typ]} must be between {lo} and {hi}")
        return value
    if typ in (7, 8):
        import math
        import struct
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("A finite numeric value is required")
        if typ == 7:
            try:
                struct.pack("<f", value)
            except OverflowError:
                raise ValueError("The value exceeds the Float range") from None
        return value
    return text


def edit_variable(original, values, labels=(), dictionaries=()):
    """Validate a modal draft without changing the original document."""
    result = copy.deepcopy(original)
    label = str(values["label"]).strip()
    if not label:
        raise ValueError("A variable label is required")
    if label != original.get("label") and label in labels:
        raise ValueError(f"Variable label already exists: {label}")
    import re
    if label != original.get("label") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", label):
        raise ValueError("Labels must start with a letter or underscore and contain letters, digits or underscores")
    typ = int(values["type"])
    if not 0 <= typ < len(TYPE_NAMES):
        raise ValueError("Select an original Reaper variable type")
    result.update(label=label, type=typ, DisplayName=values.get("DisplayName") or None,
                  comment=values.get("comment") or None, baseId=values.get("baseId", ""),
                  index=parse_integer(values.get("index", original.get("index", 0))),
                  offset=parse_integer(values.get("offset", "0")),
                  isStatic=bool(values.get("isStatic")),
                  isAlwaysEnabled=bool(values.get("isAlwaysEnabled")))
    for key in ("defaultValue", "newValue"):
        text = values.get(key, "")
        absent = values.get(key + "Absent", False)
        if typ == original.get("type") and text == value_text(original.get(key)) and absent == (original.get(key) is None):
            result[key] = copy.deepcopy(original.get(key))
        else:
            result[key] = parse_value(text, typ, absent)
    edit_type = int(values.get("editType", 0))
    var_type = int(values.get("varType", typ))
    if not 0 <= edit_type <= 2 or not 0 <= var_type <= 12:
        raise ValueError("Select an original Reaper editor and display type")
    prior = original.get("editor")
    result["editor"] = (dict(prior or {}, editType=edit_type, varType=var_type)
                        if edit_type or prior is not None else None)
    for key in ("offsetFinder", "offsetFinderPtr"):
        text = values.get(key, json.dumps(original.get(key)))
        finder = json.loads(text) if text.strip() else None
        if finder is not None and not isinstance(finder, dict):
            raise ValueError(f"{key} must be a JSON object or null")
        result[key] = finder
    selected = values.get("dictionary", "preserve")
    if selected != "preserve":
        result.pop("dicoId", None)
        result["option"] = None
        if selected is not None:
            dictionary = dictionaries[int(selected)]
            if dictionary.get("id"):
                result["dicoId"] = dictionary["id"]
                result.pop("option", None)
            else:
                result["option"] = copy.deepcopy(dictionary)
    from native_project import validate_variable
    validate_variable(result)
    return result


def dictionary_draft(original, label, text):
    """Dictionary rows use a display name followed by a tab and the hex value."""
    original_text = "\n".join(f"{name}\t{value}" for name, value in original.get("items", {}).items())
    if label == original.get("Label") and text == original_text:
        return copy.deepcopy(original)
    if not label.strip():
        raise ValueError("A dictionary name is required")
    items = {}
    width = None
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if "\t" not in line:
            raise ValueError(f"Row {line_number} needs a name, a tab, and a hex value")
        name, value = line.rsplit("\t", 1)
        value = value.strip()
        if not name.strip() or not value:
            raise ValueError(f"Row {line_number} needs both a name and a value")
        if name in items:
            raise ValueError(f"Duplicate dictionary entry: {name}")
        try:
            raw = bytes.fromhex(value.replace("-", ""))
            if not raw:
                raise ValueError()
        except ValueError:
            raise ValueError(f"Row {line_number} needs complete hex bytes") from None
        if width is not None and len(raw) != width:
            raise ValueError(f"Row {line_number} must contain {width} bytes, like the other entries")
        width = len(raw)
        items[name] = value
    result = copy.deepcopy(original)
    result.update(Label=label.strip(), items=items)
    return result


def _asm_symbols(text, old, new):
    import re
    pattern = r';[^\r\n]*|//[^\r\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[A-Za-z_][A-Za-z0-9_]*'
    return re.sub(pattern, lambda match: new if match.group() == old else match.group(), text)


def update_variable(patches, patch_index, variable_index, draft):
    """Rename references in the symbol's scope before publishing the edit."""
    edited = copy.deepcopy(patches)
    owner = edited[patch_index]
    old = owner["Variables"][variable_index]["label"]
    new = draft["label"]
    owner["Variables"][variable_index] = copy.deepcopy(draft)
    if old == new:
        return edited
    from native_project import symbol_owner
    if any(index != variable_index and variable["label"] == new
           for index, variable in enumerate(owner["Variables"])):
        raise ValueError(f"Variable label already exists: {new}")
    existing = symbol_owner(patches, patch_index, new)
    if existing is not None and existing != patch_index:
        raise ValueError(f"Master symbol already exists: {new}")
    if owner.get("isMasterCode") and any(index != patch_index and patch.get("isMasterCode")
            and any(variable["label"] == new for variable in patch["Variables"])
            for index, patch in enumerate(patches)):
        raise ValueError(f"Master symbol already exists: {new}")
    for index, patch in enumerate(edited):
        if symbol_owner(patches, index, old) != patch_index:
            continue
        for variable in patch["Variables"]:
            if variable.get("baseId") == old:
                variable["baseId"] = new
            if variable.get("type") == 11:
                for key in ("defaultValue", "newValue"):
                    if isinstance(variable.get(key), str):
                        variable[key] = _asm_symbols(variable[key], old, new)
    return edited


def variable_references(patches, patch_index, variable_index):
    from native_project import symbol_owner
    old = patches[patch_index]["Variables"][variable_index]["label"]
    for pi, patch in enumerate(patches):
        if symbol_owner(patches, pi, old) != patch_index:
            continue
        for vi, variable in enumerate(patch["Variables"]):
            if (pi, vi) == (patch_index, variable_index):
                continue
            if variable.get("baseId") == old:
                return True
            if variable.get("type") == 11 and any(isinstance(variable.get(key), str)
                    and _asm_symbols(variable[key], old, "__renamed_symbol__") != variable[key]
                    for key in ("defaultValue", "newValue")):
                return True
    return False


def _label(parent, text, **kwargs):
    return tk.Label(parent, text=text, bg=T.BG, fg=T.TEXT_DIM, anchor="w", **kwargs)


def _button(parent, text, command):
    return tk.Button(parent, text=text, command=command, bg=T.BG_CARD, fg=T.ACCENT,
                     activebackground=T.BG_CARD_HVR, activeforeground=T.ACCENT,
                     relief="flat", padx=9, pady=5)


def _entry(parent, variable):
    return tk.Entry(parent, textvariable=variable, bg=T.BG_CARD, fg=T.TEXT,
                    insertbackground=T.TEXT, relief="flat")


def _text(parent, height=5):
    return tk.Text(parent, height=height, bg=T.BG_CARD, fg=T.TEXT, insertbackground=T.TEXT,
                   relief="flat", wrap="none", undo=True, font=("Consolas", 10))


class VariableDialog(tk.Toplevel):
    def __init__(self, parent, variable, labels, dictionaries, commit):
        super().__init__(parent, bg=T.BG)
        self.title("Edit variable")
        self.geometry("850x790")
        self.minsize(700, 600)
        self.original = copy.deepcopy(variable)
        self.labels, self.dictionaries, self.commit = labels, dictionaries, commit
        self.fields = {}
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        top = tk.Frame(self, bg=T.BG)
        top.pack(fill="x", padx=14, pady=12)
        fields = (("label", "Symbol label"), ("DisplayName", "Display name"), ("index", "Order index"),
                  ("baseId", "Base label / section"), ("offset", "Offset (decimal or 0x)"))
        for row, (key, caption) in enumerate(fields):
            self.fields[key] = tk.StringVar(value=value_text(variable.get(key, "")))
            _label(top, caption).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
            _entry(top, self.fields[key]).grid(row=row, column=1, sticky="ew", pady=4)
        top.columnconfigure(1, weight=1)
        self.type_combo = ttk.Combobox(top, values=TYPE_NAMES, state="readonly")
        self.type_combo.current(int(variable.get("type", 2)))
        self.editor_combo = ttk.Combobox(top, values=EDITOR_NAMES, state="readonly")
        self.editor_combo.current(int((variable.get("editor") or {}).get("editType", 0)))
        self.display_combo = ttk.Combobox(top, values=TYPE_NAMES, state="readonly")
        self.display_combo.current(int((variable.get("editor") or {}).get("varType", variable.get("type", 2))))
        for row, (caption, widget) in enumerate((("Data type", self.type_combo), ("Card control", self.editor_combo),
                                                  ("Control display type", self.display_combo)), len(fields)):
            _label(top, caption).grid(row=row, column=0, sticky="w", pady=4)
            widget.grid(row=row, column=1, sticky="ew", pady=4)
        choices = ["Keep current binding", "No dictionary"] + [str(d.get("Label", "Dictionary")) for d in dictionaries]
        self.dictionary_combo = ttk.Combobox(top, values=choices, state="readonly")
        self.dictionary_combo.current(0)
        _label(top, "Dictionary").grid(row=len(fields) + 3, column=0, sticky="w", pady=4)
        self.dictionary_combo.grid(row=len(fields) + 3, column=1, sticky="ew", pady=4)
        _button(top, "Edit inline dictionary", self.edit_inline_dictionary).grid(
            row=len(fields) + 4, column=1, sticky="w", pady=4)
        flags = tk.Frame(self, bg=T.BG)
        flags.pack(fill="x", padx=14)
        for key, caption in (("isStatic", "Static address"), ("isAlwaysEnabled", "Always enabled")):
            self.fields[key] = tk.BooleanVar(value=bool(variable.get(key, False)))
            tk.Checkbutton(flags, text=caption, variable=self.fields[key], bg=T.BG,
                           fg=T.TEXT, selectcolor=T.BG_CARD, activebackground=T.BG).pack(side="left")
        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=14, pady=10)
        self.texts = {}
        for key, caption in (("defaultValue", "Default value / original ASM"), ("newValue", "Enabled value / ASM"),
                              ("comment", "Comment"), ("offsetFinder", "AOB finder"), ("offsetFinderPtr", "Pointer finder")):
            page = tk.Frame(notebook, bg=T.BG)
            notebook.add(page, text=caption)
            if key in ("defaultValue", "newValue"):
                self.fields[key + "Absent"] = tk.BooleanVar(value=variable.get(key) is None)
                tk.Checkbutton(page, text="No value (null)", variable=self.fields[key + "Absent"], bg=T.BG,
                               fg=T.TEXT, selectcolor=T.BG_CARD, activebackground=T.BG).pack(anchor="w")
            elif key.startswith("offsetFinder"):
                _label(page, "Persisted finder JSON. Empty or null removes the finder.").pack(anchor="w", pady=5)
            host = tk.Frame(page, bg=T.BG)
            host.pack(fill="both", expand=True)
            host.columnconfigure(0, weight=1)
            host.rowconfigure(0, weight=1)
            self.texts[key] = _text(host)
            self.texts[key].configure(wrap="word" if key == "comment" else "none")
            self.texts[key].grid(row=0, column=0, sticky="nsew")
            vertical = ttk.Scrollbar(host, orient="vertical", command=self.texts[key].yview)
            horizontal = ttk.Scrollbar(host, orient="horizontal", command=self.texts[key].xview)
            self.texts[key].configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
            vertical.grid(row=0, column=1, sticky="ns")
            horizontal.grid(row=1, column=0, sticky="ew")
            value = variable.get(key)
            text = json.dumps(value, indent=2) if key.startswith("offsetFinder") else value_text(value)
            self.texts[key].insert("1.0", text)
        footer = tk.Frame(self, bg=T.BG)
        footer.pack(fill="x", padx=14, pady=(0, 12))
        self.error = tk.Label(footer, text="", bg=T.BG, fg=T.ERROR, anchor="w")
        self.error.pack(side="left", fill="x", expand=True)
        _button(footer, "Cancel", self.destroy).pack(side="right", padx=(8, 0))
        _button(footer, "Apply variable", self.apply).pack(side="right")
        self.bind("<Control-Return>", lambda event: self.apply())
        self.grab_set()

    def edit_inline_dictionary(self):
        dictionary = self.original.get("option") or {"Label": "Choices", "items": {}}
        def commit(draft):
            self.original["option"] = draft
            self.original.pop("dicoId", None)
            self.dictionary_combo.current(0)
        return DictionaryDialog(self, dictionary, commit)

    def draft(self):
        values = {key: value.get() for key, value in self.fields.items()}
        values.update({key: widget.get("1.0", "end-1c") for key, widget in self.texts.items()})
        values.update(type=self.type_combo.current(), editType=self.editor_combo.current(),
                      varType=self.display_combo.current())
        selected = self.dictionary_combo.current()
        values["dictionary"] = "preserve" if selected == 0 else None if selected == 1 else selected - 2
        return edit_variable(self.original, values, self.labels, self.dictionaries)

    def apply(self):
        try:
            self.commit(self.draft())
        except (ValueError, TypeError, KeyError) as error:
            self.error.configure(text=str(error))
            return
        self.destroy()


class DictionaryDialog(tk.Toplevel):
    def __init__(self, parent, dictionary, commit):
        super().__init__(parent, bg=T.BG)
        self.title("Inline dictionary")
        self.geometry("760x560")
        self.minsize(560, 380)
        self.transient(parent)
        self.original, self.commit = copy.deepcopy(dictionary), commit
        self.name = tk.StringVar(value=dictionary.get("Label", ""))
        _label(self, "Dictionary name").pack(anchor="w", padx=14, pady=(14, 5))
        _entry(self, self.name).pack(fill="x", padx=14, ipady=5)
        _label(self, "One entry per line. Display name, TAB, then hex bytes.").pack(anchor="w", padx=14, pady=9)
        host = tk.Frame(self, bg=T.BG)
        host.pack(fill="both", expand=True, padx=14)
        host.rowconfigure(0, weight=1)
        host.columnconfigure(0, weight=1)
        self.text = _text(host)
        self.text.insert("1.0", "\n".join(f"{k}\t{v}" for k, v in dictionary.get("items", {}).items()))
        self.text.bind("<Tab>", self.insert_tab)
        self.text.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(host, orient="vertical", command=self.text.yview)
        horizontal = ttk.Scrollbar(host, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        footer = tk.Frame(self, bg=T.BG)
        footer.pack(fill="x", padx=14, pady=12)
        self.error = tk.Label(footer, text="", bg=T.BG, fg=T.ERROR, anchor="w")
        self.error.pack(side="left", fill="x", expand=True)
        _button(footer, "Cancel", self.close).pack(side="right", padx=(8, 0))
        _button(footer, "Apply dictionary", self.apply).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.grab_set()

    def insert_tab(self, event):
        self.text.insert("insert", "\t")
        return "break"

    def apply(self):
        try:
            result = dictionary_draft(self.original, self.name.get(), self.text.get("1.0", "end-1c"))
            self.commit(result)
        except (ValueError, KeyError, TypeError) as error:
            self.error.configure(text=str(error))
            return
        self.close()

    def close(self):
        parent = self.master
        self.destroy()
        if parent.winfo_exists():
            parent.grab_set()


class EditorWindow(tk.Toplevel):
    def __init__(self, app, project, patch_path=None):
        super().__init__(app.root, bg=T.BG)
        self.app, self.project = app, project
        self.title("ReaperPy - Project editor")
        self.geometry("1100x790")
        self.minsize(900, 650)
        style_ttk(self)
        self._saved = self.snapshot()
        self.patch_index = None
        self.dictionary_index = None
        self.protocol("WM_DELETE_WINDOW", self.close)
        header = tk.Frame(self, bg=T.BG)
        header.pack(fill="x", padx=14, pady=10)
        _label(header, str(project.path)).pack(side="left", fill="x", expand=True)
        _button(header, "Save project", self.save).pack(side="right")
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=14)
        self._build_project()
        self._build_patches()
        self._build_dictionaries()
        self.status = _label(self, "Edits are saved with Save project")
        self.status.pack(fill="x", padx=14, pady=9)
        self.bind("<Control-s>", lambda event: self.save())
        self.refresh_patches()
        self.refresh_dictionaries()
        if patch_path:
            target = Path(patch_path).resolve()
            for index, path in enumerate(project.patch_paths):
                if path.resolve() == target:
                    self.patch_list.selection_set(index)
                    self.select_patch(index)
                    self.notebook.select(self.patch_page)
                    break

    def snapshot(self):
        return copy.deepcopy((self.project.metadata, self.project.patches, self.project.dictionaries,
                              self.project.patch_paths, self.project.dictionary_paths))
    def _build_project(self):
        page = tk.Frame(self.notebook, bg=T.BG)
        self.notebook.add(page, text="Project")
        self.metadata_fields = {}
        for row, (key, caption) in enumerate((("name", "Project name"), ("game", "Game name"), ("cusa", "Title ID"),
                                               ("version", "Game version"), ("processName", "Process name"), ("coverPath", "Cover file"))):
            _label(page, caption).grid(row=row, column=0, sticky="w", padx=12, pady=8)
            value = tk.StringVar(value=value_text(self.project.metadata.get(key)))
            self.metadata_fields[key] = value
            _entry(page, value).grid(row=row, column=1, sticky="ew", padx=(0, 12), pady=8, ipady=5)
        _label(page, "Trainer comment").grid(row=6, column=0, sticky="nw", padx=12, pady=8)
        self.project_comment = _text(page, 8)
        self.project_comment.configure(wrap="word")
        self.project_comment.insert("1.0", self.project.metadata.get("comment") or "")
        self.project_comment.grid(row=6, column=1, sticky="nsew", padx=(0, 12), pady=8)
        page.columnconfigure(1, weight=1)
        page.rowconfigure(6, weight=1)

    def _build_patches(self):
        self.patch_page = page = tk.Frame(self.notebook, bg=T.BG)
        self.notebook.add(page, text="Patches and variables")
        left = tk.Frame(page, bg=T.BG)
        left.pack(side="left", fill="y", padx=(0, 12))
        self.patch_list = tk.Listbox(left, bg=T.BG_CARD, fg=T.TEXT, selectbackground=T.SELECT,
                                     exportselection=False, width=30, relief="flat")
        self.patch_list.pack(fill="both", expand=True, pady=8)
        self.patch_list.bind("<<ListboxSelect>>", self.select_patch_event)
        buttons = tk.Frame(left, bg=T.BG)
        buttons.pack(fill="x", pady=(0, 8))
        _button(buttons, "Add patch", self.add_patch).pack(side="left")
        _button(buttons, "Delete", self.delete_patch).pack(side="right")
        right = tk.Frame(page, bg=T.BG)
        right.pack(side="left", fill="both", expand=True)
        self.patch_fields = {}
        fields = tk.Frame(right, bg=T.BG)
        fields.pack(fill="x", pady=(4, 0))
        for row, (key, caption) in enumerate((("name", "Patch name"), ("author", "Author"), ("index", "Order index"))):
            self.patch_fields[key] = tk.StringVar()
            _label(fields, caption).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=5)
            _entry(fields, self.patch_fields[key]).grid(row=row, column=1, sticky="ew", pady=5)
        fields.columnconfigure(1, weight=1)
        flags = tk.Frame(right, bg=T.BG)
        flags.pack(fill="x")
        for key, caption in (("isMasterCode", "Master patch"), ("isIgnored", "Ignore in trainer")):
            self.patch_fields[key] = tk.BooleanVar()
            tk.Checkbutton(flags, text=caption, variable=self.patch_fields[key], bg=T.BG, fg=T.TEXT,
                           selectcolor=T.BG_CARD, activebackground=T.BG).pack(side="left")
        _label(right, "Patch notes").pack(anchor="w", pady=(8, 3))
        self.patch_info = _text(right, 3)
        self.patch_info.pack(fill="x")
        _label(right, "Variables").pack(anchor="w", pady=(12, 5))
        columns = ("label", "type", "editor", "display", "base", "offset")
        tree_host = tk.Frame(right, bg=T.BG)
        tree_host.pack(fill="both", expand=True)
        self.variable_tree = ttk.Treeview(tree_host, columns=columns, show="headings", selectmode="browse")
        for key, caption, width in zip(columns, ("Symbol", "Type", "Control", "Display name", "Base", "Offset"),
                                        (140, 75, 90, 110, 90, 65)):
            self.variable_tree.heading(key, text=caption)
            self.variable_tree.column(key, width=width, minwidth=45)
        scroll = ttk.Scrollbar(tree_host, orient="vertical", command=self.variable_tree.yview)
        self.variable_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.variable_tree.pack(side="left", fill="both", expand=True)
        self.variable_tree.bind("<Double-1>", lambda event: self.edit_selected_variable())
        buttons = tk.Frame(right, bg=T.BG)
        buttons.pack(fill="x", pady=8)
        for caption, command in (("Add variable", self.add_variable), ("Edit", self.edit_selected_variable),
                                 ("Delete", self.delete_variable), ("Move up", lambda: self.move_variable(-1)),
                                 ("Move down", lambda: self.move_variable(1))):
            _button(buttons, caption, command).pack(side="left", padx=(0, 5))

    def _build_dictionaries(self):
        page = tk.Frame(self.notebook, bg=T.BG)
        self.notebook.add(page, text="Dictionaries")
        left = tk.Frame(page, bg=T.BG)
        left.pack(side="left", fill="y", padx=(0, 12))
        self.dictionary_list = tk.Listbox(left, bg=T.BG_CARD, fg=T.TEXT, selectbackground=T.SELECT,
                                          exportselection=False, width=30, relief="flat")
        self.dictionary_list.pack(fill="both", expand=True, pady=8)
        self.dictionary_list.bind("<<ListboxSelect>>", self.select_dictionary_event)
        buttons = tk.Frame(left, bg=T.BG)
        buttons.pack(fill="x", pady=(0, 8))
        _button(buttons, "Add", self.add_dictionary).pack(side="left")
        _button(buttons, "Import", self.import_dictionary).pack(side="left", padx=4)
        _button(buttons, "Delete", self.delete_dictionary).pack(side="left")
        right = tk.Frame(page, bg=T.BG)
        right.pack(side="left", fill="both", expand=True)
        self.dictionary_name = tk.StringVar()
        _label(right, "Dictionary name").pack(anchor="w", pady=(8, 4))
        _entry(right, self.dictionary_name).pack(fill="x", ipady=5)
        _label(right, "One entry per line. Display name, then TAB, then complete hex bytes.").pack(anchor="w", pady=10)
        text_host = tk.Frame(right, bg=T.BG)
        text_host.pack(fill="both", expand=True, pady=(0, 8))
        self.dictionary_text = _text(text_host)
        self.dictionary_text.configure(wrap="none")
        vertical = ttk.Scrollbar(text_host, orient="vertical", command=self.dictionary_text.yview)
        horizontal = ttk.Scrollbar(text_host, orient="horizontal", command=self.dictionary_text.xview)
        self.dictionary_text.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        text_host.columnconfigure(0, weight=1)
        text_host.rowconfigure(0, weight=1)
        self.dictionary_text.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.dictionary_text.bind("<Tab>", self.insert_tab)

    def insert_tab(self, event):
        self.dictionary_text.insert("insert", "\t")
        return "break"

    def show_error(self, error):
        self.status.configure(text=str(error), fg=T.ERROR)

    def commit_patch(self):
        if self.patch_index is None:
            return
        values = {k: v.get() for k, v in self.patch_fields.items()}
        if not values["name"].strip():
            raise ValueError("A patch name is required")
        values["index"] = parse_integer(values["index"])
        values["info"] = self.patch_info.get("1.0", "end-1c")
        original = self.project.patches[self.patch_index]
        for key in ("name", "author", "info"):
            if values[key] == value_text(original.get(key)):
                values[key] = original.get(key)
        self.project.patches[self.patch_index].update(values)

    def commit_dictionary(self):
        if self.dictionary_index is None:
            return
        self.project.dictionaries[self.dictionary_index] = dictionary_draft(
            self.project.dictionaries[self.dictionary_index], self.dictionary_name.get(),
            self.dictionary_text.get("1.0", "end-1c"))

    def refresh_patches(self):
        self.patch_list.delete(0, "end")
        for patch in self.project.patches:
            self.patch_list.insert("end", patch.get("name") or "Patch")
        if self.project.patches:
            self.select_patch(min(self.patch_index or 0, len(self.project.patches) - 1))
        else:
            self.patch_index = None
            self.variable_tree.delete(*self.variable_tree.get_children())
            for key, variable in self.patch_fields.items():
                variable.set(False if key.startswith("is") else "0" if key == "index" else "")
            self.patch_info.delete("1.0", "end")

    def select_patch_event(self, event=None):
        selected = self.patch_list.curselection()
        if not selected:
            return
        try:
            self.commit_patch()
        except ValueError as error:
            self.show_error(error)
            self.patch_list.selection_clear(0, "end")
            self.patch_list.selection_set(self.patch_index)
            return
        self.select_patch(selected[0])

    def select_patch(self, index):
        self.patch_index = index
        patch = self.project.patches[index]
        for key, var in self.patch_fields.items():
            value = patch.get(key, False if key.startswith("is") else "0" if key == "index" else "")
            var.set(bool(value) if key.startswith("is") else value_text(value))
        self.patch_info.delete("1.0", "end")
        self.patch_info.insert("1.0", patch.get("info") or "")
        self.patch_list.selection_clear(0, "end")
        self.patch_list.selection_set(index)
        self.refresh_variables()

    def refresh_variables(self):
        self.variable_tree.delete(*self.variable_tree.get_children())
        for index, variable in enumerate(self.project.patches[self.patch_index].get("Variables", [])):
            typ = variable.get("type", 2)
            edit_type = (variable.get("editor") or {}).get("editType", 0)
            self.variable_tree.insert("", "end", iid=str(index), values=(variable.get("label"),
                TYPE_NAMES[typ] if 0 <= typ <= 12 else str(typ),
                EDITOR_NAMES[edit_type] if 0 <= edit_type <= 2 else str(edit_type),
                variable.get("DisplayName") or "", variable.get("baseId") or "", variable.get("offset", 0)))

    def add_patch(self):
        name = simpledialog.askstring("Add patch", "Patch name", parent=self)
        if not name:
            return
        try:
            self.commit_patch()
            self.project.add_patch(name)
            self.patch_index = len(self.project.patches) - 1
            self.refresh_patches()
        except (OSError, ValueError) as error:
            self.show_error(error)

    def delete_patch(self):
        if self.patch_index is None:
            return
        if not messagebox.askyesno("Delete patch", "Delete the selected patch when this project is saved?", parent=self):
            return
        try:
            self.project.remove_patch(self.patch_index, persist=False)
            self.patch_index = None
            self.refresh_patches()
        except (OSError, ValueError, RuntimeError) as error:
            self.show_error(error)

    def variable_index(self):
        selected = self.variable_tree.selection()
        return int(selected[0]) if selected else None

    def add_variable(self):
        if self.patch_index is None:
            return
        from native_project import new_variable
        variables = self.project.patches[self.patch_index].setdefault("Variables", [])
        labels = [v.get("label") for v in variables]
        number = 1
        while "Value" + str(number) in labels:
            number += 1
        variable = new_variable("Value" + str(number))
        variable["index"] = max((v.get("index", 0) for v in variables), default=-1) + 1
        VariableDialog(self, variable, labels, self.project.dictionaries,
                       lambda draft: self._append_variable(draft))

    def _append_variable(self, draft):
        variables = self.project.patches[self.patch_index]["Variables"]
        variables.append(draft)
        self.refresh_variables()

    def edit_selected_variable(self):
        index = self.variable_index()
        if index is None:
            return
        patch_index = self.patch_index
        variables = self.project.patches[patch_index]["Variables"]
        def commit(draft):
            self.project.patches = update_variable(self.project.patches, patch_index, index, draft)
            self.refresh_variables()
        VariableDialog(self, variables[index], [v.get("label") for v in variables], self.project.dictionaries, commit)

    def delete_variable(self):
        index = self.variable_index()
        if index is None:
            return
        variables = self.project.patches[self.patch_index]["Variables"]
        label = variables[index]["label"]
        if variable_references(self.project.patches, self.patch_index, index):
            self.show_error("This variable is referenced by another variable")
            return
        if messagebox.askyesno("Delete variable", f"Delete {label}?", parent=self):
            variables.pop(index)
            self.refresh_variables()

    def move_variable(self, direction):
        index = self.variable_index()
        if index is None:
            return
        variables = self.project.patches[self.patch_index]["Variables"]
        target = index + direction
        if not 0 <= target < len(variables):
            return
        variables[index], variables[target] = variables[target], variables[index]
        for order, variable in enumerate(variables):
            variable["index"] = order
        self.refresh_variables()
        self.variable_tree.selection_set(str(target))

    def refresh_dictionaries(self):
        self.dictionary_list.delete(0, "end")
        for dictionary in self.project.dictionaries:
            self.dictionary_list.insert("end", dictionary.get("Label") or "Dictionary")
        if self.project.dictionaries:
            self.select_dictionary(min(self.dictionary_index or 0, len(self.project.dictionaries) - 1))
        else:
            self.dictionary_index = None
            self.dictionary_name.set("")
            self.dictionary_text.delete("1.0", "end")

    def select_dictionary_event(self, event=None):
        selected = self.dictionary_list.curselection()
        if not selected:
            return
        try:
            self.commit_dictionary()
        except ValueError as error:
            self.show_error(error)
            self.dictionary_list.selection_clear(0, "end")
            self.dictionary_list.selection_set(self.dictionary_index)
            return
        self.select_dictionary(selected[0])

    def select_dictionary(self, index):
        self.dictionary_index = index
        dictionary = self.project.dictionaries[index]
        self.dictionary_name.set(dictionary.get("Label", ""))
        self.dictionary_text.delete("1.0", "end")
        self.dictionary_text.insert("1.0", "\n".join(f"{name}\t{value}" for name, value in dictionary.get("items", {}).items()))
        self.dictionary_list.selection_clear(0, "end")
        self.dictionary_list.selection_set(index)

    def add_dictionary(self):
        name = simpledialog.askstring("Add dictionary", "Dictionary name", parent=self)
        if not name:
            return
        try:
            self.commit_dictionary()
            self.project.add_dictionary(name)
            self.dictionary_index = len(self.project.dictionaries) - 1
            self.refresh_dictionaries()
        except (OSError, ValueError) as error:
            self.show_error(error)

    def import_dictionary(self):
        path = filedialog.askopenfilename(parent=self, title="Import dictionary", filetypes=[("Reaper dictionary", "*.Dico *.dico"), ("JSON", "*.json")])
        if not path:
            return
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            items = doc["items"]
            if not isinstance(items, dict):
                raise ValueError("Dictionary items must be an object")
            doc = dictionary_draft(doc, doc["Label"], "\n".join(f"{k}\t{v}" for k, v in items.items()))
            self.commit_dictionary()
            created = self.project.add_dictionary(doc["Label"])
            doc.pop("id", None)
            created.update(doc)
            self.dictionary_index = len(self.project.dictionaries) - 1
            self.refresh_dictionaries()
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.show_error(error)

    def delete_dictionary(self):
        if self.dictionary_index is None:
            return
        dictionary = self.project.dictionaries[self.dictionary_index]
        if dictionary.get("id") and any(v.get("dicoId") == dictionary["id"] for p in self.project.patches for v in p.get("Variables", [])):
            self.show_error("Unbind this dictionary from its variables before deleting it")
            return
        if not messagebox.askyesno("Delete dictionary", "Delete the selected dictionary when this project is saved?", parent=self):
            return
        try:
            self.project.remove_dictionary(self.dictionary_index, persist=False)
            self.dictionary_index = None
            self.refresh_dictionaries()
        except (OSError, ValueError, RuntimeError) as error:
            self.show_error(error)

    def collect_drafts(self):
        self.commit_patch()
        self.commit_dictionary()
        metadata = {key: value.get() for key, value in self.metadata_fields.items()}
        if not metadata["name"].strip():
            raise ValueError("A project name is required")
        metadata["comment"] = self.project_comment.get("1.0", "end-1c")
        for key, value in metadata.items():
            if value == value_text(self.project.metadata.get(key)):
                metadata[key] = self.project.metadata.get(key)
        self.project.metadata.update(metadata)

    def save(self):
        try:
            self.collect_drafts()
            self.project.save()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
            self.show_error(error)
            return False
        self._saved = self.snapshot()
        self.status.configure(text="Project saved", fg=T.OK)
        callback = getattr(self.app, "native_project_saved", None)
        if callback:
            callback(self.project)
        return True

    def close(self):
        try:
            self.collect_drafts()
            changed = self.snapshot() != self._saved
        except ValueError:
            changed = True
        if changed:
            answer = messagebox.askyesnocancel("Unsaved project", "Save project changes before closing?", parent=self)
            if answer is None or answer and not self.save():
                return
        self.destroy()


def open_editor(app, path=None, new=False):
    from native_project import Project
    if new:
        folder = filedialog.askdirectory(parent=app.root, title="New project folder")
        if not folder:
            return None
        name = simpledialog.askstring("New project", "Project name", parent=app.root)
        if not name:
            return None
        try:
            project = Project.create(folder, name)
        except (OSError, ValueError) as error:
            messagebox.showerror("Project editor", str(error), parent=app.root)
            return None
    else:
        path = path or getattr(app, "PATCH_DIR", None)
        if not path:
            path = filedialog.askopenfilename(parent=app.root, title="Open project", filetypes=[("Reaper project", "*.ProjReap *.projreap"), ("Reaper patch", "*.ReapPatch *.reappatch")])
        if not path:
            return None
        try:
            project_path = Path(path)
            if project_path.suffix.lower() == ".reappatch":
                project_path = project_path.parent.parent
            project = Project.open(project_path)
        except (OSError, ValueError) as error:
            messagebox.showerror("Project editor", str(error), parent=app.root)
            return None
    patch_path = path if path and Path(path).suffix.lower() == ".reappatch" else None
    return EditorWindow(app, project, patch_path)
