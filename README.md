# WittSheet
Python script to post weather data to your google sheets

WittSheet reads live data from an Ecowitt Wittboy (WS90) weather station through its
gateway (GW1100/GW2000) at `http://<WittBoy_GW_IP>/get_livedata_info`. It then:

1. Translates the cryptic JSON IDs (`0x02`, `0x0B`, …) into readable names using
   `id_names.json`.
2. Saves a local copy with the translated names to `/tmp/wittsheet_latest.json`.
3. Appends one row per reading to a Google Sheet. The header row is created automatically,
   numbers are stored as numbers and units go into the column names
   (for example `Outdoor Temp (F)`).

It can run once (good for cron) or loop on an interval (good for systemd).

## Files

| File | Purpose |
|---|---|
| `wittsheet.py` | The script |
| `id_names.json` | Resource file mapping JSON IDs and field names to readable names |
| `credentials.json` | Google service-account key. **The committed copy is a dummy.** Replace it locally. |
| `config.ini.example` | Example settings. Copy it to `config.ini`, which git ignores. |
| `tools/lock-credentials.sh` | Stops git from tracking your real `credentials.json` |
| `tests/` | Unit tests plus a sample gateway payload |

## Install

Requires Python 3.9 or newer.

```sh
git clone <this repo> && cd WittSheet
./tools/lock-credentials.sh          # do this FIRST, before adding real keys (see below)
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp config.ini.example config.ini     # then edit config.ini
```

To find the gateway IP, look in your router's DHCP client list, or in the WS View Plus /
Ecowitt app under *Device → More → Network*. Check that it answers:

```sh
curl http://192.168.1.50/get_livedata_info
```

## Getting the Google credentials

WittSheet uses a Google Cloud **service account**, which is a robot account with its own key file.
You share the sheet with the service account, the same way you would share it with a person.

1. **Create a project.** Go to <https://console.cloud.google.com/>, open the project picker at
   the top, choose **New Project**, give it a name (for example `wittsheet`), and click **Create**.
   Make sure the new project is selected.
2. **Enable the APIs.** Go to **APIs & Services → Library**. Search for and **Enable** both:
   - *Google Sheets API*
   - *Google Drive API*
3. **Create the service account.** Go to **IAM & Admin → Service Accounts → + Create Service
   Account**. Enter a name (for example `wittsheet-writer`), click **Create and Continue**,
   skip the optional role and user steps, and click **Done**.
4. **Create a key.** Click the new service account, open the **Keys** tab, then choose
   **Add Key → Create new key → JSON → Create**. Your browser downloads a `.json` file.
   Keep it secret, because it grants access to anything shared with this account.
   > If your organization blocks key creation (`iam.disableServiceAccountKeyCreation`), an
   > admin must allow it for the project.
5. **Install the key.** Copy the downloaded file over the dummy file:
   ```sh
   cp ~/Downloads/wittsheet-xxxxxx.json credentials.json
   chmod 600 credentials.json
   ```
   Make sure you ran `./tools/lock-credentials.sh` first (see below).
6. **Create the sheet and share it.** Create a Google Sheet at <https://sheets.google.com>.
   Click **Share**, paste the service account's `client_email` from `credentials.json`
   (it looks like `wittsheet-writer@your-project.iam.gserviceaccount.com`), choose **Editor**,
   untick *Notify people*, and click **Share**.
7. **Copy the spreadsheet ID.** It is the long string in the sheet's URL:
   `https://docs.google.com/spreadsheets/d/`**`1AbC…xyz`**`/edit`. Put it in `config.ini`
   as `spreadsheet_id`.

The worksheet (tab) named in `config.ini` (default `Weather`) is created if it does not exist.

## Keeping credentials.json out of git

The repository contains `credentials.json` with `REPLACE_ME` placeholder values, so the expected
file is present when you clone. To make sure your real key never ends up in a commit, run this
**once per clone**:

```sh
./tools/lock-credentials.sh
```

The script does two things:

