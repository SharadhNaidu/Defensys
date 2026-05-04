#include <Arduino.h>
#include <BluetoothSerial.h>
#include <Servo.h>

#ifndef LED_BUILTIN
#define LED_BUILTIN 2
#endif

static constexpr const char *kBtDeviceName = "DefensysGate";
static constexpr int kServoPin = 18;
static constexpr int kClosedAngle = 10;
static constexpr int kOpenAngle = 90;
static constexpr uint32_t kHoldOpenMillis = 3500;

BluetoothSerial SerialBT;
Servo gateServo;
unsigned long lastOpenCommand = 0;
bool gateOpen = false;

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
    Serial.println(F("[BT] Client connected"));
    blinkLed(2, 200, 200);
    digitalWrite(LED_BUILTIN, gateOpen ? HIGH : LOW);
  }
  else if (event == ESP_SPP_CLOSE_EVT)
  {
    Serial.println(F("[BT] Client disconnected"));
  }
}

// ==================== Gate Control ====================
void moveGate(bool open)
{
  gateServo.write(open ? kOpenAngle : kClosedAngle);
  gateOpen = open;
  digitalWrite(LED_BUILTIN, open ? HIGH : LOW);
}

void handleCommand(const String &cmd)
{
  if (cmd.equalsIgnoreCase("OPEN"))
  {
    moveGate(true);
    lastOpenCommand = millis();
    SerialBT.println(F("ACK OPEN"));
  }
  else if (cmd.equalsIgnoreCase("CLOSE"))
  {
    moveGate(false);
    SerialBT.println(F("ACK CLOSE"));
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
  digitalWrite(LED_BUILTIN, LOW);

  gateServo.attach(kServoPin);
  moveGate(false);

  Serial.begin(115200);
  Serial.println(F("[DefensysGate] Booting"));

  if (!SerialBT.begin(kBtDeviceName))
  {
    Serial.println(F("Bluetooth init failed"));
    while (true) delay(1000);
  }

  SerialBT.register_callback(btCallback);
  Serial.println(F("Bluetooth ready — LED blinks x2 on connect"));
}

void loop()
{
  if (SerialBT.available())
  {
    String incoming = SerialBT.readStringUntil('\n');
    incoming.trim();
    if (incoming.length())
    {
      Serial.printf("[BT] %s\n", incoming.c_str());
      handleCommand(incoming);
    }
  }

  if (gateOpen && (millis() - lastOpenCommand) > kHoldOpenMillis)
  {
    moveGate(false);
    SerialBT.println(F("AUTO CLOSE"));
  }
}
