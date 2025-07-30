from flask import Flask, request, render_template_string
from pymodbus.client import ModbusSerialClient
import logging
import colorlog
import time
import os
import struct
import serial  # Ensure this is at the top of the file
import threading

# Configure logging
logger = colorlog.getLogger()
logger.setLevel(logging.DEBUG)

if logger.handlers:
    logger.handlers = []

handler = colorlog.StreamHandler()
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
logger.addHandler(handler)

# Constants
SLAVE_ID = 1
UPDATE_ENABLE = 301
UPDATE_FILE = 301
UPDATE_SIZE_REG = 302
CHUNK_SIZE = 96
MAX_RETRIES = 3
# Add a constant for expected errors during reboot
EXPECTED_REBOOT_ERRORS = [
    "No response received after 3 retries",
    "Modbus Error: [Input/Output]",
    "Exception response 144",  # Common error during device reboot
    "Connection reset by peer"
]

# Serial port settings
# SERIAL_PORT = '/dev/cu.usbmodem58A80421031'  # Update this to match your port
SERIAL_PORT = '/dev/usb_rs485'  # Update this to match your port
BAUDRATE = 115200

# Flask app
app = Flask(__name__)

# Detected devices list
detected_devices = []
scan_status = {"status": "Not started", "progress": 0, "completed": False}

# Update the progress tracking structure to include update state
update_progress = {
    'percent': 0,
    'bytes_sent': 0,
    'total_bytes': 0,
    'chunks_sent': 0,
    'total_chunks': 0,
    'speed': 0,
    'status': 'Idle',
    'error': None,
    'completed': False,  # Flag to prevent progress reset
    'current_device': None,  # Current device being updated
    'devices_total': 0,      # Total number of devices to update
    'devices_completed': 0,  # Number of devices completed
    'devices_status': {}     # Status for each device
}

# Read HTML template from file
try:
    with open('templates/index.html', 'r') as f:
        HTML_TEMPLATE = f.read()
except FileNotFoundError:
    # Provide a path to the templates directory based on the script's location
    import os
    script_dir = os.path.dirname(os.path.abspath(__file__))
    template_path = os.path.join(script_dir, 'templates', 'index.html')
    
    try:
        with open(template_path, 'r') as f:
            HTML_TEMPLATE = f.read()
    except FileNotFoundError:
        logging.error(f"Template file not found at {template_path}")
        HTML_TEMPLATE = "<html><body><h1>Error: Template file not found</h1></body></html>"

# Add a global dedicated serial connection
_dedicated_serial = None

def connect_modbus():
    """Connect to Modbus device with retries"""
    max_attempts = 5
    base_delay = 1.0  # seconds
    
    for attempt in range(max_attempts):
        try:
            # Calculate exponential backoff delay (1s, 2s, 4s, 8s, 16s)
            retry_delay = base_delay * (2 ** attempt) if attempt > 0 else 0
            if attempt > 0:
                logging.info(f"Retrying connection in {retry_delay:.1f} seconds (attempt {attempt+1}/{max_attempts})")
                time.sleep(retry_delay)
            
            client = ModbusSerialClient(
                port=SERIAL_PORT,
                baudrate=BAUDRATE,
                bytesize=8,
                parity='N',
                stopbits=1,
                timeout=1.0
            )
            
            if client.connect():
                if attempt > 0:
                    logging.info(f"Successfully connected after {attempt+1} attempts")
                return client
            
            logging.warning(f"Failed to connect to Modbus device (attempt {attempt+1}/{max_attempts})")
        except Exception as e:
            logging.warning(f"Connection error (attempt {attempt+1}/{max_attempts}): {e}")
    
    raise ConnectionError(f"Failed to connect to Modbus device on {SERIAL_PORT} after {max_attempts} attempts")

