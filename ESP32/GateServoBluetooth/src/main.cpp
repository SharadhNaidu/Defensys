#include <Arduino.h>
#include <BluetoothSerial.h>
#include <ESP32Servo.h>
#include <Keypad.h>

#ifndef LED_BUILTIN
#define LED_BUILTIN 2
#endif

// ==================== Configuration ====================
static const char *kBtDeviceName = "DefensysGate";
static const int kServoPin = 18;

// Continuous rotation servo — detach to stop (no calibration needed)
static const int kServoForward = 110;  // open direction
static const int kServoReverse = 70;   // close direction
static const uint32_t kTravelMs       = 600;  // ms to travel ~90°
static const uint32_t kHoldOpenMillis = 4000; // hold open before auto-close

static const char *kUnlockCode = "1234";
static const int kCodeLength = 4;
static const uint32_t kCodeTimeoutMillis = 5000;

static const int kMaxWrongAttempts = 3;
static const uint32_t kLockoutMillis = 5 * 60 * 1000;

// ==================== Keypad Setup ====================
const byte ROWS = 4;
const byte COLS = 4;

char keys[ROWS][COLS] = {
  {'1', '2', '3', 'A'},
  {'4', '5', '6', 'B'},
  {'7', '8', '9', 'C'},
  {'*', '0', '#', 'D'}
};

byte rowPins[ROWS] = {13, 12, 14, 27};
byte colPins[COLS] = {26, 25, 33, 32};

Keypad keypad = Keypad(makeKeymap(keys), rowPins, colPins, ROWS, COLS);

// ==================== Global Variables ====================
BluetoothSerial SerialBT;
Servo gateServo;
unsigned long lastOpenCommand = 0;
bool gateOpen = false;

char enteredCode[10] = "";
int codeIndex = 0;
unsigned long lastKeyPress = 0;

int wrongAttempts = 0;
unsigned long lockoutStartTime = 0;
bool isLockedOut = false;

// ==================== LED Helpers ====================
void blinkLed(int times, int onMs = 200, int offMs = 200)
{
  for (int i = 0; i < times; i++)
  {
    digitalWrite(LED_BUILTIN, HIGH);
    delay(onMs);
    digitalWrite(LED_BUILTIN, LOW);
    if (i < times - 1) delay(offMs);
  }
}

// ==================== BT Connection Callback ====================
void btCallback(esp_spp_cb_event_t event, esp_spp_cb_param_t *param)
{
  if (event == ESP_SPP_SRV_OPEN_EVT)
  {
    // Client connected — blink twice then return to normal
    Serial.println(F("[BT] Client connected"));
    blinkLed(2, 200, 200);
    // Restore LED to reflect actual gate state
    digitalWrite(LED_BUILTIN, gateOpen ? HIGH : LOW);
  }
  else if (event == ESP_SPP_CLOSE_EVT)
  {
    Serial.println(F("[BT] Client disconnected"));
  }
}

// ==================== Gate Control ====================
void servoStop()
{
  gateServo.detach();  // cut PWM signal — CR servo truly stops, no calibration needed
}

void moveGate(bool open)
{
  digitalWrite(LED_BUILTIN, open ? HIGH : LOW);
  gateServo.attach(kServoPin, 544, 2400);
  gateServo.write(open ? kServoForward : kServoReverse);
  delay(kTravelMs);
  servoStop();
  gateOpen = open;
}

// ==================== Keypad Functions ====================
void resetCodeEntry()
{
  memset(enteredCode, 0, sizeof(enteredCode));
  codeIndex = 0;
}

void checkLockout()
{
  if (isLockedOut && (millis() - lockoutStartTime) >= kLockoutMillis)
  {
    isLockedOut = false;
    wrongAttempts = 0;
    Serial.println(F("[KEYPAD] Lockout expired"));
  }
}

unsigned long getRemainingLockoutSeconds()
{
  if (!isLockedOut) return 0;
  unsigned long elapsed = millis() - lockoutStartTime;
  return elapsed >= kLockoutMillis ? 0 : (kLockoutMillis - elapsed) / 1000;
}

