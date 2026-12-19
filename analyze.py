"""
analyze.py - turn a recorded CSV into swing statistics and charts.

Usage (Windows):
    py analyze.py data\\20261219_153000_alex_serve.csv
    py analyze.py data\\20261219_153000_alex_serve.csv --show     (also open the charts)

Results go to output/<session name>/:
    signal.png        - the whole recording, with each swing and spike marked
    swing_peaks.png   - peak strain and bend speed of every swing over time
    summary.csv       - one row per swing (opens in Excel)
    report.txt        - the plain-English summary that is printed at the end

Units used everywhere:
    strain %  - 0% = flat calibration position, 100% = bent calibration position
    speed %/s - how fast the strain changes. 500 %/s means bending through
                5 times the full calibration range in one second (or the whole
                range in 0.2 s).
"""

# =============================================================================
# SETTINGS YOU CAN TUNE
# Change these numbers, run the analysis again, and look at signal.png to see
# what changed. Flex sensors differ a lot, so expect to adjust them.
# =============================================================================

RESAMPLE_RATE_HZ = 100        # readings per second after evening out the timing

LOWPASS_CUTOFF_HZ = 10.0      # the filter removes wiggles faster than this.
                              # Lower = smoother but softens fast swings.
FILTER_ORDER = 4              # how sharply the filter cuts off (2-4 is typical)

REMOVE_DRIFT = True           # flex sensors slowly drift. If True, the resting
DRIFT_WINDOW_S = 10.0         # level is measured over this many seconds and
                              # subtracted, so rest always sits near 0%.

SWING_MIN_PEAK_PERCENT = 25.0       # a swing must reach at least this strain
SWING_MIN_RISE_PERCENT = 15.0       # ...and rise at least this much above the
                                    # signal around it (scipy "prominence")
SWING_MIN_GAP_S = 0.8               # two swings can't be closer together than this
SWING_EDGE_FRACTION = 0.10          # a swing starts/ends where the signal is 10% of
                                    # the way from its resting level up to the peak
SWING_BASELINE_LOOKBACK_S = 1.5     # how far before a peak to look for the resting level

SPIKE_SPEED_LIMIT = 1500.0          # %/s. Bending or releasing faster than this is
                                    # flagged as a spike ("erratic strain").
                                    # Look at the bottom panel of signal.png to tune.

FATIGUE_CHANGE_PERCENT = 10.0       # changes smaller than this between the first and
                                    # last third are reported as "about the same"

# =============================================================================

import argparse
import csv
import os
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.signal import butter, find_peaks, sosfiltfilt

import calibrate

PROJECT_FOLDER = Path(__file__).parent
MIN_RECORDING_S = 3.0   # shorter recordings are too short to analyze

# Chart colours (a colour-blind-friendly set)
COLOR_RAW = "#b5b5b5"
COLOR_FILTERED = "#257de0"
COLOR_SWING = "#f47230"
COLOR_SPIKE = "#dc3c3d"
COLOR_TEXT = "#444444"
COLOR_GRID = "#e6e6e6"


# -----------------------------------------------------------------------------
# Step 1: load and clean up the timing
# -----------------------------------------------------------------------------

def load_recording(csv_path):
    """Read a logger CSV and return (t_ms, raw) as numpy arrays."""
    table = pd.read_csv(csv_path, comment="#")
    missing = {"t_ms", "raw"} - set(table.columns)
    if missing:
        raise ValueError(f"{csv_path} is missing the column(s) {sorted(missing)}")
    table = table[["t_ms", "raw"]].apply(pd.to_numeric, errors="coerce").dropna()
    return table["t_ms"].to_numpy(dtype=float), table["raw"].to_numpy(dtype=float)


