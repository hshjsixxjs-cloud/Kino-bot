import asyncio
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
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
class CreateBotState(StatesGroup):
    waiting_for_token = State()
    waiting_for_admin_id = State()


class AddMovieState(StatesGroup):
    waiting_for_title = State()
    waiting_for_code = State()
    waiting_for_file = State()


class DeleteMovieState(StatesGroup):
    waiting_for_code = State()


class AddChannelState(StatesGroup):
    waiting_for_link = State()


class DeleteChannelState(StatesGroup):
    waiting_for_link = State()


class BroadcastState(StatesGroup):
    waiting_for_message = State()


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
            [KeyboardButton(text="📊 Statistika"), KeyboardButton(text="🤖 Botlar ro'yxati")],
            [KeyboardButton(text="⬅️ Asosiy menyu")],
        ],
        resize_keyboard=True,
    )


def child_admin_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🎬 Kino qo'shish"), KeyboardButton(text="🗑 Kino o'chirish")],
            [KeyboardButton(text="📢 Kanal qo'shish"), KeyboardButton(text="❌ Kanal o'chirish")],
            [KeyboardButton(text="📊 Statistika"), KeyboardButton(text="✉️ Xabar yuborish")],
            [KeyboardButton(text="📜 Kanallar ro'yxati")],
        ],
        resize_keyboard=True,
    )


def bot_toggle_kb(bot_id: int, is_active: bool) -> InlineKeyboardMarkup:
    if is_active:
        btn = InlineKeyboardButton(text="🚫 O'chirish", callback_data=f"toggle_bot:{bot_id}:off")
    else:
        btn = InlineKeyboardButton(text="✅ Yoqish", callback_data=f"toggle_bot:{bot_id}:on")
    return InlineKeyboardMarkup(inline_keyboard=[[btn]])


# --- Globals ---
master_bot: Optional[Bot] = None
master_dp = Dispatcher(storage=MemoryStorage())
child_router = Router()
child_bots: Dict[int, Tuple[Bot, Dispatcher, int]] = {}
db_pool: Optional[asyncpg.Pool] = None


def is_super_admin(user_id: Optional[int]) -> bool:
    return bool(user_id and SUPER_ADMIN_ID and user_id == SUPER_ADMIN_ID)