def scan_modbus_addresses(start=1, end=5):
    """
    Scan Modbus addresses from start to end and return a list of responsive addresses
    """
    global scan_status
    responsive_addresses = []
    
    # Update scan status
    scan_status = {"status": "In progress", "progress": 0, "completed": False}
    
    try:
        client = connect_modbus()
        total_addresses = end - start + 1
        
        logging.info(f"Starting Modbus address scan from {start} to {end}")
        
        for address in range(start, end + 1):
            # Update scan progress
            scan_status["progress"] = int((address - start) / total_addresses * 100)
            
            try:
                # Try to read a single register from the device
                reg_kwargs = {SLAVE_PARAM: address}
                result = client.read_holding_registers(address=0, count=1, **reg_kwargs)
                
                # If we get a response (even an error response), the device exists
                if not result.isError() or hasattr(result, 'function_code'):
                    logging.info(f"Found Modbus device at address {address}")
                    responsive_addresses.append(address)
                    
            except Exception as e:
                # No response or communication error - device likely not present
                pass
                
            # Add a small delay between scans to avoid flooding the bus
            time.sleep(0.01)
        
        logging.info(f"Modbus scan complete. Found {len(responsive_addresses)} devices: {responsive_addresses}")
        
        # Update scan status
        scan_status = {
            "status": "Complete", 
            "progress": 100, 
            "completed": True,
            "devices": responsive_addresses,
            "count": len(responsive_addresses)
        }
        
        client.close()
        return responsive_addresses
        
    except Exception as e:
        logging.error(f"Error during Modbus scan: {e}")
        scan_status = {"status": "Failed", "error": str(e), "completed": True}
        return []

def start_scan_in_background():
    """Start the Modbus scan in a background thread"""
    global detected_devices
    
    def scan_thread():
        global detected_devices
        detected_devices = scan_modbus_addresses()
        
        # Initialize device status tracking
        for device_id in detected_devices:
            update_progress['devices_status'][device_id] = {
                'status': 'Pending',
                'percent': 0,
                'error': None
            }
        
        update_progress['devices_total'] = len(detected_devices)
    
    thread = threading.Thread(target=scan_thread)
    thread.daemon = True
    thread.start()
    
    return "Scan started in background"

def bytes_to_registers(data):
    """Convert bytes to 16-bit registers (big-endian)"""
    registers = []
    for i in range(0, len(data), 2):
        if i+1 < len(data):
            registers.append((data[i] << 8) | data[i+1])
        else:
            registers.append(data[i] << 8)
    return registers

def create_file_record_message(file_number, record_number, record_data):
    """
    Create a raw Modbus file record message without using pymodbus.file_message
    This is a direct implementation for compatibility with various PyModbus versions
    """
    # Calculate the data length 
    data_len = 7 + len(record_data) * 2  # 1 byte ref type + 2 file number + 2 record number + 2 record length + data

    # Create the request
    request = struct.pack('>B', 0x15)  # Function code 21 (Write File Record)
    request += struct.pack('>B', data_len)  # Data length
    request += struct.pack('>B', 0x06)  # Reference type
    request += struct.pack('>H', file_number)  # File number
    request += struct.pack('>H', record_number)  # Record number
    request += struct.pack('>H', len(record_data))  # Record length (in registers)
    
    # Add the register data
    for reg in record_data:
        request += struct.pack('>H', reg)
        
    return request

def detect_client_parameters():
    """Detect which parameter names this client version accepts"""
    # Create a temporary client to test with
    client = ModbusSerialClient(port=SERIAL_PORT, baudrate=BAUDRATE)
    
    # Test which parameter names work
    try:
        # Try 'slave' parameter
        try:
            client.write_coil(address=0, value=False, slave=1)
            slave_param = 'slave'
        except TypeError:
            # Try 'unit' parameter
            try:
                client.write_coil(address=0, value=False, unit=1)
                slave_param = 'unit'
            except TypeError:
                slave_param = None
        
        # Test execute parameter
        try:
            # For the execute method, create a dummy request
            req = struct.pack('>B', 0x01)  # Dummy request
            client.execute(req, slave=1)
            execute_param = 'slave'
        except TypeError as e:
            if "unexpected keyword argument 'slave'" in str(e):
                try:
                    client.execute(req, unit=1)
                    execute_param = 'unit'
                except TypeError:
                    # execute might not take any slave/unit parameter
                    execute_param = None
            else:
                execute_param = None
                
        return slave_param, execute_param
    finally:
        client.close()

