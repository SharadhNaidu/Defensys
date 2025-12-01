# Defensys - Intelligent Gate Access Control System

> **Context Document for AI Models and Developers**
> 
> This document provides comprehensive context about the Defensys project, its architecture, components, and how they interact. Use this as a reference for understanding the codebase and making modifications.

---

## 📋 Project Overview

**Defensys** is a multi-component smart gate access control system designed to run on a Raspberry Pi 4B. It combines:
- **Face recognition** for automated, hands-free access
- **Web-based administration** for managing user profiles
- **Bluetooth-controlled hardware** (ESP32 + servo) for physical gate operation
- **Keypad backup** for manual PIN-based entry

### Primary Use Case
A security gate that automatically unlocks when it recognizes an authorized person's face, while also providing manual override options via a web dashboard or physical keypad.

---

## 🏗️ System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        USER INTERFACES                          │
├─────────────────┬─────────────────┬─────────────────────────────┤
│   Web Dashboard │  Face Camera    │     Physical Keypad         │
│   (Port 8000)   │  (USB Webcam)   │     (4x4 Matrix)            │
└────────┬────────┴────────┬────────┴─────────────┬───────────────┘
         │                 │                       │
         ▼                 ▼                       │
┌─────────────────┐ ┌─────────────────┐            │
│   Webserver     │ │ Face Recognition│            │
│   (Flask)       │ │   (OpenCV/ONNX) │            │
│   Port 8000     │ │   Port 5051     │            │
└────────┬────────┘ └────────┬────────┘            │
         │                   │                     │
         └─────────┬─────────┘                     │
                   ▼                               │
         ┌─────────────────┐                       │
         │  Gate Service   │                       │
         │ (HTTP→Bluetooth)│                       │
         │   Port 5050     │                       │
         └────────┬────────┘                       │
                  │                                │
                  │ Bluetooth RFCOMM               │
                  ▼                                ▼
         ┌─────────────────────────────────────────┐
         │           ESP32 Controller              │
         │  • Bluetooth Serial (DefensysGate)      │
         │  • Servo Motor (GPIO18)                 │
         │  • 4x4 Keypad Input                     │
         └─────────────────────────────────────────┘
```

---

## 📁 Directory Structure

```
Defensys/
├── context.md              # This file - project documentation
├── gate_service.py         # Central Bluetooth communication service
├── start_all.sh            # Script to launch all services
├── .gitignore
│
├── ESP32/                  # Microcontroller firmware
│   ├── README.md
│   └── GateServoBluetooth/
│       ├── platformio.ini  # PlatformIO build configuration
│       └── src/
│           └── main.cpp    # ESP32 firmware (Bluetooth + Servo + Keypad)
│
├── Face_Recongnition/      # Face recognition service
│   ├── face_gate.py        # Main recognition script (CLI)
│   ├── requirements.txt    # Python dependencies
│   ├── README.md
│   ├── data/
│   │   ├── face_db.json    # Serialized face embeddings database
│   │   └── known_faces/    # Captured face images per user
│   └── models/             # ML models (auto-downloaded)
│       ├── deploy.prototxt
│       ├── res10_300x300_ssd_iter_140000_fp16.caffemodel
│       └── face_recognition_sface.onnx
│
└── webserver/              # Admin web console
    ├── app.py              # Flask application
    ├── requirements.txt
    ├── README.md
    ├── database.db         # SQLite database (profiles, logs)
    ├── static/
    │   ├── css/main.css
    │   └── js/
    │       ├── capture.js
    │       └── dashboard.js
    ├── templates/
    │   ├── layout.html
    │   ├── login.html
    │   ├── dashboard.html
    │   └── edit_profile.html
    └── uploads/            # Stored profile images + metadata JSON
```

---

## 🔧 Component Details

### 1. Gate Service (`gate_service.py`)

**Purpose:** Central Bluetooth communication hub that prevents concurrent Bluetooth access conflicts.

**Why it exists:** Both the webserver and face recognition need to send commands to the ESP32. Bluetooth RFCOMM doesn't handle concurrent connections well, so this service serializes all requests.

**Key Features:**
- HTTP server on port 5050
- Thread-safe Bluetooth access with mutex lock
- Command cooldown (3 seconds between OPEN commands)
- Endpoints:
  - `GET /health` - Service health check
  - `GET /ping` - Ping ESP32 for connectivity test
  - `POST /unlock` - Send OPEN command (body: `{actor, reason}`)

**Configuration (Environment Variables):**
```bash
BT_DEVICE_ADDR="68:25:DD:33:CD:D6"  # ESP32 Bluetooth MAC
BT_CHANNEL=1                         # RFCOMM channel
BT_TIMEOUT=8.0                       # Connection timeout
GATE_SERVICE_PORT=5050               # HTTP port
```

---

### 2. Face Recognition (`Face_Recongnition/face_gate.py`)

**Purpose:** Real-time face detection and recognition using a USB webcam.

**Technology Stack:**
- **Face Detection:** OpenCV DNN with Res10 SSD (Caffe model)
- **Face Embedding:** MobileFaceNet via ONNX Runtime
- **Matching:** Cosine similarity with configurable threshold

**Key Classes:**
- `FaceDetector` - Wraps OpenCV DNN for face detection
- `FaceEmbedder` - Generates 128D face embeddings using ONNX
- `FaceDatabase` - JSON-based storage for name↔embedding mappings
- `GateNotifier` - Sends unlock requests when faces match

**CLI Commands:**
```bash
# Enroll a new person from images
python face_gate.py enroll --name "Alice" --images ./photos/