def parse_channel_link(raw: str) -> Tuple[str, str]:
    """
    Qabul qiladi: https://t.me/channel, t.me/channel, @channel
    Qaytaradi: (chat_ref_for_api, normalized_url)
    """
    s = raw.strip()
    if s.startswith("@"):
        uname = s[1:].strip()
        return f"@{uname}", f"https://t.me/{uname}"
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]+)/?$", s)
    if m:
        uname = m.group(1)
        return f"@{uname}", f"https://t.me/{uname}"
    raise ValueError("Faqat ochiq kanal silkasi (@username yoki https://t.me/username) kiriting.")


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
                    created_by_id BIGINT,
                    is_active BOOLEAN DEFAULT TRUE,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                );
                """
            )
            await conn.execute("ALTER TABLE bots ADD COLUMN IF NOT EXISTS created_by_id BIGINT;")
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_users (
                    bot_id BIGINT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (bot_id, user_id)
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
                    media_type TEXT DEFAULT 'video',
                    caption TEXT DEFAULT '',
                    downloads INTEGER DEFAULT 0,
                    UNIQUE (bot_id, code)
                );
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channels (
                    id SERIAL PRIMARY KEY,
                    bot_id BIGINT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
                    chat_ref TEXT NOT NULL,
                    url TEXT NOT NULL,
                    UNIQUE (bot_id, url)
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


async def get_bot_channels(bot_id: int) -> List[Dict[str, Any]]:
    if not db_pool:
        return []
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, chat_ref, url FROM channels WHERE bot_id = $1 ORDER BY id ASC",
            bot_id,
        )
        return [dict(r) for r in rows]


async def check_user_subscribed(bot: Bot, bot_id: int, user_id: int) -> Tuple[bool, List[Dict[str, Any]]]:
    channels = await get_bot_channels(bot_id)
    if not channels:
        return True, []

    missing: List[Dict[str, Any]] = []
    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch["chat_ref"], user_id=user_id)
            if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                missing.append(ch)
        except Exception as exc:
            logger.warning("Kanal obunasini tekshirishda xato (%s): %s", ch["chat_ref"], exc)
            missing.append(ch)

    return len(missing) == 0, missing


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
    if not is_super_admin(u.id if u else None):
        await message.answer("❌ Siz Super Admin emassiz.")
        return

    users_cnt = bots_cnt = total_bots = 0
    if db_pool:
        async with db_pool.acquire() as conn:
            users_cnt = await conn.fetchval("SELECT COUNT(*) FROM constructor_users") or 0
            bots_cnt = await conn.fetchval("SELECT COUNT(*) FROM bots WHERE is_active = TRUE") or 0
            total_bots = await conn.fetchval("SELECT COUNT(*) FROM bots") or 0

    await message.answer(
        f"👑 <b>Super Admin panel</b>\n"
        f"👤 Konstruktor foydalanuvchilari: <b>{users_cnt}</b>\n"
        f"🤖 Faol kino botlar: <b>{bots_cnt}</b> / {total_bots}",
        reply_markup=super_admin_kb(),
    )


@master_dp.message(F.text == "📊 Statistika")
async def m_stats(message: Message) -> None:
    await m_super_admin(message)


@master_dp.message(F.text == "🤖 Botlar ro'yxati")
async def m_admin_bots_list(message: Message) -> None:
    u = message.from_user
    if not is_super_admin(u.id if u else None):
        await message.answer("❌ Siz Super Admin emassiz.")
        return
    if not db_pool:
        await message.answer("⚠️ Baza ulanmagan.")
        return

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT b.bot_id, b.bot_username, b.bot_admin_id, b.created_by_id, b.is_active,
                   cu.username AS creator_username
            FROM bots b
            LEFT JOIN constructor_users cu ON cu.user_id = COALESCE(b.created_by_id, b.bot_admin_id)
            ORDER BY b.created_at DESC
            LIMIT 25
            """
        )

    if not rows:
        await message.answer("Hozircha ulangan kino botlar yo'q.")
        return

    for r in rows:
        creator_id = r["created_by_id"] or r["bot_admin_id"]
        creator_tag = f"@{r['creator_username']}" if r["creator_username"] else "username yo'q"
        status = "✅ Faol" if r["is_active"] else "🚫 O'chirilgan"
        bot_tag = f"@{r['bot_username']}" if r["bot_username"] else str(r["bot_id"])
        text = (
            f"🤖 <b>{bot_tag}</b> (<code>{r['bot_id']}</code>)\n"
            f"Holati: <b>{status}</b>\n"
            f"Yaratgan: <code>{creator_id}</code> ({creator_tag})\n"
            f"Bot admini ID: <code>{r['bot_admin_id']}</code>"
        )
        await message.answer(text, reply_markup=bot_toggle_kb(r["bot_id"], bool(r["is_active"])))


@master_dp.callback_query(F.data.startswith("toggle_bot:"))
async def cb_toggle_bot(callback: CallbackQuery) -> None:
    u = callback.from_user
    if not is_super_admin(u.id if u else None):
        await callback.answer("Ruxsat yo'q", show_alert=True)
        return
    if not db_pool or not callback.data:
        await callback.answer("Baza ulanmagan", show_alert=True)
        return

    _, raw_id, action = callback.data.split(":", 2)
    bot_id = int(raw_id)
    turn_on = action == "on"

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT bot_id, bot_token, bot_username, bot_admin_id FROM bots WHERE bot_id = $1",
            bot_id,
        )
        if not row:
            await callback.answer("Bot topilmadi", show_alert=True)
            return
        await conn.execute("UPDATE bots SET is_active = $1 WHERE bot_id = $2", turn_on, bot_id)

    if turn_on:
        await register_child_bot(
            bot_id=row["bot_id"],
            token=row["bot_token"],
            admin_id=row["bot_admin_id"],
            bot_username=row["bot_username"] or "",
            set_webhook=bool(WEBHOOK_HOST),
        )
    else:
        await unregister_child_bot(bot_id=bot_id, delete_webhook=True)

    if callback.message:
        old_text = callback.message.text or ""
        new_text = old_text.replace(
            "Holati: ✅ Faol" if not turn_on else "Holati: 🚫 O'chirilgan",
            "Holati: ✅ Faol" if turn_on else "Holati: 🚫 O'chirilgan",
        )
        await callback.message.edit_text(new_text, reply_markup=bot_toggle_kb(bot_id, turn_on))
    await callback.answer("Bot yoqildi" if turn_on else "Bot o'chirildi")


@master_dp.message(F.text == "➕ Kino bot yaratish")
async def m_create_bot_start(message: Message, state: FSMContext) -> None:
    await state.set_state(CreateBotState.waiting_for_token)
    await message.answer("Yangi kino bot uchun <b>@BotFather</b> dan olingan tokenni yuboring:")


