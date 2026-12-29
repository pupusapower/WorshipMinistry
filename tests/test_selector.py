from datetime import date

import pandas as pd
import pytest

from selector import (
    ColumnMapping,
    Song,
    append_song_to_spreadsheet,
    detect_column_mapping,
    eligible_songs,
    export_setlist_csv,
    format_last_played_date,
    format_setlist,
    load_column_mapping,
    normalize_spreadsheet,
    read_spreadsheet,
    save_column_mapping,
    swap_all_songs,
    update_spreadsheet_copy,
    upcoming_sundays,
)


def test_mapping_detects_aliases_and_reports_unparseable_dates():
    source = pd.DataFrame(
        {
            "Song Title": ["Song A", "Song B"],
            "Last Played": ["2026-01-01", "not a date"],
            "Tags": ["Guitar", "Christmas"],
        }
    )
    mapping = detect_column_mapping(list(source.columns))

    assert mapping == ColumnMapping(
        song="Song Title",
        last_date="Last Played",
        note="Tags",
    )
    loaded = normalize_spreadsheet(source, mapping)
    assert loaded.missing_columns == ()
    assert loaded.invalid_date_rows == (3,)
    assert loaded.frame.loc[0, "Song"] == "Song A"


def test_mapping_falls_back_to_legacy_names_and_reports_missing_fields():
    mapping = detect_column_mapping(["Name", "Played", "Labels"])
    loaded = normalize_spreadsheet(pd.DataFrame({"Name": ["Song"]}), mapping)

    assert mapping == ColumnMapping()
    assert set(loaded.missing_columns) == {"Song", "Last Date Performed", "Note"}


def test_mapping_parses_slash_and_iso_dates_in_the_same_column():
    source = pd.DataFrame(
        {
            "Song": ["Existing date", "ISO date"],
            "Last Date Performed": ["11/22/2026", "2027-01-03"],
            "Note": ["Guitar", "Guitar"],
        }
    )

    loaded = normalize_spreadsheet(source, ColumnMapping())

    assert loaded.invalid_date_rows == ()
    assert loaded.frame["Last Date Performed"].dt.strftime("%Y-%m-%d").tolist() == [
        "2026-11-22",
        "2027-01-03",
    ]


def test_mapping_persistence_round_trip(tmp_path):
    path = tmp_path / "column_mapping.json"
    expected = ColumnMapping(song="Title", last_date="Played", note="Tags")

    save_column_mapping(path, expected)

    assert load_column_mapping(path) == expected


def test_default_cooldown_includes_only_songs_at_least_six_weeks_old():
    frame = pd.DataFrame(
        {
            "Song": ["At cutoff", "Too recent", "Unknown"],
            "Last Date Performed": ["2026-01-04", "2026-01-05", None],
            "Note": ["Guitar", "Guitar", "Guitar"],
        }
    )

    eligible = eligible_songs(frame, date(2026, 2, 15))

    assert eligible["Song"].tolist() == ["At cutoff"]


def test_sunday_options_extend_at_least_four_sundays_ahead():
    choices = upcoming_sundays(date(2026, 12, 28))

    assert choices[0] == date(2027, 1, 3)
    assert choices[4] == date(2027, 1, 31)
    assert len(choices) >= 5


def test_swap_all_preserves_pinned_slots_and_replaces_by_category():
    frame = pd.DataFrame(
        {
            "Song": ["Guitar Pick", "Guitar Replacement", "Pinned Christmas", "Christmas Replacement"],
            "Last Date Performed": ["2025-12-01"] * 4,
            "Note": ["Guitar", "Guitar", "Christmas", "Christmas"],
        }
    )
    songs = [
        Song("Guitar Pick", date(2025, 12, 1), "Guitar"),
        Song("Pinned Christmas", date(2025, 12, 1), "Christmas"),
    ]

    swapped = swap_all_songs(
        frame,
        songs,
        pinned_indices={1},
        reference_date=date(2026, 2, 15),
        random_state=0,
    )

    assert swapped[0].title == "Guitar Replacement"
    assert swapped[0].categories == ["Guitar"]
    assert swapped[1] == songs[1]


