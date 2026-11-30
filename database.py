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