# Get parameter names at module level
try:
    SLAVE_PARAM, EXECUTE_PARAM = detect_client_parameters()
    logging.info(f"Detected parameters: slave_param={SLAVE_PARAM}, execute_param={EXECUTE_PARAM}")
except Exception as e:
    logging.warning(f"Parameter detection failed: {e}")
    SLAVE_PARAM = 'slave'  # Default
    EXECUTE_PARAM = None   # Default to None for execute

def send_raw_request(client, request_data, slave_id):
    """Send a raw Modbus request with correct parameter name"""
    # Skip the PyModbus execute calls entirely - they're causing errors
    # Go directly to our serial implementation which is more reliable
    success = send_direct_serial_request(client, request_data, slave_id)
    return DummyModbusResponse(success)

def get_dedicated_serial():
    """Get or create a dedicated serial connection for direct communication"""
    global _dedicated_serial
    
    if _dedicated_serial is None or not _dedicated_serial.is_open:
        try:
            # Close any existing connection
            if _dedicated_serial is not None:
                try:
                    _dedicated_serial.close()
                except:
                    pass
                    
            # Wait for port to be available
            time.sleep(0.5)
            
            # Create new connection
            _dedicated_serial = serial.Serial(
                port=SERIAL_PORT,
                baudrate=BAUDRATE,
                bytesize=8,
                parity='N',
                stopbits=1,
                timeout=1.0
            )
            logging.info("Created dedicated serial connection")
            
            # Flush buffers to ensure clean state
            _dedicated_serial.reset_input_buffer()
            _dedicated_serial.reset_output_buffer()
        except Exception as e:
            logging.error(f"Failed to create dedicated serial connection: {e}")
            return None
            
    return _dedicated_serial

def close_dedicated_serial():
    """Safely close the dedicated serial connection with proper resource release"""
    global _dedicated_serial
    
    if _dedicated_serial is not None and _dedicated_serial.is_open:
        try:
            # Flush buffers before closing
            _dedicated_serial.reset_input_buffer()
            _dedicated_serial.reset_output_buffer()
            _dedicated_serial.flush()
            _dedicated_serial.close()
            logging.debug("Closed dedicated serial connection")
        except Exception as e:
            logging.error(f"Error closing serial connection: {e}")
        finally:
            _dedicated_serial = None
    
    # Important: Add delay to ensure OS releases the resource
    # This delay is crucial for macOS which can be slow to release serial resources
    time.sleep(3)

def send_direct_serial_request(client, request_data, slave_id):
    """Send directly via serial using the dedicated connection"""
    try:
        # Use the dedicated serial connection
        serial_port = get_dedicated_serial()
        
        if serial_port is None or not serial_port.is_open:
            logging.error("No valid serial connection available")
            return False
            
        # Calculate CRC
        crc = 0xFFFF
        message = bytearray([slave_id]) + request_data
        for byte in message:
            crc ^= byte
            for _ in range(8):
                if crc & 0x0001:
                    crc = (crc >> 1) ^ 0xA001
                else:
                    crc = crc >> 1
                    
        # Add CRC
        message += bytearray([crc & 0xFF, (crc >> 8) & 0xFF])
        
        # Debug log the message
        logging.debug(f"Sending raw frame: {' '.join(f'0x{b:02x}' for b in message)}")
        
        # Send and flush
        serial_port.write(message)
        serial_port.flush()
        
        # Read response with timeout
        start_time = time.time()
        timeout = 0.5  # 500ms timeout
        response = bytearray()
        
        while (time.time() - start_time) < timeout:
            if serial_port.in_waiting > 0:
                new_bytes = serial_port.read(serial_port.in_waiting)
                response.extend(new_bytes)
                if len(response) >= 5:  # Minimum valid response
                    break
            time.sleep(0.01)
        
        # Debug log the response
        if response:
            logging.debug(f"Received raw response: {' '.join(f'0x{b:02x}' for b in response)}")
        else:
            logging.warning("No response received")
            
        # Check for error response
        if len(response) >= 2 and (response[1] & 0x80):
            error_code = response[2] if len(response) >= 3 else "unknown"
            # Don't log as error if we're at 100% - likely device is rebooting
            if update_progress.get('percent', 0) >= 99.9:
                logging.info(f"Modbus exception received (code: {error_code}), expected as device may be rebooting")
            else:
                logging.error(f"Modbus error response: {error_code}")
            return False
            
        # Return success if we got a response
        return len(response) > 0
        
    except Exception as e:
        # Don't log as error if we're at 100% - likely device is rebooting
        if update_progress.get('percent', 0) >= 99.9:
            logging.info(f"Communication error (expected as device may be rebooting): {e}")
        else:
            logging.error(f"Direct serial request failed: {e}")
        return False

