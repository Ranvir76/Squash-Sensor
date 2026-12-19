"""
logger.py - record flex-sensor readings to a CSV file.

Examples (Windows):
    py logger.py --player alex --label serve
    py logger.py --player alex --label slow_swing --duration 30
    py logger.py --simulate --duration 20          (no Arduino needed)
    py logger.py --list-ports                      (show serial ports)

Saves to data/YYYYMMDD_HHMMSS_<player>_<label>.csv with columns t_ms,raw,voltage.
Press Ctrl+C to stop recording at any time; everything so far is kept.
"""

import argparse
import csv
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import data_sources

PROJECT_FOLDER = Path(__file__).parent
FLUSH_EVERY_S = 1.0          # save to disk at least this often
STATUS_EVERY_S = 1.0         # how often to print progress
NO_DATA_WARNING_S = 4.0      # warn if nothing valid has arrived after this long
EXPECTED_STEP_MS = 10        # the sketch sends one reading every 10 ms


def parse_arguments():
    parser = argparse.ArgumentParser(description="Record flex-sensor data to a CSV file.")
    parser.add_argument("--player", default="player", help="player's name, e.g. alex")
    parser.add_argument("--label", default="session", help="what is being recorded, e.g. serve")
    parser.add_argument("--duration", type=float, default=None,
                        help="stop after this many seconds (default: until Ctrl+C)")
    parser.add_argument("--port", default=None, help="serial port, e.g. COM5 (default: auto-detect)")
    parser.add_argument("--simulate", action="store_true", help="use fake data instead of the Arduino")
    parser.add_argument("--data-dir", default=str(PROJECT_FOLDER / "data"),
                        help="folder to save CSV files in (default: data)")
    parser.add_argument("--list-ports", action="store_true", help="list serial ports and exit")
    return parser.parse_args()


def short_path(path):
    """Show a path relative to the current folder if possible (easier to read and copy)."""
    try:
        return os.path.relpath(path)
    except ValueError:  # e.g. a different drive on Windows
        return str(path)


def clean_name(text):
    """Make text safe for a file name: 'Alex B!' -> 'Alex_B'."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip())
    return cleaned.strip("_") or "unnamed"


def make_csv_path(data_dir, player, label):
    """data/20261219_153000_alex_serve.csv"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_name = f"{stamp}_{clean_name(player)}_{clean_name(label)}.csv"
    return Path(data_dir) / file_name


class TimestampChecker:
    """
    Keeps the Arduino timestamps going forward in the file.

    - A single reading with a time that goes backwards (or jumps far ahead)
      is almost certainly a corrupted line, so we skip it.
    - But if MANY readings in a row go backwards, the Arduino has restarted
      and its clock began again at 0. Then we shift the new times so the
      file carries on smoothly from where it was.
    """

    RESTART_AFTER_BAD_IN_A_ROW = 20
    BIGGEST_NORMAL_GAP_MS = 2000

    def __init__(self):
        self.last_t_ms = None
        self.shift_ms = 0
        self.bad_in_a_row = 0
        self.skipped_count = 0
        self.restart_count = 0

    def check(self, arduino_t_ms):
        """Return the timestamp to save, or None if this reading should be skipped."""
        t_ms = arduino_t_ms + self.shift_ms
        if self.last_t_ms is None:
            self.last_t_ms = t_ms
            return t_ms

        step = t_ms - self.last_t_ms
        if 0 < step <= self.BIGGEST_NORMAL_GAP_MS:
            self.bad_in_a_row = 0
            self.last_t_ms = t_ms
            return t_ms

        # This reading's time doesn't fit.
        self.bad_in_a_row += 1
        if self.bad_in_a_row < self.RESTART_AFTER_BAD_IN_A_ROW:
            self.skipped_count += 1
            return None

        # Lots in a row: the Arduino clock really did restart. Carry on from here.
        self.restart_count += 1
        self.bad_in_a_row = 0
        self.shift_ms = self.last_t_ms + EXPECTED_STEP_MS - arduino_t_ms
        self.last_t_ms = arduino_t_ms + self.shift_ms
        return self.last_t_ms


def duration_reached(first_t_ms, t_ms, duration_s):
    """True once a reading is later than the requested duration (Arduino clock)."""
    if duration_s is None or first_t_ms is None:
        return False
    return t_ms - first_t_ms > duration_s * 1000


