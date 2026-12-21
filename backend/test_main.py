from datetime import datetime, timedelta, timezone
import sqlite3

from fastapi.testclient import TestClient
import pytest

import main


@pytest.fixture()
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "test_meter.db"
    monkeypatch.setattr(main, "DB_PATH", test_db)
    with TestClient(main.app) as test_client:
        yield test_client


def test_version_consistency_and_health(client):
    assert main.app.version == "0.3.1"

    home_resp = client.get("/")
    assert home_resp.status_code == 200
    assert home_resp.json()["version"] == "0.3.1"

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json() == {"status": "ok", "database": "ok", "version": "0.3.1"}


def test_sqlite_wal_and_indexes(client):
    conn = sqlite3.connect(main.DB_PATH)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        assert journal_mode == "wal"

        indexes = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        assert "idx_readings_meter_id" in indexes
        assert "idx_readings_meter_tariff_id" in indexes
    finally:
        conn.close()


def test_get_simulator_is_strictly_read_only(client, monkeypatch):
    current_time = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    monkeypatch.setattr(main, "now_local", lambda: current_time)

    # Для нового лічильника без запису simulator_state GET не створює рядок у БД.
    meter_resp = client.post(
        "/api/meters",
        json={
            "name": "Вода",
            "service_type": "water",
            "unit": "m3",
            "mode": "single",
            "tariffs": [{"code": "T1", "name": "Вода", "rate": 30.0}],
        },
    )
    assert meter_resp.status_code == 201
    new_meter_id = meter_resp.json()["id"]

    sim_get = client.get(f"/api/simulator/{new_meter_id}")
    assert sim_get.status_code == 200
    assert sim_get.json()["enabled"] is False

    conn = sqlite3.connect(main.DB_PATH)
    try:
        row = conn.execute(
            "SELECT * FROM simulator_state WHERE meter_id = ?", (new_meter_id,)
        ).fetchone()
        assert row is None
    finally:
        conn.close()

    # Навіть коли симулятор увімкнений і минув час, GET не записує показники та не змінює last_tick.
    client.put("/api/simulator/1", json={"speed": 60, "appliances": {"Лампа": 100}})
    start_resp = client.post("/api/simulator/1/start")
    assert start_resp.status_code == 200
    initial_last_tick = start_resp.json()["last_tick"]
    readings_before = client.get("/api/readings?meter_id=1").json()

    current_time = current_time + timedelta(minutes=10)
    get_after = client.get("/api/simulator/1")
    assert get_after.status_code == 200
    assert get_after.json()["last_tick"] == initial_last_tick
    assert client.get("/api/readings?meter_id=1").json() == readings_before


def test_simulator_syncs_with_external_reading_and_preserves_substep(client, monkeypatch):
    current_time = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    monkeypatch.setattr(main, "now_local", lambda: current_time)

    # Початковий ручний запис 100.0
    assert client.post(
        "/api/readings",
        json={"meter_id": 1, "tariff_code": "T1", "value": 100.0, "unit": "kWh", "source": "manual"},
    ).status_code == 201

    client.put("/api/simulator/1", json={"speed": 1, "appliances": {"Індикатор": 1}})
    assert client.post("/api/simulator/1/start").status_code == 200

    # 1 Вт * 1 с = 0.0000002778 кВт·год (< 0.000001). Субкрок має накопичуватися, не скидаючись до ручних 100.0.
    for _ in range(3):
        current_time = current_time + timedelta(seconds=1)
        assert client.post("/api/simulator/1/tick").status_code == 200
        assert len(client.get("/api/readings?meter_id=1").json()) == 1

    current_time = current_time + timedelta(seconds=1)
    assert client.post("/api/simulator/1/tick").status_code == 200
    readings = client.get("/api/readings?meter_id=1").json()
    assert len(readings) == 2
    assert readings[0]["source"] == "simulation"
    assert readings[0]["value"] == pytest.approx(100.000001)

    # Новий ручний запис 250.0 -> симулятор одразу підхоплює 250.0 замість застарілого кешу.
    assert client.post(
        "/api/readings",
        json={"meter_id": 1, "tariff_code": "T1", "value": 250.0, "unit": "kWh", "source": "manual"},
    ).status_code == 201

    current_time = current_time + timedelta(seconds=10)
    tick_after_manual = client.post("/api/simulator/1/tick").json()
    assert tick_after_manual["totals"]["T1"] == pytest.approx(250.000003, abs=1e-6)
    latest = client.get("/api/readings/latest?meter_id=1").json()
    assert latest["source"] == "simulation"
    assert latest["value"] == pytest.approx(250.000002)

    # Reset прибирає лише simulation-записи, залишаючи ручні 100.0 та 250.0.
    reset_resp = client.post("/api/simulator/1/reset").json()
    assert reset_resp["enabled"] is False
    assert reset_resp["totals"]["T1"] == pytest.approx(250.0)
    remaining = client.get("/api/readings?meter_id=1").json()
    assert len(remaining) == 2
    assert {r["source"] for r in remaining} == {"manual"}


