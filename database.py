import asyncpg


async def create_pool(database_url: str) -> asyncpg.Pool:
    return await asyncpg.create_pool(dsn=database_url, min_size=1, max_size=10)


async def init_db(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS constructor_users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS bots (
                id SERIAL PRIMARY KEY,
                owner_id BIGINT NOT NULL,
                admin_id BIGINT NOT NULL,
                bot_id BIGINT UNIQUE NOT NULL,
                bot_username TEXT NOT NULL,
                bot_token TEXT NOT NULL,
                is_active BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMPTZ DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS bot_users (
                bot_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                PRIMARY KEY (bot_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS bot_channels (
                id SERIAL PRIMARY KEY,
                bot_id BIGINT NOT NULL,
                channel_id TEXT NOT NULL,
                title TEXT NOT NULL,
                invite_link TEXT NOT NULL DEFAULT '',
                UNIQUE (bot_id, channel_id)
            );

            ALTER TABLE bot_channels ADD COLUMN IF NOT EXISTS invite_link TEXT NOT NULL DEFAULT '';

            CREATE TABLE IF NOT EXISTS movies (
                id SERIAL PRIMARY KEY,
                bot_id BIGINT NOT NULL,
                code TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT 'Kino',
                file_id TEXT NOT NULL,
                downloads INTEGER NOT NULL DEFAULT 0,
                UNIQUE (bot_id, code)
            );

            ALTER TABLE movies ADD COLUMN IF NOT EXISTS title TEXT NOT NULL DEFAULT 'Kino';
            ALTER TABLE movies ADD COLUMN IF NOT EXISTS downloads INTEGER NOT NULL DEFAULT 0;
            """
        )