def resample_uniform(t_ms, raw, rate_hz):
    """
    The Arduino's readings are *about* 10 ms apart, but not exactly, and a few
    may be missing. Filters need exactly even spacing, so we draw a straight
    line between readings and pick values at perfectly even times.

    Returns (t_s, raw_even, gap_count). t_s starts at 0.
    """
    # Keep readings in time order and drop repeated timestamps.
    order = np.argsort(t_ms, kind="stable")
    t_ms, raw = t_ms[order], raw[order]
    keep = np.concatenate(([True], np.diff(t_ms) > 0))
    t_ms, raw = t_ms[keep], raw[keep]

    t_s = (t_ms - t_ms[0]) / 1000.0
    even_t_s = np.arange(0.0, t_s[-1], 1.0 / rate_hz)
    even_raw = np.interp(even_t_s, t_s, raw)

    gap_count = int(np.sum(np.diff(t_s) > 0.1))  # holes longer than 0.1 s
    return even_t_s, even_raw, gap_count


# -----------------------------------------------------------------------------
# Step 2: smooth and correct the signal
# -----------------------------------------------------------------------------

def lowpass_filter(signal, rate_hz, cutoff_hz=LOWPASS_CUTOFF_HZ, order=FILTER_ORDER):
    """
    Butterworth low-pass filter, run forwards AND backwards ("zero-phase") so
    the peaks don't get shifted later in time.
    """
    filter_sections = butter(order, cutoff_hz, btype="low", fs=rate_hz, output="sos")
    return sosfiltfilt(filter_sections, signal)


def measure_drift(strain, rate_hz, window_s=DRIFT_WINDOW_S):
    """
    Estimate the slowly-changing resting level. Within each window of time we
    take a low value (the 10th percentile) - swings are short bursts upward,
    so most of the time the sensor is near rest and this ignores the swings.
    """
    window = max(1, int(window_s * rate_hz))
    series = pd.Series(strain)
    return series.rolling(window, center=True, min_periods=1).quantile(0.10).to_numpy()


def bend_speed(strain, rate_hz):
    """How fast the strain changes, in % per second (the slope)."""
    return np.gradient(strain) * rate_hz


# -----------------------------------------------------------------------------
# Step 3: find swings and spikes
# -----------------------------------------------------------------------------

def find_swing_edges(strain, peak_index, rate_hz):
    """Return (start_index, end_index) of the swing around one peak."""
    lookback = int(SWING_BASELINE_LOOKBACK_S * rate_hz)
    resting_level = strain[max(0, peak_index - lookback):peak_index + 1].min()
    edge_level = resting_level + SWING_EDGE_FRACTION * (strain[peak_index] - resting_level)

    start = peak_index
    while start > 0 and strain[start - 1] > edge_level:
        start -= 1

    end = peak_index
    while end < len(strain) - 1 and strain[end + 1] > edge_level:
        end += 1
    return start, end


def find_swings(t_s, strain, speed, raw, rate_hz):
    """Find each swing (a bend-and-release) and measure it. Returns a list of dicts."""
    peak_indexes, _ = find_peaks(
        strain,
        height=SWING_MIN_PEAK_PERCENT,
        prominence=SWING_MIN_RISE_PERCENT,
        distance=max(1, int(SWING_MIN_GAP_S * rate_hz)),
    )

    swings = []
    for number, peak in enumerate(peak_indexes, start=1):
        start, end = find_swing_edges(strain, peak, rate_hz)
        swings.append({
            "swing": number,
            "start_s": t_s[start],
            "peak_time_s": t_s[peak],
            "end_s": t_s[end],
            "peak_strain_pct": strain[peak],
            "peak_raw": raw[start:end + 1].max(),
            "time_to_peak_s": t_s[peak] - t_s[start],
            "max_bend_speed_pct_per_s": speed[start:peak + 1].max(),
            "max_release_speed_pct_per_s": -speed[peak:end + 1].min(),
            "duration_s": t_s[end] - t_s[start],
            "recovery_time_s": t_s[end] - t_s[peak],
        })
    return swings


