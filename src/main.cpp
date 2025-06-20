// #define BASIC

#ifdef BASIC
#include <Arduino.h>
#include <ModbusRTU.h>

#define SLAVE_ID 1
#define REG_COUNT 10

ModbusRTU mb;

void setup()
{
  Serial.begin(115200);
  Serial2.begin(9600, SERIAL_8N1, 18, 17); // RX, TX pins (adjust for your board)

  mb.begin(&Serial2); // Omit DE_PIN if your adapter handles direction automatically
  mb.slave(SLAVE_ID);

  // Setup holding registers
  for (int i = 0; i < REG_COUNT; i++)
  {
    mb.addHreg(i, 0);
  }

  Serial.println("Modbus Slave Ready");
}

void loop()
{
  mb.task();

  uint16_t regValue = mb.Hreg(0);
  Serial.printf("Register 0 value: %d\n", regValue);

  delay(10);
}

#else

// ==========================================================

#include <Arduino.h>
#include <ModbusRTU.h>
#include <Update.h>

#define SLAVE_ID 1
#define TX_PIN 17
#define RX_PIN 18
#define DE_PIN 16 // Not used, but can be set if needed

ModbusRTU mb;

// Register Map
enum
{
  OTA_CTRL_REG,       // 0: Control register
  OTA_STATUS_REG,     // 1: Status register
  OTA_SIZE_LOW_REG,   // 2: Firmware size low word
  OTA_SIZE_HIGH_REG,  // 3: Firmware size high word
  OTA_CRC_LOW_REG,    // 4: CRC16 low byte
  OTA_CRC_HIGH_REG,   // 5: CRC16 high byte
  OTA_DATA_START = 10 // 10-41: Data registers (32 bytes)
};

// OTA Control Commands
enum
{
  OTA_CMD_NONE = 0,
  OTA_CMD_START = 1,
  OTA_CMD_WRITE = 2,
  OTA_CMD_FINALIZE = 3,
  OTA_CMD_RESET = 4
};

// OTA Status Codes
enum
{
  OTA_STAT_READY,
  OTA_STAT_RECEIVING,
  OTA_STAT_WRITING,
  OTA_STAT_SUCCESS,
  OTA_STAT_ERROR
};

// Global variables
size_t otaTotalSize = 0;
size_t otaReceived = 0;
uint16_t currentCrc = 0;

// Function declarations
void startOTA();
void writeOTAData();
void finalizeOTA();
void resetOTA();
uint16_t _crc16_update(uint16_t crc, uint8_t a);

void setup()
{
  Serial.begin(115200);
  Serial2.begin(9600, SERIAL_8N1, RX_PIN, TX_PIN);
  mb.begin(&Serial2, DE_PIN); // Omit DE_PIN if your adapter handles direction automatically
  mb.slave(SLAVE_ID);

  // Initialize Modbus registers
  mb.addHreg(OTA_CTRL_REG, 0);
  mb.addHreg(OTA_STATUS_REG, OTA_STAT_READY);
  mb.addHreg(OTA_SIZE_LOW_REG, 0);
  mb.addHreg(OTA_SIZE_HIGH_REG, 0);
  mb.addHreg(OTA_CRC_LOW_REG, 0);
  mb.addHreg(OTA_CRC_HIGH_REG, 0);

  // Add data registers (32 bytes = 16 registers)
  for (int i = 0; i < 16; i++)
  {
    mb.addHreg(OTA_DATA_START + i, 0);
  }

  // Set up OTA control callback
  mb.onSetHreg(OTA_CTRL_REG, [](TRegister *reg, uint16_t val) -> bool {
    switch (val) {
      case OTA_CMD_START:
        startOTA();
        break;
      case OTA_CMD_WRITE:
        writeOTAData();
        break;
      case OTA_CMD_FINALIZE:
        finalizeOTA();
        break;
      case OTA_CMD_RESET:
        resetOTA();
        break;
      default:
        return false;
    }
    return true;
  });

  Serial.println("Modbus OTA Ready");
}

void loop()
{
  mb.task();

  // uint16_t regValue = mb.Hreg(OTA_CTRL_REG);
  // Serial.printf("Register 0 value: %d\n", regValue);

  delay(10);
}

