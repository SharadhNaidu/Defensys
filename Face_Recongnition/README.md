# Face Recognition (Step 1)

Minimal live face-recognition loop for the gate project running on a Raspberry Pi 4B with Ubuntu 22.04. This stage prepares the Pi to (1) enroll trusted faces and (2) recognise them in real time through a USB camera. Later stages can plug into the notifier stub to trigger the ESP32 over Bluetooth.

The pipeline now pairs OpenCV's Res10 SSD face detector with a lightweight MobileFaceNet (ONNX) embedder executed via ONNX Runtime, keeping everything CPU-friendly without the `dlib` dependency. Recognised faces can optionally trigger the ESP32 gate over Bluetooth when the relevant environment variables are set.

## Dependencies

Install system packages first:

```bash
sudo apt update
sudo apt install python3-opencv python3-pip python3-venv libatlas-base-dev
```
The Python stack relies on OpenCV's DNN module, NumPy, and ONNX Runtime. No `dlib` build is required anymore.

Optional Bluetooth unlock (shared with the webserver) requires PyBluez, already listed in `requirements.txt`, and the following environment variables:

```bash
export BT_DEVICE_ADDR="AA:BB:CC:DD:EE:FF"
export BT_CHANNEL=1
export BT_TIMEOUT=4.0
export BT_COOLDOWN=5.0
```

Then install the Python dependencies listed in `requirements.txt` (virtual environment recommended):

```bash
cd Face_Recongnition
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

## Directory layout

```
Face_Recongnition/
├── face_gate.py          # CLI for enrollment + live recognition
├── requirements.txt      # Python dependencies
├── models/               # Auto-downloaded detector + MobileFaceNet ONNX
└── data/
    ├── face_db.json      # Auto-created database of embeddings
    └── known_faces/      # Captured raw frames organised per user
```

## Enrolling faces

You can load existing images or capture samples from the USB camera (any `/dev/video*`). Examples below assume the repo root.

```bash
# Using existing image directory
python face_gate.py --db data/face_db.json enroll --name Alice --images data/known_faces/Alice

# Capture 5 fresh samples while previewing the feed (press q to abort)
python face_gate.py enroll --name Bob --capture --samples 5 --preview
```

Tips:

- Keep each sample front-lit and centered. The script only keeps frames where the SSD detector finds a face.
- You can pass multiple `--images` directories/files at once. The command replaces previous encodings for that label.

## Running live recognition

```bash
python face_gate.py recognize --camera-id 0 --preview
```

Important switches:

- `--resize 0.5` downsamples frames to cut CPU load (default 0.5 works well on a Pi 4B).
- `--stride 2` runs the detector every other frame. Increase the stride if you still need more headroom.
- `--threshold` controls the maximum cosine distance between embeddings (lower values = stricter matches). Start with 0.38 and tune per dataset.
- The first run will download the OpenCV SSD detector weights and the MobileFaceNet ONNX file into `Face_Recongnition/models/`.
- If `BT_DEVICE_ADDR` is exported, every successful match triggers the ESP32 unlock command (rate-limited by `BT_COOLDOWN`). Otherwise the notifier just logs to stdout.

Whenever a known face is matched you will see a `[GateNotifier]` log. Replace the `GateNotifier` stub in `face_gate.py` later to send the Bluetooth unlock command to the ESP32.

## Next steps

1. **Webserver (Step 2):** expose endpoints to upload face images, list enrolled users, and trigger recognition.
2. **ESP32 link (Step 3):** implement Bluetooth Low Energy or Classic message handling in `GateNotifier` so the Pi can issue an `OPEN` command when a known face is present.
