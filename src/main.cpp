/*
  Modbus Library for Arduino Example - Modbus RTU Firmware Update - ESP8266/ESP32
  Update target node to update.
  Receives firmware to upload and flashes it.
  
  (c)2021 Alexander Emelianov (a.m.emelianov@gmail.com)
  https://github.com/emelianov/modbus-esp8266
*/
#include <ModbusRTU.h>
ModbusRTU rtu;
#if defined (ESP32)
 #include <Update.h>
 #define ESP32_SKETCH_SIZE 1310720
#endif
#if defined(ESP8266)
 #include <SoftwareSerial.h>
 // SoftwareSerial S(D1, D2, false, 256);

 // receivePin, transmitPin, inverse_logic, bufSize, isrBufSize
 // connect RX to D2 (GPIO4, Arduino pin 4), TX to D1 (GPIO5, Arduino pin 4)
 SoftwareSerial S(4, 5);
#endif

#define UPDATE_ENABLE 301
#define UPDATE_FILE 301
#define SLAVE_ID 1
#define MAX_CHUNK_SIZE 96   // Updated to match Python client

// Add buffer size definition for better performance
#define SERIAL_BUFFER_SIZE 1024

uint32_t written = 0;
uint32_t updateStartTime = 0;
uint32_t lastProgressTime = 0;
uint32_t lastChunkTime = 0;    // Track time between chunks

uint16_t update_enable(TRegister* reg, uint16_t val) {
    uint32_t sketchSpace;
    if (rtu.Reg(reg->address)) {
        if (COIL_BOOL(val))
            return BIT_VAL(true);    
        Serial.println("!");
        Serial.print("Written: ");
        Serial.println(written * 2);
        
        // Calculate and print update statistics
        uint32_t updateTime = (millis() - updateStartTime) / 1000;
        float updateSpeed = (written * 2.0) / updateTime / 1024.0; // KB/s
        
        Serial.printf("Update completed in %u seconds\n", updateTime);
        Serial.printf("Average speed: %.2f KB/s\n", updateSpeed);
        
        if(Update.end(true)){ //true to set the size to the current progress
            Serial.println("Update Success. \nRebooting...");
            esp_restart(); // Reboot the ESP after successful update
        }
        return BIT_VAL(false);
    }
    #ifdef ESP8266
    sketchSpace = (ESP.getFreeSketchSpace() - 0x1000) & 0xFFFFF000;
   #else
    sketchSpace = ESP32_SKETCH_SIZE;
   #endif
    Serial.printf("Starting update. FW max size: %ld\n", sketchSpace);
    if(!Update.begin(sketchSpace)) {
        Update.printError(Serial);
        return BIT_VAL(false);
    }
    written = 0;
    updateStartTime = millis();
    lastProgressTime = updateStartTime;
    return BIT_VAL(true);
}

// Expected arguments are:
// func = EX_WRITE_FILE_REC
// fileNum = UPDATE_FILE
// recNumber ignored
// recLength = data size (words)
// frame = data to write ptr 
Modbus::ResultCode handle_file(Modbus::FunctionCode func, uint16_t fileNum, uint16_t recNumber, uint16_t recLength, uint8_t* frame) {
    if (func != Modbus::FC_WRITE_FILE_REC) {
      Serial.println("X:func");
      return Modbus::EX_ILLEGAL_FUNCTION;
    }
    if (!rtu.Reg(COIL(UPDATE_ENABLE))) {
      Serial.println("X:idle");
      return Modbus::EX_ILLEGAL_VALUE;
    }
    if (fileNum != UPDATE_FILE) {
      Serial.println("X:file");
      return Modbus::EX_ILLEGAL_VALUE;
    }
    
    // Print more diagnostic information
    Serial.printf("Received chunk: %d bytes (rec=%d)\n", recLength * 2, recNumber);
    
    // Calculate byte length and update progress
    uint16_t byteLength = recLength * 2;
    
    // Calculate time since last chunk (debug info)
    uint32_t now = millis();
    uint32_t chunkInterval = now - lastChunkTime;
    lastChunkTime = now;
    
    // Show progress periodically (once per second)
    if (now - lastProgressTime >= 1000) {
      float percent = 0;
      if (ESP32_SKETCH_SIZE > 0) {
        percent = (written * 2.0 * 100.0) / ESP32_SKETCH_SIZE;
      }
      Serial.printf("Progress: %.1f%% (%u bytes), Chunk interval: %ums\n", 
                    percent, written * 2, chunkInterval);
      lastProgressTime = now;
    }
    
    // Add minimal processing delay if chunks are coming too fast
    if (chunkInterval < 10) {  // If chunks arrive faster than 10ms apart
        delayMicroseconds(500); // Brief delay to allow internal processing
    }
    
    // Write data with optimized buffer handling
    if(Update.write(frame, byteLength) != byteLength){
      Serial.println("Update error:");
      Update.printError(Serial);
      return Modbus::EX_ILLEGAL_VALUE;
    }
    
    written += recLength;
    return Modbus::EX_SUCCESS;
}

void setup() {
    Serial.begin(115200);
#if defined(ESP8266)
    S.begin(19200, SWSERIAL_8N1);
    rtu.begin(&S);
#else
    // Increased buffer sizes for faster transfers
    Serial2.setRxBufferSize(SERIAL_BUFFER_SIZE);
    Serial2.begin(115200, SERIAL_8N1, 18, 17);
    rtu.begin(&Serial2);
 #endif
    rtu.server(SLAVE_ID);
    rtu.onFile(handle_file);
    rtu.addReg(COIL(UPDATE_ENABLE));
    rtu.onSet(COIL(UPDATE_ENABLE), update_enable);
    
    Serial.println("\nModbus RTU OTA Server Ready");
    Serial.printf("Slave ID: %d, Chunk size: %d bytes, Buffer: %d bytes\n", 
                  SLAVE_ID, MAX_CHUNK_SIZE, SERIAL_BUFFER_SIZE);
}

void loop() {
    rtu.task();
    yield();
}