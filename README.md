# Worship Song Selector

## Desktop setlist builder

The CustomTkinter desktop app loads the default `SongList.csv` (or an `.xlsx`/`.csv`
chosen with **Load Spreadsheet...**), lets you map required Song, Last Date, and
Note columns, and builds/export a Sunday setlist. The existing command-line
selector remains available with `python SongSelector.py`.

Install the desktop dependencies and launch the app:

```powershell
python -m pip install -r requirements.txt
python SongSelectorGUI.py
```

The GUI defaults to the existing selector's six-week cooldown (42 days), category
tags from the Note column, and ten-song maximum. Note categories are used for
the Category filter, new-song assignments, and setlist exports; there is no
separate Category column mapping. Column choices are saved locally in
`column_mapping.json`.

The date dropdown offers the next 12 Sundays. Key and BPM are not displayed or
included in setlist exports.
The Song Library and setlist rows show the last-played date rather than elapsed
days.
**Copy Setlist** copies only song titles, one per line.

Use **Add New Song...** to add a song name and choose an existing category. The
app asks for confirmation before writing the new row directly to the loaded
spreadsheet; its last-played date is left blank.

Use **Swap All (keep pins)** to regenerate every unpinned setlist slot while
keeping its category; pinned slots remain unchanged and cooldown mode still
applies.

Optional standalone packaging can be done with PyInstaller:

```powershell
python -m pip install pyinstaller
pyinstaller --onefile --windowed SongSelectorGUI.py
```
