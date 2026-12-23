#pragma once
#include <Arduino.h>
#include "app_types.h"

namespace WifiManager {
    AppError connect(const char* ssid, const char* password, uint32_t timeoutMs = 15000);
    bool isConnected();
    void disconnect();
}