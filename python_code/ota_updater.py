from pymodbus.client import ModbusSerialClient
import os
import time
import crcmod

def modbus_crc(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc >>= 1
                crc ^= 0xA001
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
            # baudrate=9600,
            baudrate=4800,
            stopbits=1,
            bytesize=8,
            parity='N',
            timeout=2  # Increased timeout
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
        
        # if not self.client.connect():
        #     print("Failed to connect to Modbus device")
        #     print("Available ports:", serial.tools.list_ports.comports())
        #     exit(1)
        
    def connect(self):
        return self.client.connect()
    
    def disconnect(self):
        self.client.close()
    
    def wait_for_status(self, desired_status, timeout=15):
        start_time = time.time()
        while time.time() - start_time < timeout:
            response = self.client.read_holding_registers(
                address=self.reg_map['status'],
                count=1,
                slave=self.slave_id
            )
            if response.isError():
                print("Status read error")
                return False
            
            current_status = response.registers[0]
            if current_status == desired_status:
                return True
            time.sleep(0.1)
        print("Status wait timeout")
        return False
    
    def verify_device_state(self):
        """Verify device is in a valid state before sending commands"""
        print("Checking device state...")
        try:
            # Read all important registers
            status = self.client.read_holding_registers(
                address=self.reg_map['status'],
                count=1,
                slave=self.slave_id
            )
            if status.isError():
                print(f"Failed to read status register: {status}")
                return False
            
            print(f"Current device status: {status.registers[0]}")
            return True
        except Exception as e:
            print(f"Error checking device state: {e}")
            return False

    def send_firmware(self, file_path):
        try:
            # First verify device state
            if not self.verify_device_state():
                print("Device state verification failed")
                return False

            # Read firmware file
            if not os.path.exists(file_path):
                print(f"File not found: {file_path}")
                return False

            with open(file_path, 'rb') as f:
                firmware = f.read()


            file_size = len(firmware)


            print(f"Firmware size: {file_size} bytes")

            # Calculate size low and high bytes
            size_low = file_size & 0xFF
            size_high = (file_size >> 8) & 0xFF

            # With explicit checks:
            print(f"DEBUG: Sending size - low={size_low}, high={size_high}")

            # Calculate CRC16
            # crc16 = crcmod.predefined.Crc('modbus')
            # crc16.update(firmware)
            # firmware_crc = crc16.crcValue
            # print(f"Firmware CRC16: 0x{firmware_crc:04X}")

            # Replace the Python CRC calculation with:
            # crc16 = crcmod.mkCrcFun(0x18005, rev=True, initCrc=0xFFFF)
            # firmware_crc = crc16(firmware)
            firmware_crc = modbus_crc(firmware)
            print(f"DEBUG: Python CRC={firmware_crc:04X}")

            # Reset OTA state
            print("Sending reset command...")
            for retry in range(3):  # Add retries
                result = self.client.write_register(
                    address=self.reg_map['ctrl'],
                    value=self.CMD_RESET,
                    slave=self.slave_id
                )
                
                if not result.isError():
                    break
                    
                print(f"Reset attempt {retry + 1} failed: {result}")
                if hasattr(result, 'exception_code'):
                    print(f"Exception code: {result.exception_code}")
                time.sleep(0.5)  # Wait before retry
            
            if result.isError():
                print("All reset attempts failed")
                return False

            # Wait longer after reset
            time.sleep(2)  # Increased from 1 second

            # Verify new status
            status = self.client.read_holding_registers(
                address=self.reg_map['status'],
                count=1,
                slave=self.slave_id
            )
            
            if status.isError():
                print(f"Failed to read status after reset: {status}")
                return False
                
            if status.registers[0] != self.STATUS_READY:
                print(f"Unexpected status after reset: {status.registers[0]}")
                return False

            print("Device reset successful")
            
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
            if not self.wait_for_status(1):  # Wait for RECEIVING status
                return False

            # Send firmware in 32-byte chunks
            chunk_size = 32
            total_chunks = (file_size + chunk_size - 1) // chunk_size

            for i in range(total_chunks):
                start = i * chunk_size
                end = min(start + chunk_size, file_size)
                chunk = firmware[start:end]

                # Pad last chunk if needed
                if len(chunk) < chunk_size:
                    chunk += b'\xFF' * (chunk_size - len(chunk))

                # Prepare 16-bit register values
                reg_values = []
                for j in range(0, chunk_size, 2):
                    word = (chunk[j] << 8) | chunk[j+1]
                    reg_values.append(word)

                # Write data registers
                self.client.write_registers(
                    address=self.reg_map['data_start'],
                    values=reg_values,
                    slave=self.slave_id  # Change from unit to slave
                )

                # Trigger write command
                self.client.write_register(
                    address=self.reg_map['ctrl'],
                    value=self.CMD_WRITE,  # Write command
                    slave=self.slave_id  # Change from unit to slave
                )

                # Wait for RECEIVING status
                if not self.wait_for_status(1):
                    print(f"Write failed at chunk {i+1}/{total_chunks}")
                    return False

                # Progress indicator
                if (i+1) % 10 == 0 or (i+1) == total_chunks:
                    print(f"Sent {i+1}/{total_chunks} chunks")
                    print(f"Chunk {i}: {reg_values}")

            # Finalize OTA
            self.client.write_register(
                address=self.reg_map['ctrl'],
                value=self.CMD_FINALIZE,  # Finalize command
                slave=self.slave_id  # Change from unit to slave
            )

            # In send_firmware():
            print(f"First chunk: {firmware[:32].hex()}")
            print(f"Last chunk: {firmware[-32:].hex()}")

            if self.wait_for_status(3):  # Wait for SUCCESS status
                print("OTA update successful!")
                return True
            else:
                print("OTA finalization failed")
                return False
            
        except Exception as e:
            print(f"Error cuy: {str(e)}")
            return False

if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='ESP32 OTA Update via Modbus')
    parser.add_argument('port', help='Serial port (e.g., /dev/tty.usbserial-1420)')
    parser.add_argument('firmware', help='Firmware binary file')
    
    args = parser.parse_args()
    
    updater = OTAUpdater(args.port)
    if not updater.connect():
        print("Failed to connect to Modbus device")
        exit(1)
    
    try:
        success = updater.send_firmware(args.firmware)
        # if success:
        #     print("Update successful! Device will run new firmware on next reboot")
        # else:
        #     print("Update failed")
    finally:
        updater.disconnect()