@master_dp.message(CreateBotState.waiting_for_token)
async def m_create_bot_receive_token(message: Message, state: FSMContext) -> None:
    u = message.from_user
    token = (message.text or "").strip()
    if not u or ":" not in token:
        await message.answer("❌ Token formati noto'g'ri. Qaytadan yuboring:")
        return

    temp_bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        me = await temp_bot.get_me()
    except Exception as exc:
        await message.answer(
            f"❌ Token yaroqsiz yoki Telegram rad etdi: <code>{exc}</code>\nQaytadan yuboring:"
        )
        return
    finally:
        await temp_bot.session.close()

    await state.update_data(
        pending_bot_id=me.id,
        pending_bot_token=token,
        pending_bot_username=me.username or "",
    )
    await state.set_state(CreateBotState.waiting_for_admin_id)
    await message.answer(
        f"✅ Token tasdiqlandi: <b>@{me.username}</b>\n\n"
        f"Endi shu kino botning <b>Admin ID</b> sini yuboring "
        f"(o'zingizni admin qilish uchun <code>{u.id}</code> yuboring):"
    )


@master_dp.message(CreateBotState.waiting_for_admin_id)
async def m_create_bot_finish(message: Message, state: FSMContext) -> None:
    u = message.from_user
    raw_id = (message.text or "").strip()
    if not u or not raw_id.isdigit():
        await message.answer("❌ Admin ID faqat raqamlardan iborat bo'lsin. Qaytadan yuboring:")
        return

    admin_id = int(raw_id)
    data = await state.get_data()
    bot_id = data.get("pending_bot_id")
    token = data.get("pending_bot_token")
    username = data.get("pending_bot_username", "")

    if not bot_id or not token:
        await state.clear()
        await message.answer("❌ Sessiya eskirgan. Qaytadan <b>➕ Kino bot yaratish</b> bosing.")
        return

    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO bots (bot_id, bot_token, bot_username, bot_admin_id, created_by_id, is_active)
                VALUES ($1, $2, $3, $4, $5, TRUE)
                ON CONFLICT (bot_id) DO UPDATE
                SET bot_token = EXCLUDED.bot_token,
                    bot_username = EXCLUDED.bot_username,
                    bot_admin_id = EXCLUDED.bot_admin_id,
                    is_active = TRUE
                """,
                bot_id,
                token,
                username,
                admin_id,
                u.id,
            )

    await register_child_bot(
        bot_id=bot_id,
        token=token,
        admin_id=admin_id,
        bot_username=username,
        set_webhook=bool(WEBHOOK_HOST),
    )
    await state.clear()
    await message.answer(
        f"✅ <b>@{username}</b> kino boti ishga tushirildi!\n👤 Admin ID: <code>{admin_id}</code>",
        reply_markup=master_menu_kb(u.id),
    )


@master_dp.message(F.text == "🤖 Botlarim")
async def m_my_bots(message: Message) -> None:
    u = message.from_user
    if not u or not db_pool:
        return
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT bot_username, bot_admin_id, is_active
            FROM bots
            WHERE created_by_id = $1 OR bot_admin_id = $1
            ORDER BY created_at DESC
            """,
            u.id,
        )
    if not rows:
        await message.answer("Sizda hali kino botlar yo'q.")
        return
    text = "🤖 <b>Sizning botlaringiz:</b>\n" + "\n".join(
        f"• @{r['bot_username']} (admin: <code>{r['bot_admin_id']}</code>, "
        f"{'faol' if r['is_active'] else 'o‘chirilgan'})"
        for r in rows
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

    if db_pool:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO bot_users (bot_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                bot.id,
                u.id,
            )

    if u.id == bot_info["bot_admin_id"]:
        await message.answer(
            "👑 <b>Admin panel</b>\nKerakli bo'limni tanlang:",
            reply_markup=child_admin_kb(),
        )
        return

    await message.answer("🎬 <b>Kino botga xush kelibsiz!</b>\nKino ko'rish uchun kodini yuboring:")


# 1) Kino qo'shish: Nomi -> Kodi -> Fayl
@child_router.message(F.text == "🎬 Kino qo'shish")
async def child_add_movie_start(message: Message, bot: Bot, state: FSMContext) -> None:
    u = message.from_user
    bot_info = await get_bot_by_id(bot.id)
    if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
        return
    await state.set_state(AddMovieState.waiting_for_title)
    await message.answer("1/3. Kino <b>nomini</b> yuboring:")


@child_router.message(AddMovieState.waiting_fo
