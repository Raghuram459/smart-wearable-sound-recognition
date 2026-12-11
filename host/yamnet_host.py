"""
Smart Wearable - laptop brain.

ESP32 (INMP441) --USB serial--> this script --YAMNet--> label --USB serial--> ESP32 (OLED + vibration)

Usage:
    python yamnet_host.py --port COM5              # Windows
    python yamnet_host.py --port /dev/ttyUSB0      # Linux
    python yamnet_host.py --laptop-mic             # test the ML with no ESP32 at all

Close the Arduino Serial Monitor first (only one program can own the port).
"""
import argparse
import collections
import csv
import queue
import threading
import time

import matplotlib.pyplot as plt
import numpy as np

SAMPLE_RATE = 16000
BLOCK = 512                       # must match firmware
FRAME_BYTES = BLOCK * 2
HEADER = bytes([0xAA, 0x55, 0xAA, 0x55])
WINDOW = 15600                    # 0.975 s, YAMNet's native window
HOP = 8000                        # run the model every 0.5 s

# ---- which YAMNet (AudioSet) classes count as each alert type ----
GROUPS = {
    "FIRE":     ["Smoke detector, smoke alarm", "Fire alarm", "Alarm"],
    "DOORBELL": ["Doorbell", "Ding-dong", "Ding"],
    "HORN":     ["Vehicle horn, car horn, honking", "Car alarm", "Air horn, truck horn",
                 "Toot", "Siren", "Emergency vehicle"],
    "COOKER":   ["Steam", "Hiss", "Whistle"],
}
# minimum model confidence (0..1) before a group may trigger. Tune these while testing.
THRESH = {"FIRE": 0.35, "DOORBELL": 0.30, "HORN": 0.35, "COOKER": 0.40}
PRETTY = {"FIRE": "FIRE ALARM", "DOORBELL": "DOORBELL", "HORN": "HORN", "COOKER": "COOKER"}

CONFIRM_N, CONFIRM_OF = 2, 3      # alert only if seen in 2 of the last 3 windows
COOLDOWN_S = 4.0                  # min gap between repeat alerts of the same type
SILENCE_RMS = 0.002               # below this, skip the model (pure silence)


# ------------------------------------------------------------------ audio sources
class SerialAudio(threading.Thread):
    """Reads framed int16 audio from the ESP32 and pushes blocks into a queue."""

    def __init__(self, port, baud, q):
        super().__init__(daemon=True)
        import serial
        self.ser = serial.Serial(port, baud, timeout=0.1)
        time.sleep(2.0)                       # ESP32 resets when the port opens
        self.ser.reset_input_buffer()
        self.q = q
        self.buf = bytearray()
        self.running = True

    def send(self, text):
        try:
            self.ser.write((text + "\n").encode("ascii", "ignore"))
        except Exception:
            pass

    def run(self):
        while self.running:
            data = self.ser.read(4096)
            if data:
                self.buf += data
            while True:
                i = self.buf.find(HEADER)
                if i < 0:
                    del self.buf[:-3]         # keep a possible partial header
                    break
                if len(self.buf) < i + 4 + FRAME_BYTES:
                    if i > 0:
                        del self.buf[:i]
                    break
                payload = bytes(self.buf[i + 4: i + 4 + FRAME_BYTES])
                del self.buf[: i + 4 + FRAME_BYTES]
                self.q.put(np.frombuffer(payload, dtype="<i2").copy())


class LaptopMic:
    """Fallback so you can test the ML without the ESP32."""

    def __init__(self, q, device=None):
        import sounddevice as sd
        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK, device=device,
            callback=lambda indata, frames, t, status: q.put(indata[:, 0].copy()))
        self.stream.start()

    def send(self, text):
        print("   (would send to ESP32):", text)


# ------------------------------------------------------------------ model
def load_yamnet():
    import tensorflow_hub as hub
    print("Loading YAMNet (first run downloads ~15 MB)...")
    model = hub.load("https://tfhub.dev/google/yamnet/1")
    path = model.class_map_path().numpy().decode("utf-8")
    with open(path) as f:
        names = [row["display_name"] for row in csv.DictReader(f)]
    return model, names


def build_group_indices(names):
    idx = {}
    for key, wanted in GROUPS.items():
        found = [names.index(n) for n in wanted if n in names]
        missing = [n for n in wanted if n not in names]
        if missing:
            print(f"  [warn] {key}: class names not found in YAMNet: {missing}")
        idx[key] = np.array(found, dtype=int)
    return idx


