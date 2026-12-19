# Flex-Sensor Strain Logger

A wearable flex sensor, taped over your wrist or elbow, measures how much the
joint bends during squash or tennis swings. This project records that signal
from an Arduino and turns it into charts and numbers:

- how hard each swing bends the joint (**peak strain**)
- how fast it bends (**bend speed**)
- sudden, jerky movements (**spikes**)
- whether swings get weaker or slower as you tire (**fatigue**)

> This is a learning project, not a medical device. A "spike" is something to
> look at with a coach, not a diagnosis.

---

## What's in the folder

```
firmware/strain_logger/strain_logger.ino   Arduino sketch (upload this to the board)
logger.py        records a session to a CSV file in data/
calibrate.py     teaches the software what "flat" and "bent" look like
analyze.py       turns a CSV into charts + summary in output/
live_plot.py     live chart of the sensor, for quick checks
data_sources.py  reads from the Arduino (or the simulator) - the only file that knows about USB
simulator.py     makes fake swing data so you can test without the Arduino
tests/           automatic tests (run with: py -m pytest)
data/            your recordings go here
output/          analysis results go here
calibration.json created by calibrate.py
```

---

## One-time setup (Windows 11)

### 1. Install Python
1. Download Python 3 from python.org and run the installer.
2. **Tick "Add python.exe to PATH"** on the first screen, then Install.

### 2. Install the libraries
1. Open the project folder in File Explorer.
2. Click the address bar, type `cmd`, press Enter. A terminal opens *in this folder*.
3. Run:

```bash
py -m pip install -r requirements.txt
```

### 3. Try it without the Arduino first
This uses fake data, so you can check everything works:

```bash
py logger.py --simulate --player test --label practice --duration 30
```

It prints the analyze command to run next. It looks like this (your file name will have the current date and time):

```bash
py analyze.py data\20261219_153000_test_practice_sim.csv
```

Open the `output\...` folder it names and look at `signal.png`. If you see
swings with orange dots, everything is working.

### 4. Upload the sketch to the Arduino
1. Plug in the Elegoo UNO with the USB cable.
2. Open **Arduino IDE**, then **File > Open** and pick
   `firmware\strain_logger\strain_logger.ino`.
3. **Tools > Board**: Arduino Uno. **Tools > Port**: COM5 (or whichever appears).
4. Click **Upload** (the right-arrow button).
5. Optional check: open **Tools > Serial Monitor**, set it to **115200 baud**.
   You should see lines like `12340,231` scrolling fast.
6. **Close the Serial Monitor.** Only one program can use the port at a time,
   and the Python scripts can't connect while it's open.

---

## How to run a session (step by step)

**Before you start:** sketch uploaded, Arduino plugged in, Serial Monitor
closed, terminal open in the project folder.

**Step 1: Tape the sensor on.** Put it over the joint, flat side down, and
tape both ends firmly. If it can slide around, the readings will jump.

**Step 2: Check the live signal.**

```bash
py live_plot.py
```

Bend and straighten the joint. The blue line should move up and down and the
"readings/s" number should be close to 100. Close the window when you're happy.

**Step 3: Calibrate** (every time you re-tape the sensor):

```bash
py calibrate.py
```

Follow the prompts: hold straight for 5 seconds, then hold your bent position
for 5 seconds. Pick a bent position you can repeat, like "wrist bent back as far
as is comfortable". This creates `calibration.json`.

**Step 4: Record.**

```bash
py logger.py --player alex --label serve
```

Play your swings. Press **Ctrl+C** when you're done. To record for a fixed time
instead, add `--duration 120` (seconds). Use a label that says what you did, like
`slow_swing`, `serve`, `forehand` or `drills`.

**Step 5: Analyze.** Copy the command the logger printed at the end, for example:

```bash
py analyze.py data\20261219_153000_alex_serve.csv
```

