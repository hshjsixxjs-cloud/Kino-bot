import asyncio
import logging
import os
from typing import Any, Dict, Optional, Tuple

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup
from aiohttp import web

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("kino-constructor")

# --- Environment Variables ---
PORT = int((os.getenv("PORT") or "10000").strip())
WEBHOOK_HOST = (os.getenv("WEBHOOK_HOST") or "").strip().rstrip("/")
MASTER_BOT_TOKEN = (os.getenv("MASTER_BOT_TOKEN") or "").strip()
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()

raw_super_admin = (os.getenv("SUPER_ADMIN_ID") or "0").strip()
try:
    SUPER_ADMIN_ID = int(raw_super_admin) if raw_super_admin else 0
except ValueError:
    SUPER_ADMIN_ID = 0

MASTER_WEBHOOK_PATH = "/webhook/master"
CHILD_WEBHOOK_PREFIX = "/webhook/child/"

# --- FSM States ---
class AddMovieState(StatesGroup):
    waiting_for_video = State()
    waiting_for_code = State()
    waiting_for_title = State()


class CreateBotState(StatesGroup):
    waiting_for_token = State()


# --- Keyboards ---
def master_menu_kb(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="➕ Kino bot yaratish"), KeyboardButton(text="🤖 Botlarim")],
    ]
    if SUPER_ADMIN_ID and user_id == SUPER_ADMIN_ID:
        rows.append([KeyboardButton(text="👑 Super Admin")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def super_admin_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📊 Statistika"), KeyboardButton(text="⬅️ Asosiy menyu")],
        ],
        resize_keyboard=True,
    )


def child_admin_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="➕ Kino qo'shish")]],
        resize_keyboard=True,
    )


# --- Globals ---
master_bot: Optional[Bot] = None
master_dp = Dispatcher(storage=MemoryStorage())
child_router = Router()
child_bots: Dict[int, Tuple[Bot, Dispatcher, int]] = {}
db_pool: Optional[asyncpg.Pool] = None


# --- Database Helpers ---
async def init_db_pool() -> Optional[asyncpg.Pool]:
    if not DATABASE_URL:
        logger.warning("DATABASE_URL kiritilmagan — baza ulanmasdan davom etiladi.")
        return None

    dsn = DATABASE_URL
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]

    ssl_arg = "require" if "sslmode=" not in dsn and "neon.tech" in dsn else None
    try:
        pool = await asyncpg.create_pool(
            dsn=dsn,
            min_size=1,
            max_size=5,
            ssl=ssl_arg,
            command_timeout=30,
        )
        async with pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS constructor_users (
                    user_id BIGINT PRIMARY KEY,
                    username TEXT DEFAULT '',
                    full_name TEXT DEFAULT '',
                    created_at TIMESTAMPTZ DEFAULT NOW()
                );
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bots (
                    bot_id BIGINT PRIMARY KEY,
                    bot_token TEXT NOT NULL,
                    bot_username TEXT DEFAULT '',
                    bot_admin_id BIGINT NOT NULL,
                    is_active BOOLEAN DEFAULT TRUE,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                );
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS movies (
                    id SERIAL PRIMARY KEY,
                    bot_id BIGINT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
                    code TEXT NOT NULL,
                    title TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    caption TEXT DEFAULT '',
                    downloads INTEGER DEFAULT 0,
                    UNIQUE (bot_id, code)
                );
                """
            )
        logger.info("PostgreSQL pool ulandi va jadvallar tayyor.")
        return pool
    except Exception as exc:
        logger.exception("PostgreSQL ulanishida xato: %s", exc)
        return None


async def get_bot_by_id(bot_id: int) -> Optional[Dict[str, Any]]:
    if not db_pool:
        return None
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT bot_id, bot_token, bot_username, bot_admin_id, is_active FROM bots WHERE bot_id = $1",
            bot_id,
        )
        return dict(row) if row else None


# --- Master Bot Handlers ---
@master_dp.message(CommandStart())
async def m_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not u:
        return

    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO constructor_users (user_id, username, full_name)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (user_id) DO UPDATE
                    SET username = EXCLUDED.username,
                        full_name = EXCLUDED.full_name
                    """,
                    u.id,
                    u.username or "",
                    u.full_name or "",
                )
        except Exception as exc:
            logger.exception("constructor_users yozishda xato: %s", exc)

    await message.answer(
        "Assalomu alaykum! Kino bot konstruktoriga xush kelibsiz.\nBo'limni tanlang:",
        reply_markup=master_menu_kb(u.id),
    )


