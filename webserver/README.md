# Step 2 – Defensys Web Console

Monochrome Defensys admin console for the gate project, built for a Raspberry Pi 4B. The UI sticks to white backgrounds, black Consolas text, and provides:

- Login screen (`admin / admin123`).
- Dashboard to create, edit, or delete user profiles.
- Upload from disk or capture live frames via the connected USB camera using `getUserMedia`.
- Automatic storage of images inside `webserver/uploads/` plus per-upload metadata JSON and profile data inside `webserver/database.db`.
- Gate control buttons to send the unlock signal and to watch a live feed from the Pi's USB camera.
- An audit log that records every unlock button press with the operator name and timestamp.

Profiles created here can later sync with the recognition service (Step 1) or any backing store you prefer.

## Setup

```bash
cd webserver
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

Optionally set a stronger session secret, configure the USB camera index, and point the app at the ESP32 Bluetooth address (RFCOMM channel 1 by default):

```bash
export WEB_SECRET="some-long-random-string"
export CAMERA_ID=0  # defaults to 0
export BT_DEVICE_ADDR="AA:BB:CC:DD:EE:FF"  # set to your ESP32's Bluetooth MAC
export BT_CHANNEL=1      # BluetoothSerial uses RFCOMM channel 1
export BT_TIMEOUT=4.0    # Seconds to wait for ACK
```

> Tip: find the ESP32 address via `bluetoothctl scan on` while the board is powered.

## Run locally

```bash
python app.py
```

The server listens on `0.0.0.0:8000`. Browse to `http://<pi-ip>:8000` and sign in with admin / admin123.

### Pairing the ESP32 over Bluetooth

1. Flash the ESP32 sketch in `../ESP32/GateServoBluetooth/` (see that folder's README) so it advertises as `DefensysGate`.
2. On the Pi install Bluetooth tooling if needed: `sudo apt install bluetooth bluez bluez-tools`.
3. Use `bluetoothctl` to pair and trust the board:

	```bash
	bluetoothctl
	scan on                 # wait for DefensysGate and note its MAC
	pair AA:BB:CC:DD:EE:FF
	trust AA:BB:CC:DD:EE:FF
	connect AA:BB:CC:DD:EE:FF   # optional, verifies RFCOMM link
	exit
	```

4. Export `BT_DEVICE_ADDR` with that MAC and restart the Flask server.

## Using the dashboard

1. **Unlock / Live feed** – The top panel lets you send an unlock request (which now sends an `OPEN` command to the ESP32 over Bluetooth) and toggle a live MJPEG feed sourced from the Pi's USB webcam. Each successful unlock writes a log entry underneath with operator + timestamp.
2. **Add profile** – Enter a name, either upload a file or use the inline camera capture, then submit.
3. **Edit profile** – Click *Edit* on any card to change the name or replace the image (file upload or capture).
4. **Delete profile** – Use the delete button if a profile expires.

Every upload (file or live capture) stores an image under `webserver/uploads/<filename>.jpg` along with a JSON sibling (`<filename>.json`) that records profile id, name, original filename, source (upload/capture), and timestamps. SQLite metadata lives in `webserver/database.db`. Back these up if you plan to sync with the recognition pipeline.

## Exposing over the internet (ngrok)

The provided token can map the Pi to a temporary HTTPS URL:

```bash
ngrok config add-authtoken 36BsiY718Trzlo6g4gIJQaAfe9v_69W6DG3WLYvKfbYSAySQb
ngrok http 8000
```

Share the HTTPS endpoint only with trusted parties—the console provides full control over enrolled faces.

## Connecting to Step 1

- Mount or sync `webserver/uploads/` into `Face_Recongnition/data/known_faces/` if you want the Pi to pull newly added images for encoding.
- Alternatively, add an API endpoint later that transfers the files directly to the recognition process before retraining.
- The same Bluetooth env vars (`BT_DEVICE_ADDR`, etc.) are reused by the recognition loop so both the UI button and automatic detections can trigger the ESP32 servo.

## Next ideas

1. Replace the hardcoded gate controller stub with the actual ESP32/Bluetooth unlock routine.
2. Replace hardcoded credentials with a proper user table + hashed passwords.
3. Offer an API (REST or MQTT) for the ESP32 or future services to fetch the latest whitelist and gate logs.
4. Add background jobs to push new images straight into the recognition encoder.