def record(source, csv_path, duration_s=None, show_status=True):
    """
    Read from `source` and write rows to `csv_path` until the duration is
    reached, the source runs out (simulator only), or Ctrl+C is pressed.

    Returns a dictionary with some numbers about the recording.
    """
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    checker = TimestampChecker()
    row_count = 0
    first_t_ms = None
    last_t_ms = None
    last_raw = None
    stopped_by_user = False
    warned_no_data = False
    reached_end = False

    start_time = time.monotonic()
    last_flush_time = start_time
    last_status_time = start_time

    with open(csv_path, "w", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["t_ms", "raw", "voltage"])

        try:
            while True:
                for arduino_t_ms, raw in source.read_samples():
                    t_ms = checker.check(arduino_t_ms)
                    if t_ms is None:
                        continue
                    if duration_reached(first_t_ms, t_ms, duration_s):
                        reached_end = True
                        break
                    writer.writerow([t_ms, raw, data_sources.raw_to_voltage(raw)])
                    row_count += 1
                    if first_t_ms is None:
                        first_t_ms = t_ms
                    last_t_ms = t_ms
                    last_raw = raw

                now = time.monotonic()
                recorded_s = 0.0 if first_t_ms is None else (last_t_ms - first_t_ms) / 1000.0

                if reached_end:
                    break
                if hasattr(source, "finished") and source.finished():
                    break

                if row_count == 0 and not warned_no_data and now - start_time > NO_DATA_WARNING_S:
                    print("\nNo valid readings yet. Check that strain_logger.ino is uploaded,")
                    print("the Serial Monitor is closed, and the right port is used (--port).")
                    warned_no_data = True

                if now - last_flush_time >= FLUSH_EVERY_S:
                    csv_file.flush()
                    last_flush_time = now

                if show_status and now - last_status_time >= STATUS_EVERY_S and last_raw is not None:
                    print(f"\rRecording: {recorded_s:6.1f} s   {row_count:6d} readings   "
                          f"raw now {last_raw:4d}   (Ctrl+C to stop)", end="", flush=True)
                    last_status_time = now
        except KeyboardInterrupt:
            stopped_by_user = True

    recorded_s = 0.0 if first_t_ms is None else (last_t_ms - first_t_ms) / 1000.0
    return {
        "rows": row_count,
        "recorded_s": recorded_s,
        "bad_lines": source.bad_line_count,
        "skipped_timestamps": checker.skipped_count,
        "arduino_restarts": checker.restart_count,
        "stopped_by_user": stopped_by_user,
    }


def print_report(csv_path, stats):
    print()
    if stats["stopped_by_user"]:
        print("Stopped (Ctrl+C).")
    print(f"Saved {stats['rows']} readings ({stats['recorded_s']:.1f} s) to {short_path(csv_path)}")
    if stats["recorded_s"] > 0:
        rate = (stats["rows"] - 1) / stats["recorded_s"]
        print(f"Average rate: {rate:.1f} readings per second (aim: about 100)")
    if stats["bad_lines"] or stats["skipped_timestamps"]:
        print(f"Skipped {stats['bad_lines']} broken lines and "
              f"{stats['skipped_timestamps']} readings with bad timestamps (this is normal in small numbers).")
    if stats["arduino_restarts"]:
        print(f"Warning: the Arduino restarted {stats['arduino_restarts']} time(s) during recording.")
    if stats["rows"] > 0:
        print(f"\nNext step:  py analyze.py \"{short_path(csv_path)}\"")


def main():
    args = parse_arguments()

    if args.list_ports:
        ports = data_sources.describe_ports()
        print("\n".join(ports) if ports else "No serial ports found. Is the Arduino plugged in?")
        return 0

    try:
        source = data_sources.open_source(simulate=args.simulate, port=args.port,
                                          duration_s=args.duration)
    except data_sources.PortError as error:
        print(f"\nERROR: {error}")
        return 1

    label = args.label
    if args.simulate and "sim" not in label:
        label = f"{label}_sim"   # so fake files are easy to spot
    csv_path = make_csv_path(args.data_dir, args.player, label)

    print(f"Reading from {source.name}. Saving to {short_path(csv_path)}")
    if args.duration:
        print(f"Recording for {args.duration:g} seconds...")
    else:
        print("Recording until you press Ctrl+C...")

    try:
        stats = record(source, csv_path, duration_s=args.duration)
    except data_sources.PortError as error:
        print(f"\nERROR: {error}\nThe data recorded so far is saved in {csv_path}")
        return 1
    finally:
        source.close()

    print_report(csv_path, stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
