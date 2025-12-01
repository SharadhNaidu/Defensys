#include <Arduino.h>
#include <BluetoothSerial.h>
#include <ESP32Servo.h>
#include <Keypad.h>

#ifndef LED_BUILTIN
#define LED_BUILTIN 2
#endif

// ==================== Configuration ====================
static const char *kBtDeviceName = "DefensysGate";
static const int kServoPin = 18;  // GPIO18 for servo
static const int kClosedAngle = 10;
static const int kOpenAngle = 90;
static const uint32_t kHoldOpenMillis = 3500;

// Keypad unlock code (auto-submits when complete)
static const char *kUnlockCode = "1234";
static const int kCodeLength = 4;
static const uint32_t kCodeTimeoutMillis = 5000;  // Reset after 5 sec of no input

// Lockout settings
static const int kMaxWrongAttempts = 3;
static const uint32_t kLockoutMillis = 5 * 60 * 1000;  // 5 minutes lockout

// ==================== Keypad Setup ====================
// 4x4 Matrix Keypad wiring (adjust pins as needed for your setup)
// ROW pins: GPIO 13, 12, 14, 27 (directly connect rows to these pins)
// COL pins: GPIO 26, 25, 33, 32 (directly connect columns to these pins)

const byte ROWS = 4;
const byte COLS = 4;

char keys[ROWS][COLS] = {
  {'1', '2', '3', 'A'},
  {'4', '5', '6', 'B'},
  {'7', '8', '9', 'C'},
  {'*', '0', '#', 'D'}
};

// ESP32 GPIO pins for keypad
byte rowPins[ROWS] = {13, 12, 14, 27};  // Connect to keypad row pins
byte colPins[COLS] = {26, 25, 33, 32};  // Connect to keypad column pins

Keypad keypad = Keypad(makeKeymap(keys), rowPins, colPins, ROWS, COLS);

// ==================== Global Variables ====================
BluetoothSerial SerialBT;
Servo gateServo;
unsigned long lastOpenCommand = 0;
bool gateOpen = false;

// Keypad code entry
char enteredCode[10] = "";
int codeIndex = 0;
unsigned long lastKeyPress = 0;

// Lockout tracking
int wrongAttempts = 0;
unsigned long lockoutStartTime = 0;
bool isLockedOut = false;

// ==================== Gate Control ====================
void moveGate(bool open)
{
  int target = open ? kOpenAngle : kClosedAngle;
  gateServo.write(target);
  gateOpen = open;
  digitalWrite(LED_BUILTIN, open ? HIGH : LOW);
}

// ==================== Keypad Functions ====================
void resetCodeEntry()
{
  memset(enteredCode, 0, sizeof(enteredCode));
  codeIndex = 0;
}

void checkLockout()
{
  if (isLockedOut)
  {
    unsigned long elapsed = millis() - lockoutStartTime;
    if (elapsed >= kLockoutMillis)
    {
      isLockedOut = false;
      wrongAttempts = 0;
      Serial.println(F("[KEYPAD] Lockout expired - keypad unlocked"));
    }
  }
}

unsigned long getRemainingLockoutSeconds()
{
  if (!isLockedOut) return 0;
  unsigned long elapsed = millis() - lockoutStartTime;
  if (elapsed >= kLockoutMillis) return 0;
  return (kLockoutMillis - elapsed) / 1000;
}

void handleKeyPress(char key)
{
  unsigned long now = millis();
  
  // Check if locked out
  checkLockout();
  if (isLockedOut)
  {
    unsigned long remaining = getRemainingLockoutSeconds();
    Serial.printf("[KEYPAD] LOCKED! %lu seconds remaining\n", remaining);
    
    // Flash LED rapidly to indicate lockout
    for (int i = 0; i < 5; i++)
    {
      digitalWrite(LED_BUILTIN, HIGH);
      delay(50);
      digitalWrite(LED_BUILTIN, LOW);
      delay(50);
    }
    return;
  }
  
  // Reset if timeout exceeded
  if (codeIndex > 0 && (now - lastKeyPress) > kCodeTimeoutMillis)
  {
    Serial.println(F("[KEYPAD] Timeout - code reset"));
    resetCodeEntry();
  }
  
  lastKeyPress = now;
  
  // Handle special keys
  if (key == '*')
  {
    // Clear/reset code
    resetCodeEntry();
    Serial.println(F("[KEYPAD] Code cleared"));
    return;
  }
  else if (key == '#')
  {
    // Manual submit (optional, code auto-submits)
    Serial.println(F("[KEYPAD] Manual submit"));
    // Fall through to check
  }
  else if (key >= '0' && key <= '9')
  {
    // Add digit to code
    if (codeIndex < kCodeLength)
    {
      enteredCode[codeIndex++] = key;
      enteredCode[codeIndex] = '\0';
      
      // Show partial code (masked)
      Serial.printf("[KEYPAD] Digit entered: ");
      for (int i = 0; i < codeIndex; i++) Serial.print("*");
      Serial.println();
    }
  }
  else
  {
    // Ignore A, B, C, D keys
    return;
  }
  
  // Auto-submit when code length reached
  if (codeIndex == kCodeLength)
  {
    if (strcmp(enteredCode, kUnlockCode) == 0)
    {
      Serial.println(F("[KEYPAD] ✓ Correct code - GATE OPENING"));
      wrongAttempts = 0;  // Reset wrong attempts on success
      moveGate(true);
      lastOpenCommand = millis();
      
      // Notify via Bluetooth if connected
      if (SerialBT.hasClient())
      {
        SerialBT.println(F("KEYPAD UNLOCK"));
      }
    }
    else
    {
      wrongAttempts++;
      Serial.printf("[KEYPAD] ✗ Wrong code (attempt %d/%d)\n", wrongAttempts, kMaxWrongAttempts);
      
      // Check if should lockout
      if (wrongAttempts >= kMaxWrongAttempts)
      {
        isLockedOut = true;
        lockoutStartTime = millis();
        Serial.println(F("[KEYPAD] ⚠ TOO MANY ATTEMPTS - LOCKED FOR 5 MINUTES"));
        
        // Long LED flash to indicate lockout
        for (int i = 0; i < 10; i++)
        {
          digitalWrite(LED_BUILTIN, HIGH);
          delay(200);
          digitalWrite(LED_BUILTIN, LOW);
          delay(200);
        }
      }
      else
      {
        // Quick LED flash to indicate wrong code
        for (int i = 0; i < 3; i++)
        {
          digitalWrite(LED_BUILTIN, HIGH);
          delay(100);
          digitalWrite(LED_BUILTIN, LOW);
          delay(100);
        }
      }
    }
    resetCodeEntry();
  }
}