void startOTA()
{
  if (mb.Hreg(OTA_STATUS_REG) != OTA_STAT_READY)
  {
    Serial.println("OTA already in progress");
    return;
  }

  // // Get firmware size from registers
  // uint16_t sizeLow = mb.Hreg(OTA_SIZE_LOW_REG);
  // uint16_t sizeHigh = mb.Hreg(OTA_SIZE_HIGH_REG);
  // otaTotalSize = (sizeHigh << 16) | sizeLow;

  // if (otaTotalSize == 0)
  // {
  //   Serial.println("Invalid firmware size");
  //   mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
  //   return;
  // }

  // Get firmware size
  uint32_t size = (mb.Hreg(OTA_SIZE_HIGH_REG) << 16 | mb.Hreg(OTA_SIZE_LOW_REG));

  // print high and low size registers values
  Serial.printf("DEBUG: Size registers: low=%d, high=%d\n",
                mb.Hreg(OTA_SIZE_LOW_REG), mb.Hreg(OTA_SIZE_HIGH_REG));

  Serial.printf("Received size: %u bytes\n", size);

  // if (size == 0 || size > 0x100000)
  // { // 1MB max
  //   Serial.println("Invalid firmware size");
  //   mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
  //   return;
  // }

  // // Initialize OTA update
  // if (!Update.begin(otaTotalSize))
  // {
  //   Serial.println("OTA init failed");
  //   mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
  //   return;
  // }

  Update.setCryptMode(false);

  // Initialize Update
  if (!Update.begin(size))
  {
    Serial.printf("OTA begin failed: %s\n", Update.errorString());
    mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
    return;
  }


  // otaReceived = 0;
  // currentCrc = 0;
  // mb.Hreg(OTA_STATUS_REG, OTA_STAT_RECEIVING);
  // Serial.printf("OTA started. Size: %d bytes\n", otaTotalSize);

  otaReceived = 0;
  currentCrc = 0xFFFF;
  mb.Hreg(OTA_STATUS_REG, OTA_STAT_RECEIVING);
  Serial.println("OTA ready for data");
}

void writeOTAData()
{
  if (mb.Hreg(OTA_STATUS_REG) != OTA_STAT_RECEIVING)
  {
    Serial.println("Not ready to write data");
    return;
  }

  mb.Hreg(OTA_STATUS_REG, OTA_STAT_WRITING);

  // Read 32 bytes from data registers
  uint8_t buffer[32];
  for (int i = 0; i < 16; i++)
  {
    uint16_t regVal = mb.Hreg(OTA_DATA_START + i);
    buffer[i * 2] = regVal >> 8;
    buffer[i * 2 + 1] = regVal & 0xFF;
  }

  // Write to OTA
  size_t written = Update.write(buffer, sizeof(buffer));
  if (written != sizeof(buffer)) {
    Serial.printf("Write failed: expected %d bytes, wrote %d bytes\n", sizeof(buffer), written);
    mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
    return;
  }

  // Update CRC and received count
  for (int i = 0; i < sizeof(buffer); i++)
  {
    currentCrc = _crc16_update(currentCrc, buffer[i]);
  }
  otaReceived += written;

  mb.Hreg(OTA_STATUS_REG, OTA_STAT_RECEIVING);
}

void finalizeOTA()
{
  if (mb.Hreg(OTA_STATUS_REG) != OTA_STAT_RECEIVING)
  {
    Serial.println("Not ready to finalize");
    return;
  }

  // Verify checksum
  uint16_t receivedCrc = (mb.Hreg(OTA_CRC_HIGH_REG) << 8) | mb.Hreg(OTA_CRC_LOW_REG);
  Serial.printf("DEBUG: Received CRC: %04X, Calculated CRC: %04X\n", receivedCrc, currentCrc);
  if (receivedCrc != currentCrc)
  {
    Serial.printf("CRC mismatch. Expected: %04X, Got: %04X\n", receivedCrc, currentCrc);
    mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
    return;
  }

  Serial.printf("Size registers: low=%d, high=%d\n",
                mb.Hreg(OTA_SIZE_LOW_REG), mb.Hreg(OTA_SIZE_HIGH_REG));

  // Finalize update
  if (Update.end())
  {
    Serial.println("OTA successful!");
    mb.Hreg(OTA_STATUS_REG, OTA_STAT_SUCCESS);
  }
  else
  {
    Serial.println("OTA finalize failed");
    mb.Hreg(OTA_STATUS_REG, OTA_STAT_ERROR);
  }
}

void resetOTA()
{
  Update.abort();
  otaTotalSize = 0;
  otaReceived = 0;
  currentCrc = 0;
  mb.Hreg(OTA_STATUS_REG, OTA_STAT_READY);
  mb.Hreg(OTA_CTRL_REG, 0);
  Serial.println("OTA reset");
}

// CRC16 implementation for checksum verification
uint16_t _crc16_update(uint16_t crc, uint8_t a)
{
  crc ^= a;
  for (int i = 0; i < 8; ++i)
  {
    if (crc & 1)
      crc = (crc >> 1) ^ 0xA001;
    else
      crc = (crc >> 1);
  }
  return crc;
}

#endif