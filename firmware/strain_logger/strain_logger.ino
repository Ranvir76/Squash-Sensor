/*
  strain_logger.ino
  -----------------
  Reads a flex sensor about 100 times per second and sends each reading
  to the computer over USB as one line of text:

      millis,raw
      12340,231
      12350,233
      ...

  millis = milliseconds since the Arduino started (its own clock)
  raw    = analog reading from pin A0, from 0 (0 V) to 1023 (5 V)

  WIRING (do not change - this is the validated setup)
  -----------------------------------------------------
      5V  ----[ flex sensor ]----+---- A0
                                 |
                              [ 10k ]   (fixed resistor)
                                 |
      GND -----------------------+

  The flex sensor and the 10k resistor form a "voltage divider". When the
  sensor bends, its resistance changes, so the voltage at A0 changes.
  Because the sensor and the analog reference both use the same 5V, the raw
  number does not depend on the exact USB voltage.

  Settings for the computer side:
    - Baud rate: 115200 (the Python scripts already use this)
    - Close the Arduino IDE Serial Monitor before running the Python
      logger, because only one program can use the port at a time.

  Note: opening the serial port restarts the Arduino, so millis starts
  again from about 0 every time a new recording starts. That is normal.
*/

const int SENSOR_PIN = A0;              // flex sensor divider output
const long BAUD_RATE = 115200;          // must match the Python scripts
const unsigned long SAMPLE_INTERVAL_MS = 10;  // 10 ms = 100 readings/second

unsigned long nextSampleTime = 0;       // when the next reading is due

void setup() {
  Serial.begin(BAUD_RATE);
  // Lines starting with '#' are ignored by the Python scripts, so we can
  // use them for friendly messages.
  Serial.println("# strain_logger ready. Columns: millis,raw");
  nextSampleTime = millis();
}

void loop() {
  unsigned long now = millis();

  // Non-blocking timing: instead of delay(), we check the clock each time
  // through loop() and only take a reading when it is due. This keeps the
  // spacing between readings steady.
  // (Subtracting like this keeps working even when millis() wraps around
  // after about 49 days.)
  if ((long)(now - nextSampleTime) >= 0) {
    nextSampleTime += SAMPLE_INTERVAL_MS;   // schedule the next reading

    int raw = analogRead(SENSOR_PIN);

    Serial.print(now);
    Serial.print(',');
    Serial.println(raw);
  }

  // Nothing else to do here. Later, other non-blocking tasks (like an LED
  // or a button) could go in loop() without upsetting the timing.
}
