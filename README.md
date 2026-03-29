# WeatherPi

A Raspberry Pi–based maritime radio logger that receives and decodes **DWD weather broadcasts** (NAVTEX and RTTY) on shortwave and longwave, stores messages in a local SQLite database, and serves a nautical-themed web UI for live monitoring and browsing.

---

## What it receives

| Mode | Frequency | Station | Content |
|---|---|---|---|
| NAVTEX 518 kHz | International | Multiple (B1 code identifies station) | Nav warnings, weather, SAR |
| NAVTEX 490 kHz | Local/German | Multiple | German coastal warnings |
| RTTY 450 Hz | Various SW | DWD Hamburg | Weather forecasts, SYNOP, BBXX |
| RTTY 85 Hz | 147.3 kHz LW | DDH47 Hamburg | DWD Programme 2 |

Messages are decoded by FLdigi via its XML-RPC API, stored in SQLite, and displayed in a browser-based UI with filtering, date grouping, and live decode streaming.

---

## Hardware requirements

- **Raspberry Pi** (tested on Pi 5 with 64 GB, should work on any Pi that can run Fldigi)
- Raspberry Pi OS Bookworm (64-bit recommended)
- A receiver capable of tuning HF/LW — options:
  - SDR (RTL-SDR, SDRplay, etc.) with a VB-Audio or hardware loopback into the Pi audio input
  - Dedicated HF receiver with audio output connected to Pi audio input
  - **WebSDR** audio streamed via a loopback cable from a second PC (the author's setup)
- A display connected to the Pi (FLdigi requires a desktop session)

---

## Software requirements

- **FLdigi 4.1+** — installed automatically by `install.sh` via apt
- **Python 3.9+** — standard on Raspberry Pi OS Bookworm
- **Flask** — installed automatically into the venv

---

## Installation

### 1. Clone the repository

```bash
cd /home/pi
git clone https://github.com/YOUR_USERNAME/weatherpi.git fldigi-venv
cd fldigi-venv
```

> The project intentionally lives at `/home/pi/fldigi-venv` — the systemd services and all paths assume this location.

### 2. Run the installer

```bash
bash install.sh
```

This will:
- Install `fldigi` and Python 3 via apt
- Create a Python virtual environment
- Install Flask
- Create FLdigi config directories
- Install and enable the systemd services

### 3. Configure FLdigi profiles

WeatherPi uses three separate FLdigi configurations (one per mode). You must configure each one manually before use. Run each command, configure the modem in the FLdigi UI, save, and close before moving to the next:

**NAVTEX (518/490 kHz):**
```bash
fldigi --config-dir /home/pi/.fldigi-navtex
```
- Op Mode → NAVTEX
- Configure → Modems → NAVTEX: carrier 1000 Hz
- Configure → XML-RPC: ensure server is enabled on port 7362

**RTTY 450 Hz shift (DWD shortwave):**
```bash
fldigi --config-dir /home/pi/.fldigi-rtty450
```
- Op Mode → RTTY
- Configure → Modems → RTTY: shift 450 Hz, baud 50, carrier 995 Hz

**RTTY 85 Hz shift (DDH47 longwave):**
```bash
fldigi --config-dir /home/pi/.fldigi-rtty85
```
- Op Mode → RTTY
- Configure → Modems → RTTY: shift 85 Hz, baud 50, carrier 995 Hz

> **XML-RPC must be enabled** in FLdigi: Configure → XML-RPC → check "Enable server", port 7362. This applies to all three profiles.

### 4. Start

Start a FLdigi profile and the logger:

```bash
sudo systemctl start fldigi-navtex.service
sudo systemctl start navtex-logger.service
```

Open the web UI at `http://<pi-ip>:8080`

To run at boot (already enabled by the installer for the logger):
```bash
sudo systemctl enable fldigi-navtex.service   # or whichever profile you want at startup
```

---

## Usage

### Mode switching

The header contains five mode buttons:

| Button | FLdigi profile | Frequency |
|---|---|---|
| NAVTEX 518 | fldigi-navtex | 518.0 kHz USB |
| NAVTEX 490 | fldigi-navtex | 490.0 kHz USB |
| DWD Prog 1 | fldigi-rtty450 | 4583 / 7646 / 10100.8 kHz |
| DWD Prog 2 | fldigi-rtty450 | 11039 / 14467.3 kHz |
| Prog 2 LW | fldigi-rtty85 | 147.3 kHz USB |

Clicking a mode button prompts you to tune your receiver, then switches FLdigi (and restarts the appropriate systemd service). Switching between 518 and 490 kHz within NAVTEX mode does **not** restart FLdigi — it only updates the frequency tag applied to new messages.

### Database view tabs

Independent of the mode buttons, three tabs let you browse the message database:

- **NAVTEX** — all NAVTEX messages; filterable by station (B1), message type (B2), quality, and keyword
- **RTTY Weather HF** — DWD shortwave messages; filterable by WMO code (TT/AA), content type, quality
- **RTTY Weather LW** — DDH47 longwave messages

### Date grouping

Messages are grouped by day by default. Use the **Day / Week / Month / None** buttons in the tab bar to change the grouping. Groups are collapsible.

### Live Decode panel

The top of the page shows real-time decoded text from FLdigi via an SSE stream. If FLdigi disconnects, reload the page.

### Maintenance

Each view has a "Delete older than N days" control to keep the database tidy. The log file at `/home/pi/weatherpi.log` rotates automatically at 5 MB (3 archives kept).

---

## Project structure

```
fldigi-venv/
├── navtex_logger.py      # Main daemon — polls FLdigi, writes SQLite, serves Flask UI
├── wordlist.py           # Maritime lexicon + German umlaut correction
├── synop_decoder.py      # WMO bulletin decoder (SYNOP, BBXX, METAR, TAF, etc.)
├── install.sh            # One-shot installer
├── requirements.txt      # Python dependencies (Flask only)
├── templates/
│   └── index.html        # Web UI (Jinja2 + vanilla JS, inline CSS)
├── data/
│   ├── schedule_prog1.csv   # DWD Programme 1 transmission schedule
│   └── schedule_prog2.csv   # DWD Programme 2 transmission schedule
├── systemd/              # Service files (copied to /etc/systemd/system/ by installer)
│   ├── fldigi-navtex.service
│   ├── fldigi-rtty450.service
│   ├── fldigi-rtty85.service
│   └── navtex-logger.service
└── migrate_autocorrect.py   # One-shot migration utility (existing databases)
```

---

## Database

SQLite at `/home/pi/navtex_messages.db` (WAL mode). Schema:

```sql
CREATE TABLE messages (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp         TEXT,    -- ISO 8601, UTC
    msg_type          TEXT,    -- FORECAST, WARNING, SYNOP, BBXX, NAVTEX, ...
    profile           TEXT,    -- rtty450 | rtty85 | navtex
    station           TEXT,    -- WMO ID or 4-char NAVTEX identifier (B1B2NN)
    snr               REAL,    -- currently unused
    content           TEXT UNIQUE,
    content_corrected TEXT,    -- umlaut-corrected version (corrections in [brackets])
    quality           TEXT,    -- good | truncated | fragment | unknown
    frequency         TEXT,    -- navtex_518 | navtex_490 | rtty_prog1 | rtty_prog2 | rtty_lw
    decoded_json      TEXT     -- structured JSON from synop_decoder, or NULL
);
```

---

## Troubleshooting

**Logger won't start / XML-RPC connection refused**
- Check that a FLdigi service is running: `sudo systemctl status fldigi-navtex.service`
- Verify XML-RPC is enabled in FLdigi: Configure → XML-RPC → port 7362
- Test connectivity: `python3 fldigi-venv/test_single_call.py`

**No messages appearing**
- Check the live decode panel — if it shows signal, FLdigi is connected
- Verify your receiver is tuned to the correct frequency and mode (USB)
- Check signal with the FLdigi waterfall

**Profile switch fails / times out**
- FLdigi takes 10–15 seconds to restart after a profile switch — this is normal
- If it times out, check `sudo journalctl -u fldigi-navtex.service -n 20`

**Log file**: `/home/pi/weatherpi.log`

---

## Notes on FLdigi version

The installer uses `apt install fldigi` which provides **FLdigi 4.1.x** on Raspberry Pi OS Bookworm. This version includes XML-RPC support and works fully with WeatherPi.

If you prefer the latest version (4.2.x), you can compile from source following the [FLdigi build instructions](http://www.w1hkj.com/files/fldigi/). After compiling, update the `ExecStart` path in the service files from `/usr/bin/fldigi` to `/usr/local/bin/fldigi`.

---

## License

MIT