class DummyModbusResponse:
    """Dummy class to provide isError() method compatibility"""
    def __init__(self, success):
        self.success = success
        
    def isError(self):
        return not self.success

@app.route('/')
def index():
    # Start the Modbus scan when the index page is loaded
    start_scan_in_background()
    return render_template_string(HTML_TEMPLATE)

# Add route to get scan status
@app.route('/scan_status')
def get_scan_status():
    return scan_status

# Add route to get progress updates
@app.route('/progress')
def get_progress():
    return update_progress

def set_firmware_size(client, firmware_size, slave_id):
    """Write the firmware size as two 16-bit registers (little endian)"""
    size_low = firmware_size & 0xFFFF
    size_high = (firmware_size >> 16) & 0xFFFF
    reg_kwargs = {SLAVE_PARAM: slave_id}
    
    # Try multiple times for reliability
    for attempt in range(3):
        try:
            # Write low word first, then high word
            result_low = client.write_register(address=UPDATE_SIZE_REG, value=size_low, **reg_kwargs)
            result_high = client.write_register(address=UPDATE_SIZE_REG + 1, value=size_high, **reg_kwargs)
            
            if not result_low.isError() and not result_high.isError():
                logging.info(f"Successfully set firmware size: {firmware_size} bytes for device {slave_id}")
                return True
            else:
                logging.warning(f"Attempt {attempt+1}: Failed to set firmware size for device {slave_id}")
                time.sleep(0.1)
        except Exception as e:
            logging.warning(f"Attempt {attempt+1}: Error setting firmware size for device {slave_id}: {e}")
            time.sleep(0.1)
    
    # If we reach here, all attempts failed
    logging.error(f"Failed to set firmware size after multiple attempts for device {slave_id}")
    return False