void handleKeyPress(char key)
{
  unsigned long now = millis();
  checkLockout();

  if (isLockedOut)
  {
    Serial.printf("[KEYPAD] LOCKED! %lu seconds remaining\n", getRemainingLockoutSeconds());
    blinkLed(5, 50, 50);
    return;
  }

  if (codeIndex > 0 && (now - lastKeyPress) > kCodeTimeoutMillis)
  {
    Serial.println(F("[KEYPAD] Timeout - code reset"));
    resetCodeEntry();
  }

  lastKeyPress = now;

  if (key == '*')
  {
    resetCodeEntry();
    Serial.println(F("[KEYPAD] Code cleared"));
    return;
  }
  else if (key >= '0' && key <= '9')
  {
    if (codeIndex < kCodeLength)
    {
      enteredCode[codeIndex++] = key;
      enteredCode[codeIndex] = '\0';
      Serial.printf("[KEYPAD] Digit %d entered\n", codeIndex);
    }
  }
  else if (key != '#')
  {
    return;
  }

  if (codeIndex == kCodeLength)
  {
    if (strcmp(enteredCode, kUnlockCode) == 0)
    {
      Serial.println(F("[KEYPAD] Correct code - OPEN"));
      wrongAttempts = 0;
      moveGate(true);
      lastOpenCommand = millis();
      if (SerialBT.hasClient()) SerialBT.println(F("KEYPAD UNLOCK"));
    }
    else
    {
      wrongAttempts++;
      Serial.printf("[KEYPAD] Wrong code (%d/%d)\n", wrongAttempts, kMaxWrongAttempts);
      if (wrongAttempts >= kMaxWrongAttempts)
      {
        isLockedOut = true;
        lockoutStartTime = millis();
        Serial.println(F("[KEYPAD] LOCKED FOR 5 MINUTES"));
        blinkLed(10, 200, 200);
      }
      else
      {
        blinkLed(3, 100, 100);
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
    Serial.println(F("[CMD] OPEN"));
  }
  else if (cmd.equalsIgnoreCase("CLOSE"))
  {
    moveGate(false);
    SerialBT.println(F("ACK CLOSE"));
    Serial.println(F("[CMD] CLOSE"));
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

// ==================== Setup ====================
void setup()
{
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, LOW);

  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);
  ESP32PWM::allocateTimer(2);
  ESP32PWM::allocateTimer(3);

  gateServo.setPeriodHertz(50);
  gateServo.attach(kServoPin, 544, 2400);
  delay(50);
  servoStop();  // detach immediately — CR servo stops, no drift
  gateOpen = false;
  digitalWrite(LED_BUILTIN, LOW);

  Serial.begin(115200);
  Serial.println();
  Serial.println(F("============================================"));
  Serial.println(F("       DEFENSYS GATE CONTROLLER"));
  Serial.println(F("============================================"));

  if (!SerialBT.begin(kBtDeviceName))
  {
    Serial.println(F("Bluetooth init failed"));
    while (true) delay(1000);
  }

  SerialBT.register_callback(btCallback);

  Serial.println(F("Bluetooth ready: DefensysGate"));
  Serial.println(F("LED: slow blink = waiting for Pi, x2 = connected, solid = gate open"));
  Serial.println(F("============================================"));

  // Slow blink while waiting for Pi to connect
  xTaskCreate([](void *) {
    while (!SerialBT.hasClient()) {
      digitalWrite(LED_BUILTIN, HIGH); delay(800);
      digitalWrite(LED_BUILTIN, LOW);  delay(800);
    }
    vTaskDelete(NULL);
  }, "wait_bt", 1024, NULL, 1, NULL);
}

// ==================== Loop ====================
void loop()
{
  checkLockout();

  char key = keypad.getKey();
  if (key) handleKeyPress(key);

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

  if (gateOpen && (millis() - lastOpenCommand) > kHoldOpenMillis)
  {
    moveGate(false);
    if (SerialBT.hasClient()) SerialBT.println(F("AUTO CLOSE"));
    Serial.println(F("[AUTO] Gate closed"));
  }

  if (!isLockedOut && codeIndex > 0 && (millis() - lastKeyPress) > kCodeTimeoutMillis)
  {
    Serial.println(F("[KEYPAD] Timeout - code reset"));
    resetCodeEntry();
  }
}
