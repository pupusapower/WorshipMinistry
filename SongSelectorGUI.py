"""CustomTkinter desktop application for building a Sunday worship setlist."""

from __future__ import annotations

import random
import re
import threading
import queue
import zipfile
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable

import customtkinter as ctk
import pandas as pd

from selector import (
    DEFAULT_COOLDOWN_DAYS,
    MAX_SONGS,
    ColumnMapping,
    SheetLoad,
    Song,
    append_song_to_spreadsheet,
    detect_column_mapping,
    eligible_songs,
    export_setlist_csv,
    format_last_played_date,
    format_setlist,
    load_column_mapping,
    normalize_spreadsheet,
    parse_categories,
    read_spreadsheet,
    sample_by_category,
    save_column_mapping,
    song_from_row,
    swap_all_songs,
    update_spreadsheet_copy,
    upcoming_sundays,
)

ROOT = Path(__file__).resolve().parent
MAPPING_PATH = ROOT / "column_mapping.json"
DEFAULT_SHEET = ROOT / "SongList.csv"


class SetlistApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        self.title("Worship Setlist Builder")
        self.geometry("1250x820")
        self.minsize(1000, 650)

        self.source_path: Path | None = DEFAULT_SHEET if DEFAULT_SHEET.exists() else None
        self.pending_path: Path | None = None
        self.mapping = self._load_mapping()
        self.source_frame: pd.DataFrame | None = None
        self.loaded: SheetLoad | None = None
        self.songs: list[Song] = []
        self.pinned: set[int] = set()
        self.worker_results: queue.Queue[
            tuple[
                Callable[[object], None],
                object,
                Exception | None,
                Callable[[Exception], None] | None,
            ]
        ] = queue.Queue()
        self.sunday_choices = upcoming_sundays(date.today(), count=12)
        self.sunday_choice_by_label = {
            self._format_sunday(choice): choice for choice in self.sunday_choices
        }
        self.sunday = self.sunday_choices[0]
        self.category_filter = "All"
        self.search_text = ""

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self._build_topbar()
        self._build_workspace()
        self._build_footer()
        self._set_active_filename()
        self._refresh_library()
        self._refresh_setlist()
        self.after(75, self._poll_workers)
        if self.source_path:
            self.load_spreadsheet(str(self.source_path))

    def _load_mapping(self) -> ColumnMapping:
        try:
            return load_column_mapping(MAPPING_PATH)
        except (OSError, ValueError, TypeError) as error:
            self.after(
                100,
                lambda error=error: self._set_status(
                    f"Could not read column_mapping.json: {error}"
                ),
            )
            return ColumnMapping()

    def _build_topbar(self) -> None:
        top = ctk.CTkFrame(self, corner_radius=0)
        top.grid(row=0, column=0, sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        self.filename_button = ctk.CTkButton(
            top, text="Load Spreadsheet...", command=self._choose_spreadsheet
        )
        self.filename_button.grid(row=0, column=0, padx=(14, 6), pady=12, sticky="w")
        self.map_button = ctk.CTkButton(
            top, text="Map Columns...", command=self._open_mapping_dialog
        )
        self.map_button.grid(row=0, column=1, padx=6, pady=12)
        ctk.CTkLabel(top, text="Appearance").grid(row=0, column=2, padx=(14, 4))
        self.appearance = ctk.CTkOptionMenu(
            top, values=["Light", "Dark"], command=ctk.set_appearance_mode, width=100
        )
        self.appearance.set("Dark")
        self.appearance.grid(row=0, column=3, padx=6, pady=12)
        ctk.CTkLabel(top, text="Setlist Sunday").grid(row=0, column=4, padx=(12, 4))
        self.sunday_menu = ctk.CTkOptionMenu(
            top,
            values=list(self.sunday_choice_by_label),
            command=self._on_sunday_change,
            width=160,
        )
        self.sunday_menu.set(self._format_sunday(self.sunday))
        self.sunday_menu.grid(row=0, column=5, padx=4, pady=12)
        self.generate_button = ctk.CTkButton(
            top, text="Generate Setlist", command=self._open_generate_dialog,
            font=ctk.CTkFont(weight="bold"),
        )
        self.generate_button.grid(row=0, column=6, padx=(6, 14), pady=12)

    def _build_workspace(self) -> None:
        workspace = ctk.CTkFrame(self, fg_color="transparent")
        workspace.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        workspace.grid_columnconfigure(0, weight=4)
        workspace.grid_columnconfigure(1, weight=5)
        workspace.grid_rowconfigure(0, weight=1)
        self.library_panel = ctk.CTkFrame(workspace)
        self.library_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.library_panel.grid_columnconfigure(0, weight=1)
        self.library_panel.grid_rowconfigure(5, weight=1)
        library_header = ctk.CTkFrame(self.library_panel, fg_color="transparent")
        library_header.grid(row=0, column=0, padx=12, pady=(12, 6), sticky="ew")
        library_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            library_header, text="Song Library", font=ctk.CTkFont(size=18, weight="bold")
        ).grid(row=0, column=0, sticky="w")
        self.add_song_button = ctk.CTkButton(
            library_header, text="Add New Song...", width=130,
            command=self._open_add_song_dialog,
        )
        self.add_song_button.grid(row=0, column=1, padx=(8, 0), sticky="e")
        self.validation_label = ctk.CTkLabel(
            self.library_panel, text="", anchor="w", justify="left",
            text_color=("#b91c1c", "#fca5a5"), wraplength=480,
        )
        self.validation_label.grid(row=1, column=0, padx=12, pady=2, sticky="ew")
        self.search_entry = ctk.CTkEntry(
            self.library_panel, placeholder_text="Search title or tag..."
        )
        self.search_entry.grid(row=2, column=0, padx=12, pady=5, sticky="ew")
        self.search_entry.bind("<KeyRelease>", self._on_search)
        filter_row = ctk.CTkFrame(self.library_panel, fg_color="transparent")
        filter_row.grid(row=3, column=0, padx=12, pady=5, sticky="ew")
        filter_row.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(filter_row, text="Category").grid(row=0, column=0, padx=2, sticky="w")
        self.category_menu = ctk.CTkOptionMenu(
            filter_row, values=["All"], command=self._on_category_filter
        )
        self.category_menu.set("All")
        self.category_menu.grid(row=1, column=0, sticky="ew")
        cooldown = ctk.CTkFrame(self.library_panel, fg_color="transparent")
        cooldown.grid(row=4, column=0, padx=12, pady=6, sticky="ew")
        ctk.CTkLabel(cooldown, text="Cooldown days").grid(row=0, column=0, sticky="w")
        self.cooldown_entry = ctk.CTkEntry(cooldown, width=64)
        self.cooldown_entry.insert(0, str(DEFAULT_COOLDOWN_DAYS))
        self.cooldown_entry.grid(row=0, column=1, padx=(5, 12))
        self.cooldown_entry.bind("<Return>", lambda _event: self._refresh_library())
        ctk.CTkLabel(cooldown, text="Mode").grid(row=0, column=2, padx=(0, 5))
        self.cooldown_mode = ctk.CTkOptionMenu(
            cooldown, values=["Hard block", "Warning only"], command=lambda _value: self._refresh_library()
        )
        self.cooldown_mode.set("Hard block")
        self.cooldown_mode.grid(row=0, column=3, sticky="e")
        cooldown.grid_columnconfigure(4, weight=1)
        self.library_list = ctk.CTkScrollableFrame(self.library_panel)
        self.library_list.grid(row=5, column=0, padx=8, pady=(4, 10), sticky="nsew")
        self.library_list.grid_columnconfigure(0, weight=1)

        self.setlist_panel = ctk.CTkFrame(workspace)
        self.setlist_panel.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.setlist_panel.grid_columnconfigure(0, weight=1)
        self.setlist_panel.grid_rowconfigure(2, weight=1)
        setlist_header = ctk.CTkFrame(self.setlist_panel, fg_color="transparent")
        setlist_header.grid(row=0, column=0, padx=12, pady=(12, 6), sticky="ew")
        setlist_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            setlist_header, text="Sunday Setlist Builder",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.swap_all_button = ctk.CTkButton(
            setlist_header, text="Swap All (keep pins)", width=150,
            command=self._swap_all_songs,
        )
        self.swap_all_button.grid(row=0, column=1, padx=(8, 0), sticky="e")
        self.warning_label = ctk.CTkLabel(
            self.setlist_panel, text="", anchor="w", justify="left",
            text_color=("#9a3412", "#fdba74"),
        )
        self.warning_label.grid(row=1, column=0, padx=12, pady=4, sticky="ew")
        self.setlist_list = ctk.CTkScrollableFrame(self.setlist_panel)
        self.setlist_list.grid(row=2, column=0, padx=8, pady=(2, 10), sticky="nsew")
        self.setlist_list.grid_columnconfigure(0, weight=1)

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, corner_radius=0)
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_columnconfigure(0, weight=1)
        self.status_label = ctk.CTkLabel(footer, text="Ready", anchor="w")
        self.status_label.grid(row=0, column=0, padx=14, pady=10, sticky="ew")
        ctk.CTkButton(footer, text="Copy Setlist", command=self._copy_setlist).grid(
            row=0, column=1, padx=5, pady=8
        )
        ctk.CTkButton(footer, text="Export CSV...", command=self._export_csv).grid(
            row=0, column=2, padx=5, pady=8
        )
        ctk.CTkButton(
            footer, text="Save Updated Sheet Copy...", command=self._save_updated_copy
        ).grid(row=0, column=3, padx=(5, 12), pady=8)

    def _set_status(self, message: str) -> None:
        self.status_label.configure(text=message)

    def _set_active_filename(self) -> None:
        name = self.source_path.name if self.source_path else "Load Spreadsheet..."
        self.filename_button.configure(text=name)

    @staticmethod
    def _format_sunday(value: date) -> str:
        return f"{value.strftime('%a, %b')} {value.day}, {value.year}"

    def _on_sunday_change(self, label: str) -> None:
        self.sunday = self.sunday_choice_by_label[label]
        self._refresh_library()
        self._refresh_setlist()
        self._set_status(f"Setlist date set to {label}.")

    def _run_worker(
        self,
        work: Callable[[], object],
        on_success: Callable[[object], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self._set_status("Working...")

        def run() -> None:
            try:
                result = work()
            except (
                OSError, ValueError, TypeError, KeyError, ImportError,
                pd.errors.ParserError, zipfile.BadZipFile,
            ) as error:
                self.worker_results.put((on_success, None, error, on_error))
                return
            self.worker_results.put((on_success, result, None, on_error))

        threading.Thread(target=run, daemon=True).start()

    def _poll_workers(self) -> None:
        while True:
            try:
                callback, result, error, on_error = self.worker_results.get_nowait()
            except queue.Empty:
                break
            if error is not None:
                self._set_status(f"Error: {error}")
                if on_error is not None:
                    on_error(error)
            else:
                callback(result)
        self.after(75, self._poll_workers)

    def _choose_spreadsheet(self) -> None:
        options: dict[str, object] = {
            "title": "Load song spreadsheet",
            "filetypes": [("Song spreadsheets", "*.xlsx *.csv"), ("Excel workbook", "*.xlsx"), ("CSV", "*.csv")],
        }
        if self.source_path and self.source_path.exists():
            options["initialdir"] = str(self.source_path.parent)
            options["initialfile"] = self.source_path.name
        else:
            options["initialdir"] = str(ROOT)
        path = filedialog.askopenfilename(**options)
        if path:
            self.load_spreadsheet(path)

    def load_spreadsheet(self, path: str) -> None:
        source = Path(path)
        self.pending_path = source
        self._set_status(f"Loading {source.name}...")
        self._run_worker(
            lambda: read_spreadsheet(source),
            lambda raw, expected=source: self._accept_source(raw, expected),
        )

    def _accept_source(self, raw: object, expected_path: Path) -> None:
        if self.pending_path != expected_path:
            return
        if not isinstance(raw, pd.DataFrame):
            self._set_status("Spreadsheet reader returned an unexpected result.")
            return
        self.source_path = expected_path
        self.pending_path = None
        self._set_active_filename()
        self.source_frame = raw
        self._apply_mapping()

    def _apply_mapping(self) -> None:
        if self.source_frame is None:
            return
        self.loaded = normalize_spreadsheet(self.source_frame, self.mapping)
        self._update_filters()
        self._refresh_library()
        self._refresh_setlist()
        warnings: list[str] = []
        if self.loaded.missing_columns:
            warnings.append("Missing required columns: " + ", ".join(self.loaded.missing_columns))
        if self.loaded.invalid_date_rows:
            warnings.append(
                f"Could not parse Last Date on spreadsheet row(s): "
                f"{', '.join(map(str, self.loaded.invalid_date_rows[:8]))}"
            )
        self.validation_label.configure(text="  •  ".join(warnings))
        self._set_status(" | ".join(warnings) if warnings else f"Loaded {len(self.loaded.frame)} songs")

    def _update_filters(self) -> None:
        if self.loaded is None:
            return
        frame = self.loaded.frame
        categories = parse_categories(frame)
        self.category_menu.configure(values=["All", *categories])
        if self.category_filter not in ["All", *categories]:
            self.category_filter = "All"
            self.category_menu.set("All")

    def _on_search(self, _event: object) -> None:
        self.search_text = self.search_entry.get().strip().lower()
        self._refresh_library()

    def _on_category_filter(self, value: str) -> None:
        self.category_filter = value
        self._refresh_library()

    def _cooldown_days(self) -> int:
        try:
            days = int(self.cooldown_entry.get())
        except ValueError as error:
            raise ValueError("Cooldown must be a whole number of days.") from error
        if days < 0:
            raise ValueError("Cooldown must be zero or greater.")
        return days

    def _on_cooldown_error(self, error: ValueError) -> None:
        self._set_status(str(error))

    def _cooldown_violation(self, song: Song) -> bool:
        if song.last_date is None:
            return song.date_invalid
        try:
            return (self.sunday - song.last_date).days < self._cooldown_days()
        except ValueError as error:
            self._on_cooldown_error(error)
            return False

    def _is_hard_blocked(self, song: Song) -> bool:
        return self.cooldown_mode.get() == "Hard block" and (
            self._cooldown_violation(song)
        )

    def _clear_frame(self, frame: ctk.CTkScrollableFrame) -> None:
        for child in frame.winfo_children():
            child.destroy()

    def _refresh_library(self) -> None:
        self._clear_frame(self.library_list)
        if self.loaded is None:
            ctk.CTkLabel(self.library_list, text="Load a spreadsheet to browse songs.").grid(
                row=0, column=0, padx=8, pady=12, sticky="w"
            )
            return
        try:
            self._cooldown_days()
        except ValueError as error:
            self._on_cooldown_error(error)
            return
        frame = self.loaded.frame
        visible = 0
        for _, row in frame.iterrows():
            song = song_from_row(row)
            haystack = f"{song.title} {song.note}".lower()
            if self.search_text and self.search_text not in haystack:
                continue
            category = song.categories[0] if song.categories else ""
            if self.category_filter != "All" and self.category_filter not in song.categories:
                continue
            blocked = self.cooldown_mode.get() == "Hard block" and self._cooldown_violation(song)
            row_frame = ctk.CTkFrame(self.library_list)
            row_frame.grid(row=visible, column=0, padx=3, pady=3, sticky="ew")
            row_frame.grid_columnconfigure(0, weight=1)
            color = ("#b91c1c", "#f87171") if self._cooldown_violation(song) else ("#15803d", "#4ade80")
            ctk.CTkLabel(
                row_frame, text=f"{song.title}\n{category or 'Uncategorized'} · "
                f"Last played: {format_last_played_date(song)}", anchor="w", justify="left",
            ).grid(row=0, column=0, padx=8, pady=6, sticky="ew")
            ctk.CTkLabel(row_frame, text="Cooldown" if self._cooldown_violation(song) else "Ready", text_color=color).grid(
                row=0, column=1, padx=4
            )
            ctk.CTkButton(
                row_frame, text="Pin to Slot", width=82,
                command=lambda selected=song: self._pin_song(selected),
                state="disabled" if blocked else "normal",
            ).grid(row=0, column=2, padx=3)
            ctk.CTkButton(
                row_frame, text="Add", width=48,
                command=lambda selected=song: self._add_song(selected),
                state="disabled" if blocked else "normal",
            ).grid(row=0, column=3, padx=(3, 7))
            visible += 1
        if not visible:
            ctk.CTkLabel(self.library_list, text="No songs match these filters.").grid(
                row=0, column=0, padx=8, pady=12, sticky="w"
            )

    def _add_song(self, song: Song) -> None:
        if self._is_hard_blocked(song):
            self._set_status(f"{song.title} is within the cooldown window.")
            return
        if len(self.songs) >= MAX_SONGS:
            self._set_status(f"The legacy selector limit is {MAX_SONGS} songs.")
            return
        self.songs.append(song)
        self.pinned.discard(len(self.songs) - 1)
        self._refresh_setlist()

    def _pin_song(self, song: Song) -> None:
        if self._is_hard_blocked(song):
            self._set_status(f"{song.title} is within the cooldown window.")
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title("Pin song to slot")
        dialog.transient(self)
        dialog.grab_set()
        ctk.CTkLabel(dialog, text=f"Place “{song.title}” in slot:").pack(padx=18, pady=(18, 8))
        options = [str(number) for number in range(1, min(len(self.songs) + 1, MAX_SONGS) + 1)]
        if len(self.songs) < MAX_SONGS:
            options.append("Append")
        selected = ctk.StringVar(value=options[-1])
        ctk.CTkOptionMenu(dialog, values=options, variable=selected).pack(padx=18, pady=8)

        def place() -> None:
            index = len(self.songs) if selected.get() == "Append" else int(selected.get()) - 1
            if index < len(self.songs):
                self.songs[index] = song
                self.pinned.discard(index)
                self.pinned.add(index)
            else:
                self.songs.append(song)
                self.pinned.add(index)
            self._refresh_setlist()
            dialog.destroy()

        ctk.CTkButton(dialog, text="Pin in Slot", command=place).pack(padx=18, pady=(8, 18))

    def _open_add_song_dialog(self) -> None:
        if self.source_path is None or self.loaded is None:
            self._set_status("Load a spreadsheet before adding a song.")
            return
        if self.loaded.missing_columns:
            self._set_status("Map all required columns before adding a song.")
            return
        categories = parse_categories(self.loaded.frame)
        if not categories:
            self._set_status("Add a category to the spreadsheet before creating a song.")
            return

        dialog = ctk.CTkToplevel(self)
        dialog.title("Add New Song")
        dialog.transient(self)
        dialog.grab_set()
        ctk.CTkLabel(
            dialog, text="Add a song to the loaded spreadsheet",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(padx=18, pady=(18, 10), anchor="w")
        ctk.CTkLabel(dialog, text="Song name").pack(padx=18, pady=(4, 2), anchor="w")
        title_entry = ctk.CTkEntry(dialog, width=340, placeholder_text="Song title")
        title_entry.pack(padx=18, pady=(0, 8), fill="x")
        ctk.CTkLabel(dialog, text="Existing category").pack(
            padx=18, pady=(4, 2), anchor="w"
        )
        category_choice = ctk.StringVar(value=categories[0])
        ctk.CTkOptionMenu(
            dialog, values=categories, variable=category_choice, width=340
        ).pack(padx=18, pady=(0, 12), fill="x")

        def add() -> None:
            title = title_entry.get().strip()
            category = category_choice.get()
            if not title:
                self._set_status("Enter a song name.")
                return
            source = self.source_path
            mapping = self.mapping
            if not messagebox.askyesno(
                "Add song to spreadsheet",
                f"Add “{title}” in category “{category}” directly to "
                f"{source.name}?",
                parent=dialog,
            ):
                return
            dialog.destroy()

            def added(result: object) -> None:
                if not isinstance(result, pd.DataFrame):
                    self._set_status("Spreadsheet writer returned an unexpected result.")
                    return
                self.source_frame = result
                self._apply_mapping()
                self._set_status(f"Added “{title}” to {source.name}.")

            self._run_worker(
                lambda: append_song_to_spreadsheet(
                    source, mapping, title, category
                ),
                added,
            )

        ctk.CTkButton(dialog, text="Add Song", command=add).pack(
            padx=18, pady=(2, 18), anchor="e"
        )

    def _open_mapping_dialog(self) -> None:
        if self.source_frame is None:
            messagebox.showinfo("Map columns", "Load a spreadsheet before mapping its columns.", parent=self)
            return
        headers = [str(column) for column in self.source_frame.columns]
        guessed = detect_column_mapping(headers)
        dialog = ctk.CTkToplevel(self)
        dialog.title("Map Spreadsheet Columns")
        dialog.geometry("440x470")
        dialog.transient(self)
        dialog.grab_set()
        ctk.CTkLabel(
            dialog, text="Choose the source column for each field.",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(padx=16, pady=(16, 8), anchor="w")
        choices = ["(Not mapped)", *headers]
        fields = (
            ("Song (required)", "song", guessed.song),
            ("Last Date (required)", "last_date", guessed.last_date),
            ("Note (required)", "note", guessed.note),
        )
        variables: dict[str, ctk.StringVar] = {}
        scroll = ctk.CTkScrollableFrame(dialog, height=320)
        scroll.pack(fill="both", expand=True, padx=14, pady=8)
        for label, field, guess in fields:
            ctk.CTkLabel(scroll, text=label).pack(anchor="w", padx=6, pady=(8, 2))
            default = getattr(self.mapping, field) or guess
            if default not in choices:
                default = "(Not mapped)"
            variable = ctk.StringVar(value=default)
            variables[field] = variable
            ctk.CTkOptionMenu(scroll, values=choices, variable=variable).pack(
                fill="x", padx=6, pady=(0, 4)
            )
        ctk.CTkLabel(
            dialog, text="Song, Last Date, and Note must be mapped.",
            text_color=("#b91c1c", "#fca5a5"),
        ).pack(padx=16, pady=4, anchor="w")

        def save() -> None:
            self.mapping = ColumnMapping(
                **{
                    key: "" if variable.get() == "(Not mapped)" else variable.get()
                    for key, variable in variables.items()
                }
            )
            try:
                save_column_mapping(MAPPING_PATH, self.mapping)
            except OSError as error:
                self._set_status(f"Could not save column mapping: {error}")
                return
            self._apply_mapping()
            dialog.destroy()

        ctk.CTkButton(dialog, text="Save Mapping", command=save).pack(padx=16, pady=(4, 14))

    def _open_generate_dialog(self) -> None:
        if self.loaded is None:
            self._set_status("Load a spreadsheet first.")
            return
        if self.loaded.missing_columns:
            self._set_status("Map all required columns before generating.")
            return
        try:
            days = self._cooldown_days()
            source = self.loaded.frame
            candidates = (
                eligible_songs(source, self.sunday, days)
                if self.cooldown_mode.get() == "Hard block"
                else source
            )
        except ValueError as error:
            self._set_status(str(error))
            return
        fixed_songs = tuple(
            song for index, song in enumerate(self.songs) if index in self.pinned
        )
        available_slots = MAX_SONGS - len(fixed_songs)
        if available_slots <= 0:
            self._set_status(f"All {MAX_SONGS} slots are already pinned.")
            return
        reserved_titles = {song.title for song in fixed_songs}
        candidates = candidates.loc[~candidates["Song"].isin(reserved_titles)]
        categories = parse_categories(source)
        if not categories:
            self._set_status("No song categories were found in the Note column.")
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title("Choose Song Categories")
        dialog.geometry("460x560")
        dialog.transient(self)
        dialog.grab_set()
        ctk.CTkLabel(
            dialog,
            text=f"Choose up to {available_slots} songs by category.\n"
            f"{'Cooldown is a warning only.' if self.cooldown_mode.get() == 'Warning only' else f'Only songs played at least {days} days ago are available.'}",
            justify="left",
        ).pack(anchor="w", padx=16, pady=(16, 8))
        scroller = ctk.CTkScrollableFrame(dialog)
        scroller.pack(fill="both", expand=True, padx=12, pady=8)
        entries: dict[str, ctk.CTkEntry] = {}
        for category in categories:
            count = int(candidates["Note"].fillna("").astype(str).str.contains(
                category, case=False
            ).sum())
            line = ctk.CTkFrame(scroller)
            line.pack(fill="x", padx=4, pady=3)
            line.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(line, text=f"{category}  ({count} eligible)").grid(
                row=0, column=0, padx=8, pady=5, sticky="w"
            )
            entry = ctk.CTkEntry(line, width=64)
            entry.insert(0, "0")
            entry.grid(row=0, column=1, padx=8)
            entries[category] = entry

        def generate() -> None:
            counts: dict[str, int] = {}
            try:
                total = 0
                for category, entry in entries.items():
                    count = int(entry.get())
                    if count < 0:
                        raise ValueError("Category counts cannot be negative.")
                    counts[category] = count
                    total += count
                if total < 1:
                    raise ValueError("Choose at least one song.")
                if total > available_slots:
                    raise ValueError(f"Choose no more than {available_slots} songs.")
            except ValueError as error:
                self._set_status(str(error))
                return
            dialog.destroy()

            def work() -> pd.DataFrame:
                return sample_by_category(candidates, counts)

            def complete(result: object) -> None:
                sampled = result
                assert isinstance(sampled, pd.DataFrame)
                self.songs = list(fixed_songs) + [
                    song_from_row(row) for _, row in sampled.iterrows()
                ]
                self.pinned = set(range(len(fixed_songs)))
                self._refresh_setlist()
                self._set_status(f"Generated {len(self.songs)} songs.")

            self._run_worker(work, complete)

        ctk.CTkButton(dialog, text="Generate", command=generate).pack(padx=14, pady=(4, 14))

    def _refresh_setlist(self) -> None:
        self._clear_frame(self.setlist_list)
        warnings: list[str] = []
        seen: set[str] = set()
        try:
            days = self._cooldown_days()
        except ValueError as error:
            self._on_cooldown_error(error)
            days = DEFAULT_COOLDOWN_DAYS
        for index, song in enumerate(self.songs):
            recent = self._cooldown_violation(song)
            if recent:
                warnings.append(f"{song.title} is inside the {days}-day cooldown")
            if song.title.casefold() in seen:
                warnings.append(f"Duplicate song: {song.title}")
            seen.add(song.title.casefold())
            badge_text = "Cooldown" if recent else "Ready"
            color = ("#b91c1c", "#f87171") if recent else ("#15803d", "#4ade80")
            row = ctk.CTkFrame(self.setlist_list)
            row.grid(row=index, column=0, padx=3, pady=4, sticky="ew")
            row.grid_columnconfigure(0, weight=1)
            category = song.categories[0] if song.categories else "Uncategorized"
            details = f"{category} · {song.title}"
            ctk.CTkLabel(row, text=details, anchor="w").grid(
                row=0, column=0, padx=8, pady=(6, 1), sticky="ew"
            )
            ctk.CTkLabel(
                row, text=f"Last played: {format_last_played_date(song)}", anchor="w"
            ).grid(row=1, column=0, padx=8, pady=1, sticky="w")
            ctk.CTkLabel(row, text=song.note or "No notes", anchor="w").grid(
                row=2, column=0, padx=8, pady=(0, 6), sticky="w"
            )
            ctk.CTkLabel(row, text=badge_text, text_color=color).grid(
                row=0, column=1, padx=5
            )
            actions = ctk.CTkFrame(row, fg_color="transparent")
            actions.grid(row=0, column=2, rowspan=3, padx=5)
            ctk.CTkButton(
                actions, text="Unpin" if index in self.pinned else "Pin",
                width=54, command=lambda position=index: self._toggle_pin(position),
            ).grid(row=0, column=0, padx=2, pady=2)
            ctk.CTkButton(
                actions, text="Swap", width=52,
                command=lambda position=index: self._swap_song(position),
            ).grid(row=0, column=1, padx=2, pady=2)
            ctk.CTkButton(
                actions, text="↑", width=34,
                command=lambda position=index: self._move_song(position, -1),
            ).grid(row=0, column=2, padx=2, pady=2)
            ctk.CTkButton(
                actions, text="↓", width=34,
                command=lambda position=index: self._move_song(position, 1),
            ).grid(row=0, column=3, padx=2, pady=2)
            ctk.CTkButton(
                actions, text="Remove", width=62,
                command=lambda position=index: self._remove_song(position),
            ).grid(row=0, column=4, padx=2, pady=2)
        if not self.songs:
            ctk.CTkLabel(self.setlist_list, text="Add songs or generate a setlist.").grid(
                row=0, column=0, padx=8, pady=12, sticky="w"
            )
        if warnings:
            self.warning_label.configure(text="⚠ " + "  •  ".join(dict.fromkeys(warnings)))
        else:
            self.warning_label.configure(text="")

    def _toggle_pin(self, index: int) -> None:
        if index in self.pinned:
            self.pinned.remove(index)
        else:
            self.pinned.add(index)
        self._refresh_setlist()

    def _move_song(self, index: int, offset: int) -> None:
        target = index + offset
        if target < 0 or target >= len(self.songs):
            return
        self.songs[index], self.songs[target] = self.songs[target], self.songs[index]
        self.pinned = {
            target if position == index else index if position == target else position
            for position in self.pinned
        }
        self._refresh_setlist()

    def _remove_song(self, index: int) -> None:
        self.songs.pop(index)
        self.pinned = {position - 1 if position > index else position for position in self.pinned if position != index}
        self._refresh_setlist()

    def _swap_song(self, index: int) -> None:
        if self.loaded is None:
            return
        current = self.songs[index]
        category = current.categories[0] if current.categories else ""
        frame = self.loaded.frame
        candidates = frame
        if category:
            candidates = frame.loc[
                frame["Note"].fillna("").astype(str).apply(
                    lambda note: category.casefold() in {
                        item.casefold() for item in re.split(r"[,;\s]+", note) if item
                    }
                )
            ]
        if self.cooldown_mode.get() == "Hard block":
            try:
                candidates = eligible_songs(candidates, self.sunday, self._cooldown_days())
            except ValueError as error:
                self._set_status(str(error))
                return
        existing = {song.title for position, song in enumerate(self.songs) if position != index}
        candidates = candidates.loc[
            ~candidates["Song"].isin(existing | {current.title})
        ]
        if candidates.empty:
            self._set_status(f"No replacement is available for {current.title}.")
            return

        def work() -> Song:
            return song_from_row(candidates.iloc[random.randrange(len(candidates))])

        def complete(result: object) -> None:
            assert isinstance(result, Song)
            self.songs[index] = result
            self._refresh_setlist()
            self._set_status(f"Replaced slot {index + 1}.")

        self._run_worker(work, complete)

    def _swap_all_songs(self) -> None:
        if self.loaded is None or not self.songs:
            self._set_status("Load a spreadsheet and add songs before swapping the setlist.")
            return
        if len(self.pinned) == len(self.songs):
            self._set_status("All slots are pinned; unpin a slot before swapping.")
            return
        try:
            cooldown_days = self._cooldown_days()
        except ValueError as error:
            self._set_status(str(error))
            return
        frame = self.loaded.frame.copy(deep=True)
        current_songs = tuple(self.songs)
        pinned_indices = set(self.pinned)
        sunday = self.sunday
        hard_block = self.cooldown_mode.get() == "Hard block"
        self.swap_all_button.configure(state="disabled")

        def work() -> list[Song]:
            return swap_all_songs(
                frame,
                current_songs,
                pinned_indices,
                sunday,
                cooldown_days,
                hard_block,
            )

        def complete(result: object) -> None:
            if not isinstance(result, list) or not all(
                isinstance(song, Song) for song in result
            ):
                self.swap_all_button.configure(state="normal")
                self._set_status("Bulk swap returned an unexpected result.")
                return
            self.songs = result
            self._refresh_setlist()
            self.swap_all_button.configure(state="normal")
            self._set_status("Swapped all unpinned songs, keeping their categories.")

        def failed(_error: Exception) -> None:
            self.swap_all_button.configure(state="normal")

        self._run_worker(work, complete, on_error=failed)

    def _copy_setlist(self) -> None:
        text = format_setlist(self.songs)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()
        self._set_status("Setlist copied to clipboard.")

    def _export_csv(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Export setlist as CSV",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile=f"setlist-{self.sunday.isoformat()}.csv",
        )
        if not path:
            return
        songs = tuple(self.songs)
        sunday = self.sunday
        self._run_worker(
            lambda: export_setlist_csv(songs, path, sunday),
            lambda _result: self._set_status(f"Exported setlist to {Path(path).name}"),
        )

    def _save_updated_copy(self) -> None:
        if not self.source_path or not self.songs:
            self._set_status("Load a spreadsheet and add songs before saving an updated copy.")
            return
        path = filedialog.asksaveasfilename(
            title="Save updated spreadsheet copy",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("Excel workbook", "*.xlsx")],
            initialfile=f"{self.source_path.stem}-updated-{self.sunday.isoformat()}.csv",
        )
        if not path:
            return
        destination = Path(path)
        if self.source_path.resolve() == destination.resolve():
            if not messagebox.askyesno(
                "Confirm overwrite", "This is the original spreadsheet. Overwrite it?", parent=self
            ):
                return
        source = self.source_path
        mapping = self.mapping
        songs = tuple(self.songs)
        sunday = self.sunday
        self._run_worker(
            lambda: update_spreadsheet_copy(
                source, destination, mapping, songs, sunday,
                allow_overwrite=source.resolve() == destination.resolve(),
            ),
            lambda _result: self._set_status(f"Saved updated sheet copy to {destination.name}"),
        )


if __name__ == "__main__":
    SetlistApp().mainloop()