def update_single_device(firmware_data, slave_id, start_time, client=None):
    """Update a single device with the firmware data"""
    global update_progress
    firmware_size = len(firmware_data)
    
    # Update progress tracking for this device
    update_progress['current_device'] = slave_id
    update_progress['percent'] = 0
    update_progress['bytes_sent'] = 0
    update_progress['total_bytes'] = firmware_size
    update_progress['chunks_sent'] = 0
    update_progress['status'] = f'Starting update for device {slave_id}'
    update_progress['error'] = None
    update_progress['completed'] = False
    
    # Update device-specific status
    update_progress['devices_status'][slave_id] = {
        'status': 'Connecting',
        'percent': 0,
        'bytes_sent': 0,
        'total_bytes': firmware_size,
        'error': None
    }
    
    # Calculate overall progress based on all devices
    calculate_overall_progress()
    
    # Update overall status message but keep individual devices' progress
    update_progress['status'] = f'Starting update for device {slave_id}'
    
    try:
        # Use provided client or connect if none provided
        if client is None:
            client = connect_modbus()
            new_client = True
        else:
            new_client = False
        
        # Set firmware size on device before enabling update mode
        update_progress['status'] = f'Setting firmware size for device {slave_id}'
        set_firmware_size(client, firmware_size, slave_id)
        
        # Enable update mode
        update_progress['status'] = f'Enabling update mode for device {slave_id}'
        coil_kwargs = {SLAVE_PARAM: slave_id}
        result = client.write_coil(address=UPDATE_ENABLE, value=True, **coil_kwargs)
        if result.isError():
            error_msg = f'Failed to enable update mode for device {slave_id}'
            update_progress['devices_status'][slave_id]['status'] = 'Failed'
            update_progress['devices_status'][slave_id]['error'] = error_msg
            return False, error_msg, client
        
        logging.info(f"Update mode enabled for device {slave_id}")
        
        # Update device status
        update_progress['devices_status'][slave_id]['status'] = 'Updating'
        
        # Process firmware in chunks
        total_chunks = (firmware_size + CHUNK_SIZE - 1) // CHUNK_SIZE
        logging.info(f"Sending {total_chunks} chunks of {CHUNK_SIZE} bytes each to device {slave_id}")
        
        # Update progress info
        update_progress['total_chunks'] = total_chunks
        update_progress['status'] = f'Transferring firmware to device {slave_id}'
        
        chunks_sent = 0
        success = False
        
        for retry in range(MAX_RETRIES):
            # Skip retry if we've already completed the update
            if update_progress['completed']:
                logging.info(f"Update already completed for device {slave_id}, skipping retry")
                break
                
            if retry > 0:
                logging.warning(f"Retry {retry}/{MAX_RETRIES} for device {slave_id}")
                update_progress['status'] = f'Retrying transfer for device {slave_id} (attempt {retry+1})'
                time.sleep(1)
            
            success = True
            chunks_sent = 0
            
            # Reset position for retry - need to check if client exists
            if client is not None:
                try:
                    client.close()
                except:
                    pass
                client = None
                
            # Create a new client for each retry
            client = connect_modbus()
            
            # Re-enable update mode if needed
            if retry > 0:
                # Close dedicated serial first
                close_dedicated_serial()
                
                # Use existing client to enable update mode
                coil_kwargs = {SLAVE_PARAM: slave_id}
                client.write_coil(address=UPDATE_ENABLE, value=True, **coil_kwargs)
                
                # Reopen dedicated serial
                if get_dedicated_serial() is None:
                    error_msg = f'Failed to re-establish dedicated serial connection for device {slave_id}'
                    update_progress['devices_status'][slave_id]['status'] = 'Failed'
                    update_progress['devices_status'][slave_id]['error'] = error_msg
                    return False, error_msg
            
            for offset in range(0, firmware_size, CHUNK_SIZE):
                # Skip processing if update is already completed
                if update_progress['completed']:
                    break
                    
                chunk = firmware_data[offset:offset + CHUNK_SIZE]
                registers = bytes_to_registers(chunk)
                chunks_sent += 1
                
                # Update progress tracking
                update_progress['chunks_sent'] = chunks_sent
                
                # Calculate bytes sent - make sure we don't exceed the total
                bytes_sent = min(offset + len(chunk), firmware_size)
                update_progress['bytes_sent'] = bytes_sent
                
                # Calculate percentage - cap at 100%
                device_percent = min(100, (bytes_sent / firmware_size) * 100)
                update_progress['percent'] = device_percent
                update_progress['devices_status'][slave_id]['percent'] = device_percent
                update_progress['devices_status'][slave_id]['bytes_sent'] = bytes_sent
                
                # Calculate speed
                elapsed = time.time() - start_time
                update_progress['speed'] = bytes_sent / elapsed / 1024 if elapsed > 0 else 0
                
                # Mark as completed if we're at 100%
                if device_percent >= 100:
                    update_progress['completed'] = True
                
                # Log progress for every 10th chunk or first/last chunk
                if chunks_sent % 10 == 0 or chunks_sent == 1 or chunks_sent == total_chunks:
                    logging.info(f"Device {slave_id} Progress: {update_progress['percent']:.1f}% ({bytes_sent}/{firmware_size} bytes) - {update_progress['speed']:.2f} KB/s")
                
                # Try to write the chunk
                record_num = offset // CHUNK_SIZE  # Use sequential record numbers
                
                # Try standard register write first (simpler)
                reg_kwargs = {SLAVE_PARAM: slave_id}
                try:
                    result = client.write_registers(
                        address=UPDATE_FILE,
                        values=registers,
                        **reg_kwargs
                    )
                    
                    # For better diagnostics, catch and log specific issues
                    if result.isError():
                        error_code = getattr(result, 'exception_code', None)
                        error_msg = f"Error code: {error_code}" if error_code else "Unknown error"
                        # Don't log as warning if we're near completion (expected behavior)
                        if device_percent >= 99.9:
                            logging.info(f"Register write response for device {slave_id} (expected as device may be rebooting): {error_msg}, trying file record approach")
                        else:
                            logging.warning(f"Register write failed for device {slave_id}: {error_msg}, trying file record approach")
                        raise Exception("Register write failed, trying file record")
                except Exception:
                    # If any part of the register write fails, use file record approach
                    raw_request = create_file_record_message(
                        file_number=UPDATE_FILE,
                        record_number=record_num,
                        record_data=registers
                    )
                    
                    # Execute with direct serial approach - bypass PyModbus execute
                    result = send_raw_request(client, raw_request, slave_id)
                
                # Check result safely regardless of which method was used
                is_error = False
                if hasattr(result, 'isError'):
                    is_error = result.isError()
                elif result is False:
                    is_error = True
                
                if is_error:
                    # Special handling for the last chunk (device might be rebooting)
                    is_last_chunk = (offset + CHUNK_SIZE >= firmware_size)
                    
                    if is_last_chunk and device_percent >= 99.9:
                        logging.info(f"Last chunk response for device {slave_id} indicates device may be rebooting (expected)")
                        update_progress['completed'] = True
                        update_progress['percent'] = 100
                        update_progress['devices_status'][slave_id]['percent'] = 100
                        success = True
                        break
                    else:
                        logging.error(f"Failed to write chunk {chunks_sent}/{total_chunks} for device {slave_id}")
                        update_progress['status'] = f'Failed for device {slave_id}'
                        update_progress['error'] = f"Failed to write chunk {chunks_sent}"
                        update_progress['devices_status'][slave_id]['status'] = 'Failed'
                        update_progress['devices_status'][slave_id]['error'] = f"Failed to write chunk {chunks_sent}"
                        success = False
                        break
                
                # Check if we're on the last chunk
                is_last_chunk = (offset + CHUNK_SIZE >= firmware_size)
                if is_last_chunk and success:
                    logging.info(f"Last chunk processed successfully for device {slave_id}")
                    update_progress['completed'] = True
                    update_progress['percent'] = 100
                    update_progress['devices_status'][slave_id]['percent'] = 100
                
                # Short delay between chunks - slightly increase for stability
                time.sleep(0.01)
    
        if not success:
            error_msg = f'Failed to upload firmware to device {slave_id} after retries'
            update_progress['status'] = f'Failed for device {slave_id}'
            update_progress['error'] = error_msg
            update_progress['devices_status'][slave_id]['status'] = 'Failed'
            update_progress['devices_status'][slave_id]['error'] = error_msg
            return False, error_msg
        
        # After the update loop completes successfully
        if success:
            logging.info(f"Firmware update successful for device {slave_id}")
            update_progress['status'] = f'Firmware update successful for device {slave_id}, waiting for device to reboot'
            update_progress['devices_status'][slave_id]['status'] = 'Complete'
            
            # Try to disable update mode, but don't fail if it doesn't work
            # (device might be rebooting)
            try:
                coil_kwargs = {SLAVE_PARAM: slave_id}
                client.write_coil(address=UPDATE_ENABLE, value=False, **coil_kwargs)
            except Exception as e:
                # Check if this is an expected error during reboot
                error_str = str(e)
                expected_reboot = any(expected_error in error_str for expected_error in EXPECTED_REBOOT_ERRORS)
                
                if expected_reboot:
                    logging.info(f"Could not disable update mode for device {slave_id}, device likely rebooting (expected behavior)")
                else:
                    logging.warning(f"Could not disable update mode for device {slave_id}: {e}")
            
            return True, None, client
            
    except Exception as e:
        error_msg = f"Update failed for device {slave_id}: {str(e)}"
        logging.error(error_msg, exc_info=True)
        
        # Update progress info
        update_progress['status'] = f'Failed for device {slave_id}'
        update_progress['error'] = str(e)
        update_progress['devices_status'][slave_id]['status'] = 'Failed'
        update_progress['devices_status'][slave_id]['error'] = str(e)
        
        # Ensure device is reset
        if client:
            try:
                coil_kwargs = {SLAVE_PARAM: slave_id}
                client.write_coil(address=UPDATE_ENABLE, value=False, **coil_kwargs)
            except:
                pass
        
        return False, error_msg, client

