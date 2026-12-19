"""
data_sources.py - where the sensor readings come from.

Every "source" in this file works the same way:

    source = SerialSource("COM5")      # or SimulatedSource()
    samples = source.read_samples()    # a list of (t_ms, raw) pairs, maybe empty
    ...
    source.close()

  t_ms = the Arduino's own clock (millis()) in milliseconds
  raw  = the analog reading from A0 (0-1023)

The logger, calibration and live plot only ever call read_samples() and
close(). They don't care whether the numbers come from USB, the simulator or
(one day) Bluetooth. To add Bluetooth (BLE) later, write a new class here with
those same two methods, and nothing else needs to change.
"""

import time

import serial
from serial.tools import list_ports

import simulator

BAUD_RATE = 115200          # must match the Arduino sketch
ADC_MAX = 1023              # biggest number analogRead() can give
ADC_REFERENCE_VOLTS = 5.0   # the Uno's analog reference (its 5V pin)
FALLBACK_PORT = "COM5"      # used if we can't find the Arduino automatically

# USB chip makers found on Arduino Uno boards and clones (vendor IDs).
KNOWN_USB_VENDORS = {
    0x2341: "Arduino",
    0x2A03: "Arduino",
    0x1A86: "CH340 (used on many Elegoo boards)",
    0x0403: "FTDI",
    0x10C4: "Silicon Labs CP210x",
}


class PortError(Exception):
    """Raised with a friendly message when the serial port can't be used."""


# ---------------------------------------------------------------------------
# Helpers for turning text into numbers
# ---------------------------------------------------------------------------

def raw_to_voltage(raw):
    """Convert a raw reading (0-1023) to volts (0-5 V), rounded to 4 decimals."""
    return round(raw * ADC_REFERENCE_VOLTS / ADC_MAX, 4)


def parse_line(line):
    """
    Turn one line from the Arduino, like "12340,231", into (12340, 231).

    Returns None for anything that isn't a good reading: empty lines,
    messages starting with '#', half-received lines, or garbage.
    """
    line = line.strip()
    if line == "" or line.startswith("#"):
        return None

    parts = line.split(",")
    if len(parts) != 2:
        return None

    try:
        t_ms = int(parts[0])
        raw = int(parts[1])
    except ValueError:
        return None

    if t_ms < 0 or raw < 0 or raw > ADC_MAX:
        return None
    return t_ms, raw


def split_into_lines(leftover_text, new_text):
    """
    Serial data arrives in random-sized chunks, so a line can be cut in half.
    Join the leftover from last time with the new text, and return
    (complete_lines, new_leftover). The new leftover is the unfinished end.
    """
    all_text = leftover_text + new_text
    pieces = all_text.split("\n")
    complete_lines = pieces[:-1]
    unfinished_end = pieces[-1]
    return complete_lines, unfinished_end


def parse_lines(lines):
    """Parse many lines. Returns (good_samples, number_of_bad_lines)."""
    samples = []
    bad_count = 0
    for line in lines:
        sample = parse_line(line)
        if sample is not None:
            samples.append(sample)
        elif line.strip() != "" and not line.strip().startswith("#"):
            bad_count += 1  # it had text in it, but not a valid reading
    return samples, bad_count


def explain_missing_data(bad_line_count):
    """
    Explain why no good readings have arrived yet. If lines ARE arriving but
    can't be read, the Arduino is almost always running an old sketch (or one
    with a different baud rate) - not a broken sensor.
    """
    if bad_line_count > 0:
        return ("Data is arriving, but not in the 'millis,raw' format.\n"
                "Upload strain_logger.ino to the Arduino (the old sketch is still on it,\n"
                "or the baud rate isn't 115200).")
    return ("No data is arriving. Check the USB cable, that strain_logger.ino is\n"
            "uploaded, and that the right port is used (--port).")


# ---------------------------------------------------------------------------
# Finding and opening the serial port
# ---------------------------------------------------------------------------

def describe_ports():
    """Return a list of text lines describing every serial port on the PC."""
    descriptions = []
    for port in list_ports.comports():
        descriptions.append(f"{port.device}  -  {port.description}")
    return descriptions


def find_arduino_port():
    """Look for a USB serial port that looks like an Arduino. None if not found."""
    for port in list_ports.comports():
        if port.vid in KNOWN_USB_VENDORS:
            return port.device
        description = (port.description or "").lower()
        if "arduino" in description or "ch340" in description:
            return port.device
    return None


def choose_port(requested_port=None):
    """Decide which port to use: --port if given, else auto-detect, else COM5."""
    if requested_port:
        return requested_port

    found = find_arduino_port()
    if found:
        print(f"Found Arduino on {found}")
        return found

    print(f"Could not auto-detect the Arduino, trying {FALLBACK_PORT}")
    return FALLBACK_PORT


def open_serial_port(port_name, baud_rate=BAUD_RATE):
    """Open the port, or raise PortError with a message a person can act on."""
    try:
        # timeout=0.1 means a read waits at most 0.1 s, so Ctrl+C stays responsive.
        return serial.Serial(port_name, baud_rate, timeout=0.1)
    except serial.SerialException as error:
        text = str(error)
        if "Access is denied" in text or "PermissionError" in text or "busy" in text.lower():
            raise PortError(
                f"{port_name} is busy - another program is using it.\n"
                "Close the Arduino IDE Serial Monitor / Serial Plotter (or any other\n"
                "program connected to the Arduino) first, then try again."
            ) from error
        if "FileNotFoundError" in text or "No such file" in text or "cannot find" in text:
            raise PortError(
                f"Could not find {port_name}. Is the Arduino plugged in?\n"
                "Run  py logger.py --list-ports  to see the ports, then use --port."
            ) from error
        raise PortError(f"Could not open {port_name}: {text}") from error