@master_dp.message(F.text == "⬅️ Asosiy menyu")
async def m_back_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    if message.from_user:
        await message.answer("Asosiy menyu:", reply_markup=master_menu_kb(message.from_user.id))


@master_dp.message(Command("admin"))
@master_dp.message(F.text == "👑 Super Admin")
async def m_super_admin(message: Message) -> None:
    u = message.from_user
    if not u or not SUPER_ADMIN_ID or u.id != SUPER_ADMIN_ID:
        await message.answer("❌ Siz Super Admin emassiz.")
        return

    users_cnt = 0
    bots_cnt = 0
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                users_cnt = await conn.fetchval("SELECT COUNT(*) FROM constructor_users") or 0
                bots_cnt = (
                    await conn.fetchval("SELECT COUNT(*) FROM bots WHERE is_active = TRUE") or 0
                )
        except Exception as exc:
            logger.exception("Super Admin statistikasida xato: %s", exc)

    await message.answer(
        f"👑 <b>Super Admin panel</b>\n"
        f"👤 Konstruktor foydalanuvchilari: <b>{users_cnt}</b>\n"
        f"🤖 Faol kino botlar: <b>{bots_cnt}</b>",
        reply_markup=super_admin_kb(),
    )


@master_dp.message(F.text == "📊 Statistika")
async def m_stats(message: Message) -> None:
    await m_super_admin(message)


@master_dp.message(F.text == "➕ Kino bot yaratish")
async def m_create_bot_start(message: Message, state: FSMContext) -> None:
    await state.set_state(CreateBotState.waiting_for_token)
    await message.answer(
        "Yangi kino bot uchun <b>@BotFather</b> dan olingan tokenni yuboring:"
    )


