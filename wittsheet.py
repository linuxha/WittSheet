#!/usr/bin/env python3
"""WittSheet - post Ecowitt Wittboy (GW1100/GW2000/WS90) live data to a Google Sheet.

Reads http://<gateway_ip>/get_livedata_info, translates the JSON IDs to readable
names using id_names.json, saves a translated copy to /tmp, and appends a row to
a Google Sheet.  Can run once (cron friendly) or periodically.
"""

import argparse
import configparser
import json
import logging
import logging.handlers
import os
import re
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import requests

__version__ = "1.0.0"

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = SCRIPT_DIR / "config.ini"
DEFAULTS = {
    "gateway": {"ip": "", "timeout": "10"},
    "google": {
        "credentials_file": str(SCRIPT_DIR / "credentials.json"),
        "spreadsheet_id": "",
        "worksheet": "Weather",
    },
    "run": {"interval_seconds": "300"},
    "output": {
        "tmp_file": "/tmp/wittsheet_latest.json",
        "id_names_file": str(SCRIPT_DIR / "id_names.json"),
    },
    "logging": {
        "log_file": "",
        "level": "INFO",
        "max_bytes": "1048576",
        "backup_count": "3",
    },
}

# Keys inside a list item that are structural, not data values.
_STRUCTURAL_KEYS = {"id", "val", "unit", "channel"}
# "45.1", "68%", "29.90 inHg", "0.00 in/Hr", "-3.2 C", "0.00 W/m2"
_NUM_UNIT_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*([^\d\s:\-.][^\s]*)?\s*$")

log = logging.getLogger("wittsheet")


class ConfigError(Exception):
    """Raised for missing or invalid configuration."""


# --------------------------------------------------------------------------
# Gateway / translation
# --------------------------------------------------------------------------
def fetch_livedata(ip, timeout=10.0):
    """Fetch the raw live-data JSON from the Ecowitt gateway."""
    url = f"http://{ip}/get_livedata_info"
    log.debug("GET %s", url)
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def load_id_map(path):
    """Load the ID -> name resource file."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    for key in ("ids", "fields", "sections"):
        data.setdefault(key, {})
    data.setdefault("unit_fields", [])
    return data


def _with_unit(value, unit):
    """Append a separate unit to a value string when the value has none."""
    if value is None:
        return None
    value = str(value)
    if unit and _NUM_UNIT_RE.match(value) and not _NUM_UNIT_RE.match(value).group(2):
        return f"{value} {unit}"
    return value


def translate(data, id_map):
    """Translate gateway JSON.

    Returns (translated, flat):
      translated - same structure as the gateway JSON, with a "name" added to
                   every item that has an "id" and field keys renamed.
      flat       - ordered {readable name: value string} for the spreadsheet.
    """
    ids = id_map["ids"]
    fields = id_map["fields"]
    sections = id_map["sections"]
    unit_fields = set(id_map["unit_fields"])

    translated = {}
    flat = {}

    def put(key, value, section):
        if key in flat:  # same name in two sections: disambiguate
            key = f"{key} ({section})"
        flat[key] = value

    for section, items in data.items():
        if not isinstance(items, list):
            translated[section] = items
            continue
        prefix = sections.get(section, section)
        out_items = []
        for item in items:
            if not isinstance(item, dict):
                out_items.append(item)
                continue
            sub = prefix
            if "channel" in item:
                sub = f"{prefix} CH{item['channel']}".strip()
            unit = item.get("unit")
            out = {}

            if "id" in item:
                raw_id = str(item["id"])
                name = ids.get(raw_id)
                if name is None:
                    name = f"Unknown ({raw_id})"
                    log.warning("Unmapped ID %r in section %r (val=%r) - add it to id_names.json",
                                raw_id, section, item.get("val"))
                out["id"] = raw_id
                out["name"] = name
                value = _with_unit(item.get("val"), unit)
                out["val"] = value
                put(f"{sub} {name}".strip(), value, section)

            for key, value in item.items():
                if key in _STRUCTURAL_KEYS:
                    if key not in out:
                        out[key] = value
                    continue
                fname = fields.get(key)
                if fname is None:
                    fname = key
                    log.debug("Unmapped field %r in section %r", key, section)
                if key in unit_fields:
                    value = _with_unit(value, unit)
                out[fname] = value
                put(f"{sub} {fname}".strip(), value, section)

            out_items.append(out)
        translated[section] = out_items
    return translated, flat


def save_tmp(translated, flat, path, timestamp):
    """Atomically write the translated data to a local JSON file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"timestamp": timestamp, "values": flat, "data": translated}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    log.debug("Saved translated data to %s", path)


