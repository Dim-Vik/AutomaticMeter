#include "api_client.h"
#include <HTTPClient.h>
#include <WiFi.h>
#include <stdio.h>

ApiClient::ApiClient(const char* baseUrl, const char* deviceToken)
    : baseUrl_(baseUrl), deviceToken_(deviceToken ? deviceToken : "") {
    // Прибираємо зайвий '/' в кінці URL, якщо він є
    while (baseUrl_.endsWith("/")) {
        baseUrl_.remove(baseUrl_.length() - 1);
    }
}

String ApiClient::buildUrl(const char* path) const {
    return baseUrl_ + path;
}

bool ApiClient::checkHealth() {
    if (WiFi.status() != WL_CONNECTED) {
        return false;
    }

    HTTPClient http;
    String url = buildUrl("/health");
    http.begin(url);
    int code = http.GET();
    http.end();

    Serial.printf("[API] GET %s -> %d\n", url.c_str(), code);
    return code == 200;
}

bool ApiClient::sendReading(int meterId, const char* tariffCode, float value, const char* unit) {
    if (WiFi.status() != WL_CONNECTED) {
        return false;
    }

    HTTPClient http;
    String url = buildUrl("/api/readings");
    http.begin(url);
    http.addHeader("Content-Type", "application/json");

    if (deviceToken_.length() > 0) {
        http.addHeader("X-Device-Token", deviceToken_);
    }

    char payload[256];
    snprintf(
        payload,
        sizeof(payload),
        "{\"meter_id\":%d,\"tariff_code\":\"%s\",\"value\":%.3f,\"unit\":\"%s\",\"source\":\"esp32\"}",
        meterId,
        tariffCode,
        value,
        unit
    );

    int code = http.POST(reinterpret_cast<uint8_t*>(payload), strlen(payload));
    String response = http.getString();
    http.end();

    Serial.printf("[API] POST %s -> %d | %s\n", url.c_str(), code, response.c_str());
    return code >= 200 && code < 300;
}

bool ApiClient::sendImage(const uint8_t* imageData, size_t imageLen, int meterId, const char* tariffCode) {
    if (WiFi.status() != WL_CONNECTED || imageData == nullptr || imageLen == 0) {
        return false;
    }

    HTTPClient http;
    String url = buildUrl("/api/readings/image");
    http.begin(url);
    http.addHeader("Content-Type", "image/jpeg");
    http.addHeader("X-Meter-Id", String(meterId));
    http.addHeader("X-Tariff-Code", tariffCode);

    if (deviceToken_.length() > 0) {
        http.addHeader("X-Device-Token", deviceToken_);
    }

    int code = http.POST(const_cast<uint8_t*>(imageData), imageLen);
    http.end();

    Serial.printf("[API] POST %s -> %d\n", url.c_str(), code);
    return code >= 200 && code < 300;
}