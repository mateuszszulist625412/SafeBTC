#include <WiFi.h>
#include <Keypad.h>
#include <WiFiClient.h>
#include <GxEPD2_BW.h>
#include <Fonts/FreeMonoBold9pt7b.h>

#define RELAY_PIN 26
#define EPD_CS    5
#define EPD_DC    17
#define EPD_RST   16
#define EPD_BUSY  4

// SSID lokalnej sieci Wi-Fi
const char* ssid = "AndroidAP";

// Hasło dostępu do lokalnej sieci Wi-Fi
const char* password = "166032183020";

// Adres komputera, na którym będzie uruchomiony plik safebtc_python
const char* python_host = "192.168.84.48";
const uint16_t python_port = 12345;
WiFiServer server(23456);

GxEPD2_BW<GxEPD2_154_D67, GxEPD2_154_D67::HEIGHT> display(GxEPD2_154_D67(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));

#include "error_bitmap.h"

const byte ROWS = 4;
const byte COLS = 3;
char keys[ROWS][COLS] = {
  {'1','2','3'},
  {'4','5','6'},
  {'7','8','9'},
  {'*','0','#'}
};
byte rowPins[ROWS] = {13, 12, 14, 25};
byte colPins[COLS] = {33, 32, 27};
Keypad keypad = Keypad(makeKeymap(keys), rowPins, colPins, ROWS, COLS);

const uint32_t MAGIC_NUMBER = 0xABCD1234;
const uint16_t MAX_BMP_WIDTH = 200;
const uint16_t MAX_BMP_HEIGHT = 200;
const size_t MAX_BMP_SIZE = (MAX_BMP_WIDTH * MAX_BMP_HEIGHT) / 8;

String inputCode = "";
String correctCode = "";
bool codeSet = false;
WiFiClient persistentClient;

void connectToWiFi() {
  WiFi.begin(ssid, password);
  Serial.print("Connecting to WiFi");
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.println("\nConnected to WiFi: " + WiFi.localIP().toString());
}

void sendTCP(const char* msg) {
  WiFiClient client;
  if (client.connect(python_host, python_port)) {
    client.print(msg);
    client.stop();
    Serial.println("Sent to server: " + String(msg));
  } else {
    Serial.println("Failed to connect to Python server");
  }
}

void clearDisplay() {
  display.setFullWindow();
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
  } while (display.nextPage());
  delay(500);
}

void showBitmap(const uint8_t *bmp, uint16_t width, uint16_t height) {
  display.setFullWindow();
  display.firstPage();
  do {
    display.drawBitmap(0, 0, bmp, width, height, GxEPD_BLACK);
  } while (display.nextPage());
  Serial.println("Bitmap displayed");
}

void unlockDoor() {
  Serial.println("Unlocking door");
  digitalWrite(RELAY_PIN, HIGH);
  delay(5000);
  digitalWrite(RELAY_PIN, LOW);
  clearDisplay();
}

void setup() {
  Serial.begin(115200);
  pinMode(RELAY_PIN, OUTPUT);
  digitalWrite(RELAY_PIN, LOW);
  display.init(115200);
  display.setRotation(1);
  clearDisplay();

  connectToWiFi();
  server.begin();
  server.setTimeout(5000);

  Serial.println("System ready");
  Serial.println("Enter 4-digit code and confirm with #");
}

void handleKeypadInput() {
  char key = keypad.getKey();
  if (!key) return;

  Serial.print(key);

  if (key == '#') {
    if (!codeSet) {
      if (inputCode.length() == 4) {
        correctCode = inputCode;
        codeSet = true;
        sendTCP("START");
        Serial.println("\nCode set. Sent START.");
      } else {
        Serial.println("\nCode must be 4 digits");
        showBitmap(myBitmap, 200, 200);
        delay(15);
        clearDisplay();
      }
    } else {
      if (inputCode.length() == 4 && inputCode == correctCode) {
        sendTCP("STOP");
        Serial.println("\nCorrect code. Sent STOP. Code reset.");
        correctCode = "";
        codeSet = false;
      } else {
        Serial.println("\nWrong code or incomplete input");
        showBitmap(myBitmap, 200, 200);
        delay(15);
        clearDisplay();
      }
    }
    inputCode = "";
  } else if (key == '*') {
    inputCode = "";
    Serial.println("\nInput cleared");
  } else {
    if (inputCode.length() < 4) {
      inputCode += key;
    } else {
      Serial.println("\nPress # to confirm code");
      inputCode = "";
    }
  }
}

void handlePersistentConnection() {
  if (!persistentClient || !persistentClient.connected()) {
    if (persistentClient) {
      persistentClient.stop();
      Serial.println("Client disconnected, waiting for new connection");
    }
    persistentClient = server.available();
    if (persistentClient) {
      persistentClient.setTimeout(5000);
      Serial.println("New client connected");
      persistentClient.print("ESP_READY\n");
    }
    return;
  }

  while (persistentClient.available() > 0) {
    if (persistentClient.peek() == 'C') {
      String cmd = persistentClient.readStringUntil('\n');
      cmd.trim();
      Serial.println("Command: " + cmd);

      if (cmd == "C:UNLOCK") {
        unlockDoor();
        persistentClient.print("ACK:UNLOCKED\n");
      } else if (cmd == "C:PING") {
        persistentClient.print("ACK:PONG\n");
      }
      continue;
    }

    if (persistentClient.available() >= 8) {
      uint8_t header[8];
      persistentClient.readBytes(header, 8);
      Serial.println("Header received");

      uint32_t receivedMagic = (header[0] << 24) | (header[1] << 16) | 
                              (header[2] << 8) | header[3];
      Serial.print("Received magic: 0x");
      Serial.println(receivedMagic, HEX);
      
      if (receivedMagic != MAGIC_NUMBER) {
        Serial.println("Invalid magic number");
        persistentClient.print("ERR:INVALID_MAGIC\n");
        while (persistentClient.available()) persistentClient.read();
        continue;
      }

      uint16_t width = (header[4] << 8) | header[5];
      uint16_t height = (header[6] << 8) | header[7];
      Serial.printf("Bitmap dimensions: %dx%d\n", width, height);

      if (width > MAX_BMP_WIDTH || height > MAX_BMP_HEIGHT) {
        Serial.println("Invalid dimensions");
        persistentClient.print("ERR:INVALID_DIMENSIONS\n");
        continue;
      }

      size_t rowBytes = (width + 7) / 8;
      size_t totalBytes = rowBytes * height;

      uint8_t *bitmap = (uint8_t*)malloc(totalBytes);
      if (!bitmap) {
        Serial.println("Memory allocation failed");
        persistentClient.print("ERR:MEMORY\n");
        continue;
      }

      size_t received = 0;
      unsigned long startTime = millis();
      while (received < totalBytes && (millis() - startTime < 10000)) {
        if (persistentClient.available()) {
          received += persistentClient.readBytes(bitmap + received, totalBytes - received);
        } else {
          delay(10);
        }
      }

      if (received == totalBytes) {
        clearDisplay();
        showBitmap(bitmap, width, height);
        persistentClient.print("ACK:BITMAP_RECEIVED\n");
      } else {
        Serial.println("Incomplete data received");
        persistentClient.print("ERR:INCOMPLETE_DATA\n");
      }
      free(bitmap);
    }
  }
}

void loop() {
  handleKeypadInput();
  handlePersistentConnection();
  delay(10);
}