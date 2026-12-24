#include "wifi_manager.h"
#include <WiFi.h>

namespace WifiManager {

AppError connect(const char* ssid, const char* password, uint32_t timeoutMs) {
    if (WiFi.status() == WL_CONNECTED) {
        return AppError::OK;
    }

    Serial.printf("[INFO] Connecting to Wi-Fi: %s\n", ssid);
    WiFi.mode(WIFI_STA);
    WiFi.begin(ssid, password);

    uint32_t start = millis();
    while (WiFi.status() != WL_CONNECTED) {
        if (millis() - start >= timeoutMs) {
            Serial.println("[ERROR] Wi-Fi connection timeout");
            return AppError::WIFI_DISCONNECTED;
        }
        delay(500);
        Serial.print(".");
    }

    Serial.println();
    Serial.printf("[INFO] Wi-Fi connected! IP: %s\n", WiFi.localIP().toString().c_str());
    return AppError::OK;
}

bool isConnected() {
    return WiFi.status() == WL_CONNECTED;
}

void disconnect() {
    WiFi.disconnect(true);
}

} // namespace WifiManager