"""
simulator.py - makes FAKE flex-sensor data that looks like a swing session.

Why? So you can test the logger, the analysis and the live plot without the
Arduino plugged in. Every script that has a --simulate option uses this file.

What the fake data looks like (based on the real sensor readings):
  - Resting (flat) raw value about 85.
  - A normal swing bends the sensor up to roughly 280-350 raw, then releases.
  - Now and then a "hard" swing: a very fast bend that spikes to 700-800 raw.
  - Small random noise on every reading, like a real sensor.
  - Slow drift: the resting value creeps up a little during the session
    (real flex sensors do this as they warm up and get bent many times).
  - Fatigue: later swings are a bit weaker and a bit slower than early ones.

None of this is real data. It only needs to be "swing-like" enough to check
that the code works.
"""

import numpy as np

# Raw values (0-1023) taken from the real sensor tests.
SIM_FLAT_RAW = 85     # sensor straight
SIM_BENT_RAW = 370    # sensor bent on a slow bend
SAMPLE_RATE_HZ = 100  # same as the Arduino sketch


def smooth_step(x):
    """Goes smoothly from 0 to 1 as x goes from 0 to 1 (an S-shaped curve)."""
    return 0.5 * (1.0 - np.cos(np.pi * x))


def add_bend(bend, t_s, start_s, rise_s, hold_s, release_s, height):
    """
    Add one bend-and-release shape to the `bend` array (changed in place).

    height is how far the sensor bends: 0 = flat, 1 = the "bent" calibration
    position, above 1 = bent further than that.
    """
    peak_start = start_s + rise_s
    peak_end = peak_start + hold_s
    end = peak_end + release_s

    rising = (t_s >= start_s) & (t_s < peak_start)
    holding = (t_s >= peak_start) & (t_s < peak_end)
    releasing = (t_s >= peak_end) & (t_s < end)

    bend[rising] += height * smooth_step((t_s[rising] - start_s) / rise_s)
    bend[holding] += height
    bend[releasing] += height * (1.0 - smooth_step((t_s[releasing] - peak_end) / release_s))


def make_simulated_session(duration_s=60.0, fatigue=0.25, hard_swing_chance=0.08,
                           noise_raw=2.5, drift_raw=12.0, seed=None):
    """
    Build a whole fake session at 100 readings per second.

    duration_s        - length of the session in seconds
    fatigue           - 0 = no tiredness; 0.25 = by the end, swings are ~25%
                        weaker and ~25% slower to reach their peak
    hard_swing_chance - chance that any swing is a hard, spiky one
    noise_raw         - size of the random noise, in raw ADC counts
    drift_raw         - how far the resting value creeps up by the end
    seed              - give a number to get the same "random" session each time

    Returns a dictionary:
      "t_ms"          - Arduino-style timestamps in milliseconds
      "raw"           - fake raw readings (whole numbers 0-1023)
      "swing_peak_s"  - when each swing really peaked (seconds from start),
                        so tests can check the analysis found them
      "hard_swing_peak_s" - the subset of those that were hard/spiky swings
    """
    rng = np.random.default_rng(seed)
    sample_count = int(duration_s * SAMPLE_RATE_HZ)
    t_s = np.arange(sample_count) / SAMPLE_RATE_HZ
    bend = np.zeros(sample_count)

    swing_peak_s = []
    hard_swing_peak_s = []

    next_swing_s = rng.uniform(1.0, 2.0)
    while next_swing_s < duration_s - 2.0:
        progress = next_swing_s / duration_s  # 0 at the start, 1 at the end
        tiredness = fatigue * progress

        if rng.random() < hard_swing_chance:
            # Hard swing: very fast bend and release, big spike.
            height = rng.uniform(2.2, 2.5)       # about 710-800 raw
            rise_s = rng.uniform(0.05, 0.07)
            release_s = rng.uniform(0.08, 0.12)
            hard_swing_peak_s.append(next_swing_s + rise_s)
        else:
            # Normal swing: gets weaker and slower as the player tires.
            height = rng.uniform(0.75, 0.95) * (1.0 - tiredness)
            rise_s = rng.uniform(0.15, 0.25) * (1.0 + tiredness)
            release_s = rng.uniform(0.35, 0.55)

        hold_s = rng.uniform(0.03, 0.08)
        add_bend(bend, t_s, next_swing_s, rise_s, hold_s, release_s, height)
        swing_peak_s.append(next_swing_s + rise_s + hold_s / 2)

        next_swing_s += rng.uniform(2.0, 3.5)  # rest between swings

    raw = SIM_FLAT_RAW + (SIM_BENT_RAW - SIM_FLAT_RAW) * bend
    raw = raw + drift_raw * (t_s / duration_s)               # slow drift
    raw = raw + rng.normal(0.0, noise_raw, sample_count)     # sensor noise
    raw = np.clip(np.round(raw), 0, 1023).astype(int)

    # The Arduino has usually been on for a moment before we see data.
    t_ms = 1500 + np.round(t_s * 1000).astype(int)

    return {
        "t_ms": t_ms,
        "raw": raw,
        "swing_peak_s": swing_peak_s,
        "hard_swing_peak_s": hard_swing_peak_s,
    }


def make_held_readings(level_raw, count, noise_raw=2.5, rng=None):
    """Fake readings of a sensor held still at one position (for calibration)."""
    if rng is None:
        rng = np.random.default_rng()
    readings = level_raw + rng.normal(0.0, noise_raw, count)
    return np.clip(np.round(readings), 0, 1023).astype(int)
