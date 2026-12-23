#include "api_client.h"
#include <Arduino.h>
#include <HTTPClient.h>

namespace ApiClient {

AppError uploadJpeg(const char* endpoint, const char* token, const uint8_t* data, size_t len, uint32_t timeoutMs) {
    if (!endpoint || !data || len == 0) {
        Serial.println("[ERROR] Invalid upload parameters");
        return AppError::HTTP_CONNECT_FAILED;
    }

    HTTPClient http;
    http.setTimeout(timeoutMs);

    if (!http.begin(endpoint)) {
        Serial.println("[ERROR] HTTP begin() failed");
        return AppError::HTTP_CONNECT_FAILED;
    }

    http.addHeader("Content-Type", "image/jpeg");
    if (token && strlen(token) > 0) {
        http.addHeader("Authorization", String("Bearer ") + token);
    }

    Serial.printf("[INFO] Uploading %u bytes to %s\n", static_cast<unsigned int>(len), endpoint);
    int httpCode = http.POST(const_cast<uint8_t*>(data), len);

    if (httpCode <= 0) {
        Serial.printf("[ERROR] HTTP POST failed: %s\n", http.errorToString(httpCode).c_str());
        http.end();
        return AppError::HTTP_CONNECT_FAILED;
    }

    Serial.printf("[INFO] Server responded with HTTP %d\n", httpCode);
    String response = http.getString();
    if (response.length() > 0) {
        Serial.printf("[INFO] Response: %s\n", response.c_str());
    }

    http.end();

    if (httpCode >= 200 && httpCode < 300) {
        return AppError::OK;
    }

    return AppError::HTTP_SERVER_ERROR;
}

} // namespace ApiClient