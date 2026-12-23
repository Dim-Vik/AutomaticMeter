#pragma once

// Wi-Fi налаштування (для локального тесту — та сама мережа, що й ноутбук Дані)
#define WIFI_SSID "YOUR_WIFI_NAME"
#define WIFI_PASSWORD "YOUR_WIFI_PASSWORD"

// Базова адреса Backend (для локального тесту: http://192.168.x.x:8000, без слеша в кінці)
// На проді достатньо буде змінити на https://your-domain.com
#define API_BASE_URL "http://192.168.0.100:8000"

// Токен пристрою (поки залишаємо порожнім, бо в backend v0.3.1 авторизації ще немає)
#define DEVICE_TOKEN ""

// Дані лічильника за замовчуванням
#define DEFAULT_METER_ID 1
#define DEFAULT_TARIFF_CODE "T1"
#define DEFAULT_UNIT "kWh"