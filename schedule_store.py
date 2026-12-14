
import ctypes
import sqlite3
import sys
import time

from contextlib import contextmanager
from pathlib import Path
from ctypes import wintypes


DB_FILE = Path(__file__).resolve().parent / "schedule.sqlite3"
ALLIANCES = (
    "Battle Frenzy",
    "Second Best",
    "Lost Tribe",
)


# --------------------------------------------------
# Windows DPAPI encryption
# --------------------------------------------------

class DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _make_blob(data):
    buffer = ctypes.create_string_buffer(data)

    blob = DATA_BLOB(
        len(data),
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))
    )

    return blob, buffer


def _dpapi(data, decrypt=False):
    if sys.platform != "win32":
        raise OSError("DPAPI is only available on Windows")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB)
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB)
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL

    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    input_blob, input_buffer = _make_blob(data)
    output_blob = DATA_BLOB()

    if decrypt:
        success = crypt32.CryptUnprotectData(
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            1,
            ctypes.byref(output_blob)
        )
    else:
        success = crypt32.CryptProtectData(
            ctypes.byref(input_blob),
            "RoK Bandit Bot schedule password",
            None,
            None,
            None,
            1,
            ctypes.byref(output_blob)
        )

    if not success:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        return ctypes.string_at(
            output_blob.pbData,
            output_blob.cbData
        )
    finally:
        kernel32.LocalFree(
            ctypes.cast(output_blob.pbData, ctypes.c_void_p)
        )


def encrypt_password(password):
    return _dpapi(password.encode("utf-8"))


def decrypt_password(encrypted):
    return _dpapi(encrypted, decrypt=True).decode("utf-8")


# --------------------------------------------------
# Database
# --------------------------------------------------

@contextmanager
def get_connection():
    connection = sqlite3.connect(DB_FILE, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def init_db():
    with get_connection() as db:
        table = db.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'schedule'
        """).fetchone()

        if table:
            columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(schedule)")
            }

            if "alliance" not in columns:
                db.execute("DROP TABLE schedule")

        db.execute("""
            CREATE TABLE IF NOT EXISTS schedule (
                alliance TEXT PRIMARY KEY
                    CHECK (alliance IN (
                        'Battle Frenzy',
                        'Second Best',
                        'Lost Tribe'
                    )),
                region TEXT NOT NULL,
                email TEXT NOT NULL,
                password BLOB NOT NULL,
                channel_id INTEGER NOT NULL,
                configured_channel_id INTEGER,
                interval_seconds INTEGER NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                next_run_at REAL,
                last_run_at REAL,
                last_status TEXT,
                last_error TEXT
            )
        """)


# --------------------------------------------------
# Interval handling
# --------------------------------------------------

def parse_interval(value):
    value = value.strip().lower()

    if not value:
        raise ValueError("Interval cannot be empty")

    units = {
        "m": 60,
        "h": 3600,
        "d": 86400
    }

    if value[-1] not in units:
        raise ValueError("Use an interval such as 30m, 6h or 1d")

    try:
        amount = int(value[:-1])
    except ValueError:
        raise ValueError("Invalid interval")

    if amount <= 0:
        raise ValueError("Interval must be greater than zero")

    seconds = amount * units[value[-1]]

    if seconds < 60:
        raise ValueError("Minimum interval is 1 minute")

    if seconds > 30 * 86400:
        raise ValueError("Maximum interval is 30 days")

    return seconds


def format_interval(seconds):
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"

    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"

    if seconds % 60 == 0:
        return f"{seconds // 60}m"

    return f"{seconds}s"


# --------------------------------------------------
# Configuration management
# --------------------------------------------------

def replace_config(
    alliance,
    region,
    email,
    password,
    channel_id,
    configured_channel_id,
    interval_seconds
):
    if alliance not in ALLIANCES:
        raise ValueError("Alliance must be one of: " + ", ".join(ALLIANCES))

    encrypted_password = encrypt_password(password)
    next_run = time.time() + interval_seconds

    with get_connection() as db:
        db.execute("""
            INSERT INTO schedule (
                alliance,
                region,
                email,
                password,
                channel_id,
                configured_channel_id,
                interval_seconds,
                enabled,
                next_run_at,
                last_run_at,
                last_status,
                last_error
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, NULL, NULL, NULL)

            ON CONFLICT(alliance) DO UPDATE SET
                region = excluded.region,
                email = excluded.email,
                password = excluded.password,
                channel_id = excluded.channel_id,
                configured_channel_id = excluded.configured_channel_id,
                interval_seconds = excluded.interval_seconds,
                enabled = 1,
                next_run_at = excluded.next_run_at,
                last_run_at = NULL,
                last_status = NULL,
                last_error = NULL
        """, (
            alliance,
            region,
            email,
            encrypted_password,
            channel_id,
            configured_channel_id,
            interval_seconds,
            next_run
        ))


def get_config(alliance):
    with get_connection() as db:
        row = db.execute(
            "SELECT * FROM schedule WHERE alliance = ?",
            (alliance,)
        ).fetchone()

    if row is None:
        return None

    config = dict(row)
    config["password"] = decrypt_password(config["password"])

    return config


def get_status(alliance):
    with get_connection() as db:
        row = db.execute(
            "SELECT * FROM schedule WHERE alliance = ?",
            (alliance,)
        ).fetchone()

    return dict(row) if row else None


def get_statuses():
    with get_connection() as db:
        rows = db.execute(
            "SELECT * FROM schedule ORDER BY alliance"
        ).fetchall()

    return [dict(row) for row in rows]


# --------------------------------------------------
# Enable / disable
# --------------------------------------------------

def enable_schedule(alliance):
    now = time.time()

    with get_connection() as db:
        row = db.execute("""
            SELECT interval_seconds, enabled, next_run_at
            FROM schedule
            WHERE alliance = ?
        """, (alliance,)).fetchone()

        if row is None:
            return False

        if row["enabled"] and row["next_run_at"]:
            return True

        db.execute("""
            UPDATE schedule
            SET enabled = 1,
                next_run_at = ?
            WHERE alliance = ?
        """, (now + row["interval_seconds"], alliance))

    return True


def disable_schedule(alliance):
    with get_connection() as db:
        row = db.execute(
            "SELECT alliance FROM schedule WHERE alliance = ?",
            (alliance,)
        ).fetchone()

        if row is None:
            return False

        db.execute("""
            UPDATE schedule
            SET enabled = 0,
                next_run_at = NULL
            WHERE alliance = ?
        """, (alliance,))

    return True


# --------------------------------------------------
# Run tracking
# --------------------------------------------------

def record_run(alliance, status, error=None, advance_next_run=True):
    now = time.time()

    with get_connection() as db:
        row = db.execute("""
            SELECT interval_seconds, enabled
            FROM schedule
            WHERE alliance = ?
        """, (alliance,)).fetchone()

        if row is None:
            return

        next_run = (
            now + row["interval_seconds"]
            if row["enabled"]
            else None
        )

        db.execute("""
            UPDATE schedule
            SET last_run_at = ?,
                last_status = ?,
                last_error = ?,
                next_run_at = CASE
                    WHEN ? THEN ?
                    ELSE next_run_at
                END
            WHERE alliance = ?
        """, (
            now,
            status,
            str(error)[:1000] if error else None,
            advance_next_run,
            next_run,
            alliance
        ))
