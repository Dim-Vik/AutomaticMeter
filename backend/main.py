from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
from contextlib import contextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

app = FastAPI(title="AutomaticMeter API", version="0.3.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Для локального прототипу. Перед production обмежити доменами застосунку.
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_PATH = Path(__file__).resolve().parent / "automatic_meter.db"


def connect_db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def db_session():
    connection = connect_db()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def columns(connection, table: str) -> set[str]:
    return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}


def create_database():
    with db_session() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS meters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                service_type TEXT NOT NULL DEFAULT 'electricity',
                unit TEXT NOT NULL DEFAULT 'kWh',
                tariff_mode TEXT NOT NULL DEFAULT 'single',
                created_at TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS tariffs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meter_id INTEGER NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                rate REAL NOT NULL DEFAULT 0,
                time_from TEXT,
                time_to TEXT,
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(meter_id, code),
                FOREIGN KEY(meter_id) REFERENCES meters(id) ON DELETE CASCADE
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meter_id INTEGER NOT NULL,
                value REAL NOT NULL,
                unit TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                tariff_code TEXT NOT NULL DEFAULT 'T1',
                FOREIGN KEY(meter_id) REFERENCES meters(id)
            )
        """)

        # Міграція старої бази: усі попередні показники вважалися одним тарифом T1.
        reading_columns = columns(connection, "readings")
        if "tariff_code" not in reading_columns:
            connection.execute("ALTER TABLE readings ADD COLUMN tariff_code TEXT NOT NULL DEFAULT 'T1'")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS simulator_state (
                meter_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                speed REAL NOT NULL DEFAULT 60,
                last_tick TEXT,
                appliance_watts TEXT NOT NULL DEFAULT '{}',
                totals TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY(meter_id) REFERENCES meters(id) ON DELETE CASCADE
            )
        """)

        meter = connection.execute("SELECT id FROM meters WHERE id = 1").fetchone()
        if meter is None:
            connection.execute(
                "INSERT INTO meters (id, name, service_type, unit, tariff_mode, created_at) VALUES (1, ?, ?, ?, ?, ?)",
                ("Електроенергія", "electricity", "kWh", "single", datetime.now().isoformat()),
            )
        tariff = connection.execute("SELECT id FROM tariffs WHERE meter_id = 1 AND code = 'T1'").fetchone()
        if tariff is None:
            connection.execute(
                "INSERT INTO tariffs (meter_id, code, name, rate, sort_order) VALUES (1, 'T1', 'Загальний тариф', 4.32, 0)"
            )
        connection.execute(
            "INSERT OR IGNORE INTO simulator_state (meter_id, enabled, speed, appliance_watts, totals) VALUES (1, 0, 60, ?, '{}')",
            (json.dumps({"Освітлення": 120, "Холодильник": 150, "Телевізор": 100, "Електрочайник": 0}),),
        )


create_database()


