from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator, model_validator

APP_VERSION = "0.3.1"
DB_PATH = Path(os.getenv("DB_PATH", str(Path(__file__).resolve().parent / "automatic_meter.db")))

raw_origins = os.getenv("CORS_ORIGINS", "*").strip()
CORS_ORIGINS = [origin.strip() for origin in raw_origins.split(",") if origin.strip()] or ["*"]

TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
CODE_RE = re.compile(r"^[A-Z0-9_-]+$")
SOURCE_RE = re.compile(r"^[a-z0-9_-]+$")

DEFAULT_APPLIANCES = {
    "Освітлення": 120,
    "Холодильник": 150,
    "Телевізор": 100,
    "Електрочайник": 0,
}
SIMULATOR_WRITE_STEP = Decimal("0.000001")
SIMULATOR_INTERNAL_PRECISION = Decimal("0.0000000001")
SIMULATOR_STORE_PRECISION = Decimal("0.000001")


def now_local() -> datetime:
    # Фіксований UTC-зсув гарантує коректне обчислення elapsed навіть під час переходу на літній/зимовий час.
    return datetime.now().astimezone()


def parse_iso_aware(value: str, fallback_tz) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=fallback_tz)
    return parsed


def to_decimal(value: float | int | str) -> Decimal:
    return Decimal(str(value))


def quantize_float(value: Decimal, places: str, rounding=ROUND_HALF_UP) -> float:
    return float(value.quantize(Decimal(places), rounding=rounding))


def connect_db(*, immediate: bool = False, readonly: bool = False) -> sqlite3.Connection:
    connection = sqlite3.connect(
        DB_PATH,
        timeout=10.0,
        isolation_level=None if (immediate or readonly) else "",
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    if readonly:
        connection.execute("PRAGMA query_only = ON")
    return connection


@contextmanager
def db_session(*, immediate: bool = False, readonly: bool = False):
    connection = connect_db(immediate=immediate, readonly=readonly)
    try:
        if immediate:
            connection.execute("BEGIN IMMEDIATE")
        yield connection
        if immediate and connection.in_transaction:
            connection.execute("COMMIT")
        elif not readonly and not immediate:
            connection.commit()
    except Exception:
        if immediate:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
        elif not readonly:
            connection.rollback()
        raise
    finally:
        connection.close()


def columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}