def test_tariff_change_preserves_history_and_no_t1_resurrection(client):
    dual_resp = client.put(
        "/api/meters/1/tariffs",
        json={
            "mode": "dual",
            "tariffs": [
                {"code": "T1", "name": "День", "rate": 4.32, "time_from": "07:00", "time_to": "23:00"},
                {"code": "T2", "name": "Ніч", "rate": 2.16, "time_from": "23:00", "time_to": "07:00"},
            ],
        },
    )
    assert dual_resp.status_code == 200

    client.post("/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 10.0, "source": "test"})
    client.post("/api/readings", json={"meter_id": 1, "tariff_code": "T2", "value": 5.0, "source": "test"})

    # Перехід на одну нову зону D1: T1 і T2 мають стати архівними, але не видалитися.
    single_resp = client.put(
        "/api/meters/1/tariffs",
        json={
            "mode": "single",
            "tariffs": [{"code": "D1", "name": "Єдиний", "rate": 4.32}],
        },
    )
    assert single_resp.status_code == 200

    # Повторний запуск create_database() (імітація рестарту сервера) не повертає T1.
    main.create_database()
    meters = client.get("/api/meters").json()
    assert [t["code"] for t in meters[0]["tariffs"]] == ["D1"]

    t2_history = client.get("/api/readings?meter_id=1&tariff_code=T2").json()
    assert len(t2_history) == 1
    assert t2_history[0]["value"] == 5.0

    summary = client.get("/api/summary?meter_id=1").json()
    assert [t["code"] for t in summary["tariffs"]] == ["D1"]
    assert {t["code"] for t in summary["archived_tariffs"]} == {"T1", "T2"}
    assert "архівні дані" in summary["message"]

    # Повторна активація T1/T2 проходить без конфліктів.
    reactivate = client.put(
        "/api/meters/1/tariffs",
        json={
            "mode": "dual",
            "tariffs": [
                {"code": "T1", "name": "День", "rate": 4.32, "time_from": "07:00", "time_to": "23:00"},
                {"code": "T2", "name": "Ніч", "rate": 2.16, "time_from": "23:00", "time_to": "07:00"},
            ],
        },
    )
    assert reactivate.status_code == 200


def test_reset_detected_excluded_from_current_total(client):
    client.put(
        "/api/meters/1/tariffs",
        json={
            "mode": "dual",
            "tariffs": [
                {"code": "T1", "name": "День", "rate": 4.0, "time_from": "07:00", "time_to": "23:00"},
                {"code": "T2", "name": "Ніч", "rate": 2.0, "time_from": "23:00", "time_to": "07:00"},
            ],
        },
    )
    client.post("/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 200.0, "source": "test"})
    client.post("/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 100.0, "source": "test"})
    client.post("/api/readings", json={"meter_id": 1, "tariff_code": "T2", "value": 40.0, "source": "test"})
    client.post("/api/readings", json={"meter_id": 1, "tariff_code": "T2", "value": 50.0, "source": "test"})

    summary = client.get("/api/summary?meter_id=1").json()
    by_code = {item["code"]: item for item in summary["tariffs"]}

    assert by_code["T1"]["status"] == "reset_detected"
    assert by_code["T1"]["consumption"] is None
    assert by_code["T1"]["cost"] is None
    assert by_code["T2"]["status"] == "ok"
    assert by_code["T2"]["consumption"] == 10.0
    assert by_code["T2"]["cost"] == 20.0

    # Підозрілий current (100.0) по T1 не потрапляє в current_total.
    assert summary["current_total"] == 50.0
    assert summary["consumption"] == 10.0
    assert summary["cost"] == 20.0
    assert summary["has_anomalies"] is True
    assert summary["message"] is not None


def test_validation_time_unit_source_and_whitespace(client):
    # Невалідні часові формати та перетини.
    bad_configs = [
        {"mode": "dual", "tariffs": [
            {"code": "T1", "name": "День", "rate": 4.0, "time_from": "7:00", "time_to": "23:00"},
            {"code": "T2", "name": "Ніч", "rate": 2.0, "time_from": "23:00", "time_to": "07:00"},
        ]},
        {"mode": "dual", "tariffs": [
            {"code": "T1", "name": "День", "rate": 4.0, "time_from": "07:00"},
            {"code": "T2", "name": "Ніч", "rate": 2.0, "time_from": "23:00", "time_to": "07:00"},
        ]},
        {"mode": "dual", "tariffs": [
            {"code": "T1", "name": "День", "rate": 4.0, "time_from": "08:00", "time_to": "22:00"},
            {"code": "T2", "name": "Ніч", "rate": 2.0, "time_from": "20:00", "time_to": "06:00"},
        ]},
        {"mode": "dual", "tariffs": [
            {"code": "T1", "name": "День", "rate": 4.0, "time_from": "07:00", "time_to": "07:00"},
            {"code": "T2", "name": "Ніч", "rate": 2.0, "time_from": "08:00", "time_to": "10:00"},
        ]},
        {"mode": "single", "tariffs": [{"code": "T1", "name": "   ", "rate": 4.0}]},
    ]
    for payload in bad_configs:
        assert client.put("/api/meters/1/tariffs", json=payload).status_code == 422

    # Невірна одиниця, зарезервований source, пробіли у source, від'ємне значення.
    assert client.post(
        "/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 10.0, "unit": "m3"}
    ).status_code == 422
    assert client.post(
        "/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 10.0, "source": "simulation"}
    ).status_code == 422
    assert client.post(
        "/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 10.0, "source": "bad source!"}
    ).status_code == 422
    assert client.post(
        "/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": -5.0, "source": "test"}
    ).status_code == 422

    # Валідний source нормалізується до нижнього регістру.
    ok_resp = client.post(
        "/api/readings", json={"meter_id": 1, "tariff_code": "T1", "value": 12.5, "source": " ESP32 "}
    )
    assert ok_resp.status_code == 201
    saved = client.get("/api/readings?meter_id=1&tariff_code=%20t1%20").json()
    assert len(saved) == 1
    assert saved[0]["source"] == "esp32"

    # Неіснуючий лічильник -> 404.
    assert client.get("/api/readings?meter_id=999").status_code == 404
    assert client.get("/api/readings/latest?meter_id=999").status_code == 404


def test_legacy_db_migration_preserves_readings(tmp_path, monkeypatch):
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute("""
            CREATE TABLE meters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                service_type TEXT NOT NULL DEFAULT 'electricity',
                unit TEXT NOT NULL DEFAULT 'kWh',
                tariff_mode TEXT NOT NULL DEFAULT 'single',
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meter_id INTEGER NOT NULL,
                value REAL NOT NULL,
                unit TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT INTO meters (id, name, service_type, unit, tariff_mode, created_at) "
            "VALUES (1, 'Старий', 'electricity', 'kWh', 'single', '2026-01-01T10:00:00')"
        )
        conn.execute(
            "INSERT INTO readings (meter_id, value, unit, source, created_at) "
            "VALUES (1, 123.45, 'kWh', 'test', '2026-01-01T10:05:00')"
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(main, "DB_PATH", legacy_db)
    with TestClient(main.app) as legacy_client:
        rows = legacy_client.get("/api/readings?meter_id=1").json()
        assert len(rows) == 1
        assert rows[0]["value"] == 123.45
        assert rows[0]["tariff_code"] == "T1"