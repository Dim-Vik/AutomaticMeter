#include "camera_manager.h"
#include <Arduino.h>
#include "pins.h"

namespace CameraManager {

AppError init() {
    camera_config_t config = {};
    config.ledc_channel = LEDC_CHANNEL_0;
    config.ledc_timer   = LEDC_TIMER_0;
    config.pin_d0       = Y2_GPIO_NUM;
    config.pin_d1       = Y3_GPIO_NUM;
    config.pin_d2       = Y4_GPIO_NUM;
    config.pin_d3       = Y5_GPIO_NUM;
    config.pin_d4       = Y6_GPIO_NUM;
    config.pin_d5       = Y7_GPIO_NUM;
    config.pin_d6       = Y8_GPIO_NUM;
    config.pin_d7       = Y9_GPIO_NUM;
    config.pin_xclk     = XCLK_GPIO_NUM;
    config.pin_pclk     = PCLK_GPIO_NUM;
    config.pin_vsync    = VSYNC_GPIO_NUM;
    config.pin_href     = HREF_GPIO_NUM;
    config.pin_sccb_sda = SIOD_GPIO_NUM;
    config.pin_sccb_scl = SIOC_GPIO_NUM;
    config.pin_pwdn     = PWDN_GPIO_NUM;
    config.pin_reset    = RESET_GPIO_NUM;
    config.xclk_freq_hz = 20000000;
    config.pixel_format = PIXFORMAT_JPEG;

    // Якщо є PSRAM — беремо вищу роздільну здатність для чітких цифр
    if (psramFound()) {
        config.frame_size   = FRAMESIZE_SVGA; // 800x600
        config.jpeg_quality = 10;             // менше число = краща якість
        config.fb_count     = 2;
    } else {
        config.frame_size   = FRAMESIZE_VGA;  // 640x480
        config.jpeg_quality = 12;
        config.fb_count     = 1;
    }

    esp_err_t err = esp_camera_init(&config);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] Camera init failed with error 0x%x\n", err);
        return AppError::CAMERA_INIT_FAILED;
    }

    Serial.println("[INFO] Camera OV2640 initialized");
    return AppError::OK;
}

camera_fb_t* captureFrame(bool useFlash) {
    if (useFlash) {
        digitalWrite(FLASH_LED_PIN, HIGH);
        delay(200); // коротка пауза, щоб камера адаптувалась до світла
    }

    camera_fb_t* fb = esp_camera_fb_get();

    if (useFlash) {
        digitalWrite(FLASH_LED_PIN, LOW);
    }

    if (!fb || fb->len == 0) {
        Serial.println("[ERROR] Camera capture failed");
        if (fb) esp_camera_fb_return(fb);
        return nullptr;
    }

    Serial.printf("[INFO] Captured frame: %u bytes (%dx%d)\n", fb->len, fb->width, fb->height);
    return fb;
}

void releaseFrame(camera_fb_t* fb) {
    if (fb) {
        esp_camera_fb_return(fb);
    }
}

} // namespace CameraManager