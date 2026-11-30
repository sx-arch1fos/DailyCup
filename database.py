from datetime import datetime, timedelta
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
                last_drink TEXT DEFAULT '',
                stamps_count INTEGER DEFAULT 0,
                total_coffees INTEGER DEFAULT 0,
                last_visit_at TEXT,
                is_inactive_notified INTEGER DEFAULT 0
            )
        """)

        # Безопасная миграция: добавляем колонку last_drink в уже существующую базу
        async with db.execute("PRAGMA table_info(users)") as cursor:
            columns = [row[1] for row in await cursor.fetchall()]
        if "last_drink" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN last_drink TEXT DEFAULT ''")

        await db.commit()


async def get_user(telegram_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE telegram_id = ?",
            (telegram_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_user_by_card_id(card_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE id = ?",
            (card_id,),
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


async def update_preferences(telegram_id: int, preferences: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET preferences = ? WHERE telegram_id = ?",
            (preferences, telegram_id),
        )
        await db.commit()


async def update_last_drink(telegram_id: int, drink: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET last_drink = ? WHERE telegram_id = ?",
            (drink, telegram_id),
        )
        await db.commit()


async def process_coffee_stamp(telegram_id: int) -> dict | None:
    now = datetime.now().isoformat()
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT stamps_count, total_coffees FROM users WHERE telegram_id = ?",
            (telegram_id,),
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


async def get_inactive_users(days: int = 14) -> list[dict]:
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT telegram_id, name, stamps_count
            FROM users
            WHERE last_visit_at IS NOT NULL
              AND last_visit_at < ?
              AND is_inactive_notified = 0
        """, (cutoff,)) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]


async def mark_inactive_notified(telegram_id: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET is_inactive_notified = 1 WHERE telegram_id = ?",
            (telegram_id,),
        )
        await db.commit()


async def get_all_user_ids() -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT telegram_id FROM users") as cursor:
            rows = await cursor.fetchall()
            return [row[0] for row in rows]


async def get_stats() -> dict:
    week_ago = (datetime.now() - timedelta(days=7)).isoformat()
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT COUNT(*) FROM users") as c:
            total_users = (await c.fetchone())[0]
        async with db.execute("SELECT COALESCE(SUM(total_coffees), 0) FROM users") as c:
            total_coffees = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM users WHERE stamps_count >= 5") as c:
            ready_for_free = (await c.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM users WHERE last_visit_at >= ?", (week_ago,)
        ) as c:
            active_7d = (await c.fetchone())[0]

        return {
            "total_users": total_users,
            "total_coffees": total_coffees,
            "ready_for_free": ready_for_free,
            "active_7d": active_7d,
        }