#include <ModbusRTU.h>
#include <Update.h>
#include <esp_log.h>

static const char* TAG = "OTA_UPDATE";

// Constants
constexpr uint16_t UPDATE_ENABLE = 301;
constexpr uint16_t UPDATE_FILE = 301;
constexpr uint8_t SLAVE_ID = 1;
constexpr uint16_t MAX_CHUNK_SIZE = 64;
constexpr uint16_t SERIAL_BUFFER_SIZE = 1024;
constexpr uint32_t ESP32_SKETCH_SIZE = 1310720;
constexpr uint32_t PROGRESS_INTERVAL_MS = 1000;
constexpr uint32_t MIN_CHUNK_INTERVAL_MS = 10;
constexpr uint32_t SERIAL_BAUDRATE = 230400; // Example: 230400 baud, safe for many RS485 adapters/cables
constexpr uint16_t UPDATE_SIZE_REG = 302; // New register for firmware size

// Global variables
ModbusRTU rtu;
struct UpdateState {
  uint32_t written = 0;
  uint32_t updateStartTime = 0;
  uint32_t lastProgressTime = 0;
  uint32_t lastChunkTime = 0;
} updateState;

uint32_t expectedFirmwareSize = ESP32_SKETCH_SIZE; // Default fallback

// Function declarations
void setupSerial();
void setupModbus();
void printUpdateStats(uint32_t written, uint32_t updateTime);
void printProgress(uint32_t written, uint32_t chunkInterval);
bool startUpdate();

uint16_t update_enable(TRegister* reg, uint16_t val) {
  if (!rtu.Reg(reg->address)) {
    return BIT_VAL(startUpdate());
  }

  if (COIL_BOOL(val)) {
    return BIT_VAL(true);
  }

  ESP_LOGI(TAG, "Written: %u bytes", updateState.written);
  uint32_t updateTime = (millis() - updateState.updateStartTime) / 1000;
  printUpdateStats(updateState.written, updateTime);

  if (Update.end(true)) {
    ESP_LOGI(TAG, "Update Success. Rebooting...");
    esp_restart();
  }
  return BIT_VAL(false);
}

Modbus::ResultCode handle_file(Modbus::FunctionCode func, uint16_t fileNum, 
               uint16_t recNumber, uint16_t recLength, uint8_t* frame) {
  if (func != Modbus::FC_WRITE_FILE_REC) return Modbus::EX_ILLEGAL_FUNCTION;
  if (!rtu.Reg(COIL(UPDATE_ENABLE))) return Modbus::EX_ILLEGAL_VALUE;
  if (fileNum != UPDATE_FILE) return Modbus::EX_ILLEGAL_VALUE;

  uint16_t byteLength = recLength * 2;
  uint32_t now = millis();
  uint32_t chunkInterval = now - updateState.lastChunkTime;
  updateState.lastChunkTime = now;

  if (now - updateState.lastProgressTime >= PROGRESS_INTERVAL_MS) {
    printProgress(updateState.written, chunkInterval);
    updateState.lastProgressTime = now;
  }

  if (chunkInterval < MIN_CHUNK_INTERVAL_MS) {
    delayMicroseconds(500);
  }

  if (Update.write(frame, byteLength) != byteLength) {
    ESP_LOGE(TAG, "Update write error:");
    Update.printError(Serial);
    return Modbus::EX_ILLEGAL_VALUE;
  }

  // Track actual bytes written, not register count
  updateState.written += byteLength;  // Use byteLength (not recLength) to track actual bytes
  return Modbus::EX_SUCCESS;
}

uint16_t update_size_setter(TRegister* reg, uint16_t val) {
  // This setter will be called for each 16-bit word written to the register
  // We'll use two consecutive registers (302, 303) for a 32-bit value
  static uint16_t size_low = 0;
  
  // Extract the numeric value from TAddress
  uint16_t regAddr = reg->address.address;
  
  if (regAddr == UPDATE_SIZE_REG) {
    size_low = val;
    ESP_LOGI(TAG, "Firmware size low word set to %u", val);
    return val;
  } else if (regAddr == (UPDATE_SIZE_REG + 1)) {
    expectedFirmwareSize = (uint32_t(val) << 16) | size_low;
    ESP_LOGI(TAG, "Expected firmware size set to %u bytes", expectedFirmwareSize);
    return val;
  }
  return val;
}

