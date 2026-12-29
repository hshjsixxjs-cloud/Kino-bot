import os
import asyncpg
from dotenv import load_dotenv

load_dotenv()

_pool: asyncpg.Pool | None = None


def _normalize_dsn(dsn: str) -> str:
    dsn = dsn.strip()
    if "sslmode=" not in dsn:
        sep = "&" if "?" in dsn else "?"
        dsn = f"{dsn}{sep}sslmode=require"
    return dsn


async def init_db() -> None:
    global _pool
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_url:
        raise RuntimeError("DATABASE_URL sozlanmagan")

    _pool = await asyncpg.create_pool(dsn=_normalize_dsn(raw_url), min_size=1, max_size=5)
    async with _pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                full_name TEXT NOT NULL DEFAULT '',
                username TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS created_bots (
                id SERIAL PRIMARY KEY,
                owner_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                bot_id BIGINT NOT NULL UNIQUE,
                bot_username TEXT NOT NULL,
                bot_token TEXT NOT NULL UNIQUE,
                bot_admin_id BIGINT NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS movies (
                id SERIAL PRIMARY KEY,
                bot_id BIGINT NOT NULL REFERENCES created_bots(bot_id) ON DELETE CASCADE,
                code TEXT NOT NULL,
                file_id TEXT NOT NULL,
                caption TEXT NOT NULL DEFAULT '',
                UNIQUE(bot_id, code)
            );
        """)


async def close_db() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def _get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Baza hali ishga tushirilmagan")
    return _pool


async def add_user(user_id: int, full_name: str, username: str | None) -> None:
    pool = _get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO users (user_id, full_name, username)
            VALUES ($1, $2, $3)
            ON CONFLICT (user_id) DO UPDATE
            SET full_name = EXCLUDED.full_name,
                username = EXCLUDED.username
        """, user_id, full_name or "", username)


async def add_bot(
    owner_id: int,
    bot_id: int,
    bot_username: str,
    bot_token: str,
    bot_admin_id: int,
) -> None:
    pool = _get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO created_bots (owner_id, bot_id, bot_username, bot_token, bot_admin_id)
            VALUES ($1, $2, $3, $4, $5)
        """, owner_id, bot_id, bot_username, bot_token, bot_admin_id)


async def get_user_bots(owner_id: int):
    pool = _get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT * FROM created_bots WHERE owner_id = $1 AND is_active = TRUE ORDER BY created_at DESC",
            owner_id,
        )


async def get_all_bots():
    pool = _get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch("""
            SELECT cb.*, u.full_name, u.username
            FROM created_bots cb
            LEFT JOIN users u ON cb.owner_id = u.user_id
            WHERE cb.is_active = TRUE
            ORDER BY cb.created_at DESC
        """)


async def get_bot_by_id(bot_id: int):
    pool = _get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM created_bots WHERE bot_id = $1 AND is_active = TRUE",
            bot_id,
        )


async def delete_bot_from_db(bot_id: int) -> None:
    pool = _get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM created_bots WHERE bot_id = $1", bot_id)


async def add_movie(bot_id: int, code: str, file_id: str, caption: str) -> None:
    pool = _get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO movies (bot_id, code, file_id, caption)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (bot_id, code) DO UPDATE
            SET file_id = EXCLUDED.file_id,
                caption = EXCLUDED.caption
        """, bot_id, code, file_id, caption or "")


async def get_movie(bot_id: int, code: str):
    pool = _get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM movies WHERE bot_id = $1 AND code = $2",
            bot_id,
            code,
        )
