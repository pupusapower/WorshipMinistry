"""Spreadsheet and setlist operations shared by the desktop application."""

from __future__ import annotations

import json
import os
import random
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

MAX_SONGS = 10
DEFAULT_COOLDOWN_DAYS = 6 * 7
DATE_INVALID_COLUMN = "_Last Date Invalid"


def upcoming_sundays(today: date | None = None, count: int = 12) -> list[date]:
    """Return upcoming Sundays, including today when called on a Sunday."""
    if count < 1:
        raise ValueError("Sunday option count must be at least one.")
    current = today or date.today()
    first_sunday = current + timedelta(days=(6 - current.weekday()) % 7)
    return [first_sunday + timedelta(weeks=offset) for offset in range(count)]


@dataclass(frozen=True)
class ColumnMapping:
    song: str = "Song"
    last_date: str = "Last Date Performed"
    note: str = "Note"


@dataclass(frozen=True)
class Song:
    title: str
    last_date: date | None
    note: str = ""
    date_invalid: bool = False

    @property
    def categories(self) -> list[str]:
        return [part for part in re.split(r"[,;\s]+", self.note) if part]


def format_last_played_date(song: Song) -> str:
    if song.date_invalid:
        return "Invalid date"
    if song.last_date is None:
        return "Never played"
    return (
        f"{song.last_date.strftime('%b')} "
        f"{song.last_date.day}, {song.last_date.year}"
    )


@dataclass(frozen=True)
class SheetLoad:
    frame: pd.DataFrame
    headers: tuple[str, ...]
    missing_columns: tuple[str, ...]
    invalid_date_rows: tuple[int, ...]


def _header_key(header: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(header).lower())


def detect_column_mapping(headers: Sequence[str]) -> ColumnMapping:
    """Choose likely columns from header names, falling back to legacy names."""
    normalized = {_header_key(header): header for header in headers}

    def find(candidates: Sequence[str], fallback: str = "") -> str:
        for candidate in candidates:
            if _header_key(candidate) in normalized:
                return str(normalized[_header_key(candidate)])
        return fallback

    return ColumnMapping(
        song=find(("Song", "Title", "Song Title"), "Song"),
        last_date=find(
            ("Last Date Performed", "Last Played Date", "Last Played", "Last Date"),
            "Last Date Performed",
        ),
        note=find(("Note", "Notes", "Tags", "Category", "Categories"), "Note"),
    )


def read_spreadsheet(path: str | Path) -> pd.DataFrame:
    """Read CSV or Excel while preserving original header names and values."""
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(source)
    if suffix == ".xlsx":
        return pd.read_excel(source, engine="openpyxl")
    raise ValueError("Choose a .csv or .xlsx spreadsheet.")


def normalize_spreadsheet(
    source: pd.DataFrame, mapping: ColumnMapping
) -> SheetLoad:
    """Map source headers to a stable song model and report missing/invalid data."""
    headers = tuple(str(column) for column in source.columns)
    required = {
        "Song": mapping.song,
        "Last Date Performed": mapping.last_date,
        "Note": mapping.note,
    }
    missing = tuple(
        label for label, column in required.items() if not column or column not in source.columns
    )
    normalized = pd.DataFrame(index=source.index)
    for canonical, column in required.items():
        normalized[canonical] = (
            source[column] if column and column in source.columns else pd.NA
        )
    raw_dates = normalized["Last Date Performed"]
    parsed_dates = pd.to_datetime(
        normalized["Last Date Performed"], errors="coerce", format="mixed"
    )
    invalid_rows = tuple(
        int(position + 2)
        for position, (raw, parsed) in enumerate(zip(raw_dates, parsed_dates))
        if pd.isna(parsed) and pd.notna(raw) and str(raw).strip()
    )
    normalized[DATE_INVALID_COLUMN] = [
        pd.isna(parsed) and pd.notna(raw) and bool(str(raw).strip())
        for raw, parsed in zip(raw_dates, parsed_dates)
    ]
    normalized["Last Date Performed"] = parsed_dates
    normalized["Song"] = normalized["Song"].fillna("").astype(str).str.strip()
    normalized["Note"] = normalized["Note"].fillna("").astype(str)
    return SheetLoad(normalized, headers, missing, invalid_rows)


