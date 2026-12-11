# Smart Wearable for Environmental Sound Recognition and Assistive Alerting

A low-cost wearable prototype that helps deaf and hard-of-hearing people notice important sounds (doorbell, vehicle horn, fire alarm, cooker whistle). An ESP32 with an I2S microphone streams audio to a laptop, where the pretrained **YAMNet** model recognises the sound. The result goes back to the ESP32, which shows it on an OLED and plays a different **vibration pattern** for each sound.

**Author:** Raghuram A S

Built for the **BACSE324 - Embedded System and Architecture** course project (Fall 2026).

![Prototype circuit](docs/images/circuit.jpeg)
![OLED showing live status](docs/images/oled-silence.jpeg)
![OLED recognising a sound](docs/images/oled-recognition.jpeg)

## What this project includes
- Hardware prototype: ESP32, INMP441 I2S mic, OLED, vibration motor with BC547 driver and button.
- ESP32 firmware: I2S audio capture, serial streaming, OLED display and non-blocking vibration patterns.
- Laptop pipeline: YAMNet sound recognition, class grouping, confidence thresholds, confirmation and cooldown logic, live plot.

## How it works

```
INMP441 mic --I2S--> ESP32 --USB serial (audio)--> Laptop (Python + YAMNet)
                       ^                                   |
                       +------ USB serial (label) ---------+
                       |
              OLED text + vibration motor
```

1. The ESP32 reads 16 kHz audio from the INMP441 and sends it over USB serial (921600 baud).
2. The laptop script analyses 0.975 s windows every 0.5 s with YAMNet (521 AudioSet classes).
3. Classes are grouped into alert types and checked against confidence thresholds, a 2-of-3 window confirmation and a cooldown.
4. The laptop sends the result back; the ESP32 shows it and vibrates.

| Sound | OLED | Vibration |
|---|---|---|
| Fire alarm | FIRE ALARM | One long buzz |
| Doorbell | DOORBELL | 2 short pulses |
| Vehicle horn | HORN | 3 rapid pulses |
| Cooker whistle | COOKER | Long + short |

All processing is local; no cloud service is used (the YAMNet model file is downloaded once on first run).

## Hardware

| Part | ESP32 connection |
|---|---|
| INMP441 I2S microphone | SCK GPIO 26, WS GPIO 25, SD GPIO 32, VDD 3V3, GND and L/R to GND |
| 0.96 in I2C OLED (SSD1306, 0x3C) | SDA GPIO 21, SCL GPIO 22, VCC 3V3, GND |
| Push button | GPIO 19 to GND |
| Vibration motor (3-6 V) | One wire to VIN (5 V), other to BC547 collector |
| BC547 NPN transistor | Base through 1 kOhm to GPIO 18, emitter to GND |
| 1N4148 diode | Across the motor, banded end to VIN |

Board: classic ESP32 30-pin dev board (CP2102)

## Setup

### 1. Firmware
1. Install the Arduino IDE with ESP32 board support.
2. Install the libraries **Adafruit GFX** and **Adafruit SSD1306**.
3. Open `firmware/esp32_audio_node/esp32_audio_node.ino`, select your ESP32 board and port, and upload.
4. Close the Serial Monitor afterwards (the serial port carries binary audio).

### 2. Laptop software
Use Python 3.10 or 3.11 (TensorFlow may not install on the newest Python versions).

```
cd host
pip install -r requirements.txt
```

### 3. Run
```
python yamnet_host.py --port COM5 --gain 4
```
Replace `COM5` with your ESP32 port (`/dev/ttyUSB0` on Linux). The OLED shows `[PC]` when connected.

Test the model without the ESP32 using the laptop microphone:
```
python yamnet_host.py --list-devices
python yamnet_host.py --laptop-mic --device 1
```

## Tuning
Edit `THRESH` (per-class confidence), `GROUPS` (which YAMNet classes count as each alert) and `--gain` in `host/yamnet_host.py`.

## Troubleshooting
- **Port busy / access denied:** close the Arduino Serial Monitor and replug USB.
- **OLED stays on `[--]`:** check the port name and that the new firmware is uploaded.
- **Model always says Silence:** raise `--gain`, or check microphone permissions and device number.
- **`No module named pkg_resources`:** run `pip install "setuptools<81"`.

## Limitations
- Recognition runs on the laptop, so the device is not standalone yet.
- Formal accuracy has not been measured; results depend on distance, volume and background noise.
- The cooker class is weak (YAMNet has no pressure-cooker class; it is mapped from steam/hiss/whistle).
- Breadboard prototype; no battery or enclosure yet.

## Future work
- Train a custom classifier on YAMNet embeddings using our own INMP441 recordings.
- Run a small quantised model on the ESP32 (Edge Impulse / TensorFlow Lite Micro).
- Wireless link (BLE / Wi-Fi), battery, enclosure and wrist strap.

## Credits
- [YAMNet](https://tfhub.dev/google/yamnet/1) by Google, trained on [AudioSet](https://research.google.com/audioset/) (Apache 2.0 licensed model).
- Adafruit GFX and SSD1306 libraries.

## License
Released under the [MIT License](LICENSE).