Read the summary in the terminal, then open `output\20261219_153000_alex_serve\`.

---

## Reading the results

| File | What it shows |
|---|---|
| `signal.png` | **Top:** the whole session. Grey = raw signal, blue = filtered (smoothed). Orange dots = detected swings (numbered), shaded bands = how long each swing lasted. **Bottom:** bend speed. Red X = a spike (faster than the red dashed limit). |
| `swing_peaks.png` | Each swing's peak strain and bend speed over the session. The grey shaded areas are the first and last thirds; the dashed lines show the typical value in each. |
| `summary.csv` | One row per swing. Opens in Excel. |
| `report.txt` | The same summary that is printed in the terminal. |

**What the numbers mean:**

- **strain %**: 0% = your flat calibration position, 100% = your bent
  calibration position. Over 100% means you bent further than that.
- **time to peak**: seconds from the start of the bend to the biggest bend.
- **bend speed (%/s)**: how fast the strain changes. 500 %/s means moving
  through the whole calibration range in 0.2 s. "Release speed" is the same
  number for straightening back.
- **duration**: start of the bend until back near rest.
- **recovery time**: from the peak until back near rest.
- **fatigue**: compares the typical (median) swing in the first third of the session
  with the last third. A big drop in strain or speed can mean tiredness.

---

## Tuning the analysis

All the settings are in a block at the top of `analyze.py`. Change a number,
run the analysis again and look at `signal.png`.

| Problem | Try this |
|---|---|
| Real swings are missed | Lower `SWING_MIN_PEAK_PERCENT` (e.g. 15) |
| Small twitches count as swings | Raise `SWING_MIN_PEAK_PERCENT` or `SWING_MIN_RISE_PERCENT` |
| One swing is counted twice | Raise `SWING_MIN_GAP_S` |
| Too many spikes / none at all | Look at the bottom panel of `signal.png`, then set `SPIKE_SPEED_LIMIT` just above your normal swings |
| Filtered line looks too wobbly | Lower `LOWPASS_CUTOFF_HZ` (e.g. 6) |
| Fast swings look flattened | Raise `LOWPASS_CUTOFF_HZ` (e.g. 15) |

---

## Troubleshooting

| Message / problem | Fix |
|---|---|
| "COM5 is busy" | Close the Arduino IDE Serial Monitor/Plotter, then try again. |
| "Could not find COM5" | Check the cable. Run `py logger.py --list-ports` and use `--port COM3` (or whatever it shows). |
| "No valid readings yet" | Upload `strain_logger.ino` again (the old sketch sends a different format). Check the baud rate is 115200 in the sketch. |
| Readings/s much lower than 100 | Another program may be using the port, or a USB hub is struggling. Try a different USB socket. |
| Strain % looks wrong | Re-run `calibrate.py`, especially after re-taping. |
| `py` is not recognized | Try `python` instead, or reinstall Python with "Add to PATH" ticked. |

---

## Assumptions about the signal

Flex sensors are cheap and useful, but not precise. This is what the code assumes:

- **Readings 0-1023 from A0**, about 85 when flat and about 370 on a slow bend
  (these are the default calibration if `calibration.json` is missing). Hard,
  fast bends can reach 700-800.
- **The % is a straight-line scale** between the two calibration points. Real flex
  sensors are *not linear*, so treat % as "how far towards the calibration bend",
  not as an exact angle.
- **Drift:** the resting reading slowly creeps as the sensor warms up and gets
  bent many times. The analysis measures the resting level over a sliding
  10-second window and subtracts it (`REMOVE_DRIFT`). This means a pose held
  bent for many seconds would slowly be treated as "rest". Swings are short, so
  that's fine for swing analysis.
- **Creep:** if you hold a bend still, the reading can sag a little over a few
  seconds. That's why calibration uses the median of the 5-second hold.
- **Noise:** about +/-3 raw counts when held still. The low-pass filter
  (10 Hz, zero-phase so peaks don't shift in time) removes most of it. On very
  sudden movements the filter makes a small dip below 0% around the swing.
  That's a side effect of filtering, not a real movement.
- **Spikes of 700-800** on a hard bend and fast release might be real movement,
  or partly the sensor itself reacting to being snapped. Either way they're
  flagged so you can look at them.
- **Timing comes from the Arduino's `millis()` clock**, not the PC's, so USB
  delays don't affect it. Opening the port restarts the Arduino, so every
  recording starts at a small `t_ms`. If the Arduino restarts mid-recording,
  the logger notices and keeps the times going forward.

---

## Adding Bluetooth later

Only `data_sources.py` talks to the hardware. Every source has two methods:
`read_samples()` (returns a list of `(t_ms, raw)` pairs) and `close()`. To use a
BLE module, add a `BleSource` class with those two methods and pick it in
`open_source()`. The logger, live plot and analysis stay as they are. The analysis
only ever reads CSV files, or arrays through `analyze.analyze_recording()`.

---

## Running the tests

```bash
py -m pytest
```

The tests use simulated sessions. They check that every swing is found, hard
swings are flagged as spikes, fatigue is detected, broken serial lines are
skipped, and the whole logger-to-charts pipeline produces its files.
