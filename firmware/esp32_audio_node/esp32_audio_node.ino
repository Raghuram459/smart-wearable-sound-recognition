// Smart Wearable - audio streaming node
// ESP32 streams 16 kHz / 16-bit mic audio to the laptop over USB serial.
// Laptop runs YAMNet and sends back:
//   "S,<text>\n"          -> status text (what the model currently hears)
//   "A,<KEY>,<conf>\n"    -> alert; KEY = FIRE | DOORBELL | HORN | COOKER
// The ESP32 shows the result on the OLED and plays a vibration pattern.
//
// IMPORTANT: do NOT Serial.print anything else. The serial port carries binary audio.
// Arduino IDE: keep this file inside a folder named exactly "esp32_audio_node".

#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <driver/i2s.h>

#define OLED_SDA   21
#define OLED_SCL   22
#define I2S_SCK    26
#define I2S_WS     25
#define I2S_SD     32
#define BUTTON_PIN 19
#define MOTOR_PIN  18

#define SCREEN_W 128
#define SCREEN_H 64
Adafruit_SSD1306 display(SCREEN_W, SCREEN_H, &Wire, -1);

#define I2S_PORT    I2S_NUM_0
#define SAMPLE_RATE 16000
#define BLOCK       512            // samples per serial frame (32 ms)
#define GAIN_SHIFT  14             // 32-bit word >> 14 = 16-bit-ish (x4 gain vs >>16). Lower = louder.
#define BAUD        921600

const uint8_t HEADER[4] = {0xAA, 0x55, 0xAA, 0x55};

int32_t raw[BLOCK];
int16_t pcm[BLOCK];

// ---------- vibration patterns (even index = ON ms, odd index = OFF ms) ----------
struct Pattern { const uint16_t* steps; uint8_t len; };
const uint16_t P_FIRE[]     = {2500};                         // long, continuous
const uint16_t P_DOORBELL[] = {150, 150, 150};                // 2 short pulses
const uint16_t P_HORN[]     = {100, 100, 100, 100, 100};      // 3 rapid pulses
const uint16_t P_COOKER[]   = {800, 200, 200};                // long + short
const uint16_t P_MANUAL[]   = {400};
Pattern curPattern = {nullptr, 0};
uint8_t patIdx = 0;
unsigned long patStepStart = 0;
bool patActive = false;

void startPattern(const uint16_t* steps, uint8_t len) {
  curPattern = {steps, len};
  patIdx = 0;
  patStepStart = millis();
  patActive = true;
  digitalWrite(MOTOR_PIN, HIGH);          // step 0 is always ON
}

void updatePattern() {
  if (!patActive) return;
  if (millis() - patStepStart >= curPattern.steps[patIdx]) {
    patIdx++;
    if (patIdx >= curPattern.len) {
      patActive = false;
      digitalWrite(MOTOR_PIN, LOW);
      return;
    }
    patStepStart = millis();
    digitalWrite(MOTOR_PIN, (patIdx % 2 == 0) ? HIGH : LOW);
  }
}

// ---------- state ----------
String cmdBuf = "";
String statusText = "waiting for PC";
String alertText = "";
unsigned long alertUntil = 0;
unsigned long lastCmdMs = 0;
float level = 0;
unsigned long lastDisplay = 0;
bool buttonHeld = false;
bool lastReading = HIGH;
unsigned long lastDebounce = 0;

#define SHOW_ALERT_MS 2500

void doAlert(const String& key, const char* text) {
  alertText = text;
  alertUntil = millis() + SHOW_ALERT_MS;
  if      (key == "FIRE")     startPattern(P_FIRE, 1);
  else if (key == "DOORBELL") startPattern(P_DOORBELL, 3);
  else if (key == "HORN")     startPattern(P_HORN, 5);
  else if (key == "COOKER")   startPattern(P_COOKER, 3);
  else                        startPattern(P_MANUAL, 1);
}

void handleLine(String line) {
  line.trim();
  if (line.length() < 2) return;
  lastCmdMs = millis();
  if (line[0] == 'S' && line[1] == ',') {
    statusText = line.substring(2);
    if (statusText.length() > 20) statusText = statusText.substring(0, 20);
  } else if (line[0] == 'A' && line[1] == ',') {
    int c2 = line.indexOf(',', 2);
    String key = (c2 > 0) ? line.substring(2, c2) : line.substring(2);
    const char* text = "ALERT";
    if      (key == "FIRE")     text = "FIRE ALARM";
    else if (key == "DOORBELL") text = "DOORBELL";
    else if (key == "HORN")     text = "HORN";
    else if (key == "COOKER")   text = "COOKER";
    doAlert(key, text);
  }
}