- **Skip-worktree:** it runs `git update-index --skip-worktree credentials.json`. Git then ignores
  local changes to the file, so `git status`, `git add -A` and `git commit -a` won't pick it up,
  and `git ls-files -v credentials.json` shows an `S` prefix.
- **Pre-commit hook:** it installs a hook in `.git/hooks/pre-commit` that rejects any commit that
  stages a `credentials.json` without the `REPLACE_ME` placeholders.

These protections are local, because git does not copy flags or hooks when you clone. That's why
every clone has to run the script. To change the dummy template on purpose:

```sh
./tools/lock-credentials.sh --unlock   # edit, commit the DUMMY version, then:
./tools/lock-credentials.sh
```

`wittsheet.py` refuses to run on the dummy credentials. If you see
`credentials.json still contains the dummy placeholder values`, you haven't finished step 5 yet.

## Usage

```text
wittsheet.py [--once | --interval SECONDS] [--config FILE] [--ip HOST]
             [--credentials FILE] [--spreadsheet-id ID] [--worksheet NAME]
             [--id-names FILE] [--tmp-file FILE]
             [--log-file FILE] [--log-level DEBUG|INFO|WARNING|ERROR] [--no-sheet]
```

Command-line options override `config.ini`.

```sh
# One reading, then exit (exit code 0 = ok, 1 = reading failed, 2 = config error)
./wittsheet.py --once

# Test the gateway and the ID translation without touching Google
./wittsheet.py --once --no-sheet --log-level DEBUG
cat /tmp/wittsheet_latest.json

# Run every 60 seconds and log to a file (the log rotates at 1 MB, 3 backups kept)
./wittsheet.py --interval 60 --log-file ~/wittsheet.log
```

In periodic mode, a failed reading (gateway offline, network glitch, Google error) is logged and
the loop continues. Ctrl-C or SIGTERM stops it cleanly.

### cron (run once every 5 minutes)

```cron
*/5 * * * * cd /path/to/WittSheet && .venv/bin/python wittsheet.py --once --log-file /var/tmp/wittsheet.log
```

### systemd (periodic mode)

```ini
# /etc/systemd/system/wittsheet.service
[Unit]
Description=WittSheet weather logger
After=network-online.target
Wants=network-online.target

[Service]
User=youruser
WorkingDirectory=/path/to/WittSheet
ExecStart=/path/to/WittSheet/.venv/bin/python wittsheet.py --interval 300
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload && sudo systemctl enable --now wittsheet
journalctl -u wittsheet -f
```

## The ID → name resource file

`id_names.json` has four sections:

- `ids`: maps the `"id"` of entries in `common_list`, `rain` and `piezoRain` to a name.
- `fields`: maps keys in entries that have no ID (for example `wh25.intemp` or
  `lightning.distance`) to a name.
- `unit_fields`: fields whose unit comes from a separate `"unit"` key (temperatures).
- `sections`: a prefix added to names from each section. For example, lightning `distance`
  becomes `Lightning Distance`. An empty prefix adds nothing. If two sections produce the same
  name, the section is appended to keep the names unique.

An ID that is not in the file is recorded as `Unknown (0xNN)`, and a warning is logged.
Add the ID to `ids` to give it a proper name. Ecowitt firmware doesn't fully document these IDs,
so the rain periods in particular (`0x7C`, `0x10`–`0x13`) are worth checking against the
values in the gateway's web page or the app. Fix any name that doesn't match.

Renaming an entry changes the column header. The next run adds a new column, and the old column
stops receiving values.

## Local copy

Each run atomically overwrites `/tmp/wittsheet_latest.json` (set by `tmp_file` / `--tmp-file`).
The file contains:

```json
{
  "timestamp": "2026-12-08 20:31:50",
  "values": { "Outdoor Temp": "45.1 F", "Outdoor Humidity": "68%", "...": "..." },
  "data":   { "common_list": [ { "id": "0x02", "name": "Outdoor Temp", "val": "45.1 F" } ], "...": "..." }
}
```

## Tests

```sh
pip install pytest
python -m pytest -q tests
```
