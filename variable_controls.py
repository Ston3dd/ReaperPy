"""Original Reaper variable controls shared by the trainer cards."""
import tkinter as tk
from tkinter import ttk

import theme as T


def control_definitions(rp, errors=None):
    from reapatch import resolve_dictionary
    result = []
    for variable in rp.raw.get("Variables", []):
        editor = variable.get("editor")
        if editor is None or editor.get("editType") not in (1, 2):
            continue
        try:
            option = resolve_dictionary(rp, variable)
        except ValueError as error:
            if errors is None:
                raise
            errors.append(f"{variable.get('DisplayName') or variable['label']}: {error}")
            continue
        kind = "value"
        if variable.get("newValue") is not None or editor.get("varType") == 0:
            kind = "toggle"
        elif variable.get("type") == 12 and option is not None:
            kind = "options"
        result.append((variable, kind, option))
    return result


def dictionary_name(option, value):
    from native_values import byte_value
    try:
        wanted = byte_value(value)
        return next((name for name, item in option["items"].items() if byte_value(item) == wanted), format_value(value))
    except (ValueError, TypeError):
        return format_value(value)


def format_value(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.hex().upper()
    return str(value)


class VariableControls(tk.Frame):
    def __init__(self, parent, card):
        super().__init__(parent, bg=T.BG_CARD)
        self.card = card
        self.rows = {}
        self.errors = []
        self.columnconfigure(0, weight=1)
        for ordinal, (variable, kind, option) in enumerate(control_definitions(card.rp, self.errors)):
            self._add_row(ordinal, variable, kind, option)
        for ordinal, error in enumerate(self.errors, start=len(self.rows)):
            tk.Label(self, text=error, bg=T.BG_CARD, fg=T.ERROR, anchor="w",
                     justify="left", wraplength=250).grid(row=ordinal, column=0, sticky="ew")

    def _text(self, en, de):
        return en if self.card.app.tr.lang == "en" else de

    def _add_row(self, ordinal, variable, kind, option):
        label = variable["label"]
        row = tk.Frame(self, bg=T.BG_CARD)
        row.grid(row=ordinal, column=0, sticky="ew", pady=3)
        row.columnconfigure(0, weight=1)
        name = variable.get("DisplayName") or label
        tk.Label(row, text=name, anchor="w", bg=T.BG_CARD, fg=T.TEXT_DIM,
                 font=("Consolas", 9)).grid(row=0, column=0, columnspan=3, sticky="ew")
        value = self.card.rp.var_values.get(label, variable.get("defaultValue"))
        state = {"variable": variable, "kind": kind, "option": option, "busy": False, "revision": 0}
        if kind == "toggle":
            selected = value == (variable.get("newValue") if variable.get("newValue") is not None else 1)
            field = tk.BooleanVar(self, value=selected)
            widget = tk.Checkbutton(row, text=self._text("Enabled", "Aktiv"), variable=field,
                                    bg=T.BG_CARD, fg=T.TEXT, selectcolor=T.BG,
                                    activebackground=T.BG_CARD, activeforeground=T.ACCENT,
                                    command=lambda: self.apply(label))
            widget.grid(row=1, column=0, sticky="w")
        else:
            text = format_value(value)
            if kind == "options":
                text = dictionary_name(option, value)
            field = tk.StringVar(self, value=text)
            if kind == "options":
                widget = ttk.Combobox(row, textvariable=field, values=list(option["items"]), width=18)
                widget.bind("<KeyRelease>", lambda event: self._filter_options(label, event))
            else:
                widget = tk.Entry(row, textvariable=field, width=14, bg=T.BG,
                                  fg=T.TEXT, insertbackground=T.ACCENT, relief="flat")
            widget.grid(row=1, column=0, sticky="ew", ipady=3)
            widget.bind("<Return>", lambda event: self.apply(label))
        state.update(field=field, widget=widget)
        if kind != "toggle":
            button = tk.Button(row, text=self._text("Set", "Setzen"), bg=T.BG_CARD_HVR,
                               fg=T.ACCENT, relief="flat", command=lambda: self.apply(label))
            button.grid(row=1, column=1, padx=(4, 0))
            state["apply"] = button
        read = tk.Button(row, text=self._text("Read", "Lesen"), bg=T.BG_CARD_HVR,
                         fg=T.ACCENT, relief="flat", command=lambda: self.card.app.variable_action(self.card, label, read=True))
        read.grid(row=1, column=2, padx=(4, 0))
        status = tk.Label(row, text="", anchor="w", bg=T.BG_CARD, fg=T.TEXT_DIM2,
                          font=("Consolas", 8), wraplength=250)
        status.grid(row=2, column=0, columnspan=3, sticky="ew")
        state.update(read=read, status=status)
        self.rows[label] = state
        field.trace_add("write", lambda *args: self._changed(label))

    def _changed(self, label):
        self.rows[label]["revision"] += 1

    def _filter_options(self, label, event):
        if event.keysym in ("Up", "Down", "Return", "Escape", "Tab"):
            return
        row = self.rows[label]
        query = row["field"].get().casefold()
        row["widget"].configure(values=[name for name in row["option"]["items"] if query in name.casefold()])

    def apply(self, label):
        row = self.rows[label]
        variable = row["variable"]
        value = row["field"].get()
        if row["kind"] == "toggle":
            value = (variable.get("newValue") if variable.get("newValue") is not None else 1) if value else variable.get("defaultValue", 0)
        elif row["kind"] == "options":
            if value not in row["option"]["items"]:
                self.result(label, None, self._text("Choose an item from the list.", "Einen Listeneintrag waehlen."))
                return "break"
            value = row["option"]["items"][value]
        self.card.app.variable_action(self.card, label, value=value)
        return "break"

    def set_busy(self, label, busy):
        row = self.rows[label]
        row["busy"] = busy
        self.refresh_state()

    def refresh_state(self):
        active = self.card.state == "on"
        loading = self.card.state == "load"
        for row in self.rows.values():
            enabled = not loading and not row["busy"]
            row["widget"].configure(state="normal" if enabled else "disabled")
            if "apply" in row:
                can_apply = enabled and (active or (row["variable"].get("editor") or {}).get("editType") != 2)
                row["apply"].configure(state="normal" if can_apply else "disabled")
            row["read"].configure(state="normal" if enabled and active else "disabled")

    def result(self, label, value, error="", stored=False, revision=None):
        row = self.rows.get(label)
        if row is None:
            return
        row["busy"] = False
        if revision is not None and revision != row["revision"] and not error:
            self.refresh_state()
            return
        if error:
            row["status"].configure(text=error, fg=T.ERROR)
        else:
            if row["kind"] == "toggle":
                expected = row["variable"].get("newValue")
                if expected is None:
                    expected = 1
                row["field"].set(value == expected)
            elif row["kind"] == "options":
                row["field"].set(dictionary_name(row["option"], value))
            else:
                row["field"].set(format_value(value))
            message = self._text("Ready for activation", "Fuer Aktivierung gespeichert") if stored else self._text("Updated", "Aktualisiert")
            row["status"].configure(text=message, fg=T.TEXT_DIM2)
        self.refresh_state()
