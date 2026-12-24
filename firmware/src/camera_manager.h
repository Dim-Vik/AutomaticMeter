#pragma once
#include "esp_camera.h"
#include "app_types.h"

namespace CameraManager {
    AppError init();
    camera_fb_t* captureFrame(bool useFlash = false);
    void releaseFrame(camera_fb_t* fb);
}