# Enroll via live camera capture
python face_gate.py enroll --name "Bob" --capture --samples 5 --preview

# Run live recognition
python face_gate.py recognize --camera-id 0 --preview --threshold 0.38

# Watch mode (continuous recognition)
python face_gate.py watch --camera-id 0 --preview
```

**Key Parameters:**
- `--threshold` (default 0.38): Maximum cosine distance for match
- `--resize` (default 0.5): Frame downscale ratio for performance
- `--stride` (default 2): Run detector every N frames

**Video Stream:** Provides MJPEG stream on port 5051 at `/video`

---

### 3. Webserver (`webserver/app.py`)

**Purpose:** Admin dashboard for profile management and manual gate control.

**Technology Stack:**
- Flask 3.0.3
- SQLite for profile and log storage
- Jinja2 templates with monochrome Consolas UI

**Features:**
- **Authentication:** Hardcoded admin/admin123 (session-based)
- **Profile CRUD:** Create, edit, delete user profiles with face images
- **Image Upload:** File upload or live webcam capture via `getUserMedia`
- **Gate Control:** Manual unlock button
- **Audit Log:** Records all unlock events with actor and timestamp
- **Live Feed:** Proxies MJPEG from face recognition service
- **Ngrok Integration:** Optional tunnel for remote access

**Key Routes:**
| Route | Method | Description |
|-------|--------|-------------|
| `/login` | GET/POST | Authentication |
| `/dashboard` | GET | Main profile management UI |
| `/api/profiles` | GET/POST | Profile CRUD API |
| `/api/profiles/<id>` | PUT/DELETE | Update/delete profile |
| `/api/unlock` | POST | Trigger gate unlock |
| `/api/logs` | GET | Retrieve audit logs |
| `/video` | GET | Proxy face recognition stream |

**Database Schema:**
```sql
-- profiles table
CREATE TABLE profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    image_path TEXT NOT NULL,
    updated_at REAL NOT NULL
);

-- gate_logs table  
CREATE TABLE gate_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    created_at REAL NOT NULL
);
```

---

### 4. ESP32 Firmware (`ESP32/GateServoBluetooth/src/main.cpp`)

**Purpose:** Physical gate controller with multiple unlock methods.

**Hardware Requirements:**
- ESP32 DevKit (ESP32-WROOM)
- Servo motor (signal on GPIO18)
- 4x4 matrix keypad (optional)
- External 5V power for servo

**Bluetooth Commands:**
| Command | Response | Action |
|---------|----------|--------|
| `OPEN` | `ACK OPEN` | Open gate, auto-close after 3.5s |
| `CLOSE` | `ACK CLOSE` | Immediately close gate |
| `STATUS` | `STATUS OPEN/CLOSED` | Report current state |
| `PING` | `ACK PONG` | Connectivity test |

**Keypad Features:**
- Default PIN: `1234`
- Auto-submit when 4 digits entered
- `*` to clear entry
- 5-second timeout resets entry
- 3 wrong attempts → 5-minute lockout

**Pin Mapping:**
```
Servo Signal: GPIO18
Keypad Rows:  GPIO 13, 12, 14, 27
Keypad Cols:  GPIO 26, 25, 33, 32
Status LED:   GPIO 2 (built-in)
```

**Configuration Constants:**
```cpp
static const char *kBtDeviceName = "DefensysGate";
static const int kServoPin = 18;
static const int kClosedAngle = 10;
static const int kOpenAngle = 90;
static const uint32_t kHoldOpenMillis = 3500;
static const char *kUnlockCode = "1234";
```

---

## 🚀 Startup & Deployment

### Quick Start (All Services)
```bash
./start_all.sh
```

This script:
1. Sets `BT_DEVICE_ADDR` environment variable
2. Kills any existing service processes
3. Starts Gate Service (port 5050)
4. Starts Webserver (port 8000)
5. Starts Face Recognition with preview

### Manual Startup
```bash
# Terminal 1: Gate Service
export BT_DEVICE_ADDR="68:25:DD:33:CD:D6"
python3 gate_service.py

# Terminal 2: Webserver
cd webserver
source .venv/bin/activate
python app.py