def decide(mean_scores, group_idx):
    best = None
    for key, ids in group_idx.items():
        if len(ids) == 0:
            continue
        p = float(mean_scores[ids].max())
        if p >= THRESH[key] and (best is None or p > best[1]):
            best = (key, p)
    return best


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="serial port of the ESP32, e.g. COM5")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--laptop-mic", action="store_true", help="use laptop mic instead of ESP32")
    ap.add_argument("--gain", type=float, default=1.0, help="extra software gain on the audio")
    ap.add_argument("--device", type=int, default=None, help="laptop mic device number (see --list-devices)")
    ap.add_argument("--list-devices", action="store_true", help="show audio devices and exit")
    args = ap.parse_args()

    if args.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return

    q = queue.Queue()
    if args.laptop_mic:
        src = LaptopMic(q, args.device)
    elif args.port:
        src = SerialAudio(args.port, args.baud, q)
        src.start()
    else:
        ap.error("give --port COMx or use --laptop-mic")

    model, names = load_yamnet()
    group_idx = build_group_indices(names)

    # live plot
    plt.ion()
    fig, (ax_w, ax_b) = plt.subplots(2, 1, figsize=(9, 7))
    fig.canvas.manager.set_window_title("Smart Wearable - sound recognition")

    ring = np.zeros(WINDOW, dtype=np.float32)
    filled = 0
    since_last = 0
    history = collections.deque(maxlen=CONFIRM_OF)
    last_alert = {k: 0.0 for k in GROUPS}
    banner = "Listening..."
    banner_until = 0.0

    print("Running. Make a sound near the mic. Ctrl+C or close the plot to stop.")
    try:
        while plt.fignum_exists(fig.number):
            # drain new audio
            got = False
            while True:
                try:
                    blk = q.get_nowait()
                except queue.Empty:
                    break
                x = blk.astype(np.float32) / 32768.0
                ring = np.concatenate([ring[len(x):], x])
                filled = min(WINDOW, filled + len(x))
                since_last += len(x)
                got = True

            if not got or filled < WINDOW or since_last < HOP:
                plt.pause(0.01)
                continue
            since_last = 0

            wav = ring.copy()
            wav -= wav.mean()
            rms = float(np.sqrt(np.mean(wav ** 2)))
            wav = np.clip(wav * args.gain, -1.0, 1.0)

            print(f"input level (rms): {rms:.4f}" + ("   <-- TOO QUIET, check mic" if rms < SILENCE_RMS else ""))
            if rms < SILENCE_RMS:
                mean_scores = np.zeros(len(names), dtype=np.float32)
            else:
                scores, _, _ = model(wav)
                mean_scores = scores.numpy().mean(axis=0)

            top5 = np.argsort(mean_scores)[::-1][:5]
            top_name = names[top5[0]] if rms >= SILENCE_RMS else "Silence"
            src.send("S," + top_name.split(",")[0])

            # decision with confirmation + cooldown
            d = decide(mean_scores, group_idx)
            history.append(d[0] if d else None)
            now = time.time()
            if d:
                key, conf = d
                if history.count(key) >= CONFIRM_N and now - last_alert[key] > COOLDOWN_S:
                    last_alert[key] = now
                    src.send(f"A,{key},{int(conf * 100)}")
                    banner = f"ALERT: {PRETTY[key]}  ({conf*100:.0f}%)"
                    banner_until = now + 3.0
                    print(time.strftime("%H:%M:%S"), banner)
            if now > banner_until:
                banner = "Listening...  (top: %s %.0f%%)" % (top_name.split(",")[0], mean_scores[top5[0]] * 100)

            # draw
            ax_w.clear()
            ax_w.plot(np.arange(WINDOW) / SAMPLE_RATE, wav, lw=0.6)
            peak = float(np.max(np.abs(wav))) if len(wav) else 0.0
            lim = max(0.02, peak * 1.2)
            ax_w.set_ylim(-lim, lim)
            ax_w.set_xlabel("seconds (last 0.975 s)")
            ax_w.set_ylabel("amplitude")
            ax_w.set_title(banner, color="red" if banner.startswith("ALERT") else "black",
                           fontsize=14, fontweight="bold")
            ax_b.clear()
            ax_b.barh([names[i].split(",")[0] for i in top5][::-1],
                      [mean_scores[i] for i in top5][::-1], color="tab:green")
            ax_b.set_xlim(0, 1)
            ax_b.set_xlabel("model confidence")
            ax_b.set_title("Top 5 sound classes (YAMNet)")
            fig.tight_layout()
            plt.pause(0.001)
    except KeyboardInterrupt:
        pass
    finally:
        if hasattr(src, "running"):
            src.running = False


if __name__ == "__main__":
    main()