# --------------------------------------------------------------------------
# Google Sheets
# --------------------------------------------------------------------------
def split_value(value):
    """'29.90 inHg' -> (29.9, 'inHg'); '68%' -> (68, '%'); non-numeric -> (value, None)."""
    if value is None:
        return "", None
    m = _NUM_UNIT_RE.match(str(value))
    if not m:
        return str(value), None
    num = float(m.group(1))
    if num.is_integer() and "." not in m.group(1):
        num = int(num)
    return num, m.group(2)


def to_sheet_columns(timestamp, flat):
    """Return {header label: cell value}; units move into the header label."""
    row = {"Timestamp": timestamp}
    for name, value in flat.items():
        num, unit = split_value(value)
        label = f"{name} ({unit})" if unit else name
        row[label] = num
    return row


def check_credentials(path):
    """Fail early with a helpful message if credentials are missing or still dummies."""
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"Google credentials file not found: {path}")
    try:
        creds = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Credentials file {path} is not valid JSON: {exc}") from exc
    if "REPLACE_ME" in json.dumps(creds) or "BEGIN PRIVATE KEY" not in creds.get("private_key", ""):
        raise ConfigError(
            f"{path} still contains the dummy placeholder values. "
            "See README.md 'Getting the Google credentials'."
        )


def normalize_spreadsheet_id(value):
    """Accept either a bare spreadsheet ID or a full Google Sheets URL."""
    value = (value or "").strip().strip("'\"")
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", value)
    if m:
        return m.group(1)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ConfigError(
            f"google.spreadsheet_id {value!r} is not a valid spreadsheet ID or URL"
        )
    return value


class SheetWriter:
    """Appends rows to a worksheet, maintaining the header row."""

    def __init__(self, credentials_file, spreadsheet_id, worksheet):
        if not spreadsheet_id:
            raise ConfigError("google.spreadsheet_id is not set")
        spreadsheet_id = normalize_spreadsheet_id(spreadsheet_id)
        check_credentials(credentials_file)
        import gspread  # imported lazily so --no-sheet works without it

        self._gspread = gspread
        gc = gspread.service_account(filename=str(credentials_file))
        sh = gc.open_by_key(spreadsheet_id)
        try:
            self.ws = sh.worksheet(worksheet)
        except gspread.exceptions.WorksheetNotFound:
            log.info("Creating worksheet %r", worksheet)
            self.ws = sh.add_worksheet(title=worksheet, rows=1000, cols=50)
        log.info("Writing to spreadsheet %s / worksheet %r", spreadsheet_id, worksheet)

    def append(self, row):
        header = self.ws.row_values(1)
        new = [k for k in row if k not in header]
        if new or not header:
            header = header + new
            if len(header) > self.ws.col_count:
                self.ws.add_cols(len(header) - self.ws.col_count)
            self.ws.update(values=[header], range_name="A1")
            log.info("Header updated, new columns: %s", ", ".join(new))
        values = [row.get(col, "") for col in header]
        self.ws.append_row(values, value_input_option="USER_ENTERED",
                           insert_data_option="INSERT_ROWS", table_range="A1")
        log.debug("Appended %d values", len(values))


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def load_config(path, explicit):
    cfg = configparser.ConfigParser()
    cfg.read_dict(DEFAULTS)
    if path and Path(path).is_file():
        cfg.read(path, encoding="utf-8")
    elif explicit:
        raise ConfigError(f"Config file not found: {path}")
    return cfg