void readCommands() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n') { handleLine(cmdBuf); cmdBuf = ""; }
    else if (c != '\r' && cmdBuf.length() < 60) cmdBuf += c;
  }
}

// ---------- I2S ----------
void setupI2S() {
  i2s_config_t cfg = {};
  cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  cfg.sample_rate = SAMPLE_RATE;
  cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  cfg.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT;
  cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  cfg.dma_buf_count = 8;               // bigger buffer so OLED updates don't drop audio
  cfg.dma_buf_len = 256;
  cfg.use_apll = false;

  i2s_pin_config_t pins = {};
  pins.bck_io_num = I2S_SCK;
  pins.ws_io_num = I2S_WS;
  pins.data_out_num = I2S_PIN_NO_CHANGE;
  pins.data_in_num = I2S_SD;

  i2s_driver_install(I2S_PORT, &cfg, 0, NULL);
  i2s_set_pin(I2S_PORT, &pins);
  i2s_zero_dma_buffer(I2S_PORT);
}

// ---------- display ----------
void drawScreen() {
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.setTextSize(1);
  display.setCursor(0, 0);
  display.print("Sound Wearable ");
  display.print((millis() - lastCmdMs < 3000 && lastCmdMs > 0) ? "[PC]" : "[--]");

  if (millis() < alertUntil) {
    display.setTextSize(2);
    display.setCursor(0, 22);
    display.println(alertText);
  } else {
    display.setCursor(0, 16);
    display.println("Hearing:");
    display.setCursor(0, 28);
    display.println(statusText);
    int barW = map(constrain((int)level, 0, 3000), 0, 3000, 0, SCREEN_W - 4);
    display.drawRect(0, 48, SCREEN_W, 14, SSD1306_WHITE);
    display.fillRect(2, 50, barW, 10, SSD1306_WHITE);
  }
  display.display();
}

void setup() {
  Serial.begin(BAUD);
  pinMode(MOTOR_PIN, OUTPUT);
  digitalWrite(MOTOR_PIN, LOW);
  pinMode(BUTTON_PIN, INPUT_PULLUP);

  Wire.begin(OLED_SDA, OLED_SCL);
  Wire.setClock(400000);
  display.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.setCursor(0, 20);
  display.println("Start laptop script");
  display.display();

  setupI2S();
}

void loop() {
  // 1) read one block of audio
  size_t br = 0;
  i2s_read(I2S_PORT, raw, sizeof(raw), &br, 100);
  int n = br / sizeof(int32_t);

  if (n == BLOCK) {
    int64_t sum = 0;
    for (int i = 0; i < BLOCK; i++) {
      int32_t v = raw[i] >> GAIN_SHIFT;
      if (v > 32767) v = 32767;
      if (v < -32768) v = -32768;
      pcm[i] = (int16_t)v;
      sum += v;
    }
    int32_t mean = sum / BLOCK;
    int64_t acc = 0;
    for (int i = 0; i < BLOCK; i++) { int32_t d = pcm[i] - mean; acc += (d < 0) ? -d : d; }
    level = 0.8f * level + 0.2f * (acc / BLOCK);

    // 2) stream it to the laptop
    Serial.write(HEADER, 4);
    Serial.write((uint8_t*)pcm, BLOCK * sizeof(int16_t));
  }

  // 3) results coming back from the laptop
  readCommands();

  // 4) vibration pattern engine
  updatePattern();

  // 5) button = manual alert (local test)
  bool reading = digitalRead(BUTTON_PIN);
  if (reading != lastReading) lastDebounce = millis();
  if (millis() - lastDebounce > 30) {
    bool pressed = (reading == LOW);
    if (pressed && !buttonHeld) doAlert("MANUAL", "MANUAL");
    buttonHeld = pressed;
  }
  lastReading = reading;

  // 6) OLED (every 150 ms)
  if (millis() - lastDisplay >= 150) {
    lastDisplay = millis();
    drawScreen();
  }
}