@master_dp.message(CreateBotState.waiting_for_token)
async def m_create_bot_finish(message: Message, state: FSMContext) -> None:
    u = message.from_user
    token = (message.text or "").strip()
    if not u or ":" not in token:
        await message.answer("❌ Noto'g'ri token. Qaytadan yuboring:")
        return

    temp_bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        me = await temp_bot.get_me()
        bot_id = me.id
        username = me.username or ""

        if db_pool:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO bots (bot_id, bot_token, bot_username, bot_admin_id, is_active)
                    VALUES ($1, $2, $3, $4, TRUE)
                    ON CONFLICT (bot_id) DO UPDATE
                    SET bot_token = EXCLUDED.bot_token,
                        bot_username = EXCLUDED.bot_username,
                        bot_admin_id = EXCLUDED.bot_admin_id,
                        is_active = TRUE
                    """,
                    bot_id,
                    token,
                    username,
                    u.id,
                )

        await register_child_bot(
            bot_id=bot_id,
            token=token,
            admin_id=u.id,
            bot_username=username,
            set_webhook=bool(WEBHOOK_HOST),
        )
        await state.clear()
        await message.answer(
            f"✅ <b>@{username}</b> kino boti ulandi!",
            reply_markup=master_menu_kb(u.id),
        )
    except Exception as exc:
        logger.exception("Child bot ulashda xato: %s", exc)
        await message.answer("❌ Token tekshirishda xato yuz berdi. Tokenni tekshirib qaytadan yuboring.")
    finally:
        await temp_bot.session.close()


@master_dp.message(F.text == "🤖 Botlarim")
async def m_my_bots(message: Message) -> None:
    u = message.from_user
    if not u:
        return
    if not db_pool:
        await message.answer("⚠️ Baza ulanmagan.")
        return

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT bot_id, bot_username, is_active FROM bots WHERE bot_admin_id = $1 ORDER BY created_at DESC",
            u.id,
        )
    if not rows:
        await message.answer("Sizda hali kino botlar yo'q.")
        return

    text = "🤖 <b>Sizning botlaringiz:</b>\n" + "\n".join(
        f"• @{r['bot_username']} ({'faol' if r['is_active'] else 'nofaol'})" for r in rows
    )
    await message.answer(text)


# --- Child Bot Handlers ---
@child_router.message(CommandStart())
async def child_start(message: Message, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not u:
        return

    bot_info = await get_bot_by_id(bot.id)
    if not bot_info or not bot_info.get("is_active"):
        await message.answer("Bu bot o'chirilgan yoki faol emas.")
        return

    kb = child_admin_kb() if u.id == bot_info["bot_admin_id"] else None
    await message.answer(
        "🎬 <b>Kino botga xush kelibsiz!</b>\nKino ko'rish uchun kodini yuboring:",
        reply_markup=kb,
    )


@child_router.message(F.text == "➕ Kino qo'shish")
async def child_add_movie_start(message: Message, bot: Bot, state: FSMContext) -> None:
    u = message.from_user
    if not u:
        return
    bot_info = await get_bot_by_id(bot.id)
    if not bot_info or u.id != bot_info["bot_admin_id"]:
        await message.answer("❌ Bu bo'lim faqat bot admini uchun.")
        return

    await state.set_state(AddMovieState.waiting_for_video)
    await message.answer("Kino videosini yuboring:")


@child_router.message(AddMovieState.waiting_for_video, F.video)
async def child_receive_video(message: Message, state: FSMContext) -> None:
    video = message.video
    if not video:
        return
    await state.update_data(file_id=video.file_id, caption=message.caption or "")
    await state.set_state(AddMovieState.waiting_for_code)
    await message.answer("Endi kino kodini yuboring (masalan: <code>101</code>):")


@child_router.message(AddMovieState.waiting_for_video)
async def child_receive_video_invalid(message: Message) -> None:
    await message.answer("❌ Iltimos, video fayl yuboring.")


@child_router.message(AddMovieState.waiting_for_code)
async def child_receive_code(message: Message, state: FSMContext) -> None:
    code = (message.text or "").strip()
    if not code:
        await message.answer("❌ Kod bo'sh bo'lmasin. Qaytadan yuboring:")
        return
    await state.update_data(code=code)
    await state.set_state(AddMovieState.waiting_for_title)
    await message.answer("Kino nomini yuboring:")


@child_router.message(AddMovieState.waiting_for_title)
async def child_receive_title(message: Message, bot: Bot, state: FSMContext) -> None:
    title = (message.text or "").strip()
    if not title:
        await message.answer("❌ Nom bo'sh bo'lmasin. Qaytadan yuboring:")
        return

    data = await state.get_data()
    code = data["code"]
    file_id = data["file_id"]
    caption = data.get("caption", "")

    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO movies (bot_id, code, title, file_id, caption)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (bot_id, code) DO UPDATE
                SET title = EXCLUDED.title,
                    file_id = EXCLUDED.file_id,
                    caption = EXCLUDED.caption
                """,
                bot.id,
                code,
                title,
                file_id,
                caption,
            )

    await state.clear()
    await message.answer(f"✅ Kino saqlandi!\n🎬 <b>{title}</b>\n🔑 Kod: <code>{code}</code>")