def setup_logging(log_file, level, max_bytes, backup_count):
    handlers = [logging.StreamHandler(sys.stderr)]
    if log_file:
        Path(log_file).expanduser().parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            Path(log_file).expanduser(), maxBytes=max_bytes, backupCount=backup_count,
            encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Post Ecowitt Wittboy live data to Google Sheets.")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="run a single cycle and exit")
    mode.add_argument("--interval", type=int, metavar="SECONDS",
                      help="run periodically every SECONDS (default: config run.interval_seconds)")
    p.add_argument("--config", help=f"config file (default: {DEFAULT_CONFIG})")
    p.add_argument("--ip", help="gateway IP/hostname (overrides config)")
    p.add_argument("--credentials", help="Google service-account JSON file (overrides config)")
    p.add_argument("--spreadsheet-id", help="Google spreadsheet ID (overrides config)")
    p.add_argument("--worksheet", help="worksheet/tab name (overrides config)")
    p.add_argument("--id-names", help="ID->name resource file (overrides config)")
    p.add_argument("--tmp-file", help="where to save the translated JSON (overrides config)")
    p.add_argument("--log-file", help="log file path (overrides config)")
    p.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                   help="log level (overrides config)")
    p.add_argument("--no-sheet", action="store_true",
                   help="fetch and save to the tmp file only; do not contact Google")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def run_cycle(ip, timeout, id_map, tmp_file, writer):
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    raw = fetch_livedata(ip, timeout)
    translated, flat = translate(raw, id_map)
    save_tmp(translated, flat, tmp_file, timestamp)
    if writer is not None:
        writer.append(to_sheet_columns(timestamp, flat))
    log.info("Recorded %d values at %s", len(flat), timestamp)


def main(argv=None):
    args = parse_args(argv)
    try:
        cfg = load_config(args.config or DEFAULT_CONFIG, explicit=bool(args.config))
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    setup_logging(
        args.log_file if args.log_file is not None else cfg.get("logging", "log_file"),
        args.log_level or cfg.get("logging", "level"),
        cfg.getint("logging", "max_bytes"),
        cfg.getint("logging", "backup_count"),
    )

    ip = args.ip or cfg.get("gateway", "ip")
    timeout = cfg.getfloat("gateway", "timeout")
    tmp_file = args.tmp_file or cfg.get("output", "tmp_file")
    interval = args.interval if args.interval is not None else cfg.getint("run", "interval_seconds")

    try:
        if not ip:
            raise ConfigError("Gateway IP not set (use --ip or gateway.ip in config.ini)")
        if not args.once and interval < 10:
            raise ConfigError("Interval must be at least 10 seconds")
        id_map = load_id_map(args.id_names or cfg.get("output", "id_names_file"))
        writer = None
        if not args.no_sheet:
            writer = SheetWriter(
                args.credentials or cfg.get("google", "credentials_file"),
                args.spreadsheet_id or cfg.get("google", "spreadsheet_id"),
                args.worksheet or cfg.get("google", "worksheet"),
            )
    except (ConfigError, OSError, json.JSONDecodeError) as exc:
        log.error("%s", exc)
        return 2
    except Exception as exc:  # gspread / auth errors
        msg = str(exc)
        if "<!DOCTYPE html>" in msg or "<html" in msg:
            m = re.search(r"<title>(.*?)</title>", msg, re.S)
            msg = f"{type(exc).__name__}: Google returned an HTML page" + (
                f" ({m.group(1).strip()})" if m else "")
        log.error("Could not open Google Sheet: %s", msg)
        return 2

    if args.once:
        try:
            run_cycle(ip, timeout, id_map, tmp_file, writer)
        except Exception as exc:
            log.error("Cycle failed: %s", exc, exc_info=log.isEnabledFor(logging.DEBUG))
            return 1
        return 0

    stop = threading.Event()

    def _stop(signum, _frame):
        log.info("Received signal %d, stopping", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("Running every %d seconds (gateway %s)", interval, ip)

    next_run = time.monotonic()
    while not stop.is_set():
        try:
            run_cycle(ip, timeout, id_map, tmp_file, writer)
        except Exception as exc:
            log.error("Cycle failed: %s", exc, exc_info=log.isEnabledFor(logging.DEBUG))
        next_run += interval
        now = time.monotonic()
        if next_run < now:  # fell behind (slow network etc.) - don't burst
            next_run = now + interval
        stop.wait(next_run - now)
    return 0


if __name__ == "__main__":
    sys.exit(main())
