from pymodbus.client import ModbusSerialClient
import time

# Update the client initialization
client = ModbusSerialClient(
    port='/dev/cu.usbmodem58A80421031',  # Replace with your actual port
    baudrate=9600,
    timeout=5  # Increased timeout to 5 seconds
)

def test_modbus_communication():
    # Connect to device
    connection = client.connect()
    if not connection:
        print("Failed to connect to Modbus device")
        return False
    
    # Test writing and reading a register
    test_address = 0
    test_value = 1234
    
    try:
        # Write register
        write_result = client.write_register(
            address=test_address,
            value=test_value,
            slave=1  # Use 'slave' instead of 'unit'
        )
        
        if write_result.isError():
            print("Write error:", write_result)
            return False
        
        # Read register
        read_result = client.read_holding_registers(
            address=test_address,
            count=1,
            slave=1  # Use 'slave' instead of 'unit'
        )
        
        if read_result.isError():
            print("Read error:", read_result)
            return False
        
        # Verify value
        if read_result.registers[0] == test_value:
            print("Modbus communication successful!")
            return True
        else:
            print("Value mismatch. Expected:", test_value, "Got:", read_result.registers[0])
            return False

    except Exception as e:
        print(f"An error occurred: {e}")
        return False

if __name__ == '__main__':
    test_modbus_communication()