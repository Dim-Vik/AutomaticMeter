#pragma once

#include <Arduino.h>

class ApiClient {
public:
    explicit ApiClient(const char* baseUrl, const char* deviceToken = "");

    // Перевірка доступності сервера: GET /health
    bool checkHealth();

    // Відправка готового числового показника: POST /api/readings (JSON)
    bool sendReading(int meterId, const char* tariffCode, float value, const char* unit);

    // Залишаємо на майбутнє, якщо погодите OCR на сервері: POST /api/readings/image
    bool sendImage(const uint8_t* imageData, size_t imageLen, int meterId, const char* tariffCode);

private:
    String baseUrl_;
    String deviceToken_;

    String buildUrl(const char* path) const;
};