from flask import Flask, request, render_template_string
from pymodbus.client import ModbusSerialClient
import logging
import colorlog
import time
import os
import struct
import serial  # Ensure this is at the top of the file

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

# Serial port settings
SERIAL_PORT = '/dev/cu.usbmodem58A80421031'  # Update this to match your port
BAUDRATE = 115200

# Flask app
app = Flask(__name__)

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
    'completed': False  # Flag to prevent progress reset
}

# HTML template
HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>ESP32 Firmware Update</title>
    <style>
        body { font-family: Arial, sans-serif; max-width: 800px; margin: 0 auto; padding: 20px; }
        h1 { color: #333; }
        .container { border: 1px solid #ddd; padding: 20px; border-radius: 5px; }
        .form-group { margin-bottom: 15px; }
        .btn { background-color: #4CAF50; color: white; padding: 10px 15px; border: none; cursor: pointer; }
        .btn:hover { background-color: #45a049; }
        #progress-container { display: none; margin-top: 20px; }
        #progress-bar { width: 100%; background-color: #f1f1f1; border-radius: 5px; }
        #progress { height: 30px; background-color: #4CAF50; border-radius: 5px; text-align: center; line-height: 30px; color: white; transition: width 0.5s; }
        #status { margin-top: 10px; }
        .info { color: #31708f; }
        .error { color: #a94442; font-weight: bold; }
    </style>
    <script>
        function startUpdate() {
            document.getElementById('progress-container').style.display = 'block';
            document.getElementById('upload-form').style.display = 'none';
            
            // Start polling for progress updates
            updateProgress();
            return true;
        }
        
        function updateProgress() {
            fetch('/progress')
                .then(response => response.json())
                .then(data => {
                    // Update progress bar
                    let progressBar = document.getElementById('progress');
                    progressBar.style.width = data.percent + '%';
                    progressBar.innerText = data.percent.toFixed(1) + '%';
                    
                    // Update status message
                    let statusElement = document.getElementById('status');
                    
                    if (data.error) {
                        statusElement.innerHTML = '<span class="error">Error: ' + data.error + '</span>';
                        statusElement.className = 'error';
                    } else {
                        let statusText = data.status;
                        if (data.bytes_sent > 0) {
                            statusText += ' - ' + Math.round(data.bytes_sent/1024) + ' KB / ' + 
                                         Math.round(data.total_bytes/1024) + ' KB';
                            if (data.speed > 0) {
                                statusText += ' (' + data.speed.toFixed(2) + ' KB/s)';
                            }
                        }
                        statusElement.innerText = statusText;
                        statusElement.className = 'info';
                    }
                    
                    // Continue polling if not complete
                    if (data.status !== 'Complete' && data.status !== 'Failed' && !data.error && !data.completed) {
                        setTimeout(updateProgress, 500);
                    }
                })
                .catch(error => {
                    console.error('Error fetching progress:', error);
                    setTimeout(updateProgress, 1000);
                });
        }
    </script>
</head>
<body>
    <h1>ESP32 Firmware Update</h1>
    <div class="container">
        <form id="upload-form" method="POST" action="/update" enctype="multipart/form-data" onsubmit="return startUpdate();">
            <div class="form-group">
                <label for="firmware">Select Firmware File (.bin):</label>
                <input type="file" id="firmware" name="firmware" accept=".bin" required>
            </div>
            <button type="submit" class="btn">Upload & Update</button>
        </form>
        <div id="progress-container">
            <h3>Uploading firmware...</h3>
            <div id="progress-bar">
                <div id="progress" style="width: 0%">0%</div>
            </div>
            <p id="status" class="info">Starting update...</p>
        </div>
    </div>
</body>
</html>
"""

# Add a global dedicated serial connection
_dedicated_serial = None

def connect_modbus():
    """Connect to Modbus device"""
    client = ModbusSerialClient(
        port=SERIAL_PORT,
        baudrate=BAUDRATE,
        bytesize=8,
        parity='N',
        stopbits=1,
        timeout=1.0
    )
    
    if not client.connect():
        raise ConnectionError(f"Failed to connect to Modbus device on {SERIAL_PORT}")
    
    return client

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
    """Safely close the dedicated serial connection"""
    global _dedicated_serial
    
    if _dedicated_serial is not None and _dedicated_serial.is_open:
        try:
            _dedicated_serial.close()
            logging.debug("Closed dedicated serial connection")
        except Exception as e:
            logging.error(f"Error closing serial connection: {e}")
        finally:
            _dedicated_serial = None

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
            logging.error(f"Modbus error response: {error_code}")
            return False
            
        # Return success if we got a response
        return len(response) > 0
        
    except Exception as e:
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
    return render_template_string(HTML_TEMPLATE)

# Add route to get progress updates
@app.route('/progress')
def get_progress():
    return update_progress

def set_firmware_size(client, firmware_size):
    """Write the firmware size as two 16-bit registers (little endian)"""
    size_low = firmware_size & 0xFFFF
    size_high = (firmware_size >> 16) & 0xFFFF
    reg_kwargs = {SLAVE_PARAM: SLAVE_ID}
    # Write low word first, then high word
    client.write_register(address=UPDATE_SIZE_REG, value=size_low, **reg_kwargs)
    client.write_register(address=UPDATE_SIZE_REG + 1, value=size_high, **reg_kwargs)

@app.route('/update', methods=['POST'])
def update():
    global update_progress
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
        'completed': False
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
        
        # Update progress info
        update_progress['total_bytes'] = firmware_size
        
        if firmware_size == 0:
            return 'Empty firmware file', 400
        
        # Save file information
        filename = firmware_file.filename
        logging.info(f"Processing update for {filename}, size: {firmware_size} bytes")
        
        # Connect to device for initial setup
        client = connect_modbus()
        # Set firmware size on ESP32 before enabling update mode
        set_firmware_size(client, firmware_size)
        # Enable update mode
        coil_kwargs = {SLAVE_PARAM: SLAVE_ID}
        result = client.write_coil(address=UPDATE_ENABLE, value=True, **coil_kwargs)
        if result.isError():
            return f'Failed to enable update mode: {result}', 500
        
        logging.info("Update mode enabled")
        
        # Close the ModbusClient to free the port for our dedicated connection
        client.close()
        client = None
        
        # Open dedicated serial connection for file transfers
        if get_dedicated_serial() is None:
            return 'Failed to establish dedicated serial connection', 500
        
        # Process firmware in chunks
        total_chunks = (firmware_size + CHUNK_SIZE - 1) // CHUNK_SIZE
        logging.info(f"Sending {total_chunks} chunks of {CHUNK_SIZE} bytes each")
        
        # Update progress info
        update_progress['total_chunks'] = total_chunks
        
        chunks_sent = 0
        success = False
        
        for retry in range(MAX_RETRIES):
            # Skip retry if we've already completed the update
            if update_progress['completed']:
                logging.info("Update already completed, skipping retry")
                break
                
            if retry > 0:
                logging.warning(f"Retry {retry}/{MAX_RETRIES}")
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
                coil_kwargs = {SLAVE_PARAM: SLAVE_ID}
                client.write_coil(address=UPDATE_ENABLE, value=True, **coil_kwargs)
                
                # Reopen dedicated serial
                if get_dedicated_serial() is None:
                    return 'Failed to re-establish dedicated serial connection', 500
            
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
                percent = min(100, (bytes_sent / firmware_size) * 100)
                update_progress['percent'] = percent
                
                # Calculate speed
                elapsed = time.time() - start_time
                update_progress['speed'] = bytes_sent / elapsed / 1024 if elapsed > 0 else 0
                
                # Mark as completed if we're at 100%
                if percent >= 100:
                    update_progress['completed'] = True
                
                # Log progress for every 10th chunk or first/last chunk
                if chunks_sent % 10 == 0 or chunks_sent == 1 or chunks_sent == total_chunks:
                    logging.info(f"Progress: {update_progress['percent']:.1f}% ({bytes_sent}/{firmware_size} bytes) - {update_progress['speed']:.2f} KB/s")
                
                # Try to write the chunk
                record_num = offset // CHUNK_SIZE  # Use sequential record numbers
                
                # Try standard register write first (simpler)
                reg_kwargs = {SLAVE_PARAM: SLAVE_ID}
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
                        logging.warning(f"Register write failed: {error_msg}, trying file record approach")
                        raise Exception("Register write failed, trying file record")
                except Exception:
                    # If any part of the register write fails, use file record approach
                    raw_request = create_file_record_message(
                        file_number=UPDATE_FILE,
                        record_number=record_num,
                        record_data=registers
                    )
                    
                    # Execute with direct serial approach - bypass PyModbus execute
                    result = send_raw_request(client, raw_request, SLAVE_ID)
                
                # Check result safely regardless of which method was used
                is_error = False
                if hasattr(result, 'isError'):
                    is_error = result.isError()
                elif result is False:
                    is_error = True
                
                if is_error:
                    logging.error(f"Failed to write chunk {chunks_sent}/{total_chunks}")
                    update_progress['status'] = 'Failed'
                    update_progress['error'] = f"Failed to write chunk {chunks_sent}"
                    success = False
                    break
                
                # Check if we're on the last chunk
                is_last_chunk = (offset + CHUNK_SIZE >= firmware_size)
                if is_last_chunk and success:
                    logging.info("Last chunk processed successfully")
                    update_progress['completed'] = True
                    update_progress['percent'] = 100
                
                # Short delay between chunks - slightly increase for stability
                time.sleep(0.01)
    
        if not success:
            update_progress['status'] = 'Failed'
            update_progress['error'] = 'Failed to upload firmware after retries'
            return 'Failed to upload firmware after retries', 500
        
        # After the update loop completes successfully
        if success:
            logging.info("Firmware update successful")
            
            # Complete update - check if client exists first
            if client is None:
                try:
                    client = connect_modbus()
                except Exception as e:
                    # It's okay if we can't connect - the device might be rebooting
                    logging.info(f"Could not reconnect to device, likely rebooting: {e}")
                    client = None
            
            # Try to disable update mode, but don't fail if it doesn't work
            # (device might be rebooting)
            if client:
                try:
                    client.write_coil(address=UPDATE_ENABLE, value=False, slave=SLAVE_ID)
                    client.close()
                except Exception as e:
                    logging.info(f"Could not disable update mode, device likely rebooting: {e}")
                finally:
                    client = None
            
            # Calculate statistics
            end_time = time.time()
            duration_second = end_time - start_time
            duration_minutes = duration_second / 60
            transfer_rate = firmware_size / duration_second / 1024 if duration_second > 0 else 0
            
            logging.info(f"Update completed in {duration_minutes:.2f} minutes ({duration_second:.2f} seconds)")
            logging.info(f"Transfer rate: {transfer_rate:.2f} KB/s")
            
            # Update progress info at completion
            update_progress['status'] = 'Complete'
            update_progress['percent'] = 100
            update_progress['completed'] = True
            
            # Update the HTML template to show better progress information
            return f"""
            <html>
            <head>
                <title>Update Complete</title>
                <style>
                    body {{ font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; }}
                    .success {{ background-color: #dff0d8; border: 1px solid #d6e9c6; padding: 15px; border-radius: 4px; }}
                    h2 {{ color: #3c763d; }}
                    .stat {{ margin-bottom: 10px; }}
                </style>
            </head>
            <body>
                <div class="success">
                    <h2>Firmware Update Complete</h2>
                    <div class="stat">File: {os.path.basename(filename)}</div>
                    <div class="stat">Size: {firmware_size} bytes</div>
                    <div class="stat">Chunks Sized: {CHUNK_SIZE} bytes (each)</div>
                    <div class="stat">Baud Rate: {BAUDRATE} bps</div>
                    <div class="stat">Time: {duration_minutes:.2f} minutes ({duration_second:.2f} seconds)</div>
                    <div class="stat">Speed: {transfer_rate:.2f} KB/s</div>
                    <p><a href="/">Back to Update Page</a></p>
                </div>
            </body>
            </html>
            """
    
    except Exception as e:
        logging.error(f"Update failed: {str(e)}", exc_info=True)
        
        # Update progress info
        update_progress['status'] = 'Failed'
        update_progress['error'] = str(e)
        
        # Calculate duration even for failed updates
        duration_second = time.time() - start_time
        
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