def calculate_overall_progress():
    """Calculate the overall progress based on all devices"""
    global update_progress
    
    # If there are no devices, set to 0
    if not update_progress['devices_total']:
        update_progress['percent'] = 0
        return
    
    # Calculate overall progress as weighted average of all devices
    total_percent = 0
    completed_devices = 0
    
    for device_id, device_status in update_progress['devices_status'].items():
        # Count completed devices
        if device_status['status'] == 'Complete':
            completed_devices += 1
            total_percent += 100
        else:
            total_percent += device_status.get('percent', 0)
    
    # Update overall progress and completed count
    update_progress['percent'] = total_percent / update_progress['devices_total']
    update_progress['devices_completed'] = completed_devices
    update_progress['completed'] = (completed_devices == update_progress['devices_total'])

@app.route('/update', methods=['POST'])
def update():
    global update_progress, detected_devices
    client = None
    start_time = time.time()
    
    # Reset progress tracking with completed flag
    update_progress = {
        'percent': 0,
        'bytes_sent': 0,
        'total_bytes': 0,
        'chunks_sent': 0,
        'total_chunks': 0,
        'speed': 0,
        'status': 'Starting',
        'error': None,
        'completed': False,
        'current_device': None,
        'devices_total': len(detected_devices),
        'devices_completed': 0,
        'devices_status': {}
    }
    
    # Initialize device status tracking with more complete info
    for device_id in detected_devices:
        update_progress['devices_status'][device_id] = {
            'status': 'Pending',
            'percent': 0,
            'bytes_sent': 0,
            'total_bytes': 0,
            'error': None
        }
    
    try:
        if 'firmware' not in request.files:
            return 'No firmware file selected', 400
        
        firmware_file = request.files['firmware']
        if not firmware_file.filename:
            return 'Invalid firmware file', 400
        
        # Read firmware data
        firmware_data = firmware_file.read()
        firmware_size = len(firmware_data)
        
        if firmware_size == 0:
            return 'Empty firmware file', 400
        
        # Save file information
        filename = firmware_file.filename
        logging.info(f"Processing update for {filename}, size: {firmware_size} bytes")
        
        if not detected_devices:
            return 'No Modbus devices detected. Please refresh the page to scan again.', 400
        
        logging.info(f"Starting sequential updates for {len(detected_devices)} devices: {detected_devices}")
        
        # Create a single client to use for all devices
        try:
            client = connect_modbus()
            logging.info("Connected to Modbus bus for sequential device updates")
        except Exception as e:
            logging.error(f"Failed to connect to Modbus bus: {e}")
            return f'Failed to connect to Modbus bus: {e}', 500
        
        results = []
        
        # Update each device sequentially using the same client
        for i, device_id in enumerate(detected_devices):
            logging.info(f"Starting update for device {device_id} ({i+1}/{len(detected_devices)})")
            
            # Update current device in progress
            update_progress['current_device'] = device_id
            update_progress['status'] = f'Starting update for device {device_id} ({i+1}/{len(detected_devices)})'
            
            # Short delay between device updates (just enough to stabilize communication)
            if i > 0:
                time.sleep(1)
            
            # Try updating the device with retries
            max_device_retries = 3
            device_success = False
            device_error = None
            
            for device_retry in range(max_device_retries):
                if device_retry > 0:
                    logging.info(f"Retrying device {device_id} update (attempt {device_retry+1}/{max_device_retries})")
                    time.sleep(1)  # Short delay between retries
                    
                # Update this specific device, passing the existing client
                success, error, client = update_single_device(firmware_data, device_id, start_time, client)
                device_error = error
                
                if success:
                    device_success = True
                    break
                elif client is None:
                    # If client was closed due to error, create a new one
                    try:
                        client = connect_modbus()
                        logging.info("Reconnected to Modbus bus after error")
                    except Exception as e:
                        logging.error(f"Failed to reconnect to Modbus bus: {e}")
                        device_error = f"Failed to reconnect: {e}"
                        break
            
            if device_success:
                logging.info(f"Successfully updated device {device_id}")
                results.append(f"Device {device_id}: Success")
                update_progress['devices_completed'] += 1
            else:
                logging.error(f"Failed to update device {device_id} after {max_device_retries} attempts: {device_error}")
                results.append(f"Device {device_id}: Failed - {device_error}")
        
        # Close the client after all devices are updated
        if client:
            try:
                client.close()
            except:
                pass
        
        # Calculate overall statistics
        end_time = time.time()
        duration_second = end_time - start_time
        duration_minutes = duration_second / 60
        
        # Update final status
        update_progress['status'] = 'Complete'
        
        # Return summary of the update process
        success_count = sum(1 for r in results if "Success" in r)
        fail_count = len(results) - success_count
        
        summary = f"""
        <html>
        <head>
            <title>Update Results</title>
            <style>
                body {{ font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; }}
                .success {{ background-color: #dff0d8; border: 1px solid #d6e9c6; padding: 15px; border-radius: 4px; }}
                .error {{ background-color: #f2dede; border: 1px solid #ebccd1; padding: 15px; border-radius: 4px; }}
                h2 {{ color: #3c763d; }}
                .stat {{ margin-bottom: 10px; }}
                .device {{ margin-top: 10px; padding: 5px; border-bottom: 1px solid #eee; }}
                .device.success {{ background-color: #dff0d8; }}
                .device.error {{ background-color: #f2dede; }}
            </style>
        </head>
        <body>
            <div class="summary">
                <h2>Firmware Update Results</h2>
                <div class="stat">File: {os.path.basename(filename)}</div>
                <div class="stat">Size: {firmware_size} bytes</div>
                <div class="stat">Total Devices: {len(detected_devices)}</div>
                <div class="stat">Successful: {success_count}</div>
                <div class="stat">Failed: {fail_count}</div>
                <div class="stat">Time: {duration_minutes:.2f} minutes ({duration_second:.2f} seconds)</div>
                
                <h3>Device Results:</h3>
                {" ".join(f'<div class="device {"success" if "Success" in r else "error"}">{r}</div>' for r in results)}
                
                <p><a href="/">Back to Update Page</a></p>
            </div>
        </body>
        </html>
        """
        
        return summary
    
    except Exception as e:
        logging.error(f"Update failed: {str(e)}", exc_info=True)
        
        # Update progress info
        update_progress['status'] = 'Failed'
        update_progress['error'] = str(e)
        
        # Calculate duration even for failed updates
        duration_second = time.time() - start_time
        duration_minutes = duration_second / 60
        
        # Ensure device is reset
        if client:
            try:
                client.write_coil(address=UPDATE_ENABLE, value=False, slave=SLAVE_ID)
                client.close()
            except:
                pass
        
        close_dedicated_serial()
        
        return f'Update failed after {duration_minutes:.2f} minutes ({duration_second:.2f} seconds): {str(e)}', 500

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)