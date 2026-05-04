#!/bin/bash
# Defensys - Start All Services
# This script starts all three components:
# 1. Gate Service (Bluetooth handler)
# 2. Webserver (Flask app)
# 3. Face Recognition (Camera watcher)

cd "$(dirname "$0")"

export BT_DEVICE_ADDR="40:91:51:FD:FC:F2"
export DISPLAY=:0

echo "=================================="
echo "  Defensys Gate System Startup"
echo "=================================="

# Check Cloudflare tunnel
if systemctl is-active --quiet cloudflared; then
    echo "[✓] Cloudflare Tunnel active"
else
    echo "[!] WARNING: cloudflared not running (sudo systemctl start cloudflared)"
fi

# Kill any existing processes
echo "[*] Stopping existing services..."
pkill -f "gate_service.py" 2>/dev/null
pkill -f "app.py" 2>/dev/null
pkill -f "face_gate.py" 2>/dev/null
sleep 2

# Start Gate Service (Bluetooth handler)
echo "[1/3] Starting Gate Service..."
python3 gate_service.py &
GATE_PID=$!
sleep 3

# Check if gate service is running
if ! kill -0 $GATE_PID 2>/dev/null; then
    echo "[!] Gate service failed to start!"
    exit 1
fi
echo "[✓] Gate Service running (PID: $GATE_PID)"

# Start Webserver
echo "[2/3] Starting Webserver..."
cd webserver
.venv/bin/python app.py &
WEB_PID=$!
cd ..
sleep 3

if ! kill -0 $WEB_PID 2>/dev/null; then
    echo "[!] Webserver failed to start!"
    kill $GATE_PID 2>/dev/null
    exit 1
fi
echo "[✓] Webserver running (PID: $WEB_PID)"

# Start Face Recognition
echo "[3/3] Starting Face Recognition..."
cd Face_Recongnition
.venv/bin/python face_gate.py watch --camera-id 0 --preview &
FACE_PID=$!
cd ..
sleep 2

echo ""
echo "=================================="
echo "  All Services Started!"
echo "=================================="
echo "  Gate Service:     PID $GATE_PID  (http://localhost:5050)"
echo "  Webserver:        PID $WEB_PID   (http://localhost:8000)"
echo "  Face Recognition: PID $FACE_PID"
echo "  Remote Access:    via Cloudflare Tunnel (CF dashboard)"
echo ""
echo "Press Ctrl+C to stop all services"
echo "=================================="

# Wait and handle Ctrl+C
trap "echo 'Stopping services...'; kill $GATE_PID $WEB_PID $FACE_PID 2>/dev/null; exit 0" SIGINT SIGTERM

wait