def find_spikes(t_s, speed, limit=SPIKE_SPEED_LIMIT):
    """
    Find moments where the bend speed goes over the limit (either direction).
    Readings in a row that are all over the limit count as one spike.
    """
    too_fast = np.abs(speed) > limit
    spikes = []
    i = 0
    while i < len(speed):
        if not too_fast[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(speed) and too_fast[j + 1]:
            j += 1
        fastest = i + int(np.argmax(np.abs(speed[i:j + 1])))
        spikes.append({
            "time_s": t_s[fastest],
            "speed_pct_per_s": speed[fastest],
            "direction": "bend" if speed[fastest] > 0 else "release",
        })
        i = j + 1
    return spikes


def attach_spikes_to_swings(swings, spikes):
    """Count how many spikes happened during each swing."""
    for swing in swings:
        swing["spikes"] = sum(1 for spike in spikes
                              if swing["start_s"] <= spike["time_s"] <= swing["end_s"])


def label_session_thirds(swings, session_length_s):
    """Mark each swing as being in the 'first', 'middle' or 'last' third."""
    for swing in swings:
        position = swing["peak_time_s"] / session_length_s
        if position < 1 / 3:
            swing["session_third"] = "first"
        elif position < 2 / 3:
            swing["session_third"] = "middle"
        else:
            swing["session_third"] = "last"


def compare_first_and_last_third(swings):
    """
    Fatigue check: compare the typical swing in the first third of the session
    with the typical swing in the last third.

    We use the median ("middle value") as the average, so one or two
    unusually hard swings don't distort the comparison.
    Returns None if there aren't at least 2 swings in each third.
    """
    first = [s for s in swings if s["session_third"] == "first"]
    last = [s for s in swings if s["session_third"] == "last"]
    if len(first) < 2 or len(last) < 2:
        return None

    def typical(group, key):
        return float(np.median([s[key] for s in group]))

    def change_pct(before, after):
        return (after - before) / abs(before) * 100.0 if before != 0 else 0.0

    first_peak = typical(first, "peak_strain_pct")
    last_peak = typical(last, "peak_strain_pct")
    first_speed = typical(first, "max_bend_speed_pct_per_s")
    last_speed = typical(last, "max_bend_speed_pct_per_s")
    return {
        "first_count": len(first),
        "last_count": len(last),
        "first_peak_pct": first_peak,
        "last_peak_pct": last_peak,
        "peak_change_pct": change_pct(first_peak, last_peak),
        "first_speed": first_speed,
        "last_speed": last_speed,
        "speed_change_pct": change_pct(first_speed, last_speed),
    }


# -----------------------------------------------------------------------------
# The whole analysis in one call (this is what the tests use)
# -----------------------------------------------------------------------------

def analyze_recording(t_ms, raw, calibration):
    """
    Run every analysis step on raw readings. Doesn't read or write any files,
    so it works the same whatever the data source was (USB, Bluetooth, fake).
    Returns a dictionary with everything the charts and summary need.
    """
    t_s, raw_even, gap_count = resample_uniform(np.asarray(t_ms, float), np.asarray(raw, float),
                                                RESAMPLE_RATE_HZ)
    if len(t_s) == 0 or t_s[-1] < MIN_RECORDING_S:
        raise ValueError(f"Recording is too short to analyze (need at least {MIN_RECORDING_S:g} s).")

    strain_unfiltered = calibrate.raw_to_percent(raw_even, calibration)
    strain = lowpass_filter(strain_unfiltered, RESAMPLE_RATE_HZ)

    if REMOVE_DRIFT:
        drift = measure_drift(strain, RESAMPLE_RATE_HZ)
        strain = strain - drift
        strain_unfiltered = strain_unfiltered - drift
    else:
        drift = np.zeros_like(strain)

    speed = bend_speed(strain, RESAMPLE_RATE_HZ)
    raw_filtered = lowpass_filter(raw_even, RESAMPLE_RATE_HZ)

    swings = find_swings(t_s, strain, speed, raw_filtered, RESAMPLE_RATE_HZ)
    spikes = find_spikes(t_s, speed)
    attach_spikes_to_swings(swings, spikes)
    session_length_s = float(t_s[-1])
    label_session_thirds(swings, session_length_s)

    return {
        "t_s": t_s,
        "strain_unfiltered": strain_unfiltered,
        "strain": strain,
        "speed": speed,
        "drift": drift,
        "swings": swings,
        "spikes": spikes,
        "fatigue": compare_first_and_last_third(swings),
        "session_length_s": session_length_s,
        "gap_count": gap_count,
        "calibration": calibration,
    }


# -----------------------------------------------------------------------------
# Outputs: CSV, charts, plain-English summary
# -----------------------------------------------------------------------------

SUMMARY_COLUMNS = [
    "swing", "peak_time_s", "peak_strain_pct", "peak_raw", "time_to_peak_s",
    "max_bend_speed_pct_per_s", "max_release_speed_pct_per_s", "duration_s",
    "recovery_time_s", "spikes", "session_third",
]


def save_summary_csv(swings, path):
    with open(path, "w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(SUMMARY_COLUMNS)
        for swing in swings:
            row = []
            for column in SUMMARY_COLUMNS:
                value = swing[column]
                if isinstance(value, (float, np.floating)):
                    value = round(float(value), 3)
                row.append(value)
            writer.writerow(row)


def style_axes(ax):
    """Quiet grid and axes so the data stands out."""
    ax.grid(True, color=COLOR_GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#bbbbbb")
    ax.tick_params(colors=COLOR_TEXT)


def plot_signal(results, path, title):
    """Top: raw vs filtered strain with swings marked. Bottom: bend speed with spike limit."""
    t_s = results["t_s"]
    swings = results["swings"]
    spikes = results["spikes"]
    figure, (top, bottom) = plt.subplots(2, 1, figsize=(14, 7.5), sharex=True,
                                         gridspec_kw={"height_ratios": [3, 2]})

    # --- Top panel: strain ---
    for swing in swings:
        top.axvspan(swing["start_s"], swing["end_s"], color=COLOR_SWING, alpha=0.10, linewidth=0)
    top.plot(t_s, results["strain_unfiltered"], color=COLOR_RAW, linewidth=0.8, label="raw (unfiltered)")
    top.plot(t_s, results["strain"], color=COLOR_FILTERED, linewidth=1.6, label="filtered")
    top.axhline(SWING_MIN_PEAK_PERCENT, color=COLOR_TEXT, linewidth=0.8, linestyle="--",
                label=f"swing threshold ({SWING_MIN_PEAK_PERCENT:g}%)")
    if swings:
        top.plot([s["peak_time_s"] for s in swings], [s["peak_strain_pct"] for s in swings],
                 "o", color=COLOR_SWING, markersize=7, markeredgecolor="white", markeredgewidth=1.5,
                 label=f"swing peaks ({len(swings)})", zorder=5)
        if len(swings) <= 40:
            for swing in swings:
                top.annotate(str(swing["swing"]), (swing["peak_time_s"], swing["peak_strain_pct"]),
                             textcoords="offset points", xytext=(0, 7), ha="center",
                             fontsize=8, color=COLOR_TEXT)
    top.set_ylabel("strain (% of calibrated bend)", color=COLOR_TEXT)
    top.set_title(title, loc="left", color=COLOR_TEXT, fontsize=12)
    top.legend(loc="upper right", fontsize=8, frameon=False, ncol=4)
    style_axes(top)

    # --- Bottom panel: bend speed ---
    bottom.plot(t_s, results["speed"], color=COLOR_FILTERED, linewidth=1.0, label="bend speed")
    for limit in (SPIKE_SPEED_LIMIT, -SPIKE_SPEED_LIMIT):
        bottom.axhline(limit, color=COLOR_SPIKE, linewidth=0.9, linestyle="--")
    if spikes:
        bottom.plot([s["time_s"] for s in spikes], [s["speed_pct_per_s"] for s in spikes],
                    "X", color=COLOR_SPIKE, markersize=9, markeredgecolor="white",
                    label=f"spikes over +/-{SPIKE_SPEED_LIMIT:g} %/s ({len(spikes)})", zorder=5)
    else:
        bottom.plot([], [], "--", color=COLOR_SPIKE, label=f"spike limit +/-{SPIKE_SPEED_LIMIT:g} %/s (none found)")
    bottom.set_ylabel("speed (%/s)\n+ bending, - releasing", color=COLOR_TEXT)
    bottom.set_xlabel("time (s)", color=COLOR_TEXT)
    bottom.legend(loc="upper right", fontsize=8, frameon=False, ncol=2)
    style_axes(bottom)

    figure.tight_layout()
    figure.savefig(path, dpi=130)
    return figure


def plot_swing_peaks(results, path, title):
    """Peak strain and bend speed of every swing over the session, with thirds shaded."""
    swings = results["swings"]
    length = results["session_length_s"]
    figure, (top, bottom) = plt.subplots(2, 1, figsize=(11, 7), sharex=True)

    panels = [
        (top, "peak_strain_pct", "peak strain (%)"),
        (bottom, "max_bend_speed_pct_per_s", "max bend speed (%/s)"),
    ]
    for ax, key, label in panels:
        ax.axvspan(0, length / 3, color="#9c9c9c", alpha=0.10, linewidth=0)
        ax.axvspan(2 * length / 3, length, color="#9c9c9c", alpha=0.10, linewidth=0)
        times = [s["peak_time_s"] for s in swings]
        values = [s[key] for s in swings]
        ax.plot(times, values, "-", color=COLOR_FILTERED, linewidth=1.0, alpha=0.6)
        ax.plot(times, values, "o", color=COLOR_FILTERED, markersize=7, markeredgecolor="white",
                markeredgewidth=1.5, label="swing")
        spiky = [s for s in swings if s["spikes"] > 0]
        if spiky:
            ax.plot([s["peak_time_s"] for s in spiky], [s[key] for s in spiky], "X", color=COLOR_SPIKE,
                    markersize=10, markeredgecolor="white", label="swing with a spike", zorder=5)

        # Typical (median) value in the first and last third, as short lines.
        for third, x_from, x_to in (("first", 0, length / 3), ("last", 2 * length / 3, length)):
            group = [s[key] for s in swings if s["session_third"] == third]
            if group:
                typical = float(np.median(group))
                ax.hlines(typical, x_from, x_to, color=COLOR_TEXT, linewidth=1.2, linestyle="--")
                ax.annotate(f"{third} third median: {typical:.0f}", ((x_from + x_to) / 2, typical),
                            textcoords="offset points", xytext=(0, 6), ha="center", fontsize=8,
                            color=COLOR_TEXT)
        ax.set_ylabel(label, color=COLOR_TEXT)
        ax.set_ylim(bottom=0)
        style_axes(ax)

    top.set_title(title, loc="left", color=COLOR_TEXT, fontsize=12)
    top.legend(loc="upper right", fontsize=8, frameon=False)
    bottom.set_xlabel("time of swing peak (s)   (shaded = first and last third of the session)",
                      color=COLOR_TEXT)
    bottom.set_xlim(0, length)
    figure.tight_layout()
    figure.savefig(path, dpi=130)
    return figure


def describe_results(results, session_name):
    """Build the plain-English summary as a list of lines."""
    swings = results["swings"]
    spikes = results["spikes"]
    calibration = results["calibration"]
    length = results["session_length_s"]
    lines = [f"Session: {session_name}",
             f"Length: {length:.1f} s, {len(swings)} swings found"
             + (f" (about {len(swings) / length * 60:.0f} per minute)" if swings else "")]

    if not swings:
        lines.append("No swings found. If there should be some, lower SWING_MIN_PEAK_PERCENT "
                     "at the top of analyze.py, or re-run calibrate.py.")
    else:
        def median_of(key):
            return float(np.median([s[key] for s in swings]))
        biggest = max(swings, key=lambda s: s["peak_strain_pct"])
        lines.append(f"Typical swing: peak strain {median_of('peak_strain_pct'):.0f}%, "
                     f"reaches its peak in {median_of('time_to_peak_s'):.2f} s, "
                     f"lasts {median_of('duration_s'):.2f} s, "
                     f"back to rest {median_of('recovery_time_s'):.2f} s after the peak.")
        lines.append(f"Typical top bend speed: {median_of('max_bend_speed_pct_per_s'):.0f} %/s.")
        lines.append(f"Biggest swing: #{biggest['swing']} at {biggest['peak_time_s']:.1f} s "
                     f"with {biggest['peak_strain_pct']:.0f}% strain.")

    if spikes:
        spiky = [str(s["swing"]) for s in swings if s["spikes"] > 0]
        where = f" during swing(s) #{', #'.join(spiky)}" if spiky else ""
        lines.append(f"Spikes: {len(spikes)} moment(s) where the bend speed went over "
                     f"{SPIKE_SPEED_LIMIT:g} %/s{where}. These are very sudden bends or releases - "
                     "worth checking technique (this is a flag to look at, not a diagnosis).")
    else:
        lines.append(f"Spikes: none (no bend speed over {SPIKE_SPEED_LIMIT:g} %/s).")

    fatigue = results["fatigue"]
    if fatigue is None:
        lines.append("Fatigue: not enough swings to compare the first and last third "
                     "(need at least 2 in each).")
    else:
        lines.append("Fatigue (typical swing, first third vs last third of the session):")
        lines.append(f"  peak strain {describe_change(fatigue['peak_change_pct'])}: "
                     f"{fatigue['first_peak_pct']:.0f}% -> {fatigue['last_peak_pct']:.0f}% "
                     f"({fatigue['peak_change_pct']:+.0f}%)")
        lines.append(f"  bend speed  {describe_change(fatigue['speed_change_pct'])}: "
                     f"{fatigue['first_speed']:.0f} -> {fatigue['last_speed']:.0f} %/s "
                     f"({fatigue['speed_change_pct']:+.0f}%)")
        if (fatigue["peak_change_pct"] < -FATIGUE_CHANGE_PERCENT
                or fatigue["speed_change_pct"] < -FATIGUE_CHANGE_PERCENT):
            lines.append("  Weaker or slower swings late in a session can be a sign of tiredness.")

    lines.append(f"Calibration used: flat = {float(calibration['flat_raw']):.0f}, "
                 f"bent = {float(calibration['bent_raw']):.0f} raw "
                 f"({calibration.get('bent_description', '')}). Over 100% = bent past that position.")
    if results["gap_count"]:
        lines.append(f"Note: {results['gap_count']} gap(s) in the data longer than 0.1 s were filled in.")
    return lines


def describe_change(change_pct):
    """Words for a percentage change: 'dropped', 'rose' or 'stayed about the same'."""
    if change_pct <= -FATIGUE_CHANGE_PERCENT:
        return "dropped"
    if change_pct >= FATIGUE_CHANGE_PERCENT:
        return "rose"
    return "stayed about the same"


def analyze_file(csv_path, output_root=PROJECT_FOLDER / "output", calibration=None, show=False):
    """Analyze one CSV file and write all outputs. Returns (results, output_folder, summary_lines)."""
    csv_path = Path(csv_path)
    session_name = csv_path.stem
    if calibration is None:
        calibration = calibrate.load_calibration()

    t_ms, raw = load_recording(csv_path)
    results = analyze_recording(t_ms, raw, calibration)

    output_folder = Path(output_root) / session_name
    output_folder.mkdir(parents=True, exist_ok=True)
    save_summary_csv(results["swings"], output_folder / "summary.csv")
    plot_signal(results, output_folder / "signal.png", f"{session_name} - full signal")
    plot_swing_peaks(results, output_folder / "swing_peaks.png", f"{session_name} - swing by swing")

    lines = describe_results(results, session_name)
    (output_folder / "report.txt").write_text("\n".join(lines) + "\n")

    if show:
        plt.show()
    plt.close("all")
    return results, output_folder, lines


def main():
    parser = argparse.ArgumentParser(description="Analyze a flex-sensor recording.")
    parser.add_argument("csv_file", help="a CSV made by logger.py")
    parser.add_argument("--show", action="store_true", help="also open the charts in a window")
    parser.add_argument("--calibration", default=str(calibrate.CALIBRATION_FILE),
                        help="calibration file (default: calibration.json)")
    args = parser.parse_args()

    if not Path(args.csv_file).exists():
        print(f"ERROR: can't find {args.csv_file}")
        return 1

    calibration = calibrate.load_calibration(args.calibration)
    try:
        _results, output_folder, lines = analyze_file(args.csv_file, calibration=calibration,
                                                      show=args.show)
    except ValueError as error:
        print(f"ERROR: {error}")
        return 1

    print()
    print("\n".join(lines))
    try:
        shown_folder = os.path.relpath(output_folder)   # shorter, easier to read
    except ValueError:                                  # different drive on Windows
        shown_folder = output_folder
    print(f"\nCharts and summary.csv saved in {shown_folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
