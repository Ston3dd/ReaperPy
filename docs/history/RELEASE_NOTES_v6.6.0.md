# ReaperPy 6.6.0

**Original Reaper v1 support: open, edit, run and export `.ShnExt` trainers and native Reaper projects - contributed by Pharaoh2k.**

Huge thanks to **Pharaoh2k** for this release ([#1](https://github.com/Ston3dd/ReaperPy/pull/1))!

### Important - please read before updating
- **GoldHEN / etaHEN export is gone.** ReaperPy no longer writes `.json`, `.shn` or `.mc4` cheat files. The **GOLDHEN-JSON** button is now **SHNEXT EXPORT**. Importing `.json`, `.shn` and `.mc4` still works. If you need to export those formats, stay on 6.5.0.
- `export_goldhen.py` was replaced by `export_shnext.py`.
- The safety checks of ReaperPy cave / item trainers cannot be stored in SHNEXT v1; those projects need ReaperPy for their guards.
- Switch active patches off before updating.

### Added (original Reaper v1 trainers)
- **SHNEXT EXPORT:** export your patches as an original Reaper v1 trainer (`.ShnExt`). Works offline; signatures are not checked against the running game. Fields for title ID, version, process, game name, credits, label, comment and cover reference. Command line: `python export_shnext.py`.
- **Open original trainers:** every entry of a multi-patch `.ShnExt` shows up as its own card.
- **Variable controls on the cards:** switches, value inputs and dictionary drop-downs with **Set** and **Read**; reader values refresh automatically.
- **Master patches** a patch depends on are activated automatically; a master cannot be switched off while a dependent patch is still on.

### Added (project editor)
- New **PROJECT** menu: New project, Open project, Open trainer, Edit project, Save trainer as project.
- Editor for native Reaper projects (`.ProjReap`): project data, patches, variables and dictionaries. **Edit patch** is also in the right-click menu of a card.

### Changed
- **Recovery journal** instead of `applied.json`: the state of active patches is stored per console target and process, so it can be verified and restored after a restart or an interrupted write. Old `applied.json` files are imported.
- Switch active patches off before you change the project, reload patch definitions or change the target process.
- The target process is taken from the project (`eboot.bin` if none is set).
- **Code caves are no longer shrunk:** ReaperPy now needs a free block of the full requested size (or allocates new memory) instead of falling back to smaller blocks.
- **.ReapPatch export** keeps native definitions unchanged, copies the dictionaries they use and never overwrites existing files.
- Release cards are created by the SHNEXT export and are tagged **REAPER V1 SHNEXT**.

### Tests and docs
- Tests, how-to guides and README aligned with the SHNEXT export; tests of the removed GoldHEN export were deleted.