# Terminal 3: Face Recognition
cd Face_Recongnition
source .venv/bin/activate
python face_gate.py watch --camera-id 0 --preview
```

### Service Ports
| Service | Port | Purpose |
|---------|------|---------|
| Gate Service | 5050 | Bluetooth proxy |
| Webserver | 8000 | Admin dashboard |
| Face Recognition | 5051 | MJPEG video stream |

---

## 🔐 Security Considerations

### Current Limitations (Development Stage)
- **Hardcoded credentials:** admin/admin123
- **No HTTPS:** Plain HTTP for all services
- **Shared Ngrok token:** Embedded in code
- **No rate limiting:** On API endpoints

### Production Recommendations
1. Implement proper user authentication with hashed passwords
2. Use HTTPS with valid certificates
3. Add API rate limiting
4. Secure Bluetooth with PIN pairing
5. Use environment variables for all secrets
6. Implement session timeout

---

## 🔗 Data Flow Examples

### Face Recognition → Gate Open
```
1. Camera captures frame
2. face_gate.py detects face using Res10 SSD
3. Embedding generated via MobileFaceNet ONNX
4. Cosine similarity computed against face_db.json
5. If match found (distance ≤ threshold):
   → GateNotifier sends POST to gate_service:5050/unlock
6. gate_service.py acquires Bluetooth lock
7. OPEN command sent via RFCOMM to ESP32
8. ESP32 rotates servo to 90°, waits 3.5s, closes
```

### Web Dashboard → Gate Open
```
1. Admin clicks "Unlock" button
2. JavaScript sends POST to /api/unlock
3. Flask app calls GateController.unlock()
4. HTTP request to gate_service:5050/unlock
5. gate_service.py sends OPEN via Bluetooth
6. Gate opens, log entry created
```

### Keypad → Gate Open
```
1. User enters 4-digit code on keypad
2. ESP32 validates against kUnlockCode
3. If correct: servo opens, LED on
4. Auto-close after 3.5 seconds
5. If wrong 3 times: 5-minute lockout
```

---

## 📦 Dependencies

### Python (Face Recognition)
```
opencv-python-headless==4.10.0.84
numpy
onnxruntime
```

### Python (Webserver)
```
Flask==3.0.3
python-dotenv==1.0.1
opencv-python-headless==4.10.0.84
numpy
pyngrok
```

### ESP32 (PlatformIO)
```
ESP32Servo
Keypad
BluetoothSerial (built-in)
```

---

## 🛠️ Development Notes

### Adding a New Profile via Web
1. Login at http://localhost:8000
2. Click "Add Profile"
3. Enter name, upload/capture photo
4. Image saved to `webserver/uploads/`
5. Metadata JSON created alongside image
6. Profile entry added to SQLite

### Syncing Profiles to Face Recognition
Currently manual - copy images from `webserver/uploads/` to `Face_Recongnition/data/known_faces/` and re-run enrollment:
```bash
python face_gate.py enroll --name "Username" --images ../webserver/uploads/user_photo.jpg
```

### Modifying Servo Angles
Edit `ESP32/GateServoBluetooth/src/main.cpp`:
```cpp
static const int kClosedAngle = 10;  // Closed position
static const int kOpenAngle = 90;    // Open position
```

### Changing Recognition Threshold
More strict (fewer false positives):
```bash
python face_gate.py recognize --threshold 0.30
```
More lenient (fewer misses):
```bash
python face_gate.py recognize --threshold 0.45
```

---

## 🐛 Troubleshooting

### Bluetooth Connection Issues
```bash
# Check if ESP32 is discoverable
bluetoothctl scan on

# Re-pair the device
bluetoothctl remove 68:25:DD:33:CD:D6
bluetoothctl pair 68:25:DD:33:CD:D6
bluetoothctl trust 68:25:DD:33:CD:D6
```

### Camera Not Found
```bash
# List available cameras
ls /dev/video*

# Test camera
ffplay /dev/video0
```

### Models Not Downloading
```bash
# Manually download
cd Face_Recongnition/models
wget https://raw.githubusercontent.com/opencv/opencv/4.x/samples/dnn/face_detector/deploy.prototxt
wget https://github.com/opencv/opencv_3rdparty/raw/dnn_samples_face_detector_20180205_fp16/res10_300x300_ssd_iter_140000_fp16.caffemodel
wget https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx
```

---

## 📝 Future Enhancements

- [ ] Auto-sync profiles between webserver and face recognition
- [ ] REST API for external integrations
- [ ] MQTT support for IoT dashboards
- [ ] Multiple camera support
- [ ] Face anti-spoofing (liveness detection)
- [ ] BLE support as alternative to Classic Bluetooth
- [ ] User role management (admin vs operator)
- [ ] Export audit logs to CSV/PDF

---

## 📄 License

This project is for educational and personal use. Ensure compliance with local privacy laws when deploying face recognition systems.

---

*Last Updated: December 2024*
