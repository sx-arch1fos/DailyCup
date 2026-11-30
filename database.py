from datetime import datetime
import aiosqlite

DB_NAME = "coffee_shop.db"


async def init_db() -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER UNIQUE NOT NULL,
                name TEXT NOT NULL,
                preferences TEXT DEFAULT '',
                stamps_count INTEGER DEFAULT 0,
                total_coffees INTEGER DEFAULT 0,
                last_visit_at TEXT,
                is_inactive_notified INTEGER DEFAULT 0
            )
        """)
        await db.commit()


async def get_user(telegram_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE telegram_id = ?",
            (telegram_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def upsert_user(telegram_id: int, name: str, preferences: str = "") -> None:
    now = datetime.now().isoformat()
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            INSERT INTO users (telegram_id, name, preferences, last_visit_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                name = excluded.name,
                preferences = excluded.preferences
        """, (telegram_id, name, preferences, now))
        await db.commit()


async def process_coffee_stamp(telegram_id: int) -> dict | None:
    now = datetime.now().isoformat()
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT stamps_count, total_coffees FROM users WHERE telegram_id = ?",
            (telegram_id,)
        ) as cursor:
            user = await cursor.fetchone()
            if not user:
                return None

        current_stamps = user["stamps_count"]
        if current_stamps >= 5:
            new_stamps = 0
            was_free = True
        else:
            new_stamps = current_stamps + 1
            was_free = False

        new_total = user["total_coffees"] + 1

        await db.execute("""
            UPDATE users
            SET stamps_count = ?,
                total_coffees = ?,
                last_visit_at = ?,
                is_inactive_notified = 0
            WHERE telegram_id = ?
        """, (new_stamps, new_total, now, telegram_id))
        await db.commit()

        return {
            "new_stamps": new_stamps,
            "was_free": was_free,
            "total_coffees": new_total,
        }