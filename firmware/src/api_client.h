#pragma once
#include <stdint.h>
#include <stddef.h>
#include "app_types.h"

namespace ApiClient {
    AppError uploadJpeg(const char* endpoint, const char* token, const uint8_t* data, size_t len, uint32_t timeoutMs = 10000);
}