void setup() {
  setupSerial();
  setupModbus();
  ESP_LOGI(TAG, "\nModbus RTU OTA Server Ready");
  ESP_LOGI(TAG, "Slave ID: %d, Chunk size: %d bytes, Buffer: %d bytes",
         SLAVE_ID, MAX_CHUNK_SIZE, SERIAL_BUFFER_SIZE);

  Serial.println("Modbus RTU OTA Server Ready");
  Serial.printf("Slave ID: %d, Chunk size: %d bytes, Buffer: %d bytes\n",
         SLAVE_ID, MAX_CHUNK_SIZE, SERIAL_BUFFER_SIZE);
  
  vTaskDelay(4000 / portTICK_PERIOD_MS); // Wait for 4 seconds before starting the task
  Serial.println("Starting Modbus RTU OTA Server...");
}

void loop() {
  rtu.task();
  yield();
}

void setupSerial() {
  Serial.begin(115200);
  Serial2.setRxBufferSize(SERIAL_BUFFER_SIZE);
  Serial2.begin(SERIAL_BAUDRATE, SERIAL_8N1, 18, 17); // Use the new baudrate here
}

void setupModbus() {
  rtu.begin(&Serial2);
  rtu.server(SLAVE_ID);
  rtu.onFile(handle_file);
  rtu.addReg(COIL(UPDATE_ENABLE));
  rtu.onSet(COIL(UPDATE_ENABLE), update_enable);
  // Add two holding registers for the 32-bit firmware size
  rtu.addHreg(UPDATE_SIZE_REG, 0);
  rtu.addHreg(UPDATE_SIZE_REG + 1, 0);
  rtu.onSetHreg(UPDATE_SIZE_REG, update_size_setter);
  rtu.onSetHreg(UPDATE_SIZE_REG + 1, update_size_setter);
}

bool startUpdate() {
  ESP_LOGI(TAG, "Starting update. FW max size: %u", ESP32_SKETCH_SIZE);
  
  // Reset state before starting update
  updateState = {}; 
  updateState.updateStartTime = millis();
  updateState.lastProgressTime = updateState.updateStartTime;
  
  // Log the expected firmware size for reference
  ESP_LOGI(TAG, "Expected firmware size: %u bytes", expectedFirmwareSize);
  
  if(!Update.begin(ESP32_SKETCH_SIZE)) {
    ESP_LOGE(TAG, "Failed to begin update");
    Update.printError(Serial);
    return false;
  }
  return true;
}

void printUpdateStats(uint32_t written, uint32_t updateTime) {
  float updateSpeed = (float)written / updateTime / 1024.0; // KB/s
  ESP_LOGI(TAG, "Update completed in %u seconds", updateTime);
  ESP_LOGI(TAG, "Total bytes written: %u", written);
  ESP_LOGI(TAG, "Average speed: %.2f KB/s", updateSpeed);
}

void printProgress(uint32_t written, uint32_t chunkInterval) {
  // Use the actual byte count directly - no need to multiply by 2
  uint32_t bytesWritten = written;
  
  // Calculate percentage with bounds check
  float percent;
  if (expectedFirmwareSize > 0) {
    percent = (float)bytesWritten * 100.0f / expectedFirmwareSize;
    // Cap at 100% to avoid confusion
    if (percent > 100.0f) {
      percent = 100.0f;
    }
  } else {
    percent = 0.0f;
  }
  
  // Debug print all values to help diagnose
  ESP_LOGI(TAG, "Progress: %.1f%% (%u/%u bytes), Chunk interval: %ums",
           percent, bytesWritten, expectedFirmwareSize, chunkInterval);
}