def create_database():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    # WAL вмикається поза транзакцією, інакше SQLite повертає помилку.
    wal_connection = sqlite3.connect(DB_PATH, timeout=10.0, isolation_level=None)
    try:
        wal_connection.execute("PRAGMA journal_mode = WAL")
        wal_connection.execute("PRAGMA busy_timeout = 10000")
    finally:
        wal_connection.close()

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
                is_active INTEGER NOT NULL DEFAULT 1,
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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS simulator_state (
                meter_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                speed REAL NOT NULL DEFAULT 60,
                last_tick TEXT,
                appliance_watts TEXT NOT NULL DEFAULT '{}',
                totals TEXT NOT NULL DEFAULT '{}',
                last_reading_ids TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY(meter_id) REFERENCES meters(id) ON DELETE CASCADE
            )
        """)

        # Безпечні міграції для наявних баз даних (історія показників не видаляється).
        reading_columns = columns(connection, "readings")
        if "tariff_code" not in reading_columns:
            connection.execute("ALTER TABLE readings ADD COLUMN tariff_code TEXT NOT NULL DEFAULT 'T1'")

        tariff_columns = columns(connection, "tariffs")
        if "is_active" not in tariff_columns:
            connection.execute("ALTER TABLE tariffs ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")

        simulator_columns = columns(connection, "simulator_state")
        if "last_reading_ids" not in simulator_columns:
            connection.execute(
                "ALTER TABLE simulator_state ADD COLUMN last_reading_ids TEXT NOT NULL DEFAULT '{}'"
            )

        # Індекси під основні запити: історія за лічильником та останні показники за тарифом.
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_readings_meter_id ON readings (meter_id, id DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_readings_meter_tariff_id ON readings (meter_id, tariff_code, id DESC)"
        )

        meter = connection.execute("SELECT id FROM meters WHERE id = 1").fetchone()
        if meter is None:
            connection.execute(
                "INSERT INTO meters (id, name, service_type, unit, tariff_mode, created_at) VALUES (1, ?, ?, ?, ?, ?)",
                ("Електроенергія", "electricity", "kWh", "single", now_local().isoformat()),
            )

        # Додаємо демо-тариф лише коли в лічильника 1 узагалі немає тарифів,
        # щоб не повертати T1 після перейменування зон.
        tariff_count = connection.execute(
            "SELECT COUNT(*) AS cnt FROM tariffs WHERE meter_id = 1"
        ).fetchone()["cnt"]
        if tariff_count == 0:
            connection.execute(
                "INSERT INTO tariffs (meter_id, code, name, rate, sort_order, is_active) VALUES (1, 'T1', 'Загальний тариф', 4.32, 0, 1)"
            )

        connection.execute(
            "INSERT OR IGNORE INTO simulator_state "
            "(meter_id, enabled, speed, appliance_watts, totals, last_reading_ids) "
            "VALUES (1, 0, 60, ?, '{}', '{}')",
            (json.dumps(DEFAULT_APPLIANCES, ensure_ascii=False),),
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_database()
    yield


app = FastAPI(title="AutomaticMeter API", version=APP_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ReadingCreate(BaseModel):
    meter_id: int = Field(default=1, ge=1)
    tariff_code: str = Field(default="T1", min_length=1, max_length=12)
    value: float = Field(ge=0, allow_inf_nan=False)
    unit: str | None = Field(default=None, max_length=12)
    source: str = Field(default="test", min_length=1, max_length=40)

    @field_validator("tariff_code", mode="before")
    @classmethod
    def strip_code(cls, value):
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("tariff_code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        if not CODE_RE.fullmatch(value):
            raise ValueError("Код тарифу може містити лише латинські літери, цифри, _ та -")
        return value

    @field_validator("unit", mode="before")
    @classmethod
    def strip_unit(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("source", mode="before")
    @classmethod
    def strip_source(cls, value):
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        if not SOURCE_RE.fullmatch(value):
            raise ValueError("Джерело може містити лише латинські літери, цифри, _ та -")
        if value == "simulation":
            raise ValueError("Джерело 'simulation' зарезервовано для симулятора")
        return value


class TariffInput(BaseModel):
    code: str = Field(min_length=1, max_length=12)
    name: str = Field(min_length=1, max_length=40)
    rate: float = Field(ge=0, allow_inf_nan=False)
    time_from: str | None = None
    time_to: str | None = None

    @field_validator("code", mode="before")
    @classmethod
    def strip_code(cls, value):
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        if not CODE_RE.fullmatch(value):
            raise ValueError("Некоректний код тарифу")
        return value

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("time_from", "time_to", mode="before")
    @classmethod
    def validate_time(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Час має бути рядком у форматі HH:MM")
        cleaned = value.strip()
        if not cleaned:
            return None
        if not TIME_RE.fullmatch(cleaned):
            raise ValueError("Формат часу має бути HH:MM (від 00:00 до 23:59)")
        return cleaned

    @model_validator(mode="after")
    def check_time_pair(self):
        if (self.time_from is None) != (self.time_to is None):
            raise ValueError("Потрібно вказати обидва поля часу: time_from і time_to")
        return self


class TariffConfig(BaseModel):
    mode: Literal["single", "dual", "multi"]
    tariffs: list[TariffInput] = Field(min_length=1, max_length=8)


class MeterCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    service_type: Literal["electricity", "water", "gas"]
    unit: str = Field(min_length=1, max_length=12)
    mode: Literal["single", "dual", "multi"] = "single"
    tariffs: list[TariffInput] = Field(min_length=1, max_length=8)

    @field_validator("name", "unit", mode="before")
    @classmethod
    def strip_text(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value


class SimulatorConfig(BaseModel):
    speed: float = Field(default=60, ge=1, le=3600, allow_inf_nan=False)
    appliances: dict[str, float] = Field(default_factory=dict)

    @field_validator("appliances")
    @classmethod
    def validate_appliances(cls, value: dict[str, float]) -> dict[str, float]:
        if len(value) > 12:
            raise ValueError("Можна задати не більше 12 приладів")
        cleaned: dict[str, float] = {}
        for name, watts in value.items():
            clean_name = name.strip()
            if not clean_name:
                raise ValueError("Назва приладу не може бути порожньою")
            if clean_name in cleaned:
                raise ValueError(f"Дубльована назва приладу: '{clean_name}'")
            if not math.isfinite(watts) or watts < 0 or watts > 10000:
                raise ValueError("Потужність приладу має бути числом від 0 до 10000 Вт")
            cleaned[clean_name] = float(watts)
        return cleaned


def time_to_minutes(hhmm: str) -> int:
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def validate_tariff_config(mode: str, tariffs: list[TariffInput]):
    codes = [item.code for item in tariffs]
    if len(codes) != len(set(codes)):
        raise HTTPException(422, "Коди тарифів мають бути унікальними")
    if mode == "single" and len(tariffs) != 1:
        raise HTTPException(422, "Однотарифний лічильник повинен мати рівно один тариф")
    if mode == "dual" and len(tariffs) != 2:
        raise HTTPException(422, "Двозонний лічильник повинен мати рівно два тарифи")
    if mode == "multi" and len(tariffs) < 2:
        raise HTTPException(422, "Багатотарифний лічильник повинен мати щонайменше два тарифи")

    if mode != "single":
        segments: list[tuple[int, int, str]] = []
        for item in tariffs:
            if item.time_from is None or item.time_to is None:
                continue
            start_min = time_to_minutes(item.time_from)
            end_min = time_to_minutes(item.time_to)
            if start_min == end_min:
                raise HTTPException(
                    422,
                    f"Початок і кінець інтервалу тарифу {item.code} не можуть збігатися ({item.time_from}–{item.time_to})",
                )
            if start_min < end_min:
                segments.append((start_min, end_min, item.code))
            else:
                segments.append((start_min, 1440, item.code))
                segments.append((0, end_min, item.code))

        segments.sort(key=lambda seg: (seg[0], seg[1]))
        for idx in range(1, len(segments)):
            _prev_start, prev_end, prev_code = segments[idx - 1]
            curr_start, _curr_end, curr_code = segments[idx]
            if prev_end > curr_start:
                raise HTTPException(
                    422,
                    f"Часові інтервали тарифів {prev_code} та {curr_code} перетинаються",
                )


def ensure_meter_exists(connection: sqlite3.Connection, meter_id: int) -> sqlite3.Row:
    meter = connection.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
    if meter is None:
        raise HTTPException(404, "Лічильник не знайдено")
    return meter


def normalize_tariff_filter(tariff_code: str | None) -> str | None:
    if tariff_code is None:
        return None
    cleaned = tariff_code.strip().upper()
    return cleaned or None


def tariff_rows(connection: sqlite3.Connection, meter_id: int, *, active_only: bool = True) -> list[dict]:
    query = (
        "SELECT code, name, rate, time_from, time_to, sort_order, is_active "
        "FROM tariffs WHERE meter_id = ?"
    )
    if active_only:
        query += " AND is_active = 1"
    query += " ORDER BY sort_order, id"
    rows = connection.execute(query, (meter_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["is_active"] = bool(item["is_active"])
        result.append(item)
    return result


def meter_dict(connection: sqlite3.Connection, meter_id: int):
    row = connection.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["tariffs"] = tariff_rows(connection, meter_id, active_only=True)
    return result


@app.get("/")
def home():
    return {"message": "AutomaticMeter server is running", "status": "online", "version": APP_VERSION}


@app.get("/health")
def health():
    with db_session(readonly=True) as connection:
        connection.execute("SELECT 1").fetchone()
    return {"status": "ok", "database": "ok", "version": APP_VERSION}


@app.get("/api/meters")
def get_meters():
    with db_session(readonly=True) as connection:
        rows = connection.execute("SELECT id FROM meters ORDER BY id").fetchall()
        return [meter_dict(connection, row["id"]) for row in rows]


@app.post("/api/meters", status_code=201)
def create_meter(meter: MeterCreate):
    validate_tariff_config(meter.mode, meter.tariffs)
    with db_session(immediate=True) as connection:
        cursor = connection.execute(
            "INSERT INTO meters (name, service_type, unit, tariff_mode, created_at) VALUES (?, ?, ?, ?, ?)",
            (meter.name, meter.service_type, meter.unit, meter.mode, now_local().isoformat()),
        )
        meter_id = cursor.lastrowid
        for index, item in enumerate(meter.tariffs):
            connection.execute(
                "INSERT INTO tariffs (meter_id, code, name, rate, time_from, time_to, sort_order, is_active) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (meter_id, item.code, item.name, item.rate, item.time_from, item.time_to, index),
            )
        return meter_dict(connection, meter_id)


@app.put("/api/meters/{meter_id}/tariffs")
def update_meter_tariffs(meter_id: int, config: TariffConfig):
    validate_tariff_config(config.mode, config.tariffs)
    with db_session(immediate=True) as connection:
        ensure_meter_exists(connection, meter_id)
        connection.execute("UPDATE meters SET tariff_mode = ? WHERE id = ?", (config.mode, meter_id))

        existing_codes = {
            row["code"]
            for row in connection.execute("SELECT code FROM tariffs WHERE meter_id = ?", (meter_id,)).fetchall()
        }
        used_codes = {
            row["tariff_code"]
            for row in connection.execute(
                "SELECT DISTINCT tariff_code FROM readings WHERE meter_id = ?", (meter_id,)
            ).fetchall()
        }
        new_codes = {item.code for item in config.tariffs}

        for index, item in enumerate(config.tariffs):
            connection.execute(
                """
                INSERT INTO tariffs (meter_id, code, name, rate, time_from, time_to, sort_order, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(meter_id, code) DO UPDATE SET
                    name = excluded.name,
                    rate = excluded.rate,
                    time_from = excluded.time_from,
                    time_to = excluded.time_to,
                    sort_order = excluded.sort_order,
                    is_active = 1
                """,
                (meter_id, item.code, item.name, item.rate, item.time_from, item.time_to, index),
            )

        # Тарифи з наявними записами деактивуємо замість видалення, щоб не губити історію.
        for old_code in existing_codes - new_codes:
            if old_code in used_codes:
                connection.execute(
                    "UPDATE tariffs SET is_active = 0 WHERE meter_id = ? AND code = ?",
                    (meter_id, old_code),
                )
            else:
                connection.execute(
                    "DELETE FROM tariffs WHERE meter_id = ? AND code = ?",
                    (meter_id, old_code),
                )

        return meter_dict(connection, meter_id)


@app.post("/api/readings", status_code=201)
def add_reading(reading: ReadingCreate):
    with db_session(immediate=True) as connection:
        meter = ensure_meter_exists(connection, reading.meter_id)
        if reading.unit is not None and reading.unit.lower() != meter["unit"].strip().lower():
            raise HTTPException(
                422,
                f"Невірна одиниця вимірювання '{reading.unit}'. Очікується '{meter['unit']}'",
            )
        tariff = connection.execute(
            "SELECT code, is_active FROM tariffs WHERE meter_id = ? AND code = ?",
            (reading.meter_id, reading.tariff_code),
        ).fetchone()
        if tariff is None or not tariff["is_active"]:
            raise HTTPException(
                422,
                f"Тариф {reading.tariff_code} не налаштований або деактивований для цього лічильника",
            )
        cursor = connection.execute(
            "INSERT INTO readings (meter_id, value, unit, source, created_at, tariff_code) VALUES (?, ?, ?, ?, ?, ?)",
            (
                reading.meter_id,
                reading.value,
                meter["unit"],
                reading.source,
                now_local().isoformat(),
                reading.tariff_code,
            ),
        )
        return {
            "message": "Reading saved",
            "id": cursor.lastrowid,
            "meter_id": reading.meter_id,
            "tariff_code": reading.tariff_code,
            "value": reading.value,
        }


@app.get("/api/readings")
def get_readings(
    meter_id: int = Query(default=1, ge=1),
    tariff_code: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
):
    normalized_code = normalize_tariff_filter(tariff_code)
    with db_session(readonly=True) as connection:
        ensure_meter_exists(connection, meter_id)
        if normalized_code:
            rows = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT ?",
                (meter_id, normalized_code, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? ORDER BY id DESC LIMIT ?",
                (meter_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]


@app.get("/api/readings/latest")
def latest_reading(meter_id: int = Query(default=1, ge=1), tariff_code: str | None = None):
    normalized_code = normalize_tariff_filter(tariff_code)
    with db_session(readonly=True) as connection:
        ensure_meter_exists(connection, meter_id)
        if normalized_code:
            row = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1",
                (meter_id, normalized_code),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM readings WHERE meter_id = ? ORDER BY id DESC LIMIT 1",
                (meter_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Показників ще немає")
        return dict(row)


def active_tariff(connection: sqlite3.Connection, meter_id: int, now: datetime) -> str:
    tariffs = connection.execute(
        "SELECT code, time_from, time_to FROM tariffs WHERE meter_id = ? AND is_active = 1 ORDER BY sort_order, id",
        (meter_id,),
    ).fetchall()
    if len(tariffs) <= 1:
        return tariffs[0]["code"] if tariffs else "T1"
    current = now.strftime("%H:%M")
    for tariff in tariffs:
        start, end = tariff["time_from"], tariff["time_to"]
        if not start or not end:
            continue
        if start < end and start <= current < end:
            return tariff["code"]
        if start > end and (current >= start or current < end):
            return tariff["code"]
    return tariffs[0]["code"]


def ensure_simulator_state(connection: sqlite3.Connection, meter_id: int) -> sqlite3.Row:
    state = connection.execute("SELECT * FROM simulator_state WHERE meter_id = ?", (meter_id,)).fetchone()
    if state is None:
        connection.execute(
            "INSERT INTO simulator_state "
            "(meter_id, enabled, speed, appliance_watts, totals, last_reading_ids) "
            "VALUES (?, 0, 60, '{}', '{}', '{}')",
            (meter_id,),
        )
        state = connection.execute("SELECT * FROM simulator_state WHERE meter_id = ?", (meter_id,)).fetchone()
    return state


def sync_simulator_totals(
    connection: sqlite3.Connection,
    meter_id: int,
    raw_totals: dict,
    raw_last_ids: dict,
) -> tuple[dict[str, float], dict[str, int]]:
    # Порівняння за id останнього запису синхронізує симулятор після будь-якого нового зовнішнього запису,
    # але не скидає накопичений субкрок (< 0.000001 кВт·год), якщо нових записів не було.
    active_codes = [
        row["code"]
        for row in connection.execute(
            "SELECT code FROM tariffs WHERE meter_id = ? AND is_active = 1 ORDER BY sort_order, id",
            (meter_id,),
        ).fetchall()
    ]
    synced_totals: dict[str, float] = {}
    synced_ids: dict[str, int] = {}

    for code in active_codes:
        latest = connection.execute(
            "SELECT id, value, source FROM readings "
            "WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1",
            (meter_id, code),
        ).fetchone()

        if code not in raw_totals:
            synced_totals[code] = float(latest["value"]) if latest else 0.0
            if latest is not None:
                synced_ids[code] = int(latest["id"])
            continue

        cached_val = float(raw_totals[code])
        if latest is None:
            synced_totals[code] = cached_val
            continue

        latest_id = int(latest["id"])
        latest_val = float(latest["value"])
        if code not in raw_last_ids:
            # Безпечний перехід для баз даних, де last_reading_ids ще не заповнювався.
            if latest["source"] != "simulation" or latest_val > cached_val:
                synced_totals[code] = latest_val
            else:
                synced_totals[code] = cached_val
            synced_ids[code] = latest_id
        elif latest_id != int(raw_last_ids[code]):
            synced_totals[code] = latest_val
            synced_ids[code] = latest_id
        else:
            synced_totals[code] = cached_val
            synced_ids[code] = latest_id

    return synced_totals, synced_ids


def simulator_snapshot(connection: sqlite3.Connection, meter_id: int, *, advance: bool) -> dict:
    meter = ensure_meter_exists(connection, meter_id)
    if advance:
        state = ensure_simulator_state(connection, meter_id)
    else:
        state = connection.execute("SELECT * FROM simulator_state WHERE meter_id = ?", (meter_id,)).fetchone()

    appliances = json.loads(state["appliance_watts"] or "{}") if state else {}
    raw_totals = json.loads(state["totals"] or "{}") if state else {}
    raw_last_ids = json.loads(state["last_reading_ids"] or "{}") if state else {}
    enabled = bool(state["enabled"]) if state else False
    speed = float(state["speed"]) if state else 60.0

    now = now_local()
    last_tick = parse_iso_aware(state["last_tick"], now.tzinfo) if (state and state["last_tick"]) else now
    totals, last_reading_ids = sync_simulator_totals(connection, meter_id, raw_totals, raw_last_ids)

    elapsed = max(0.0, min((now - last_tick).total_seconds(), 86400.0))
    watts_dec = sum((to_decimal(v) for v in appliances.values()), Decimal("0"))

    if advance and enabled and elapsed > 0 and watts_dec > 0:
        energy_dec = watts_dec * to_decimal(elapsed) * to_decimal(speed) / Decimal("3600000")
        code = active_tariff(connection, meter_id, now)
        total_dec = (to_decimal(totals.get(code, 0.0)) + energy_dec).quantize(
            SIMULATOR_INTERNAL_PRECISION,
            rounding=ROUND_HALF_UP,
        )
        totals[code] = float(total_dec)

        latest = connection.execute(
            "SELECT value FROM readings WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 1",
            (meter_id, code),
        ).fetchone()
        value_to_store = total_dec.quantize(SIMULATOR_STORE_PRECISION, rounding=ROUND_DOWN)
        if latest is None or value_to_store - to_decimal(latest["value"]) >= SIMULATOR_WRITE_STEP:
            cursor = connection.execute(
                "INSERT INTO readings (meter_id, value, unit, source, created_at, tariff_code) "
                "VALUES (?, ?, ?, 'simulation', ?, ?)",
                (meter_id, float(value_to_store), meter["unit"], now.isoformat(), code),
            )
            last_reading_ids[code] = int(cursor.lastrowid)

    if advance:
        connection.execute(
            "UPDATE simulator_state SET last_tick = ?, totals = ?, last_reading_ids = ? WHERE meter_id = ?",
            (now.isoformat(), json.dumps(totals), json.dumps(last_reading_ids), meter_id),
        )
        response_last_tick = now.isoformat()
    else:
        response_last_tick = state["last_tick"] if state else None

    return {
        "meter_id": meter_id,
        "enabled": enabled,
        "speed": speed,
        "appliances": appliances,
        "total_watts": quantize_float(watts_dec, "0.1"),
        "totals": {code: round(val, 6) for code, val in totals.items()},
        "last_tick": response_last_tick,
        "source": "simulation",
    }


@app.get("/api/simulator/{meter_id}")
def get_simulator(meter_id: int):
    # Суворо read-only запит: не створює стан і не додає показники в базу даних.
    with db_session(readonly=True) as connection:
        return simulator_snapshot(connection, meter_id, advance=False)


@app.post("/api/simulator/{meter_id}/tick")
def tick_simulator(meter_id: int):
    with db_session(immediate=True) as connection:
        return simulator_snapshot(connection, meter_id, advance=True)


@app.put("/api/simulator/{meter_id}")
def configure_simulator(meter_id: int, config: SimulatorConfig):
    with db_session(immediate=True) as connection:
        simulator_snapshot(connection, meter_id, advance=True)
        connection.execute(
            "UPDATE simulator_state SET speed = ?, appliance_watts = ?, last_tick = ? WHERE meter_id = ?",
            (config.speed, json.dumps(config.appliances, ensure_ascii=False), now_local().isoformat(), meter_id),
        )
        return simulator_snapshot(connection, meter_id, advance=False)


@app.post("/api/simulator/{meter_id}/start")
def start_simulator(meter_id: int):
    with db_session(immediate=True) as connection:
        ensure_meter_exists(connection, meter_id)
        state = ensure_simulator_state(connection, meter_id)
        raw_totals = json.loads(state["totals"] or "{}")
        raw_last_ids = json.loads(state["last_reading_ids"] or "{}")
        synced_totals, synced_ids = sync_simulator_totals(connection, meter_id, raw_totals, raw_last_ids)
        connection.execute(
            "UPDATE simulator_state SET enabled = 1, totals = ?, last_reading_ids = ?, last_tick = ? "
            "WHERE meter_id = ?",
            (json.dumps(synced_totals), json.dumps(synced_ids), now_local().isoformat(), meter_id),
        )
        return simulator_snapshot(connection, meter_id, advance=False)


@app.post("/api/simulator/{meter_id}/stop")
def stop_simulator(meter_id: int):
    with db_session(immediate=True) as connection:
        snapshot = simulator_snapshot(connection, meter_id, advance=True)
        connection.execute("UPDATE simulator_state SET enabled = 0 WHERE meter_id = ?", (meter_id,))
        snapshot["enabled"] = False
        return snapshot


@app.post("/api/simulator/{meter_id}/reset")
def reset_simulator(meter_id: int):
    with db_session(immediate=True) as connection:
        ensure_meter_exists(connection, meter_id)
        ensure_simulator_state(connection, meter_id)
        # Видаляємо лише симульовані записи, не чіпаючи тестові або майбутні реальні показники.
        connection.execute("DELETE FROM readings WHERE meter_id = ? AND source = 'simulation'", (meter_id,))
        totals, last_reading_ids = sync_simulator_totals(connection, meter_id, {}, {})
        connection.execute(
            "UPDATE simulator_state SET enabled = 0, totals = ?, last_reading_ids = ?, last_tick = ? "
            "WHERE meter_id = ?",
            (json.dumps(totals), json.dumps(last_reading_ids), now_local().isoformat(), meter_id),
        )
        return simulator_snapshot(connection, meter_id, advance=False)


def build_tariff_summary(
    connection: sqlite3.Connection,
    meter_id: int,
    tariff: dict,
) -> tuple[dict, Decimal | None, Decimal | None]:
    rows = connection.execute(
        "SELECT value, unit, source, created_at FROM readings "
        "WHERE meter_id = ? AND tariff_code = ? ORDER BY id DESC LIMIT 2",
        (meter_id, tariff["code"]),
    ).fetchall()
    current = rows[0]["value"] if rows else None
    previous = rows[1]["value"] if len(rows) > 1 else None
    raw_consumption: Decimal | None = None
    raw_cost: Decimal | None = None
    consumption: float | None = None
    cost: float | None = None
    status = "waiting_for_readings"

    if current is not None and previous is not None:
        current_dec = to_decimal(current)
        previous_dec = to_decimal(previous)
        if current_dec >= previous_dec:
            raw_consumption = current_dec - previous_dec
            raw_cost = raw_consumption * to_decimal(tariff["rate"])
            consumption = quantize_float(raw_consumption, "0.001")
            cost = quantize_float(raw_cost, "0.01")
            status = "ok"
        else:
            status = "reset_detected"

    item = {
        **tariff,
        "current": current,
        "previous": previous,
        "consumption": consumption,
        "cost": cost,
        "status": status,
        "last_reading_at": rows[0]["created_at"] if rows else None,
    }
    return item, raw_consumption, raw_cost


@app.get("/api/summary")
def summary(meter_id: int = Query(default=1, ge=1)):
    with db_session(readonly=True) as connection:
        meter = meter_dict(connection, meter_id)
        if meter is None:
            raise HTTPException(404, "Лічильник не знайдено")

        tariff_summaries = []
        total_cost_dec = Decimal("0")
        total_consumption_dec = Decimal("0")
        latest_values_dec: list[Decimal] = []

        for tariff in meter["tariffs"]:
            item, raw_consumption, raw_cost = build_tariff_summary(connection, meter_id, tariff)
            if item["current"] is not None and item["status"] != "reset_detected":
                latest_values_dec.append(to_decimal(item["current"]))
            if item["status"] == "ok" and raw_consumption is not None and raw_cost is not None:
                total_consumption_dec += raw_consumption
                total_cost_dec += raw_cost
            tariff_summaries.append(item)

        # Архівні або раніше відв'язані тарифи, за якими збереглася історія показників.
        active_codes = {item["code"] for item in meter["tariffs"]}
        inactive_tariffs = {
            item["code"]: item
            for item in tariff_rows(connection, meter_id, active_only=False)
            if item["code"] not in active_codes
        }
        reading_codes = [
            row["tariff_code"]
            for row in connection.execute(
                "SELECT DISTINCT tariff_code FROM readings WHERE meter_id = ? ORDER BY tariff_code",
                (meter_id,),
            ).fetchall()
            if row["tariff_code"] not in active_codes
        ]
        archived_tariffs = []
        for code in reading_codes:
            archived_info = inactive_tariffs.get(
                code,
                {
                    "code": code,
                    "name": f"Архівний тариф ({code})",
                    "rate": 0.0,
                    "time_from": None,
                    "time_to": None,
                    "sort_order": 999,
                    "is_active": False,
                },
            )
            item, _rc, _rcost = build_tariff_summary(connection, meter_id, archived_info)
            archived_tariffs.append(item)

        populated = [item for item in tariff_summaries if item["current"] is not None]
        has_calculable_period = any(item["status"] == "ok" for item in tariff_summaries)
        has_anomalies = any(item["status"] == "reset_detected" for item in tariff_summaries)

        if not populated and archived_tariffs:
            message = "Немає показників за активними тарифами (є архівні дані)"
        elif not populated:
            message = "Очікуємо перші показники"
        elif has_anomalies:
            message = "Виявлено зменшення показника — перевірте дані (аномальні зони не включено в суму)"
        else:
            message = None

        return {
            "meter": {key: meter[key] for key in ("id", "name", "service_type", "unit", "tariff_mode")},
            "tariffs": tariff_summaries,
            "archived_tariffs": archived_tariffs,
            "current_total": quantize_float(sum(latest_values_dec, Decimal("0")), "0.001") if latest_values_dec else None,
            "consumption": quantize_float(total_consumption_dec, "0.001") if has_calculable_period else None,
            "cost": quantize_float(total_cost_dec, "0.01") if has_calculable_period else None,
            "has_anomalies": has_anomalies,
            "message": message,
        }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)