def load_column_mapping(path: str | Path) -> ColumnMapping:
    """Load persisted mappings; return default legacy mapping when absent."""
    mapping_path = Path(path)
    if not mapping_path.exists():
        return ColumnMapping()
    with mapping_path.open("r", encoding="utf-8") as file:
        data = json.load(file)
    allowed = ColumnMapping.__dataclass_fields__.keys()
    return ColumnMapping(**{key: str(value) for key, value in data.items() if key in allowed})


def save_column_mapping(path: str | Path, mapping: ColumnMapping) -> None:
    mapping_path = Path(path)
    mapping_path.write_text(
        json.dumps(asdict(mapping), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def parse_categories(frame: pd.DataFrame) -> list[str]:
    categories: dict[str, None] = {}
    for note in frame["Note"].fillna("").astype(str):
        for category in re.split(r"[,;\s]+", note):
            if category:
                categories.setdefault(category, None)
    return list(categories)


def eligible_songs(
    frame: pd.DataFrame,
    reference_date: date,
    cooldown_days: int = DEFAULT_COOLDOWN_DAYS,
) -> pd.DataFrame:
    """Return songs played no more recently than the cooldown cutoff."""
    if cooldown_days < 0:
        raise ValueError("Cooldown days must be zero or greater.")
    dates = pd.to_datetime(
        frame["Last Date Performed"], errors="coerce", format="mixed"
    )
    cutoff = pd.Timestamp(reference_date - timedelta(days=cooldown_days))
    eligible = dates.notna() & dates.le(cutoff)
    if DATE_INVALID_COLUMN in frame.columns:
        not_invalid = ~frame[DATE_INVALID_COLUMN].fillna(False).astype(bool)
        eligible |= dates.isna() & not_invalid
    return frame.loc[eligible].copy()


def sample_by_category(
    frame: pd.DataFrame,
    category_counts: Mapping[str, int],
    random_state: int | None = None,
) -> pd.DataFrame:
    """Sample requested numbers by Note token, retaining the legacy semantics."""
    random_samples = pd.DataFrame(columns=frame.columns)
    for category, count in category_counts.items():
        if count <= 0:
            continue
        category_mask = frame["Note"].fillna("").astype(str).str.contains(category, case=False)
        subset = frame.loc[category_mask]
        if count > len(subset):
            raise ValueError(
                f"Requested {count} samples for category '{category}' "
                f"but only {len(subset)} available"
            )
        random_samples = pd.concat(
            [random_samples, subset.sample(n=count, random_state=random_state)]
        )
    return random_samples


def swap_all_songs(
    frame: pd.DataFrame,
    songs: Sequence[Song],
    pinned_indices: set[int],
    reference_date: date,
    cooldown_days: int = DEFAULT_COOLDOWN_DAYS,
    hard_block: bool = True,
    random_state: int | None = None,
) -> list[Song]:
    """Replace each unpinned slot with a distinct song from the same category."""
    candidates = (
        eligible_songs(frame, reference_date, cooldown_days) if hard_block else frame
    )
    rng = random.Random(random_state)
    reserved_titles = {song.title.casefold() for song in songs}
    replacements = list(songs)

    for index, current in enumerate(songs):
        if index in pinned_indices:
            continue
        category = current.categories[0] if current.categories else ""
        available = candidates
        if category:
            available = available.loc[
                available["Note"].fillna("").astype(str).apply(
                    lambda note: category.casefold()
                    in {item.casefold() for item in re.split(r"[,;\s]+", note) if item}
                )
            ]
        available = available.loc[
            ~available["Song"].astype(str).str.casefold().isin(reserved_titles)
        ]
        if available.empty:
            raise ValueError(
                f"No replacement is available for slot {index + 1}"
                + (f" in category '{category}'." if category else ".")
            )
        replacement = song_from_row(available.iloc[rng.randrange(len(available))])
        replacements[index] = replacement
        reserved_titles.add(replacement.title.casefold())

    return replacements


def song_from_row(row: pd.Series) -> Song:
    raw_date: Any = row.get("Last Date Performed")
    parsed = pd.to_datetime(raw_date, errors="coerce", format="mixed")
    return Song(
        title=str(row.get("Song", "")),
        last_date=parsed.date() if pd.notna(parsed) else None,
        note=str(row.get("Note", "")),
        date_invalid=bool(row.get(DATE_INVALID_COLUMN, False)),
    )


def format_setlist(songs: Sequence[Song]) -> str:
    """Format song titles for clipboard use, one title per line."""
    return "\n".join(song.title for song in songs)


def export_setlist_csv(
    songs: Sequence[Song], path: str | Path, sunday: date
) -> None:
    """Write a portable CSV setlist with the fields available in the source."""
    rows = [
        {
            "Category": song.categories[0] if song.categories else "Uncategorized",
            "Title": song.title,
            "Notes": song.note,
            "Last Played Date": song.last_date.isoformat() if song.last_date else "",
            "Setlist Date": sunday.isoformat(),
        }
        for song in songs
    ]
    pd.DataFrame(
        rows,
        columns=(
            "Category",
            "Title",
            "Notes",
            "Last Played Date",
            "Setlist Date",
        ),
    ).to_csv(path, index=False)


def _write_spreadsheet(frame: pd.DataFrame, destination: Path) -> None:
    if destination.suffix.lower() not in (".csv", ".xlsx"):
        raise ValueError("Choose a .csv or .xlsx destination.")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.stem}-", suffix=destination.suffix, dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        if destination.suffix.lower() == ".csv":
            frame.to_csv(temporary, index=False)
        else:
            frame.to_excel(temporary, index=False, engine="openpyxl")
        temporary.replace(destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def append_song_to_spreadsheet(
    path: str | Path,
    mapping: ColumnMapping,
    title: str,
    category: str,
) -> pd.DataFrame:
    """Append a never-played song assigned to an existing Note category."""
    source_path = Path(path).resolve()
    original = read_spreadsheet(source_path)
    missing = [
        column
        for column in (mapping.song, mapping.last_date, mapping.note)
        if not column or column not in original.columns
    ]
    if missing:
        raise ValueError(f"Cannot add song; missing mapped columns: {', '.join(missing)}")
    title = title.strip()
    category = category.strip()
    if not title or not category:
        raise ValueError("Song name and category are required.")
    if original[mapping.song].fillna("").astype(str).str.strip().str.casefold().eq(
        title.casefold()
    ).any():
        raise ValueError(f"A song named '{title}' already exists.")
    categories = parse_categories(pd.DataFrame({"Note": original[mapping.note]}))
    if category.casefold() not in {value.casefold() for value in categories}:
        raise ValueError("Choose one of the categories already in the spreadsheet.")

    new_row: dict[str, object] = {str(column): pd.NA for column in original.columns}
    new_row[mapping.song] = title
    new_row[mapping.last_date] = pd.NA
    new_row[mapping.note] = category
    updated = pd.concat([original, pd.DataFrame([new_row])], ignore_index=True)
    _write_spreadsheet(updated, source_path)
    return updated


def update_spreadsheet_copy(
    source_path: str | Path,
    destination_path: str | Path,
    mapping: ColumnMapping,
    songs: Sequence[Song],
    sunday: date,
    allow_overwrite: bool = False,
) -> None:
    """Save a separate copy with selected song last-played dates updated."""
    source = Path(source_path).resolve()
    destination = Path(destination_path).resolve()
    if source == destination and not allow_overwrite:
        raise ValueError("Choose a different destination; the source sheet is never overwritten.")
    original = read_spreadsheet(source)
    missing = [
        column for column in (mapping.song, mapping.last_date)
        if not column or column not in original.columns
    ]
    if missing:
        raise ValueError(f"Cannot update copy; missing mapped columns: {', '.join(missing)}")
    titles = {song.title for song in songs}
    original.loc[original[mapping.song].astype(str).isin(titles), mapping.last_date] = sunday.isoformat()
    _write_spreadsheet(original, destination)