// ==================== Bluetooth Command Handler ====================

void handleCommand(const String &cmd)
{
  if (cmd.equalsIgnoreCase("OPEN"))
  {
    moveGate(true);
    lastOpenCommand = millis();
    SerialBT.println(F("ACK OPEN"));
    Serial.println(F("[CMD] OPEN executed"));
  }
  else if (cmd.equalsIgnoreCase("CLOSE"))
  {
    moveGate(false);
    SerialBT.println(F("ACK CLOSE"));
    Serial.println(F("[CMD] CLOSE executed"));
  }
  else if (cmd.equalsIgnoreCase("PING"))
  {
    SerialBT.println(F("ACK PONG"));
  }
  else if (cmd.equalsIgnoreCase("STATUS"))
  {
    SerialBT.println(gateOpen ? F("STATUS OPEN") : F("STATUS CLOSED"));
  }
  else
  {
    SerialBT.println(F("ERR UNKNOWN_CMD"));
  }
}

void setup()
{
  pinMode(LED_BUILTIN, OUTPUT);
  
  // Allow allocation of all timers for servo
  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);
  ESP32PWM::allocateTimer(2);
  ESP32PWM::allocateTimer(3);
  
  gateServo.setPeriodHertz(50);  // Standard 50Hz servo
  gateServo.attach(kServoPin, 500, 2400);  // Typical servo pulse width
  moveGate(false);

  Serial.begin(115200);
  Serial.println();
  Serial.println(F("============================================"));
  Serial.println(F("       DEFENSYS GATE CONTROLLER"));
  Serial.println(F("============================================"));

  if (!SerialBT.begin(kBtDeviceName))
  {
    Serial.println(F("Bluetooth init failed"));
    while (true)
    {
      delay(1000);
    }
  }
  Serial.print(F("Bluetooth: "));
  Serial.println(kBtDeviceName);
  Serial.println(F("Keypad: Ready (4 digits, auto-submit)"));
  Serial.println(F("Lockout: 3 wrong attempts = 5 min lock"));
  Serial.println(F("Servo: GPIO 18"));
  Serial.println(F("============================================"));
  Serial.println(F("Keypad Wiring:"));
  Serial.println(F("  Rows -> GPIO 13, 12, 14, 27"));
  Serial.println(F("  Cols -> GPIO 26, 25, 33, 32"));
  Serial.println(F("============================================"));
}

void loop()
{
  // Check lockout status periodically
  checkLockout();
  
  // Check for keypad input
  char key = keypad.getKey();
  if (key)
  {
    handleKeyPress(key);
  }
  
  // Check for Bluetooth commands
  if (SerialBT.available())
  {
    String incoming = SerialBT.readStringUntil('\n');
    incoming.trim();
    if (incoming.length())
    {
      Serial.printf("[BT RX] %s\n", incoming.c_str());
      handleCommand(incoming);
    }
  }

  // Auto-close gate after timeout
  if (gateOpen && (millis() - lastOpenCommand) > kHoldOpenMillis)
  {
    moveGate(false);
    if (SerialBT.hasClient())
    {
      SerialBT.println(F("AUTO CLOSE"));
    }
    Serial.println(F("[AUTO] Gate closed after timeout"));
  }
  
  // Reset keypad code if timeout (only if not locked out)
  if (!isLockedOut && codeIndex > 0 && (millis() - lastKeyPress) > kCodeTimeoutMillis)
  {
    Serial.println(F("[KEYPAD] Timeout - code reset"));
    resetCodeEntry();
  }
}