@child_router.message(F.text)
async def child_search_movie(message: Message, bot: Bot) -> None:
    code = (message.text or "").strip()
    if not code or not db_pool:
        return

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE movies
            SET downloads = downloads + 1
            WHERE bot_id = $1 AND code = $2
            RETURNING title, file_id, downloads
            """,
            bot.id,
            code,
        )

    if not row:
        await message.answer("❌ Bunday kodli kino topilmadi.")
        return

    caption = (
        f"🎬 <b>{row['title']}</b>\n"
        f"🔑 Kod: <code>{code}</code>\n"
        f"📥 Yuklash: {row['downloads']}"
    )
    await message.answer_video(video=row["file_id"], caption=caption)


# --- Webhook & Registration ---
async def register_child_bot(
    bot_id: int,
    token: str,
    admin_id: int,
    bot_username: str = "",
    set_webhook: bool = False,
) -> None:
    old = child_bots.get(bot_id)
    if old:
        await old[0].session.close()

    c_bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    c_dp = Dispatcher(storage=MemoryStorage())
    c_dp.include_router(child_router)
    child_bots[bot_id] = (c_bot, c_dp, admin_id)

    if set_webhook and WEBHOOK_HOST:
        url = f"{WEBHOOK_HOST}{CHILD_WEBHOOK_PREFIX}{bot_id}"
        await c_bot.set_webhook(url)
        logger.info("Child webhook o'rnatildi: @%s -> %s", bot_username, url)


async def handle_master_webhook(request: web.Request) -> web.Response:
    if not master_bot:
        return web.Response(status=503, text="master bot not ready")
    data = await request.json()
    await master_dp.feed_raw_update(master_bot, data)
    return web.Response(text="ok")


async def handle_child_webhook(request: web.Request) -> web.Response:
    raw_id = request.match_info.get("bot_id", "")
    try:
        bot_id = int(raw_id)
    except ValueError:
        return web.Response(status=400, text="invalid bot_id")

    entry = child_bots.get(bot_id)
    if not entry:
        return web.Response(status=404, text="child bot not found")

    c_bot, c_dp, _ = entry
    data = await request.json()
    await c_dp.feed_raw_update(c_bot, data)
    return web.Response(text="ok")


async def healthcheck(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def on_startup(app: web.Application) -> None:
    global master_bot, db_pool

    if not MASTER_BOT_TOKEN:
        raise RuntimeError("MASTER_BOT_TOKEN kiritilmagan!")

    master_bot = Bot(
        token=MASTER_BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    db_pool = await init_db_pool()

    if WEBHOOK_HOST:
        master_url = f"{WEBHOOK_HOST}{MASTER_WEBHOOK_PATH}"
        await master_bot.set_webhook(master_url)
        logger.info("Master webhook o'rnatildi: %s", master_url)
    else:
        logger.warning("WEBHOOK_HOST kiritilmagan — webhook o'rnatilmadi.")

    if db_pool:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT bot_id, bot_token, bot_username, bot_admin_id FROM bots WHERE is_active = TRUE"
            )
        for r in rows:
            try:
                await register_child_bot(
                    bot_id=r["bot_id"],
                    token=r["bot_token"],
                    admin_id=r["bot_admin_id"],
                    bot_username=r["bot_username"] or "",
                    set_webhook=bool(WEBHOOK_HOST),
                )
            except Exception as exc:
                logger.exception("Child bot %s ni tiklashda xato: %s", r["bot_id"], exc)


async def on_shutdown(app: web.Application) -> None:
    for bot_id, (c_bot, _, _) in list(child_bots.items()):
        try:
            await c_bot.session.close()
        except Exception:
            pass
    child_bots.clear()

    if master_bot:
        await master_bot.session.close()

    if db_pool:
        await db_pool.close()


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", healthcheck)
    app.router.add_get("/health", healthcheck)
    app.router.add_post(MASTER_WEBHOOK_PATH, handle_master_webhook)
    app.router.add_post(f"{CHILD_WEBHOOK_PREFIX}{{bot_id}}", handle_child_webhook)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
