#pragma once
#include <stdint.h>

enum class AppError : uint8_t {
    OK = 0,
    WIFI_DISCONNECTED,
    CAMERA_INIT_FAILED,
    CAMERA_CAPTURE_FAILED,
    HTTP_CONNECT_FAILED,
    HTTP_SERVER_ERROR
};

enum class DeviceState : uint8_t {
    INIT,
    CONNECT_WIFI,
    CAPTURE_IMAGE,
    UPLOAD_IMAGE,
    HANDLE_ERROR,
    SLEEP_WAIT
};