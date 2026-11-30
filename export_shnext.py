"""Offline original Reaper v1 trainer export; JSON/SHN/MC4 remain import-only."""
import argparse
import copy
import json
import os
import re
import sys

from reapatch import ReapPatch, is_patch_file, read_shnext_container
import shnext_fmt


def _patch_name(rp):
    name = rp.name or os.path.basename(rp.path)
    base, ext = os.path.splitext(name)
    return base if ext and is_patch_file(name) else name


def _require_metadata(game, title_id, version, process, preserved=None):
    preserved = preserved or {}
    for name, key, value in (("Game", "Game", game), ("Title ID", "Cusa", title_id),
                             ("Version", "Version", version), ("Process", "ProcessName", process)):
        if key in preserved and value == preserved[key]:
            continue
        if not value or (name != "Title ID" and not value.strip()):
            raise ValueError(f"{name} is required")


def _json_credits(text):
    credits = json.loads(text)
    if not isinstance(credits, list) or any(not isinstance(author, str) for author in credits):
        raise ValueError("Credits must be a JSON array of strings")
    return credits


def _gui_credits(text):
    if text == "":
        return None
    return _json_credits(text) if text.lstrip().startswith("[") else [text]


def _gui_dialog():
    import queue
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
    from tools_common import (ACCENT, BG, BG_BAR, BG_CARD, BG_CARD_HVR, ERROR, FONT_LABEL, FONT_MONO, TEXT, TEXT_DIM, WARN)
    import library

    class ExportDialog(tk.Toplevel):
        def __init__(self, app):
            super().__init__(app.root)
            self.app = app
            self.q = queue.Queue()
            self.title("SHNEXT - Reaper v1 exportieren")
            self.configure(bg=BG)
            self.geometry("840x680")
            self.transient(app.root)

            pj = app.current_project or ""
            names = [rp.name for rp in app.patches.values()]
            gid = library.extract_id(pj, os.path.basename(app.PATCH_DIR or ""), *names)
            source_metadata = next((rp.trainer_metadata for rp in app.patches.values()
                                    if getattr(rp, "trainer_metadata", None)), {})
            project = getattr(app, "native_project", None)
            if project is not None:
                document = project.metadata
                source_metadata = {target: document[key] for key, target in
                                   (("game", "Game"), ("cusa", "Cusa"), ("version", "Version"),
                                    ("processName", "ProcessName"), ("comment", "Comment"),
                                    ("coverPath", "Cover"), ("label", "label"), ("credits", "Modder"))
                                   if key in document}
            self.source_metadata = copy.deepcopy(source_metadata)
            self.v_id = tk.StringVar(value=source_metadata.get("Cusa", gid))
            self.v_ver = tk.StringVar(value=source_metadata.get("Version", "01.00"))
            self.v_game = tk.StringVar(value=source_metadata.get("Game",
                                      library.clean_title(pj, gid) if pj else ""))
            self.v_proc = tk.StringVar(value=source_metadata.get("ProcessName",
                                      getattr(app.backend, "process_name", "eboot.bin")))
            self.v_comment = tk.StringVar(value=source_metadata.get("Comment") or "")
            self.v_label = tk.StringVar(value=source_metadata.get("label") or "")
            self.v_cred = tk.StringVar(value=json.dumps(source_metadata["Modder"], ensure_ascii=False)
                                      if source_metadata.get("Modder") is not None else "")
            self.v_cover = tk.StringVar(value=source_metadata.get("Cover") or "")

            top = tk.Frame(self, bg=BG)
            top.pack(fill="x", padx=12, pady=(12, 4))
            rows = (("Titel-ID", self.v_id, 12), ("Version", self.v_ver, 8),
                    ("Prozess", self.v_proc, 14))
            for i, (lab, var, w) in enumerate(rows):
                tk.Label(top, text=lab, bg=BG, fg=TEXT_DIM, font=FONT_LABEL).grid(row=0, column=i * 2, sticky="e", padx=(8, 3))
                tk.Entry(top, textvariable=var, width=w, bg=BG_CARD, fg=ACCENT, insertbackground=ACCENT,
                         relief="flat", font=FONT_MONO).grid(row=0, column=i * 2 + 1)
            row1b = tk.Frame(self, bg=BG)
            row1b.pack(fill="x", padx=12, pady=2)
            tk.Label(row1b, text="Original Reaper v1 (.ShnExt), offline", bg=BG, fg=TEXT_DIM,
                     font=FONT_LABEL).pack(side="left", padx=8)
            tk.Button(row1b, text="TITEL-ID/VERSION VOM SPIEL", bg=BG_CARD, fg=ACCENT, font=FONT_LABEL,
                      relief="flat", bd=0, padx=10, pady=2, cursor="hand2",
                      command=self.detect_game).pack(side="right")
            row2 = tk.Frame(self, bg=BG)
            row2.pack(fill="x", padx=12, pady=2)
            for lab, var, w in (("Spielname", self.v_game, 34), ("Credits (Name oder JSON)", self.v_cred, 26)):
                tk.Label(row2, text=lab, bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(side="left", padx=(8, 3))
                tk.Entry(row2, textvariable=var, width=w, bg=BG_CARD, fg=ACCENT, insertbackground=ACCENT,
                         relief="flat", font=FONT_MONO).pack(side="left")
            tk.Label(self, text='Credits: leer = automatisch; Text = ein Autor; mehrere = ["Autor 1", "Autor 2"].',
                     bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(anchor="w", padx=20)

            metadata = tk.Frame(self, bg=BG)
            metadata.pack(fill="x", padx=12, pady=2)
            for lab, var, width in (("Label", self.v_label, 22), ("Kommentar", self.v_comment, 48)):
                tk.Label(metadata, text=lab, bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(side="left", padx=(8, 3))
                tk.Entry(metadata, textvariable=var, width=width, bg=BG_CARD, fg=ACCENT, insertbackground=ACCENT,
                         relief="flat", font=FONT_MONO).pack(side="left")

            cover = tk.Frame(self, bg=BG)
            cover.pack(fill="x", padx=12, pady=2)
            tk.Label(cover, text="Trainer-Cover (Referenz)", bg=BG, fg=TEXT_DIM,
                     font=FONT_LABEL).pack(side="left", padx=(8, 3))
            tk.Entry(cover, textvariable=self.v_cover, bg=BG_CARD, fg=ACCENT, insertbackground=ACCENT,
                     relief="flat", font=FONT_MONO).pack(side="left", fill="x", expand=True)

            row3 = tk.Frame(self, bg=BG)
            row3.pack(fill="x", padx=12, pady=2)
            self.v_card = tk.BooleanVar(value=bool(app.cfg.get("release_card", True)))
            tk.Checkbutton(row3, text="Release-Karte (PNG) mit erstellen", variable=self.v_card, bg=BG, fg=ACCENT,
                           selectcolor=BG, activebackground=BG, activeforeground=ACCENT,
                           font=FONT_LABEL).pack(side="left", padx=(8, 8))
            self.v_art = tk.StringVar(value="")
            self.v_accent = tk.StringVar(value=app.cfg.get("release_card_accent", ""))
            tk.Label(row3, text="Kartenbild", bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(side="left", padx=(4, 3))
            tk.Entry(row3, textvariable=self.v_art, width=24, bg=BG_CARD, fg=ACCENT, insertbackground=ACCENT,
                     relief="flat", font=FONT_MONO).pack(side="left")
            tk.Button(row3, text="WÄHLEN ...", bg=BG_CARD, fg=ACCENT, font=FONT_LABEL, relief="flat", bd=0, padx=8,
                      pady=2, cursor="hand2", command=self.pick_art).pack(side="left", padx=4)
            tk.Label(row3, text="Farbe", bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(side="left", padx=(8, 3))
            tk.Entry(row3, textvariable=self.v_accent, width=8, bg=BG_CARD, fg=ACCENT, insertbackground=ACCENT,
                     relief="flat", font=FONT_MONO).pack(side="left")
            tk.Button(row3, text="NUR KARTE ...", bg=BG_CARD, fg=ACCENT, font=FONT_LABEL, relief="flat", bd=0, padx=8,
                      pady=2, cursor="hand2", command=self.card_only).pack(side="right")
            tk.Label(self, text="Cover und Farbe leer lassen: das Cover wird in der Bibliothek gesucht, die Farbe kommt "
                                "aus dem Cover.", bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(anchor="w", padx=20)

            tk.Label(self, text="Patches (Mehrfachauswahl, Standard: alle)", bg=BG, fg=TEXT_DIM,
                     font=FONT_LABEL).pack(anchor="w", padx=16, pady=(10, 2))
            lf = tk.Frame(self, bg=BG)
            lf.pack(fill="both", expand=False, padx=12)
            self.lb = tk.Listbox(lf, selectmode="extended", height=9, bg=BG_CARD, fg=TEXT,
                                 selectbackground=BG_CARD_HVR, selectforeground=ACCENT,
                                 font=FONT_MONO, relief="flat", exportselection=False)
            sb = ttk.Scrollbar(lf, command=self.lb.yview)
            self.lb.configure(yscrollcommand=sb.set)
            self.lb.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self.items = list(app.patches.items())
            for path, rp in self.items:
                on = "*" if path in app.applied else " "
                self.lb.insert("end", f"{on} {_patch_name(rp)}")
            self.lb.select_set(0, "end")

            bar = tk.Frame(self, bg=BG)
            bar.pack(fill="x", padx=12, pady=8)
            self.btn = tk.Button(bar, text="EXPORTIEREN ...", bg=BG_CARD, fg=ACCENT, font=FONT_LABEL,
                                 relief="flat", bd=0, padx=14, pady=4, cursor="hand2",
                                 activebackground=BG_CARD_HVR, activeforeground=ACCENT,
                                 command=self.start)
            self.btn.pack(side="left")
            tk.Button(bar, text="IMPORTIEREN (json/shn/mc4) ...", bg=BG_CARD, fg=ACCENT, font=FONT_LABEL,
                      relief="flat", bd=0, padx=14, pady=4, cursor="hand2",
                      activebackground=BG_CARD_HVR, activeforeground=ACCENT,
                      command=self.do_import).pack(side="left", padx=6)
            tk.Button(bar, text="ALS REAPPATCH SPEICHERN ...", bg=BG_CARD, fg=ACCENT, font=FONT_LABEL,
                      relief="flat", bd=0, padx=14, pady=4, cursor="hand2",
                      activebackground=BG_CARD_HVR, activeforeground=ACCENT,
                      command=self.save_reappatch).pack(side="left", padx=6)
            tk.Label(self, text="* = aktuell aktiv; exportiert werden die gespeicherten Definitionen",
                     bg=BG, fg=TEXT_DIM, font=FONT_LABEL).pack(anchor="w", padx=12)

            self.out = tk.Text(self, bg=BG_BAR, fg=TEXT, font=FONT_MONO, relief="flat", height=14,
                               wrap="word")
            self.out.pack(fill="both", expand=True, padx=12, pady=(0, 12))
            self.out.tag_config("err", foreground=ERROR)
            self.out.tag_config("warn", foreground=WARN)
            self.out.tag_config("ok", foreground=ACCENT)
            self.after(100, self._poll)
            self._say("Offline-Export: Definitionen und Werte bleiben erhalten. "
                      "Signaturen werden nicht im laufenden Spiel geprueft.")
            try:
                import tools_i18n
                tools_i18n.apply_to(self)                   # EN-Modus: Beschriftungen, Knoepfe, Titel
            except Exception:
                pass
            self.update_idletasks()
            self.minsize(max(840, self.winfo_reqwidth()), 680)

        def do_import(self):
            import gh_import
            a = self.app
            if not a.PATCH_DIR or not os.path.isdir(a.PATCH_DIR):
                return messagebox.showerror("Import", "Kein Patch-Ordner geladen.", parent=self)
            src = filedialog.askopenfilename(parent=self, title="Cheat-Datei waehlen",
                                             filetypes=[("Cheat-Dateien", "*.json *.shn *.mc4"),
                                                        ("JSON", "*.json"), ("SHN", "*.shn"),
                                                        ("MC4", "*.mc4"), ("Alle", "*.*")])
            if not src:
                return
            try:
                base = simpledialog.askstring("Import", "Offset-Basis der Importdatei (Hex)",
                                              initialvalue="0x400000", parent=self)
                if base is None:
                    return
                tb = int(base.strip(), 16)
                notes = []
                w, sk = gh_import.import_into(a.PATCH_DIR, src, a.IMAGE_BASE, tb, notes=notes)
            except Exception as e:
                return self._say(f"Import-FEHLER: {e}", "err")
            for n in notes:
                self._say(f"   {n}", "warn")
            self._say(f"Import: {len(w)} Patch(es) geschrieben, {len(sk)} uebersprungen (existieren schon)", "ok")
            for n in sk:
                self._say(f"   uebersprungen: {n}", "warn")
            a.load_patches()

        def save_reappatch(self):
            """Die markierten Patches als .ReapPatch-Dateien (Reaper-Format) in einen Ordner schreiben - ohne Verbindung."""
            import reappatch_fmt
            sel = self.lb.curselection() or range(len(self.items))
            chosen = [self.items[i][1] for i in sel]
            if not chosen:
                return self._say("Keine Patches vorhanden.", "err")
            dest = filedialog.askdirectory(parent=self, title="Ordner fuer die .ReapPatch-Dateien",
                                           initialdir=self.app.PATCH_DIR or None)
            if not dest:
                return
            written, failed = reappatch_fmt.export_patches(chosen, dest)
            self._say(f"ReapPatch: {len(written)} Datei(en) nach {dest} geschrieben", "ok")
            for name, err in failed:
                self._say(f"   uebersprungen: {name}: {err}", "warn")

        def detect_game(self):
            """Titel-ID, Name und Version des Vordergrund-Spiels von der Konsole holen."""
            import ps5_more
            cl = self.app.backend.client
            if cl is None:
                return self._say("Nicht verbunden.", "err")

            def work():
                try:
                    res = ps5_more.foreground_app(cl)
                except Exception as e:
                    self.q.put(("log", (f"Spiel-Erkennung fehlgeschlagen: {e}", "err")))
                    return
                self.q.put(("game", res))
            threading.Thread(target=work, daemon=True).start()

        def _got_game(self, res):
            pid, tid, name, ver = res
            if not pid or not tid:
                return self._say("Kein Spiel im Vordergrund erkannt.", "warn")
            self.v_id.set(tid)
            if ver:
                self.v_ver.set(ver)
            if name and not self.v_game.get().strip():
                self.v_game.set(name)
            self._say(f"Erkannt: {tid}  \"{name}\"  Version {ver or '?'}", "ok")

        # -- Release-Karte -----------------------------------------------
        def pick_art(self):
            f = filedialog.askopenfilename(parent=self, title="Cover wählen",
                                           filetypes=[("Bilder", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Alle", "*.*")])
            if f:
                self.v_art.set(f)

        def _card_opts(self):
            """Einstellungen der Release-Karte aus dem Dialog (None = keine Karte)."""
            self.app.cfg["release_card"] = bool(self.v_card.get())
            if not self.v_card.get():
                return None
            a = self.app
            accent = self.v_accent.get().strip()
            if accent and not re.fullmatch(r"#?[0-9A-Fa-f]{6}", accent):
                self._say(f"Farbe '{accent}' ist kein Hex-Wert wie #00ffc8 - die Farbe kommt aus dem Cover.", "warn")
                accent = ""
            a.cfg["release_card"] = True
            a.cfg["release_card_accent"] = accent
            dirs = [a.cfg.get("library_dir") or "", getattr(a, "PATCH_DIR", "") or ""]
            return {"art": self.v_art.get().strip(), "accent": ("#" + accent.lstrip("#")) if accent else None,
                    "lang": getattr(getattr(a, "tr", None), "lang", "en"), "dirs": dirs}

        def card_only(self):
            """Nur die Karte - ohne Konsole, mit den Namen der markierten Patches."""
            import release_card
            sel = self.lb.curselection() or range(len(self.items))
            mods = [{"name": _patch_name(self.items[i][1])} for i in sel]
            if not mods:
                return self._say("Keine Patches vorhanden.", "err")
            tid = self.v_id.get().strip().upper()
            try:
                credits = _gui_credits(self.v_cred.get())
            except ValueError as error:
                return self._say(f"FEHLER: {error}", "err")
            if credits is None:
                credits = list(dict.fromkeys(self.items[i][1].author for i in sel if self.items[i][1].author))
            doc = {"mods": mods, "name": self.v_game.get().strip(), "id": tid,
                   "version": self.v_ver.get().strip(), "credits": credits}
            path = filedialog.asksaveasfilename(
                parent=self, title="Release-Karte speichern", defaultextension=".png",
                initialfile=release_card.card_path_for(shnext_fmt.suggested_filename(
                    doc["name"], tid or "CUSAxxxxx", doc["version"] or "01.00", credits)),
                filetypes=[("PNG", "*.png")])
            if not path:
                return
            opts = self._card_opts() or {"art": self.v_art.get().strip(), "accent": None,
                                         "lang": getattr(getattr(self.app, "tr", None), "lang", "en"),
                                         "dirs": [self.app.cfg.get("library_dir") or "", self.app.PATCH_DIR or ""]}
            self._say("--- Release-Karte ---")
            out, msg = release_card.card_for_export(doc, path, opts["dirs"], opts["art"], "", opts["accent"],
                                                    opts["lang"], out_path=path)
            self._say(f"Release-Karte: {out}" if out else msg, "ok" if out else "err")
            if out:
                self._say(msg)

        # -- Hilfen ------------------------------------------------------
        def _say(self, msg, tag=None):
            try:
                import tools_i18n
                msg = tools_i18n.translate(msg)
            except Exception:
                pass
            self.out.insert("end", msg + "\n", tag or ())
            self.out.see("end")

        def _poll(self):
            try:
                while True:
                    kind, payload = self.q.get_nowait()
                    if kind == "log":
                        self._say(*payload)
                    elif kind == "game":
                        self._got_game(payload)
                    elif kind == "done":
                        self.btn.configure(state="normal")
            except queue.Empty:
                pass
            try:
                if self.winfo_exists():
                    self.after(100, self._poll)
            except Exception:
                pass

        def start(self):
            a = self.app
            sel = [self.items[i][1] for i in self.lb.curselection()]
            if not sel:
                messagebox.showerror("Export", "Keine Patches ausgewaehlt.", parent=self)
                return
            source = getattr(self, "source_metadata", {})
            metadata = {}
            for key, variable in (("Game", self.v_game), ("Cusa", self.v_id), ("Version", self.v_ver),
                                  ("ProcessName", self.v_proc), ("Comment", self.v_comment),
                                  ("label", self.v_label), ("Cover", self.v_cover)):
                text = variable.get()
                edited = text or None if key in ("Comment", "label", "Cover") else text
                metadata[key] = source[key] if key in source and text == (source[key] or "") else edited
            game, tid, ver, proc = (metadata[key] for key in ("Game", "Cusa", "Version", "ProcessName"))
            comment, label, cover = (metadata[key] for key in ("Comment", "label", "Cover"))
            sel = copy.deepcopy(sel)
            try:
                creds = _gui_credits(self.v_cred.get())
                _require_metadata(game, tid, ver, proc, source)
                profile = shnext_fmt.build_profile(sel, game, tid, ver, proc, creds,
                                                   comment=comment, label=label, cover=cover, image_base=a.IMAGE_BASE)
            except Exception as error:
                return self._say(f"FEHLER: {error}", "err")
            path = filedialog.asksaveasfilename(
                parent=self, title="SHNEXT-Trainer speichern", defaultextension=".ShnExt",
                initialfile=shnext_fmt.suggested_filename(game, tid, ver, profile["Modder"]),
                filetypes=[("Reaper v1 SHNEXT", "*.ShnExt")])
            if not path:
                return
            # Freeze authored data before the worker runs; live patch state is never exported.
            args = (sel, a.IMAGE_BASE, path, game, tid, ver, proc, creds, comment, label, self._card_opts(), cover)
            try:
                import projects
                projects.save_config(a.cfg)
            except Exception:
                pass
            self.btn.configure(state="disabled")
            self._say(f"--- Export von {len(sel)} Patch(es) ---")
            threading.Thread(target=self._work, args=args, daemon=True).start()

        def _work(self, sel, image_base, path, game, tid, ver, proc, creds, comment=None, label=None, card=None, cover=None):
            try:
                profile = shnext_fmt.export(sel, path, game, tid, ver, proc, creds,
                                            comment=comment, label=label, cover=cover, image_base=image_base)
                count = len(profile["patchEntries"])
                self.q.put(("log", (f"SHNEXT: {count} Patch(es) -> {path}", "ok")))
                if card is not None:
                    try:
                        import release_card
                        out, msg = release_card.card_for_export(
                            shnext_fmt.card_document(profile), path, card["dirs"], card["art"], "", card["accent"],
                            card["lang"], fmt="shnext")
                        self.q.put(("log", (f"Release-Karte: {out}" if out else msg, "ok" if out else "warn")))
                        if out:
                            self.q.put(("log", (msg, None)))
                    except Exception as error:
                        self.q.put(("log", (f"Release-Karte nicht erstellt: {error}", "warn")))
            except Exception as e:
                self.q.put(("log", (f"FEHLER: {e}", "err")))
            finally:
                self.q.put(("done", None))

    return ExportDialog


def ExportDialog(app):
    return _gui_dialog()(app)


def _collect_files(paths, destination=None):
    """Preserve input order; never silently omit a missing explicit input."""
    from cave_trainer import SPEC_FILE
    destination = os.path.normcase(os.path.realpath(destination)) if destination else None
    out = []
    for path in paths:
        if os.path.isfile(path) and path.lower().endswith(".projreap"):
            import projects
            found, patch_dir = projects.has_patches(os.path.dirname(os.path.abspath(path)))
            if not found:
                raise ValueError(f"Project contains no patch files: {path}")
            out.extend(_collect_files([patch_dir], destination))
        elif os.path.isdir(path):
            for directory, folders, files in os.walk(path):
                folders.sort()
                for name in sorted(files):
                    candidate = os.path.join(directory, name)
                    if (not is_patch_file(name) or name.lower() == SPEC_FILE.lower()
                            or os.path.normcase(os.path.realpath(candidate)) == destination):
                        continue
                    if name.lower().endswith(".shnext") and read_shnext_container(candidate) is not None:
                        continue
                    out.append(candidate)
        elif os.path.isfile(path):
            out.append(path)
        else:
            raise ValueError(f"Input does not exist: {path}")
    return list(dict.fromkeys(os.path.abspath(path) for path in out))


def _source_metadata(paths, patches):
    from pathlib import Path
    metadata = [rp.trainer_metadata for rp in patches if getattr(rp, "trainer_metadata", None)]
    projects = set()
    for value in paths:
        path = Path(value)
        if path.is_file() and path.suffix.lower() == ".projreap":
            projects.add(path)
        elif path.is_dir():
            projects.update(p for p in path.iterdir() if p.is_file() and p.suffix.lower() == ".projreap")
    for path in sorted(projects):
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        metadata.append({target: doc[key] for key, target in
                         (("game", "Game"), ("cusa", "Cusa"), ("version", "Version"),
                          ("processName", "ProcessName"), ("comment", "Comment"),
                          ("coverPath", "Cover"), ("label", "label"), ("credits", "Modder")) if key in doc})
    result = {}
    for key in shnext_fmt._ROOT_KEYS:
        values = [doc[key] for doc in metadata if key in doc]
        if values and all(value == values[0] for value in values):
            result[key] = values[0]
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline original Reaper v1 SHNEXT export")
    ap.add_argument("patches", nargs="+", help="Patch files or folders")
    ap.add_argument("--process", default=None)
    ap.add_argument("--id", default=None, help="Exact game title ID")
    ap.add_argument("--version", default=None, help="Exact game version")
    ap.add_argument("--game", default=None)
    credits_group = ap.add_mutually_exclusive_group()
    credits_group.add_argument("--credits", default=None, help="Comma-separated authors; defaults to exported patch authors")
    credits_group.add_argument("--credits-json", default=None, help="Lossless JSON array of author strings")
    ap.add_argument("--comment", default=None)
    ap.add_argument("--label", default=None)
    ap.add_argument("--cover", default=None, help="Legacy trainer cover reference; separate from card artwork")
    ap.add_argument("--dictionary", action="append", default=[], help="Original .dico JSON file (repeatable)")
    ap.add_argument("--image-base", default="0x400000", help="Authored patch image base")
    ap.add_argument("--out", help="Destination .ShnExt file")
    ap.add_argument("--card", action="store_true", help="Also create a release card PNG")
    ap.add_argument("--art", default="", help="Release-card artwork; not embedded in trainer metadata")
    ap.add_argument("--accent", default="", help="Release-card colour, e.g. #00ffc8")
    ap.add_argument("--lang", choices=("de", "en"), default="en", help="Release-card language")
    a = ap.parse_args(argv)
    try:
        files = _collect_files(a.patches, a.out)
        patches = [patch for path in files for patch in ReapPatch.load_many(path)]
        if not patches:
            raise ValueError("No patch files found")
        source = _source_metadata(a.patches, patches)
        inherited = {}
        for argument, key in (("game", "Game"), ("id", "Cusa"), ("version", "Version"),
                              ("process", "ProcessName"), ("comment", "Comment"),
                              ("label", "label"), ("cover", "Cover")):
            if getattr(a, argument) is None:
                setattr(a, argument, source.get(key))
                if key in source:
                    inherited[key] = source[key]
        if a.process is None and "ProcessName" not in inherited:
            a.process = "eboot.bin"
        _require_metadata(a.game, a.id, a.version, a.process, inherited)
        creds = source.get("Modder") if a.credits is None else [c.strip() for c in a.credits.split(",") if c.strip()]
        if a.credits_json is not None:
            creds = _json_credits(a.credits_json)
        metadata = dict(comment=a.comment, label=a.label, cover=a.cover, dictionaries=a.dictionary,
                        image_base=int(a.image_base, 0))
        profile = shnext_fmt.build_profile(patches, a.game, a.id, a.version, a.process, creds, **metadata)
        out = a.out or shnext_fmt.suggested_filename(a.game, a.id, a.version, profile["Modder"])
        profile = shnext_fmt.export(patches, out, a.game, a.id, a.version, a.process, creds, **metadata)
    except Exception as error:
        print(f"Export failed: {error}", file=sys.stderr)
        return 1
    print(f"SHNEXT: {len(profile['patchEntries'])} patches -> {out}")
    if a.card:
        try:
            import release_card
            card, message = release_card.card_for_export(
                shnext_fmt.card_document(profile), out, [os.getcwd()] + [os.path.dirname(f) for f in files],
                a.art, "", a.accent or None, a.lang, fmt="shnext")
            print(f"Release card: {card}" if card else message)
        except Exception as error:
            print(f"Release card not created: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
