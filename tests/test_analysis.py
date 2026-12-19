"""
Tests for the strain logger. They use simulated data, so no Arduino is needed.

Run them from the project folder with:
    py -m pytest
"""

import sys
from pathlib import Path

import matplotlib
import numpy as np
import pytest
import serial

matplotlib.use("Agg")  # draw charts to files only, never open windows during tests

# Let the tests import the project's files (they live one folder up).
PROJECT_FOLDER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_FOLDER))

import analyze  # noqa: E402
import calibrate  # noqa: E402
import data_sources  # noqa: E402
import logger  # noqa: E402
import simulator  # noqa: E402

CALIBRATION = calibrate.DEFAULT_CALIBRATION


def run_simulated_analysis(**simulation_options):
    session = simulator.make_simulated_session(**simulation_options)
    results = analyze.analyze_recording(session["t_ms"], session["raw"], CALIBRATION)
    return session, results


def count_matches(true_times, found_times, tolerance_s=0.15):
    """How many of the true times have a found time close to them."""
    return sum(1 for true in true_times if any(abs(true - found) <= tolerance_s for found in found_times))


# --- Reading serial text ---------------------------------------------------

def test_parse_line_accepts_good_readings():
    assert data_sources.parse_line("12340,231") == (12340, 231)
    assert data_sources.parse_line("  12340,231\r\n") == (12340, 231)


def test_parse_line_rejects_bad_lines():
    bad_lines = ["", "# hello", "12", "12,", ",5", "abc,5", "1,2,3", "100,2000", "100,-5", "231,1.13"]
    for line in bad_lines:
        assert data_sources.parse_line(line) is None, line


def test_split_into_lines_keeps_the_unfinished_end():
    lines, leftover = data_sources.split_into_lines("", "10,85\n20,8")
    assert lines == ["10,85"] and leftover == "20,8"
    lines, leftover = data_sources.split_into_lines(leftover, "6\n30,87\n")
    assert lines == ["20,86", "30,87"] and leftover == ""


def test_busy_port_gives_friendly_message(monkeypatch):
    def pretend_port_is_busy(*args, **kwargs):
        raise serial.SerialException("could not open port 'COM5': PermissionError(13, 'Access is denied.', None, 5)")
    monkeypatch.setattr(serial, "Serial", pretend_port_is_busy)
    with pytest.raises(data_sources.PortError, match="Serial Monitor"):
        data_sources.open_serial_port("COM5")


def test_missing_data_message_points_to_old_sketch():
    assert "Upload strain_logger.ino" in data_sources.explain_missing_data(bad_line_count=50)
    assert "No data is arriving" in data_sources.explain_missing_data(bad_line_count=0)


# --- Logger ----------------------------------------------------------------

def test_timestamp_checker_skips_one_corrupt_time():
    checker = logger.TimestampChecker()
    assert checker.check(1000) == 1000
    assert checker.check(1010) == 1010
    assert checker.check(99999) is None   # corrupted, jumps far ahead
    assert checker.check(1020) == 1020
    assert checker.skipped_count == 1


def test_timestamp_checker_handles_arduino_restart():
    checker = logger.TimestampChecker()
    for t in range(1000, 2000, 10):
        checker.check(t)
    saved = [checker.check(t) for t in range(0, 500, 10)]  # Arduino clock started again
    kept = [t for t in saved if t is not None]
    assert checker.restart_count == 1
    assert all(b > a for a, b in zip(kept, kept[1:]))       # still moving forward
    assert kept[0] > 1990


def test_logger_writes_csv_from_simulator(tmp_path):
    source = data_sources.SimulatedSource(duration_s=20, realtime=False, seed=1)
    csv_path = tmp_path / "test_session.csv"
    stats = logger.record(source, csv_path, duration_s=10, show_status=False)
    lines = csv_path.read_text().splitlines()
    assert lines[0] == "t_ms,raw,voltage"
    assert 990 <= stats["rows"] <= 1010          # about 10 s at 100 per second
    assert stats["bad_lines"] > 0                # the simulator sends some broken lines...
    assert len(lines) == stats["rows"] + 1       # ...and none of them got into the file


def test_clean_name_makes_safe_file_names():
    assert logger.clean_name("Alex B!") == "Alex_B"
    assert logger.clean_name("   ") == "unnamed"


# --- Calibration -----------------------------------------------------------

def test_raw_to_percent_uses_calibration_points():
    calibration = {"flat_raw": 100, "bent_raw": 300}
    assert np.allclose(calibrate.raw_to_percent([100, 200, 300, 500], calibration), [0, 50, 100, 200])