# ---------------------------------------------------------------------------
# The data sources
# ---------------------------------------------------------------------------

class SerialSource:
    """Reads samples from the Arduino over USB."""

    def __init__(self, port_name, baud_rate=BAUD_RATE):
        self.name = port_name
        self.connection = open_serial_port(port_name, baud_rate)
        self.leftover_text = ""
        self.bad_line_count = 0

        # Opening the port restarts the Uno. Give it time to boot, then throw
        # away anything that arrived half-way through.
        time.sleep(2.0)
        self.connection.reset_input_buffer()

    def read_samples(self):
        """Return all complete readings received since the last call."""
        try:
            waiting = self.connection.in_waiting
            data = self.connection.read(waiting if waiting > 0 else 1)
        except serial.SerialException as error:
            raise PortError(f"Lost connection to {self.name}. Was the USB cable unplugged?") from error

        text = data.decode("ascii", errors="replace")
        lines, self.leftover_text = split_into_lines(self.leftover_text, text)
        samples, bad_count = parse_lines(lines)
        self.bad_line_count += bad_count
        return samples

    def close(self):
        self.connection.close()


class SimulatedSource:
    """
    Pretends to be the Arduino, sending a fake swing session.

    It produces text lines exactly like the real sketch (including the odd
    broken line), so the same parsing code gets tested.

    realtime=True  - readings arrive at the real speed (100 per second)
    realtime=False - every read_samples() call returns the next 1 second of
                     data straight away (handy for fast tests)
    """

    def __init__(self, duration_s=1800, realtime=True, seed=None, fatigue=0.25,
                 broken_line_every=400):
        self.name = "simulator"
        self.realtime = realtime
        self.bad_line_count = 0
        self.leftover_text = ""

        session = simulator.make_simulated_session(duration_s=duration_s, fatigue=fatigue, seed=seed)
        self.lines, self.arrival_times_s = self._make_lines(session, broken_line_every)
        self.next_line = 0
        self.start_time = time.monotonic()

    @staticmethod
    def _make_lines(session, broken_line_every):
        """Turn the fake session into text lines, with some broken ones mixed in."""
        lines = ["# strain_logger ready. Columns: millis,raw (SIMULATED)"]
        arrival_times_s = [0.0]
        first_t_ms = session["t_ms"][0]
        broken_examples = ["12", "4a7,1x3", "", ",", "99999,", "123,456,789"]

        for index, (t_ms, raw) in enumerate(zip(session["t_ms"], session["raw"])):
            arrival_s = (t_ms - first_t_ms) / 1000.0
            if broken_line_every and index > 0 and index % broken_line_every == 0:
                lines.append(broken_examples[index % len(broken_examples)])
                arrival_times_s.append(arrival_s)
            lines.append(f"{t_ms},{raw}")
            arrival_times_s.append(arrival_s)
        return lines, arrival_times_s

    def finished(self):
        return self.next_line >= len(self.lines)

    def read_samples(self):
        if self.realtime:
            time.sleep(0.02)  # don't hog the CPU
            elapsed_s = time.monotonic() - self.start_time
            end = self.next_line
            while end < len(self.lines) and self.arrival_times_s[end] <= elapsed_s:
                end += 1
        else:
            end = min(self.next_line + simulator.SAMPLE_RATE_HZ, len(self.lines))

        new_lines = self.lines[self.next_line:end]
        self.next_line = end
        samples, bad_count = parse_lines(new_lines)
        self.bad_line_count += bad_count
        return samples

    def close(self):
        pass  # nothing to close


class HeldPositionSimulatedSource:
    """
    Pretends the sensor is held still (used by calibrate.py --simulate).
    Call set_position() to pretend the sensor was moved.
    """

    def __init__(self, level_raw=simulator.SIM_FLAT_RAW):
        self.name = "simulator"
        self.level_raw = level_raw
        self.bad_line_count = 0
        self.t_ms = 0
        self.last_read_time = time.monotonic()

    def set_position(self, level_raw):
        self.level_raw = level_raw

    def read_samples(self):
        time.sleep(0.02)
        now = time.monotonic()
        count = int((now - self.last_read_time) * simulator.SAMPLE_RATE_HZ)
        if count == 0:
            return []
        self.last_read_time += count / simulator.SAMPLE_RATE_HZ
        readings = simulator.make_held_readings(self.level_raw, count)
        samples = []
        for raw in readings:
            self.t_ms += 10
            samples.append((self.t_ms, int(raw)))
        return samples

    def close(self):
        pass


def open_source(simulate=False, port=None, duration_s=None):
    """Create the right source from the command-line options."""
    if simulate:
        # Fit the fake session to the recording length, so a short test
        # recording still shows the whole fatigue pattern.
        return SimulatedSource(duration_s=duration_s + 1 if duration_s else 1800)
    return SerialSource(choose_port(port))
