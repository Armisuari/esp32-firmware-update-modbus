from pymodbus.client import ModbusSerialClient
import os
import time
import logging
import colorlog

# Configure the logger
logger = colorlog.getLogger()

# Create a colored stream handler
handler = colorlog.StreamHandler()

# Set the formatter with colors
handler.setFormatter(colorlog.ColoredFormatter(
    '%(log_color)s%(levelname)s:%(name)s:%(message)s',
    log_colors={
        'DEBUG': 'cyan',
        'INFO': 'green',
        'WARNING': 'yellow',
        'ERROR': 'red',
        'CRITICAL': 'bold_red',
    }
))

# Add the handler to the logger
logger.addHandler(handler)
logger.setLevel(logging.DEBUG)  # Set the lowest level to display


# Python CRC function replacement
def modbus_crc(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc

class OTAUpdater:
    # Status codes
    STATUS_READY = 0
    STATUS_RECEIVING = 1
    STATUS_WRITING = 2
    STATUS_SUCCESS = 3
    STATUS_ERROR = 4

    # Control commands
    CMD_START = 1
    CMD_WRITE = 2
    CMD_FINALIZE = 3
    CMD_RESET = 4

    def __init__(self, port, slave_id=1):
        self.client = ModbusSerialClient(
            framer='rtu',
            port='/dev/cu.usbmodem58A80421031',  # Verify this is correct
            baudrate=115200,
            stopbits=1,
            bytesize=8,
            parity='N',
            timeout=3  # Increased timeout
        )
        self.slave_id = slave_id
        self.reg_map = {
            'ctrl': 0,
            'status': 1,
            'size_low': 2,
            'size_high': 3,
            'crc_low': 4,
            'crc_high': 5,
            'data_start': 10
        }
        
        if not self.client.connect():
            logging.error("Failed to connect to Modbus device")
            logging.error("Available ports:", serial.tools.list_ports.comports())
            exit(1)
        
    def connect(self):
        return self.client.connect()
    
    def disconnect(self):
        self.client.close()
    
    def wait_for_status(self, desired_status, timeout=15):
        start_time = time.time()
        last_status = None
        retry_count = 0
        
        while time.time() - start_time < timeout:
            try:
                response = self.client.read_holding_registers(
                    address=self.reg_map['status'],
                    count=1,
                    slave=self.slave_id
                )
                
                if response.isError():
                    retry_count += 1
                    logging.warning(f"Status read error (attempt {retry_count})")
                    time.sleep(0.2)  # Increased delay between retries
                    continue
                
                current_status = response.registers[0]
                
                # Log status changes
                if current_status != last_status:
                    logging.debug(f"Status changed: {last_status} -> {current_status}")
                    last_status = current_status
                
                if current_status == desired_status:
                    return True
                elif current_status == self.STATUS_ERROR:
                    logging.error(f"Device reported error status")
                    return False
                    
            except Exception as e:
                logging.error(f"Status check exception: {e}")
                
            time.sleep(0.1)
        
        logging.error(f"Status wait timeout after {timeout}s. Last status: {last_status}")
        return False
    
    def verify_device_state(self):
        """Verify device is in a valid state before sending commands"""
        logging.warning("Checking device state...")
        try:
            # Read all important registers
            status = self.client.read_holding_registers(
                address=self.reg_map['status'],
                count=1,
                slave=self.slave_id
            )
            if status.isError():
                logging.error(f"Failed to read status register: {status}")
                return False
            
            logging.info(f"Current device status: {status.registers[0]}")
            return True
        except Exception as e:
            logging.error(f"Error checking device state: {e}")
            return False

    def send_firmware(self, file_path, chunk_size_=64):
        """Send firmware file to the device"""
        start_time = time.time()  # Start timing
        try:
            # First verify device state
            if not self.verify_device_state():
                logging.error("Device state verification failed")
                return False

            logging.debug(f"Device state verified, proceeding with firmware update")

            # Read firmware file
            if not os.path.exists(file_path):
                logging.error(f"File not found: {file_path}")
                return False

            with open(file_path, 'rb') as f:
                firmware = f.read()

            file_size = len(firmware)
            logging.info(f"Firmware size: {file_size} bytes")

            # Calculate size bytes (32-bit representation)
            size_low = file_size & 0xFFFF
            size_high = (file_size >> 16) & 0xFFFF

            # With explicit checks:
            logging.debug(f"Sending size - low={size_low}, high={size_high}")
            firmware_crc = modbus_crc(firmware)
            logging.debug(f"Python CRC={firmware_crc:04X}")

            # Reset OTA state
            logging.info("Sending reset command...")
            for retry in range(1):  # Increased retries
                try:
                    result = self.client.write_register(
                        address=self.reg_map['ctrl'],
                        value=self.CMD_RESET,
                        slave=self.slave_id
                    )

                    if not result.isError():
                        break

                    logging.warning(f"Reset attempt {retry + 1} failed: {result}")
                    # if hasattr(result, 'exception_code'):
                    #     logging.warning(f"Exception code: {result.exception_code}")
                    # else:
                    #     logging.warning(f"No exception code available in result")
                    # time.sleep(0.5)  # Wait before retry

                except Exception as e:
                    logging.error(f"Exception during reset attempt {retry + 1}: {e}")
                    time.sleep(0.5)

            # Wait longer after reset
            time.sleep(2)  # Increased from 1 second

            # Verify new status
            status = self.client.read_holding_registers(
                address=self.reg_map['status'],
                count=1,
                slave=self.slave_id
            )
            
            if status.isError():
                logging.error(f"Failed to read status after reset: {status}")
                return False
                
            if status.registers[0] != self.STATUS_READY:
                logging.error(f"Unexpected status after reset: {status.registers[0]}")
                return False

            logging.info(f"Device reset successful")
            
            # Send file size
            self.client.write_registers(
                address=self.reg_map['size_low'],
                values=[size_low, size_high],
                slave=self.slave_id  # Updated parameter
            )

            # Send CRC
            crc_low = firmware_crc & 0xFF
            crc_high = (firmware_crc >> 8) & 0xFF
            self.client.write_registers(
                address=self.reg_map['crc_low'],
                values=[crc_low, crc_high],
                slave=self.slave_id  # Change from unit to slave
            )

            # Start OTA
            self.client.write_register(
                address=self.reg_map['ctrl'],
                value=self.CMD_START,  # Start command
                slave=self.slave_id  # Change from unit to slave
            )
            
            logging.debug("Sent start command for OTA update")
            if not self.wait_for_status(1):  # Wait for RECEIVING status
                logging.error("Failed to enter RECEIVING status")
                return False

            chunk_size = chunk_size_ # Default chunk size in bytes
            total_chunks = (file_size + chunk_size - 1) // chunk_size
            
            for i in range(total_chunks):
                start = i * chunk_size
                end = min(start + chunk_size, file_size)
                chunk = firmware[start:end]
                
                # Add debug logging for chunk details
                logging.debug(f"Processing chunk {i+1}/{total_chunks} (bytes {start}-{end})")

                # Pad last chunk if needed
                if len(chunk) < chunk_size:
                    chunk = chunk + b'\xFF' * (chunk_size - len(chunk))

                # Prepare 16-bit register values (32 registers for 64 bytes)
                reg_values = []
                for j in range(0, len(chunk), 2):
                    high_byte = chunk[j] & 0xFF
                    low_byte = chunk[j+1] & 0xFF if j+1 < len(chunk) else 0xFF
                    word = (high_byte << 8) | low_byte
                    reg_values.append(word)

                # Write 32 registers instead of 16
                result = self.client.write_registers(
                    address=self.reg_map['data_start'],
                    values=reg_values,
                    slave=self.slave_id,
                    # count=32  # Explicitly specify 32 registers
                )
                
                # Add this delay after writing registers
                time.sleep(0.05)  # Critical for ESP32 to process

                # Add status verification after writing registers
                status = self.client.read_holding_registers(
                    address=self.reg_map['status'],
                    count=1,
                    slave=self.slave_id
                )
                if not status.isError() and status.registers[0] == self.STATUS_ERROR:
                    logging.error(f"Device entered error state after writing registers")
                    logging.error(f"Chunk {i+1}/{total_chunks}, bytes {start}-{end}")
                    return False

                # Trigger write command
                self.client.write_register(
                    address=self.reg_map['ctrl'],
                    value=self.CMD_WRITE,
                    slave=self.slave_id
                )
                
                time.sleep(0.05)  # Additional small delay

                # Add immediate status check after write command
                status = self.client.read_holding_registers(
                    address=self.reg_map['status'],
                    count=1,
                    slave=self.slave_id
                )
                if not status.isError() and status.registers[0] == self.STATUS_ERROR:
                    logging.error(f"Device entered error state after write command")
                    logging.error(f"Chunk {i+1}/{total_chunks}, bytes {start}-{end}")
                    return False

                # Add small delay between chunks
                time.sleep(0.1)  # 50ms delay

                # Progress logging
                if (i+1) % 10 == 0:
                    current_time = time.time()
                    elapsed = current_time - start_time
                    progress = ((i+1)/total_chunks)*100
                    speed = (i+1)*chunk_size / elapsed / 1024  # KB/s
                    logging.info(f"Progress: {progress:.1f}% ({i+1}/{total_chunks}) - {speed:.2f} KB/s")
            
            # Add in Python before finalize
            logging.debug(f"Final CRC: {firmware_crc:04X}")
            
            # Finalize OTA
            logging.info("Sending finalize command...")
            self.client.write_register(
                address=self.reg_map['ctrl'],
                value=self.CMD_FINALIZE,  # Finalize command
                slave=self.slave_id  # Change from unit to slave
            )

            # In send_firmware():
            logging.info(f"First chunk: {firmware[:32].hex()}")
            logging.info(f"Last chunk: {firmware[-32:].hex()}")

            # Add in Python after finalize
            logging.info(f"4096-4128 bytes: {firmware[4096:4128].hex()}")
            
            logging.debug("Sent finalize command for OTA update")
            if self.wait_for_status(3):  # Wait for SUCCESS status
                end_time = time.time()  # End timing
                duration = end_time - start_time
                logging.info(f"OTA update successful! Total time: {duration:.2f} seconds")
                return True
            else:
                end_time = time.time()  # End timing even on failure
                duration = end_time - start_time
                logging.error(f"OTA finalization failed after {duration:.2f} seconds")
                return False
            
        except Exception as e:
            end_time = time.time()  # End timing on exception
            duration = end_time - start_time
            logging.error(f"Error after {duration:.2f} seconds: {str(e)}")
            return False

if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='ESP32 OTA Update via Modbus')
    parser.add_argument('port', help='Serial port (e.g., /dev/tty.usbserial-1420)')
    parser.add_argument('firmware', help='Firmware binary file')
    
    args = parser.parse_args()
    
    updater = OTAUpdater(args.port)
    if not updater.connect():
        logging.error(f"Failed to connect to Modbus device")
        exit(1)
    
    try:
        success = updater.send_firmware(args.firmware, chunk_size_=64)
        if success:
            logging.info(f"Update successful! Device will run new firmware on next reboot")
        else:
            logging.error(f"Update failed")
    finally:
        updater.disconnect()