def test_raw_to_percent_works_when_bending_lowers_the_reading():
    calibration = {"flat_raw": 600, "bent_raw": 400}
    assert np.allclose(calibrate.raw_to_percent([600, 500, 400], calibration), [0, 50, 100])


def test_missing_calibration_file_uses_default(tmp_path):
    calibration = calibrate.load_calibration(tmp_path / "nope.json", quiet=True)
    assert calibration["flat_raw"] == calibrate.DEFAULT_CALIBRATION["flat_raw"]


# --- Analysis --------------------------------------------------------------

@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_finds_every_simulated_swing(seed):
    session, results = run_simulated_analysis(duration_s=90, seed=seed)
    found = [s["peak_time_s"] for s in results["swings"]]
    true = session["swing_peak_s"]
    assert len(found) == len(true)
    assert count_matches(true, found) == len(true)


def test_swing_measurements_are_sensible():
    _, results = run_simulated_analysis(duration_s=60, seed=7, hard_swing_chance=0)
    for swing in results["swings"]:
        assert 40 < swing["peak_strain_pct"] < 110
        assert 0.05 < swing["time_to_peak_s"] < 0.5
        assert swing["duration_s"] > swing["time_to_peak_s"]
        assert swing["recovery_time_s"] == pytest.approx(swing["duration_s"] - swing["time_to_peak_s"])
        assert swing["max_bend_speed_pct_per_s"] > 0
        assert swing["max_release_speed_pct_per_s"] > 0


def test_hard_swings_are_flagged_as_spikes():
    session, results = run_simulated_analysis(duration_s=180, seed=11)
    assert len(session["hard_swing_peak_s"]) > 0, "this seed should include hard swings"
    spike_times = [s["time_s"] for s in results["spikes"]]
    assert count_matches(session["hard_swing_peak_s"], spike_times, tolerance_s=0.2) == len(session["hard_swing_peak_s"])


def test_no_spikes_in_a_gentle_session():
    _, results = run_simulated_analysis(duration_s=120, seed=5, hard_swing_chance=0)
    assert results["spikes"] == []


def test_fatigue_shows_weaker_swings_at_the_end():
    _, results = run_simulated_analysis(duration_s=180, seed=3, fatigue=0.3)
    fatigue = results["fatigue"]
    assert fatigue["peak_change_pct"] < -10
    assert fatigue["speed_change_pct"] < -10


def test_no_fatigue_means_peaks_stay_about_the_same():
    _, results = run_simulated_analysis(duration_s=180, seed=3, fatigue=0.0, hard_swing_chance=0)
    assert abs(results["fatigue"]["peak_change_pct"]) < 10


def test_strong_drift_does_not_break_swing_detection():
    session, results = run_simulated_analysis(duration_s=90, seed=2, drift_raw=80)
    assert len(results["swings"]) == len(session["swing_peak_s"])


def test_too_short_recording_gives_clear_error():
    session = simulator.make_simulated_session(duration_s=5, seed=1)
    with pytest.raises(ValueError, match="too short"):
        analyze.analyze_recording(session["t_ms"][:100], session["raw"][:100], CALIBRATION)


def test_missing_readings_are_filled_in():
    session = simulator.make_simulated_session(duration_s=60, seed=4)
    keep = np.ones(len(session["t_ms"]), dtype=bool)
    keep[::37] = False                                   # drop some readings
    results = analyze.analyze_recording(session["t_ms"][keep], session["raw"][keep], CALIBRATION)
    assert len(results["swings"]) == len(session["swing_peak_s"])


# --- Whole pipeline: logger CSV -> analysis outputs --------------------------

def test_end_to_end_creates_charts_and_summary(tmp_path):
    csv_path = tmp_path / "20261219_120000_test_serve_sim.csv"
    source = data_sources.SimulatedSource(duration_s=60, realtime=False, seed=2)
    logger.record(source, csv_path, show_status=False)
    with open(csv_path, "a") as file:
        file.write("not,a,number\n")                      # a junk row shouldn't crash the analysis

    results, output_folder, summary_lines = analyze.analyze_file(
        csv_path, output_root=tmp_path / "output", calibration=CALIBRATION)

    assert output_folder.name == csv_path.stem
    for file_name in ["signal.png", "swing_peaks.png", "summary.csv", "report.txt"]:
        assert (output_folder / file_name).stat().st_size > 0, file_name
    summary_rows = (output_folder / "summary.csv").read_text().splitlines()
    assert len(summary_rows) == len(results["swings"]) + 1
    assert any("swings found" in line for line in summary_lines)