def test_swap_all_reports_when_category_has_no_alternative():
    frame = pd.DataFrame(
        {
            "Song": ["Only Guitar Song"],
            "Last Date Performed": ["2025-12-01"],
            "Note": ["Guitar"],
        }
    )

    with pytest.raises(ValueError, match="No replacement is available"):
        swap_all_songs(
            frame,
            [Song("Only Guitar Song", date(2025, 12, 1), "Guitar")],
            pinned_indices=set(),
            reference_date=date(2026, 2, 15),
            random_state=0,
        )


def test_setlist_export_formatting_uses_note_category_and_notes(tmp_path):
    songs = [
        Song(
            title="Amazing Grace",
            last_date=date(2026, 1, 1),
            note="Guitar, Opening",
        ),
        Song(title="Oceans", last_date=date(2026, 1, 1), note="Worship"),
    ]
    sunday = date(2026, 2, 8)

    assert format_setlist(songs) == "Amazing Grace\nOceans"
    path = tmp_path / "setlist.csv"
    export_setlist_csv(songs, path, sunday)
    exported = pd.read_csv(path)
    assert exported.loc[0, "Category"] == "Guitar"
    assert exported.loc[0, "Title"] == "Amazing Grace"
    assert "Key" not in exported.columns
    assert exported.loc[0, "Notes"] == "Guitar, Opening"


def test_last_played_date_display_handles_dates_and_missing_values():
    assert format_last_played_date(Song("Song", date(2026, 10, 18))) == "Oct 18, 2026"
    assert format_last_played_date(Song("New Song", None)) == "Never played"
    assert format_last_played_date(Song("Bad Date", None, date_invalid=True)) == "Invalid date"


def test_adding_song_appends_existing_category_with_unplayed_date(tmp_path):
    source = tmp_path / "songs.csv"
    pd.DataFrame(
        {
            "Song": ["Existing Song"],
            "Last Date Performed": ["2025-12-01"],
            "Note": ["Guitar"],
        }
    ).to_csv(source, index=False)

    updated = append_song_to_spreadsheet(
        source, ColumnMapping(), "  New Song  ", "Guitar"
    )
    loaded = normalize_spreadsheet(updated, ColumnMapping())
    eligible = eligible_songs(loaded.frame, date(2026, 2, 15))

    assert updated.loc[1, "Song"] == "New Song"
    assert updated.loc[1, "Note"] == "Guitar"
    assert pd.isna(updated.loc[1, "Last Date Performed"])
    assert loaded.invalid_date_rows == ()
    assert "New Song" in eligible["Song"].tolist()


def test_adding_song_rejects_a_category_not_already_in_sheet(tmp_path):
    source = tmp_path / "songs.csv"
    pd.DataFrame(
        {
            "Song": ["Existing Song"],
            "Last Date Performed": ["2025-12-01"],
            "Note": ["Guitar"],
        }
    ).to_csv(source, index=False)

    with pytest.raises(ValueError, match="already in the spreadsheet"):
        append_song_to_spreadsheet(source, ColumnMapping(), "New Song", "Christmas")


def test_updated_sheet_copy_changes_selected_date_without_touching_source(tmp_path):
    source = tmp_path / "songs.xlsx"
    destination = tmp_path / "songs-copy.xlsx"
    original = pd.DataFrame(
        {"Song": ["Chosen", "Other"], "Last Date Performed": ["2025-01-01", "2025-02-01"], "Note": ["Guitar", "Guitar"]}
    )
    original.to_excel(source, index=False)
    chosen = Song("Chosen", date(2025, 1, 1), "Guitar")

    update_spreadsheet_copy(
        source, destination, ColumnMapping(), [chosen], date(2026, 2, 8)
    )

    assert read_spreadsheet(source).loc[0, "Last Date Performed"] == "2025-01-01"
    assert str(read_spreadsheet(destination).loc[0, "Last Date Performed"]) == "2026-02-08"
