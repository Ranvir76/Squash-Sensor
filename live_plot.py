"""
live_plot.py - watch the sensor signal live, for quick checks.

    py live_plot.py               (Arduino, auto-detect port)
    py live_plot.py --port COM5
    py live_plot.py --simulate    (fake data, no Arduino needed)

Close the window (or press Ctrl+C in the terminal) to stop.
Nothing is saved - use logger.py to record a session.

Good things to check before recording:
  - Flat/relaxed: the line sits still near the "flat" dashed line.
  - Bend to your calibration position: the line reaches the "bent" line.
  - The readings-per-second number stays close to 100.
"""

import argparse
import sys
from collections import deque

import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation

import calibrate
import data_sources

REFRESH_MS = 50   # redraw the chart 20 times per second


def parse_arguments():
    parser = argparse.ArgumentParser(description="Live plot of the flex sensor.")
    parser.add_argument("--port", default=None, help="serial port, e.g. COM5 (default: auto-detect)")
    parser.add_argument("--simulate", action="store_true", help="use fake data instead of the Arduino")
    parser.add_argument("--window", type=float, default=10.0, help="seconds of signal to show (default 10)")
    return parser.parse_args()


def create_live_plot(source, window_s, calibration):
    """
    Build the chart and return (figure, update_function).
    update_function() reads new samples and redraws; matplotlib calls it
    over and over to animate the chart.
    """
    max_points = int(window_s * 100) + 50
    times_ms = deque(maxlen=max_points)
    raws = deque(maxlen=max_points)

    figure, ax = plt.subplots(figsize=(10, 5))
    line, = ax.plot([], [], color="#257de0", linewidth=1.5)
    flat = float(calibration["flat_raw"])
    bent = float(calibration["bent_raw"])
    ax.axhline(flat, color="#666666", linestyle="--", linewidth=0.9)
    ax.axhline(bent, color="#666666", linestyle="--", linewidth=0.9)
    ax.annotate("flat (0%)", (0, flat), xycoords=("axes fraction", "data"), xytext=(4, 4),
                textcoords="offset points", fontsize=8, color="#666666")
    ax.annotate("bent (100%)", (0, bent), xycoords=("axes fraction", "data"), xytext=(4, 4),
                textcoords="offset points", fontsize=8, color="#666666")
    status = ax.text(0.99, 0.97, "waiting for data...", transform=ax.transAxes,
                     ha="right", va="top", fontsize=11, family="monospace")

    ax.set_xlim(-window_s, 0)
    ax.set_ylim(0, data_sources.ADC_MAX)
    ax.set_xlabel("seconds ago")
    ax.set_ylabel("raw reading (0-1023)")
    ax.set_title(f"Live flex sensor - {source.name}", loc="left")
    ax.grid(True, color="#e6e6e6")

    def update(_frame=None):
        try:
            new_samples = source.read_samples()
        except data_sources.PortError as error:
            status.set_text(f"ERROR: {error}")
            return line, status

        for t_ms, raw in new_samples:
            times_ms.append(t_ms)
            raws.append(raw)
        if not times_ms:
            if source.bad_line_count > 0:   # lines arrive, but none are readable
                status.set_text(data_sources.explain_missing_data(source.bad_line_count))
            return line, status

        newest_ms = times_ms[-1]
        seconds_ago = [(t - newest_ms) / 1000.0 for t in times_ms]
        line.set_data(seconds_ago, list(raws))

        readings_last_second = sum(1 for t in times_ms if newest_ms - t < 1000)
        latest_raw = raws[-1]
        strain = float(calibrate.raw_to_percent(latest_raw, calibration))
        status.set_text(f"raw {latest_raw:4d}   strain {strain:5.0f}%   {readings_last_second:3d} readings/s")
        return line, status

    return figure, update


def main():
    args = parse_arguments()
    calibration = calibrate.load_calibration()
    try:
        source = data_sources.open_source(simulate=args.simulate, port=args.port)
    except data_sources.PortError as error:
        print(f"\nERROR: {error}")
        return 1

    figure, update = create_live_plot(source, args.window, calibration)
    # Keep a reference to the animation, otherwise Python throws it away.
    animation = FuncAnimation(figure, update, interval=REFRESH_MS, cache_frame_data=False)
    try:
        plt.show()
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
    del animation
    return 0


if __name__ == "__main__":
    sys.exit(main())
