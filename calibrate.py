"""
calibrate.py - teach the software what "flat" and "bent" look like.

Run it with the sensor taped on, exactly as it will be used:
    py calibrate.py
    py calibrate.py --simulate        (practice without the Arduino)

Step 1: hold the joint straight/relaxed (sensor flat) for 5 seconds.
Step 2: bend to a position you can repeat (for example wrist bent back as
        far as is comfortable, or elbow at 90 degrees) and hold for 5 seconds.

The results go into calibration.json. The analysis then shows strain as a
percentage: 0% = flat position, 100% = your bent position. Values above 100%
mean the sensor bent further than the calibration position.

Why use the middle value (median) instead of the lowest/highest reading?
One noisy reading would move the min or max a lot, but hardly changes the
median. The min and max are saved too, so you can see how steady you held.
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

import data_sources
import simulator

CALIBRATION_FILE = Path(__file__).parent / "calibration.json"

# Used when calibration.json doesn't exist yet. Based on the first tests:
# about 85 when flat and about 370 on a slow bend.
DEFAULT_CALIBRATION = {
    "flat_raw": 85.0,
    "bent_raw": 370.0,
    "bent_description": "default guess - run calibrate.py for your own sensor",
}

HOLD_SECONDS = 5.0
MIN_DIFFERENCE_RAW = 30   # if flat and bent are closer than this, something is wrong


# ---------------------------------------------------------------------------
# Functions the analysis uses
# ---------------------------------------------------------------------------

def load_calibration(path=CALIBRATION_FILE, quiet=False):
    """Read calibration.json, or return the default values if it's missing/broken."""
    path = Path(path)
    if not path.exists():
        if not quiet:
            print(f"No {path.name} found - using default calibration "
                  f"(flat={DEFAULT_CALIBRATION['flat_raw']:g}, bent={DEFAULT_CALIBRATION['bent_raw']:g}). "
                  "Run calibrate.py for more accurate percentages.")
        return dict(DEFAULT_CALIBRATION)

    try:
        with open(path) as file:
            calibration = json.load(file)
        float(calibration["flat_raw"])
        float(calibration["bent_raw"])
    except (ValueError, KeyError, TypeError) as error:
        print(f"Could not read {path} ({error}) - using default calibration.")
        return dict(DEFAULT_CALIBRATION)
    return calibration


def raw_to_percent(raw, calibration):
    """
    Convert raw readings to % bend: 0% at the flat value, 100% at the bent value.

    This is a straight-line conversion. Real flex sensors are not perfectly
    linear, so treat the % as "how far towards the calibration bend", not as
    an exact angle. It works whichever way the reading moves when bending
    (up or down), because it uses the two calibration points.
    """
    flat = float(calibration["flat_raw"])
    bent = float(calibration["bent_raw"])
    return (np.asarray(raw, dtype=float) - flat) / (bent - flat) * 100.0


def save_calibration(calibration, path=CALIBRATION_FILE):
    with open(path, "w") as file:
        json.dump(calibration, file, indent=2)


# ---------------------------------------------------------------------------
# The guided calibration
# ---------------------------------------------------------------------------

def record_hold(source, seconds):
    """Collect raw readings for `seconds` seconds and return them as an array."""
    readings = []
    end_time = time.monotonic() + seconds
    while time.monotonic() < end_time:
        for _t_ms, raw in source.read_samples():
            readings.append(raw)
        seconds_left = max(0.0, end_time - time.monotonic())
        print(f"\r  Hold still... {seconds_left:3.1f} s left   ", end="", flush=True)
    print()
    return np.array(readings)


def summarize_hold(readings):
    """Return the numbers we keep about one held position."""
    return {
        "median": float(np.median(readings)),
        "min": int(readings.min()),
        "max": int(readings.max()),
        "noise": round(float(np.std(readings)), 2),
        "count": int(len(readings)),
    }


def guided_step(source, instruction, seconds):
    print()
    print(instruction)
    input("  Press Enter when you are in position...")
    print("  Get ready: 3", end="", flush=True)
    for number in (2, 1):
        time.sleep(1)
        print(f" {number}", end="", flush=True)
    time.sleep(1)
    print(" go!")
    source.read_samples()  # throw away readings from while you were getting ready
    readings = record_hold(source, seconds)
    if len(readings) == 0:
        raise data_sources.PortError("No readings arrived. Is strain_logger.ino uploaded?")
    summary = summarize_hold(readings)
    print(f"  Got {summary['count']} readings: middle value {summary['median']:.0f} "
          f"(min {summary['min']}, max {summary['max']}, noise +/-{summary['noise']:.1f})")
    return summary


def parse_arguments():
    parser = argparse.ArgumentParser(description="Guided flex-sensor calibration.")
    parser.add_argument("--port", default=None, help="serial port, e.g. COM5 (default: auto-detect)")
    parser.add_argument("--simulate", action="store_true", help="practice with fake data")
    parser.add_argument("--seconds", type=float, default=HOLD_SECONDS, help="seconds to hold each position")
    parser.add_argument("--output", default=str(CALIBRATION_FILE), help="where to save (default: calibration.json)")
    return parser.parse_args()


def main():
    args = parse_arguments()

    try:
        if args.simulate:
            source = data_sources.HeldPositionSimulatedSource(simulator.SIM_FLAT_RAW)
        else:
            source = data_sources.SerialSource(data_sources.choose_port(args.port))
    except data_sources.PortError as error:
        print(f"\nERROR: {error}")
        return 1

    print("=== Flex sensor calibration ===")
    print("Tape the sensor on exactly how you will wear it while playing.")

    try:
        flat = guided_step(source, "STEP 1: Hold the joint STRAIGHT and relaxed (sensor flat).", args.seconds)

        description = input("\nWhat bent position will you use? (e.g. 'wrist bent back fully') ").strip()
        if args.simulate:
            source.set_position(simulator.SIM_BENT_RAW)  # pretend the sensor was bent

        bent = guided_step(source, f"STEP 2: BEND to your position ({description or 'bent'}) and hold it.",
                           args.seconds)
    except (KeyboardInterrupt, EOFError):
        print("\nCalibration cancelled. Nothing was saved.")
        return 1
    except data_sources.PortError as error:
        print(f"\nERROR: {error}")
        return 1
    finally:
        source.close()

    difference = abs(bent["median"] - flat["median"])
    if difference < MIN_DIFFERENCE_RAW:
        print(f"\nThe flat and bent readings are only {difference:.0f} apart - too close to use.")
        print("Check the sensor is taped over the joint and bend further. Nothing was saved.")
        return 1

    calibration = {
        "flat_raw": flat["median"],
        "bent_raw": bent["median"],
        "bent_description": description or "bent",
        "flat_hold": flat,
        "bent_hold": bent,
        "created": datetime.now().isoformat(timespec="seconds"),
        "simulated": args.simulate,
    }
    save_calibration(calibration, args.output)
    print(f"\nSaved to {args.output}: flat = {flat['median']:.0f}, bent = {bent['median']:.0f}")
    print("Tip: re-calibrate whenever you re-tape the sensor - its position changes the readings.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
