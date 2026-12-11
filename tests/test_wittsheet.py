import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
import wittsheet  # noqa: E402


@pytest.fixture
def translated():
    raw = json.loads((ROOT / "tests" / "sample_livedata.json").read_text())
    id_map = wittsheet.load_id_map(ROOT / "id_names.json")
    return wittsheet.translate(raw, id_map)


def test_ids_mapped(translated):
    data, flat = translated
    assert flat["Outdoor Temp"] == "45.1 F"
    assert flat["Outdoor Humidity"] == "68%"
    assert flat["Feels Like"] == "44.0 F"
    assert flat["Rain Year"] == "10.00 in"
    assert flat["WS90 Capacitor Voltage"] == "5.2"
    assert data["common_list"][0]["name"] == "Outdoor Temp"


def test_field_sections(translated):
    _, flat = translated
    assert flat["Indoor Temp"] == "70.3 F"
    assert flat["Relative Pressure"] == "30.01 inHg"
    assert flat["Lightning Distance"] == "5 mi"
    assert flat["Tipping Rain Day"] == "0.10 in"
    assert flat["Lightning Last Strike"] == "2026-12-01T14:22:10"


def test_unknown_id(translated, caplog):
    _, flat = translated
    assert flat["Unknown (0x99)"] == "1"


def test_collision_disambiguated():
    id_map = {"ids": {"0x10": "Rain Day"}, "fields": {}, "sections": {}, "unit_fields": []}
    _, flat = wittsheet.translate(
        {"a": [{"id": "0x10", "val": "1"}], "b": [{"id": "0x10", "val": "2"}]}, id_map)
    assert flat == {"a Rain Day": "1", "b Rain Day": "2"}


@pytest.mark.parametrize("value,expected", [
    ("45.1", (45.1, None)),
    ("68%", (68, "%")),
    ("29.90 inHg", (29.9, "inHg")),
    ("0.00 in/Hr", (0.0, "in/Hr")),
    ("12.50 W/m2", (12.5, "W/m2")),
    ("-3.2 C", (-3.2, "C")),
    ("2026-12-01T14:22:10", ("2026-12-01T14:22:10", None)),
    ("12/01/2026 14:22:10", ("12/01/2026 14:22:10", None)),
    ("--", ("--", None)),
])
def test_split_value(value, expected):
    assert wittsheet.split_value(value) == expected


def test_sheet_columns(translated):
    _, flat = translated
    row = wittsheet.to_sheet_columns("2026-12-08 12:00:00", flat)
    assert list(row)[0] == "Timestamp"
    assert row["Outdoor Temp (F)"] == 45.1
    assert row["Relative Pressure (inHg)"] == 30.01


def test_save_tmp(tmp_path, translated):
    data, flat = translated
    out = tmp_path / "latest.json"
    wittsheet.save_tmp(data, flat, out, "ts")
    saved = json.loads(out.read_text())
    assert saved["timestamp"] == "ts"
    assert saved["values"]["Outdoor Temp"] == "45.1 F"


def test_dummy_credentials_rejected(tmp_path):
    # Use our own placeholder file: the repo's credentials.json may hold real keys.
    creds = tmp_path / "credentials.json"
    creds.write_text(json.dumps({
        "type": "service_account",
        "project_id": "REPLACE_ME_project_id",
        "private_key": "REPLACE_ME_private_key",
        "client_email": "REPLACE_ME@REPLACE_ME_project_id.iam.gserviceaccount.com",
    }))
    with pytest.raises(wittsheet.ConfigError, match="dummy"):
        wittsheet.check_credentials(creds)


def test_missing_credentials_rejected(tmp_path):
    with pytest.raises(wittsheet.ConfigError, match="not found"):
        wittsheet.check_credentials(tmp_path / "nope.json")


@pytest.mark.parametrize("value", [
    "1ml-5aGg9fPxQML8_abc",
    "https://docs.google.com/spreadsheets/d/1ml-5aGg9fPxQML8_abc/edit",
    "https://docs.google.com/spreadsheets/d/1ml-5aGg9fPxQML8_abc/edit#gid=0",
    ' "1ml-5aGg9fPxQML8_abc" ',
])
def test_normalize_spreadsheet_id(value):
    assert wittsheet.normalize_spreadsheet_id(value) == "1ml-5aGg9fPxQML8_abc"


def test_normalize_spreadsheet_id_rejects_garbage():
    with pytest.raises(wittsheet.ConfigError):
        wittsheet.normalize_spreadsheet_id("https://example.com/not-a-sheet")
