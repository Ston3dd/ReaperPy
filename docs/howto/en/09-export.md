# Export for the Reaper v1 client

You can take your cheats out of ReaperPy and use them as an original Reaper v1 trainer. The export works offline.

## Formats
- `.ShnExt` - the export format of the original Reaper v1 trainer.
- `.json`, `.shn` and `.mc4` cheat files can still be **imported** into patches.

## Export
1. Open your project in the main window and switch on what you want to export.
2. Press **SHNEXT EXPORT**.
3. Use **TITLE ID/VERSION FROM GAME** so both values come from the running game.

The title ID and the version must match the game. When you import `.json`, `.shn` or `.mc4` files, mods in sections other than 0 are skipped, not imported half.

## Release card: the picture for your release
On request, the export also creates a **release card** (PNG, 1920×1080) next to the cheat file: game name, title ID, version, all cheats with Roman numerals and the count in the seal. The checkbox **Also create a release card (PNG)** is in the export dialog and is on by default.
- **Cover:** Leave the field empty and ReaperPy looks in your library for `TITLEID.png` or `TITLEID_icon0.jpg`. **CHOOSE ...** lets you pick your own image. Without a cover the card draws a portal in the game's colour.
- **Colour:** Leave it empty and the colour is taken from the cover. Or enter a hex value like `ff5d38`.
- **Author:** The credits from the export appear at the bottom left.
- **CARD ONLY ...** makes the card without a console, using the names of the selected patches.

On the command line: `python export_shnext.py ... --card` (optionally `--art`, `--accent`, `--lang`).

## Put it on the console
Load the `.ShnExt` file in your Reaper v1 client, then start the game.

## Item trainers
An item trainer is exported as several switches. Switch them on in this order:
1. `00a BASIS 1 - Cave`
2. `00b BASIS 2 - Haken`
3. then the items

(The two switches are named like this in the file; *Haken* is German for hook.)

Good to know:
- The files only fit **this game version**. Export again after a game update.
- The item numbers (FNames) come from the game session. If they change between game starts, the trainer only works until the next restart: restart the game once and test it again.
- BASE and the tool's own hook (**ITEMS → GIVE NOW**) exclude each other: switch BASE off before you use GIVE NOW.

> **Warning:** Exported cave trainers have been tested on a processor, not on every game. Save first and try one switch at a time.

If a cheat does not show up in the menu, see [Troubleshooting](howto:troubleshooting).
