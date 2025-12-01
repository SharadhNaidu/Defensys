#include <Arduino.h>
#include <BluetoothSerial.h>
#include <Servo.h>

#ifndef LED_BUILTIN
#define LED_BUILTIN 2
#endif

static constexpr const char *kBtDeviceName = "DefensysGate";
static constexpr int kServoPin = 18;  // GPIO18 as requested
static constexpr int kClosedAngle = 10;
static constexpr int kOpenAngle = 90;
static constexpr uint32_t kHoldOpenMillis = 3500;

BluetoothSerial SerialBT;
Servo gateServo;
unsigned long lastOpenCommand = 0;
bool gateOpen = false;

void moveGate(bool open)
{
  int target = open ? kOpenAngle : kClosedAngle;
  gateServo.write(target);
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
  gateServo.attach(kServoPin);
  moveGate(false);

  Serial.begin(115200);
  Serial.println();
  Serial.println(F("[DefensysGate] Booting"));

  if (!SerialBT.begin(kBtDeviceName))
  {
    Serial.println(F("Bluetooth init failed"));
    while (true)
    {
      delay(1000);
    }
  }
  Serial.println(F("Bluetooth device ready"));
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
