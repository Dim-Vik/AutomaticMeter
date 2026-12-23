#include <Arduino.h>
#include "pins.h"
#include "app_types.h"
#include "wifi_manager.h"
#include "camera_manager.h"
#include "api_client.h"

// Пізніше замінимо на "secrets.h" із реальними даними Wi-Fi та URL сервера
#include "secrets.example.h"

static constexpr uint8_t MAX_RETRIES = 3;
static constexpr uint32_t CAPTURE_INTERVAL_MS = 10000; // Тестова пауза 10 сек
static constexpr uint32_t RETRY_DELAY_MS = 3000;

static DeviceState currentState = DeviceState::INIT;
static camera_fb_t* lastFrame = nullptr;
static uint8_t retryCount = 0;

static ApiClient apiClient(API_BASE_URL, DEVICE_TOKEN);

void setup() {
    Serial.begin(115200);
    delay(500);

    pinMode(FLASH_LED_PIN, OUTPUT);
    digitalWrite(FLASH_LED_PIN, LOW);

    Serial.println("[INFO] AutomaticMeter ESP32-CAM started");

    if (CameraManager::init() != AppError::OK) {
        Serial.println("[WARN] Camera init failed at boot");
    }

    currentState = DeviceState::CONNECT_WIFI;
}

void loop() {
    switch (currentState) {
        case DeviceState::CONNECT_WIFI:
            if (WifiManager::connect(WIFI_SSID, WIFI_PASSWORD) == AppError::OK) {
                currentState = DeviceState::CAPTURE_IMAGE;
            } else {
                currentState = DeviceState::HANDLE_ERROR;
            }
            break;

        case DeviceState::CAPTURE_IMAGE:
            lastFrame = CameraManager::captureFrame(false);
            if (lastFrame != nullptr) {
                currentState = DeviceState::UPLOAD_IMAGE;
            } else {
                currentState = DeviceState::HANDLE_ERROR;
            }
            break;

        case DeviceState::UPLOAD_IMAGE: {
            bool ok = apiClient.sendImage(
                lastFrame->buf,
                lastFrame->len,
                DEFAULT_METER_ID,
                DEFAULT_TARIFF_CODE
            );

            // Обов'язково звільняємо буфер камери після відправки
            CameraManager::releaseFrame(lastFrame);
            lastFrame = nullptr;

            if (ok) {
                retryCount = 0;
                currentState = DeviceState::SLEEP_WAIT;
            } else {
                currentState = DeviceState::HANDLE_ERROR;
            }
            break;
        }

        case DeviceState::HANDLE_ERROR:
            retryCount++;
            Serial.printf("[WARN] Error occurred. Retry %u/%u\n", retryCount, MAX_RETRIES);

            if (lastFrame != nullptr) {
                CameraManager::releaseFrame(lastFrame);
                lastFrame = nullptr;
            }

            if (retryCount >= MAX_RETRIES) {
                Serial.println("[ERROR] Too many errors, restarting ESP32...");
                delay(1000);
                ESP.restart();
            }

            delay(RETRY_DELAY_MS);
            currentState = DeviceState::CONNECT_WIFI;
            break;

        case DeviceState::SLEEP_WAIT:
            delay(CAPTURE_INTERVAL_MS);
            currentState = DeviceState::CONNECT_WIFI;
            break;

        default:
            currentState = DeviceState::INIT;
            break;
    }
}