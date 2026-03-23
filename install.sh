#!/usr/bin/env bash
# WeatherPi install script
# Tested on Raspberry Pi OS Bookworm (64-bit), user: pi
set -e

INSTALL_DIR="/home/pi/fldigi-venv"
VENV_PYTHON="$INSTALL_DIR/bin/python3"

echo "=== WeatherPi installer ==="
echo

# ── 1. System packages ────────────────────────────────────────────────────────
echo "[1/5] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y fldigi python3 python3-pip python3-venv

# Detect fldigi path (apt = /usr/bin, compiled from source = /usr/local/bin)
FLDIGI_BIN=$(which fldigi)
echo "      fldigi found at: $FLDIGI_BIN"

# ── 2. Python virtual environment ─────────────────────────────────────────────
echo "[2/5] Setting up Python virtual environment..."
if [ ! -f "$VENV_PYTHON" ]; then
    python3 -m venv "$INSTALL_DIR"
fi
"$VENV_PYTHON" -m pip install --quiet --upgrade pip
"$VENV_PYTHON" -m pip install --quiet -r "$INSTALL_DIR/requirements.txt"

# ── 3. FLdigi config directories ──────────────────────────────────────────────
echo "[3/5] Creating FLdigi config directories..."
mkdir -p /home/pi/.fldigi-rtty450
mkdir -p /home/pi/.fldigi-rtty85
mkdir -p /home/pi/.fldigi-navtex

# ── 4. Systemd service files ──────────────────────────────────────────────────
echo "[4/5] Installing systemd services..."

for SVC in fldigi-rtty450 fldigi-rtty85 fldigi-navtex; do
    # Patch fldigi path in service file to match this installation
    sed "s|/usr/bin/fldigi|$FLDIGI_BIN|g" \
        "$INSTALL_DIR/systemd/$SVC.service" \
        | sudo tee "/etc/systemd/system/$SVC.service" > /dev/null
done

sudo cp "$INSTALL_DIR/systemd/navtex-logger.service" \
        /etc/systemd/system/navtex-logger.service

sudo systemctl daemon-reload
sudo systemctl enable navtex-logger.service

# ── 5. Done ───────────────────────────────────────────────────────────────────
echo "[5/5] Done."
echo
echo "Next steps:"
echo
echo "  a) Configure FLdigi for each profile — run each command, configure"
echo "     the modem in the FLdigi UI, then close it:"
echo
echo "     fldigi --config-dir /home/pi/.fldigi-navtex   (modem: NAVTEX, carrier 1000 Hz)"
echo "     fldigi --config-dir /home/pi/.fldigi-rtty450  (modem: RTTY, shift 450 Hz, carrier 995 Hz)"
echo "     fldigi --config-dir /home/pi/.fldigi-rtty85   (modem: RTTY, shift 85 Hz,  carrier 995 Hz)"
echo
echo "  b) Start your first FLdigi profile:"
echo "     sudo systemctl start fldigi-navtex.service"
echo
echo "  c) Start the WeatherPi logger:"
echo "     sudo systemctl start navtex-logger.service"
echo
echo "  d) Open the web UI:"
echo "     http://$(hostname -I | awk '{print $1}'):8080"
echo
