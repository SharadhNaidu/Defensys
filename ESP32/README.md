# ESP32 – Defensys Gate Servo

BluetoothSerial firmware that listens for simple text commands from the Raspberry Pi and drives a servo connected to GPIO18 (signal) with external power for VCC/GND. Also includes a 4x4 keypad for backup manual entry.

## Hardware

### Servo
- ESP32 DevKit (tested with ESP32-WROOM).
- Servo signal -> GPIO18 (D18). Power the servo from a dedicated 5V rail (shared ground with ESP32).
- Optional: connect the built-in LED (GPIO2) to observe open/closed state (ON = gate open).

### 4x4 Matrix Keypad
Connect a standard 4x4 membrane keypad to the ESP32:

| Keypad Pin | ESP32 GPIO | Description |
|------------|------------|-------------|
| Row 1      | GPIO 13    | First row   |
| Row 2      | GPIO 12    | Second row  |
| Row 3      | GPIO 14    | Third row   |
| Row 4      | GPIO 27    | Fourth row  |
| Col 1      | GPIO 26    | First col   |
| Col 2      | GPIO 25    | Second col  |
| Col 3      | GPIO 33    | Third col   |
| Col 4      | GPIO 32    | Fourth col  |

**Keypad Layout:**
```
[1] [2] [3] [A]
[4] [5] [6] [B]
[7] [8] [9] [C]
[*] [0] [#] [D]
```

## Unlock Methods

### 1. Bluetooth (Primary)
Commands sent from Raspberry Pi via Bluetooth.

### 2. Keypad (Backup)
- **Default Code:** `1234`
- **Auto-submit:** Code automatically submits when 4 digits are entered
- **Clear:** Press `*` to clear and start over
- **Timeout:** Code resets after 5 seconds of no input
- **Wrong code:** LED flashes 3 times

## Commands

The sketch advertises as `DefensysGate`. Supported newline-terminated commands over Bluetooth SPP:

| Command | Action |
|---------|--------|
| `OPEN`  | Rotate to the configured open angle (90°) and auto-close after 3.5 s |
| `CLOSE` | Immediately return to the closed angle (10°) |
| `STATUS`| Respond with `STATUS OPEN` or `STATUS CLOSED` |
| `PING`  | Respond with `ACK PONG` |

Responses are text lines prefixed with `ACK`, `STATUS`, `KEYPAD UNLOCK`, or `ERR`.

## Building

1. Open `GateServoBluetooth/` in PlatformIO or Arduino IDE.
2. Board: `ESP32 Dev Module`, Flash @ 80 MHz, default partition.
3. Libraries required:
   - `ESP32Servo` (for servo control)
   - `Keypad` (for matrix keypad)
4. Upload, then monitor the serial output at 115200 baud for diagnostics.

## Pairing with the Pi

1. Boot the ESP32; it starts advertising as `DefensysGate`.
2. On the Raspberry Pi run `bluetoothctl`, `scan on`, and note the MAC.
3. `pair`, `trust`, and (optionally) `connect` to the board.
4. Export `BT_DEVICE_ADDR="AA:BB:CC:DD:EE:FF"` for both the recognition script and Flask webserver.

## Customisation

- **Servo angles:** Adjust `kOpenAngle`, `kClosedAngle` in `main.cpp`
- **Hold time:** Change `kHoldOpenMillis` (default 3500ms)
- **Keypad code:** Change `kUnlockCode` (default "1234")
- **Keypad pins:** Modify `rowPins[]` and `colPins[]` arrays if using different GPIOs
- If you prefer BLE, swap `BluetoothSerial` for NimBLE and update the Pi code to use a BLE client (not included here).