class ReadingCreate(BaseModel):
    meter_id: int = Field(default=1, ge=1)
    tariff_code: str = Field(default="T1", min_length=1, max_length=12)
    value: float = Field(ge=0)
    unit: str | None = None
    source: str = Field(default="test", min_length=1, max_length=40)

    @field_validator("tariff_code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise ValueError("Код тарифу може містити лише латинські літери, цифри, _ та -")
        return value


class TariffInput(BaseModel):
    code: str = Field(min_length=1, max_length=12)
    name: str = Field(min_length=1, max_length=40)
    rate: float = Field(ge=0)
    time_from: str | None = None
    time_to: str | None = None

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise ValueError("Некоректний код тарифу")
        return value

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return value.strip()


class TariffConfig(BaseModel):
    mode: Literal["single", "dual", "multi"]
    tariffs: list[TariffInput] = Field(min_length=1, max_length=8)


class MeterCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    service_type: Literal["electricity", "water", "gas"]
    unit: str = Field(min_length=1, max_length=12)
    mode: Literal["single", "dual", "multi"] = "single"
    tariffs: list[TariffInput] = Field(min_length=1, max_length=8)


class SimulatorConfig(BaseModel):
    speed: float = Field(default=60, ge=1, le=3600)
    appliances: dict[str, float] = Field(default_factory=dict)

    @field_validator("appliances")
    @classmethod
    def validate_appliances(cls, value: dict[str, float]) -> dict[str, float]:
        if len(value) > 12 or any(not name.strip() or watts < 0 or watts > 10000 for name, watts in value.items()):
            raise ValueError("Перевірте прилади та їхню потужність (0–10000 Вт)")
        return value


def validate_tariff_count(mode: str, tariffs: list[TariffInput]):
    codes = [item.code for item in tariffs]
    if len(codes) != len(set(codes)):
        raise HTTPException(422, "Коди тарифів мають бути унікальними")
    if mode == "single" and len(tariffs) != 1:
        raise HTTPException(422, "Однотарифний лічильник повинен мати рівно один тариф")
    if mode == "dual" and len(tariffs) != 2:
        raise HTTPException(422, "Двозонний лічильник повинен мати рівно два тарифи")
    if mode == "multi" and len(tariffs) < 2:
        raise HTTPException(422, "Багатотарифний лічильник повинен мати щонайменше два тарифи")


def tariff_rows(connection, meter_id: int):
    rows = connection.execute(
        "SELECT code, name, rate, time_from, time_to, sort_order FROM tariffs WHERE meter_id = ? ORDER BY sort_order, id",
        (meter_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def meter_dict(connection, meter_id: int):
    row = connection.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["tariffs"] = tariff_rows(connection, meter_id)
    return result


@app.get("/")
def home():
    return {"message": "AutomaticMeter server is running", "status": "online", "version": "0.3.0"}


@app.get("/api/meters")
def get_meters():
    with db_session() as connection:
        rows = connection.execute("SELECT id FROM meters ORDER BY id").fetchall()
        return [meter_dict(connection, row["id"]) for row in rows]


@app.post("/api/meters", status_code=201)
def create_meter(meter: MeterCreate):
    validate_tariff_count(meter.mode, meter.tariffs)
    with db_session() as connection:
        cursor = connection.execute(
            "INSERT INTO meters (name, service_type, unit, tariff_mode, created_at) VALUES (?, ?, ?, ?, ?)",
            (meter.name.strip(), meter.service_type, meter.unit, meter.mode, datetime.now().isoformat()),
        )
        meter_id = cursor.lastrowid
        for index, item in enumerate(meter.tariffs):
            connection.execute(
                "INSERT INTO tariffs (meter_id, code, name, rate, time_from, time_to, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (meter_id, item.code, item.name, item.rate, item.time_from, item.time_to, index),
            )
        return meter_dict(connection, meter_id)


@app.put("/api/meters/{meter_id}/tariffs")
def update_meter_tariffs(meter_id: int, config: TariffConfig):
    validate_tariff_count(config.mode, config.tariffs)
    with db_session() as connection:
        exists = connection.execute("SELECT id FROM meters WHERE id = ?", (meter_id,)).fetchone()
        if exists is None:
            raise HTTPException(404, "Лічильник не знайдено")
        connection.execute("UPDATE meters SET tariff_mode = ? WHERE id = ?", (config.mode, meter_id))
        connection.execute("DELETE FROM tariffs WHERE meter_id = ?", (meter_id,))
        for index, item in enumerate(config.tariffs):
            connection.execute(
                "INSERT INTO tariffs (meter_id, code, name, rate, time_from, time_to, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (meter_id, item.code, item.name, item.rate, item.time_from, item.time_to, index),
            )
        return meter_dict(connection, meter_id)


@app.post("/api/readings", status_code=201)
def add_reading(reading: ReadingCreate):
    with db_session() as connection:
        meter = connection.execute("SELECT unit FROM meters WHERE id = ?", (reading.meter_id,)).fetchone()
        if meter is None:
            raise HTTPException(404, "Лічильник не знайдено")
        tariff = connection.execute(
            "SELECT code FROM tariffs WHERE meter_id = ? AND code = ?",
            (reading.meter_id, reading.tariff_code),
        ).fetchone()
        if tariff is None:
            raise HTTPException(422, f"Тариф {reading.tariff_code} не налаштований для цього лічильника")
        cursor = connection.execute(
            "INSERT INTO readings (meter_id, value, unit, source, created_at, tariff_code) VALUES (?, ?, ?, ?, ?, ?)",
            (reading.meter_id, reading.value, reading.unit or meter["unit"], reading.source, datetime.now().isoformat(), reading.tariff_code),
        )
        return {"message": "Reading saved", "id": cursor.lastrowid, "meter_id": reading.meter_id,
                "tariff_code": reading.tariff_code, "value": reading.value}


@app.get("/api/readings")
def get_readings(meter_id: int = 1, tariff_code: str | None = None, limit: int = Query(default=100, ge=1, le=500)):
    with db_session() as connection:
        if tariff_code:
            rows = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT ?",
                (meter_id, tariff_code.upper(), limit),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? ORDER BY id DESC LIMIT ?",
                (meter_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]


@app.get("/api/readings/latest")
def latest_reading(meter_id: int = 1, tariff_code: str | None = None):
    with db_session() as connection:
        if tariff_code:
            row = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1",
                (meter_id, tariff_code.upper()),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? ORDER BY id DESC LIMIT 1", (meter_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Показників ще немає")
        return dict(row)


def active_tariff(connection, meter_id: int, now: datetime):
    tariffs = connection.execute(
        "SELECT code, time_from, time_to FROM tariffs WHERE meter_id = ? ORDER BY sort_order, id", (meter_id,)
    ).fetchall()
    if len(tariffs) <= 1:
        return tariffs[0]["code"] if tariffs else "T1"
    current = now.strftime("%H:%M")
    for tariff in tariffs:
        start, end = tariff["time_from"], tariff["time_to"]
        if not start or not end:
            continue
        if start <= end and start <= current < end:
            return tariff["code"]
        if start > end and (current >= start or current < end):
            return tariff["code"]
    return tariffs[0]["code"]


def simulator_snapshot(connection, meter_id: int, advance: bool = True):
    meter = connection.execute("SELECT unit FROM meters WHERE id = ?", (meter_id,)).fetchone()
    if meter is None:
        raise HTTPException(404, "Лічильник не знайдено")
    state = connection.execute("SELECT * FROM simulator_state WHERE meter_id = ?", (meter_id,)).fetchone()
    if state is None:
        connection.execute(
            "INSERT INTO simulator_state (meter_id, enabled, speed, appliance_watts, totals) VALUES (?, 0, 60, '{}', '{}')", (meter_id,)
        )
        state = connection.execute("SELECT * FROM simulator_state WHERE meter_id = ?", (meter_id,)).fetchone()
    appliances = json.loads(state["appliance_watts"] or "{}")
    totals = json.loads(state["totals"] or "{}")
    now = datetime.now()
    last_tick = datetime.fromisoformat(state["last_tick"]) if state["last_tick"] else now
    if not totals:
        tariff_rows = connection.execute("SELECT code FROM tariffs WHERE meter_id = ?", (meter_id,)).fetchall()
        for tariff in tariff_rows:
            row = connection.execute(
                "SELECT value FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1",
                (meter_id, tariff["code"]),
            ).fetchone()
            totals[tariff["code"]] = float(row["value"]) if row else 0.0
    elapsed = max(0.0, min((now - last_tick).total_seconds(), 86400.0))
    watts = sum(float(value) for value in appliances.values())
    if advance and state["enabled"] and elapsed > 0 and watts > 0:
        energy = watts * elapsed * float(state["speed"]) / 3600000
        code = active_tariff(connection, meter_id, now)
        totals[code] = round(float(totals.get(code, 0.0)) + energy, 6)
        # Записуємо накопичувальний показник; частота запису обмежена зміною хоча б на 0.000001 кВт·год.
        latest = connection.execute(
            "SELECT value FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1", (meter_id, code)
        ).fetchone()
        if latest is None or totals[code] - float(latest["value"]) >= 0.000001:
            connection.execute(
                "INSERT INTO readings (meter_id, value, unit, source, created_at, tariff_code) VALUES (?, ?, ?, 'simulation', ?, ?)",
                (meter_id, totals[code], meter["unit"], now.isoformat(), code),
            )
    if advance:
        connection.execute(
            "UPDATE simulator_state SET last_tick = ?, totals = ? WHERE meter_id = ?",
            (now.isoformat(), json.dumps(totals), meter_id),
        )
    return {
        "meter_id": meter_id,
        "enabled": bool(state["enabled"]),
        "speed": float(state["speed"]),
        "appliances": appliances,
        "total_watts": round(watts, 1),
        "totals": totals,
        "last_tick": now.isoformat(),
        "source": "simulation",
    }


@app.get("/api/simulator/{meter_id}")
def get_simulator(meter_id: int):
    with db_session() as connection:
        return simulator_snapshot(connection, meter_id)


@app.put("/api/simulator/{meter_id}")
def configure_simulator(meter_id: int, config: SimulatorConfig):
    with db_session() as connection:
        current = simulator_snapshot(connection, meter_id)
        connection.execute(
            "UPDATE simulator_state SET speed = ?, appliance_watts = ?, last_tick = ? WHERE meter_id = ?",
            (config.speed, json.dumps(config.appliances), datetime.now().isoformat(), meter_id),
        )
        return simulator_snapshot(connection, meter_id, advance=False)


@app.post("/api/simulator/{meter_id}/start")
def start_simulator(meter_id: int):
    with db_session() as connection:
        simulator_snapshot(connection, meter_id, advance=False)
        connection.execute(
            "UPDATE simulator_state SET enabled = 1, last_tick = ? WHERE meter_id = ?", (datetime.now().isoformat(), meter_id)
        )
        return simulator_snapshot(connection, meter_id, advance=False)


@app.post("/api/simulator/{meter_id}/stop")
def stop_simulator(meter_id: int):
    with db_session() as connection:
        snapshot = simulator_snapshot(connection, meter_id)
        connection.execute("UPDATE simulator_state SET enabled = 0 WHERE meter_id = ?", (meter_id,))
        snapshot["enabled"] = False
        return snapshot


@app.post("/api/simulator/{meter_id}/reset")
def reset_simulator(meter_id: int):
    with db_session() as connection:
        meter = connection.execute("SELECT unit FROM meters WHERE id = ?", (meter_id,)).fetchone()
        if meter is None:
            raise HTTPException(404, "Лічильник не знайдено")
        state = connection.execute("SELECT * FROM simulator_state WHERE meter_id = ?", (meter_id,)).fetchone()
        if state is None:
            simulator_snapshot(connection, meter_id, advance=False)
        # Видаляємо лише симульовані записи, не чіпаючи тестові або майбутні реальні показники.
        connection.execute("DELETE FROM readings WHERE meter_id = ? AND source = 'simulation'", (meter_id,))
        tariffs = connection.execute("SELECT code FROM tariffs WHERE meter_id = ?", (meter_id,)).fetchall()
        totals = {}
        for tariff in tariffs:
            row = connection.execute(
                "SELECT value FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1",
                (meter_id, tariff["code"]),
            ).fetchone()
            totals[tariff["code"]] = float(row["value"]) if row else 0.0
        now = datetime.now().isoformat()
        connection.execute(
            "UPDATE simulator_state SET enabled = 0, totals = ?, last_tick = ? WHERE meter_id = ?",
            (json.dumps(totals), now, meter_id),
        )
        return simulator_snapshot(connection, meter_id, advance=False)


@app.get("/api/summary")
def summary(meter_id: int = 1):
    with db_session() as connection:
        meter = meter_dict(connection, meter_id)
        if meter is None:
            raise HTTPException(404, "Лічильник не знайдено")
        tariff_summaries = []
        total_cost = 0.0
        total_consumption = 0.0
        has_any_consumption = False
        latest_values = []

        for tariff in meter["tariffs"]:
            rows = connection.execute(
                "SELECT value, unit, source, created_at FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 2",
                (meter_id, tariff["code"]),
            ).fetchall()
            current = rows[0]["value"] if rows else None
            previous = rows[1]["value"] if len(rows) > 1 else None
            consumption = None
            cost = None
            status = "waiting_for_readings"
            if current is not None:
                latest_values.append(current)
            if current is not None and previous is not None:
                if current >= previous:
                    consumption = round(current - previous, 3)
                    cost = round(consumption * tariff["rate"], 2)
                    total_consumption += consumption
                    total_cost += cost
                    has_any_consumption = True
                    status = "ok"
                else:
                    status = "reset_detected"
            tariff_summaries.append({
                **tariff,
                "current": current,
                "previous": previous,
                "consumption": consumption,
                "cost": cost,
                "status": status,
                "last_reading_at": rows[0]["created_at"] if rows else None,
            })

        populated = [item for item in tariff_summaries if item["current"] is not None]
        # Показуємо підсумок за зонами, для яких уже є два зчитування.
        # Нова/неактивна зона не повинна блокувати розрахунок інших тарифів.
        has_calculable_period = any(item["status"] == "ok" for item in tariff_summaries)
        return {
            "meter": {key: meter[key] for key in ("id", "name", "service_type", "unit", "tariff_mode")},
            "tariffs": tariff_summaries,
            "current_total": round(sum(latest_values), 3) if populated else None,
            "consumption": round(total_consumption, 3) if has_calculable_period else None,
            "cost": round(total_cost, 2) if has_calculable_period else None,
            "message": None if populated else "Очікуємо перші показники",
        }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
