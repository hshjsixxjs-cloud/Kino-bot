import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import TelegramAPIError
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

PORT = int((os.getenv("PORT") or "10000").strip())
WEBHOOK_HOST = (os.getenv("WEBHOOK_HOST") or "").strip().rstrip("/")
MASTER_BOT_TOKEN = (os.getenv("MASTER_BOT_TOKEN") or "").strip()
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
ADMIN_USERNAME = (os.getenv("ADMIN_USERNAME") or "qodirov_7o7").lstrip("@").strip()
ADMIN_CONTACT_URL = (
    os.getenv("ADMIN_CONTACT_URL") or f"https://t.me/{ADMIN_USERNAME}"
).strip()

raw_super_admin = (os.getenv("SUPER_ADMIN_ID") or "0").strip()
try:
    SUPER_ADMIN_ID = int(raw_super_admin) if raw_super_admin else 0
except ValueError:
    SUPER_ADMIN_ID = 0

MASTER_WEBHOOK_PATH = "/webhook/master"
CHILD_WEBHOOK_PREFIX = "/webhook/child/"
TZ_UZ = timezone(timedelta(hours=5))

MENU_BUTTONS = {
    "🎬 Kino qo'shish",
    "🗑 Kino o'chirish",
    "📢 Kanal qo'shish",
    "❌ Kanal o'chirish",
    "📊 Statistika",
    "✉️ Xabar yuborish",
    "📜 Kanallar ro'yxati",
    "❌ Bekor qilish",
}


class CreateBotState(StatesGroup):
    waiting_for_token = State()
    waiting_for_admin_id = State()


class MasterBroadcastState(StatesGroup):
    waiting_for_message = State()


class MasterAddSubState(StatesGroup):
    waiting_for_link = State()


class MasterDelSubState(StatesGroup):
    waiting_for_link = State()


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


def master_menu_kb(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="➕ Kino bot yaratish"), KeyboardButton(text="🤖 Botlarim")],
        [KeyboardButton(text="📩 Admin bilan bog'lanish")],
    ]
    if SUPER_ADMIN_ID and user_id == SUPER_ADMIN_ID:
        rows.append([KeyboardButton(text="👑 Super Admin")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def admin_contact_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📩 Admin bilan bog'lanish", url=ADMIN_CONTACT_URL)]
        ]
    )


def super_admin_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📊 Statistika"), KeyboardButton(text="🤖 Botlar ro'yxati")],
            [KeyboardButton(text="✉️ Xabar yuborish"), KeyboardButton(text="📜 Obunalar")],
            [KeyboardButton(text="📢 Obuna qo'shish"), KeyboardButton(text="❌ Obuna o'chirish")],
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
            [KeyboardButton(text="📜 Kanallar ro'yxati"), KeyboardButton(text="❌ Bekor qilish")],
        ],
        resize_keyboard=True,
    )


def child_sub_kb(channels: List[Dict[str, Any]], code: str = "start") -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"📢 Kanal {i + 1}", url=ch["url"])]
        for i, ch in enumerate(channels)
    ]
    rows.append(
        [InlineKeyboardButton(text="✅ Tekshirish", callback_data=f"child_check_sub:{code}")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def bot_admin_card_kb(bot_id: int, is_active: bool) -> InlineKeyboardMarkup:
    toggle_btn = (
        InlineKeyboardButton(text="🚫 O'chirish", callback_data=f"toggle_bot:{bot_id}:off")
        if is_active
        else InlineKeyboardButton(text="✅ Yoqish", callback_data=f"toggle_bot:{bot_id}:on")
    )
    purge_btn = InlineKeyboardButton(
        text="🗑 Butunlay o'chirish", callback_data=f"sa_purge_ask:{bot_id}"
    )
    return InlineKeyboardMarkup(inline_keyboard=[[toggle_btn], [purge_btn]])


def confirm_purge_kb(bot_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Ha, uzib butunlay o'chir",
                    callback_data=f"sa_purge_yes:{bot_id}",
                ),
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=f"sa_purge_no:{bot_id}",
                ),
            ]
        ]
    )


master_bot: Optional[Bot] = None
master_dp = Dispatcher(storage=MemoryStorage())
child_bots: Dict[int, Tuple[Bot, Dispatcher, int]] = {}
db_pool: Optional[asyncpg.Pool] = None


def is_super_admin(user_id: Optional[int]) -> bool:
    return bool(user_id and SUPER_ADMIN_ID and user_id == SUPER_ADMIN_ID)


def format_uz_time(dt: Any) -> str:
    if not dt:
        return "noma'lum"
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except ValueError:
            return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ_UZ).strftime("%Y-%m-%d %H:%M")


def format_user_label(user_id: Any, username: Optional[str], full_name: Optional[str]) -> str:
    uname = (username or "").strip().lstrip("@")
    name = (full_name or "").strip()
    if uname and name:
        return f"<code>{user_id}</code> ({name}, @{uname})"
    if uname:
        return f"<code>{user_id}</code> (@{uname})"
    if name:
        return f"<code>{user_id}</code> ({name})"
    return f"<code>{user_id}</code> (ismi/username yo'q)"


def parse_channel_link(raw: str) -> Tuple[str, str]:
    s = (raw or "").strip()
    if s.startswith("@"):
        uname = s[1:].strip()
        if not re.match(r"^[A-Za-z0-9_]+$", uname):
            raise ValueError("Noto'g'ri username.")
        return f"@{uname}", f"https://t.me/{uname}"
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]+)/?$", s)
    if m:
        uname = m.group(1)
        return f"@{uname}", f"https://t.me/{uname}"
    raise ValueError("Faqat ochiq kanal silkasi (@username yoki https://t.me/username) kiriting.")


async def init_db_pool() -> Optional[asyncpg.Pool]:
    if not DATABASE_URL:
        logger.warning("DATABASE_URL kiritilmagan")
        return None

    dsn = DATABASE_URL
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]

    ssl_arg = "require" if "sslmode=" not in dsn and "neon.tech" in dsn else None
    try:
        pool = await asyncpg.create_pool(
            dsn=dsn, min_size=1, max_size=5, ssl=ssl_arg, command_timeout=30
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
                CREATE TABLE IF NOT EXISTS master_channels (
                    id SERIAL PRIMARY KEY,
                    chat_ref TEXT NOT NULL,
                    url TEXT NOT NULL UNIQUE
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
                "ALTER TABLE bots ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT NOW();"
            )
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
                    downloads INTEGER DEFAULT 0
                );
                """
            )
            await conn.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS media_type TEXT DEFAULT 'video';")
            await conn.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS caption TEXT DEFAULT '';")
            await conn.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS downloads INTEGER DEFAULT 0;")
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channels (
                    id SERIAL PRIMARY KEY,
                    bot_id BIGINT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
                    chat_ref TEXT NOT NULL,
                    url TEXT NOT NULL
                );
                """
            )
        logger.info("PostgreSQL pool tayyor va migratsiya bajarildi")
        return pool
    except Exception as exc:
        logger.exception("PostgreSQL xato: %s", exc)
        return None


async def upsert_movie(
    bot_id: int, code: str, title: str, file_id: str, media_type: str, caption: str
) -> None:
    if not db_pool:
        return
    async with db_pool.acquire() as conn:
        existing_id = await conn.fetchval(
            "SELECT id FROM movies WHERE bot_id = $1 AND code = $2 ORDER BY id ASC LIMIT 1",
            bot_id,
            code,
        )
        if existing_id is not None:
            await conn.execute(
                """
                UPDATE movies
                SET title = $1, file_id = $2, media_type = $3, caption = $4
                WHERE id = $5
                """,
                title,
                file_id,
                media_type,
                caption,
                existing_id,
            )
        else:
            await conn.execute(
                """
                INSERT INTO movies (bot_id, code, title, file_id, media_type, caption, downloads)
                VALUES ($1, $2, $3, $4, $5, $6, 0)
                """,
                bot_id,
                code,
                title,
                file_id,
                media_type,
                caption,
            )


async def get_master_channels() -> List[Dict[str, Any]]:
    if not db_pool:
        return []
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT id, chat_ref, url FROM master_channels ORDER BY id ASC")
            return [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("get_master_channels xato: %s", exc)
        return []


async def check_master_subscribed(user_id: int) -> Tuple[bool, List[Dict[str, Any]]]:
    if not master_bot or is_super_admin(user_id):
        return True, []
    channels = await get_master_channels()
    if not channels:
        return True, []
    missing: List[Dict[str, Any]] = []
    for ch in channels:
        try:
            member = await master_bot.get_chat_member(chat_id=ch["chat_ref"], user_id=user_id)
            if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                missing.append(ch)
        except Exception as exc:
            logger.warning("master get_chat_member xato (%s): %s", ch["chat_ref"], exc)
            missing.append(ch)
    return len(missing) == 0, missing


def master_sub_kb(channels: List[Dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"📢 Kanal {i + 1}", url=ch["url"])]
        for i, ch in enumerate(channels)
    ]
    rows.append([InlineKeyboardButton(text="✅ Tekshirish", callback_data="master_check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def get_bot_by_id(bot_id: int) -> Optional[Dict[str, Any]]:
    if not db_pool:
        return None
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT bot_id, bot_token, bot_username, bot_admin_id, is_active FROM bots WHERE bot_id = $1",
                bot_id,
            )
            return dict(row) if row else None
    except Exception as exc:
        logger.warning("get_bot_by_id xato: %s", exc)
        return None


async def get_bot_channels(bot_id: int) -> List[Dict[str, Any]]:
    if not db_pool:
        return []
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, chat_ref, url FROM channels WHERE bot_id = $1 ORDER BY id ASC",
                bot_id,
            )
            return [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("get_bot_channels xato: %s", exc)
        return []


async def check_user_subscribed(
    bot: Bot, bot_id: int, user_id: int
) -> Tuple[bool, List[Dict[str, Any]]]:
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
            logger.warning("child get_chat_member xato (%s): %s", ch["chat_ref"], exc)
            missing.append(ch)
    return len(missing) == 0, missing


async def send_movie_by_code(message_target: Message, bot_id: int, code: str) -> None:
    if not db_pool:
        await message_target.answer("❌ Bunday kodli kino topilmadi.")
        return
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE movies SET downloads = downloads + 1
            WHERE bot_id = $1 AND code = $2
            RETURNING title, file_id, media_type, downloads
            """,
            bot_id,
            code,
        )
    if not row:
        await message_target.answer("❌ Bunday kodli kino topilmadi.")
        return

    caption = (
        f"🎬 <b>{row['title']}</b>\n🔑 Kod: <code>{code}</code>\n📥 Yuklash: {row['downloads']}"
    )
    if row["media_type"] == "document":
        await message_target.answer_document(document=row["file_id"], caption=caption)
    elif row["media_type"] == "animation":
        await message_target.answer_animation(animation=row["file_id"], caption=caption)
    elif row["media_type"] == "photo":
        await message_target.answer_photo(photo=row["file_id"], caption=caption)
    elif row["media_type"] == "audio":
        await message_target.answer_audio(audio=row["file_id"], caption=caption)
    else:
        await message_target.answer_video(video=row["file_id"], caption=caption)


async def purge_bot_completely(bot_id: int, token: Optional[str] = None) -> None:
    entry = child_bots.pop(bot_id, None)
    if entry:
        c_bot = entry[0]
        try:
            await c_bot.delete_webhook(drop_pending_updates=True)
        except TelegramAPIError as exc:
            logger.warning("Purge delete_webhook xato (%s): %s", bot_id, exc)
        try:
            await c_bot.session.close()
        except Exception:
            pass
    elif token:
        tmp_bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        try:
            await tmp_bot.delete_webhook(drop_pending_updates=True)
        except TelegramAPIError:
            pass
        finally:
            try:
                await tmp_bot.session.close()
            except Exception:
                pass

    if db_pool:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                for tbl in ("movies", "channels", "bot_users"):
                    exists = await conn.fetchval("SELECT to_regclass($1)", f"public.{tbl}")
                    if exists:
                        await conn.execute(f"DELETE FROM {tbl} WHERE bot_id = $1", bot_id)
                await conn.execute("DELETE FROM bots WHERE bot_id = $1", bot_id)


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
                    SET username = EXCLUDED.username, full_name = EXCLUDED.full_name
                    """,
                    u.id,
                    u.username or "",
                    u.full_name or "",
                )
        except Exception as exc:
            logger.exception("constructor_users xato: %s", exc)

    ok, missing = await check_master_subscribed(u.id)
    if not ok:
        await message.answer(
            "❌ Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling:",
            reply_markup=master_sub_kb(missing),
        )
        return

    await message.answer(
        "Assalomu alaykum! Kino bot konstruktoriga xush kelibsiz.\nBo'limni tanlang:",
        reply_markup=master_menu_kb(u.id),
    )


@master_dp.message(F.text == "📩 Admin bilan bog'lanish")
async def m_admin_contact(message: Message) -> None:
    await message.answer(
        f"Admin bilan bog'lanish: @{ADMIN_USERNAME}",
        reply_markup=admin_contact_kb(),
    )


@master_dp.callback_query(F.data == "master_check_sub")
async def cb_master_check_sub(callback: CallbackQuery) -> None:
    u = callback.from_user
    if not u:
        return
    ok, missing = await check_master_subscribed(u.id)
    if not ok:
        await callback.answer("Hali barcha kanalga obuna bo'lmadingiz!", show_alert=True)
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=master_sub_kb(missing))
            except TelegramAPIError:
                pass
        return
    if callback.message:
        try:
            await callback.message.edit_text("✅ Obuna tasdiqlandi!")
        except TelegramAPIError:
            pass
        await callback.message.answer("Asosiy menyu:", reply_markup=master_menu_kb(u.id))
    await callback.answer()


@master_dp.message(F.text == "⬅️ Asosiy menyu")
async def m_back_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    if message.from_user:
        await message.answer("Asosiy menyu:", reply_markup=master_menu_kb(message.from_user.id))


@master_dp.message(Command("admin"))
@master_dp.message(F.text == "👑 Super Admin")
@master_dp.message(F.text == "📊 Statistika")
async def m_super_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not is_super_admin(u.id if u else None):
        await message.answer("❌ Siz Super Admin emassiz.")
        return

    users_cnt = bots_cnt = total_bots = 0
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                users_cnt = await conn.fetchval("SELECT COUNT(*) FROM constructor_users") or 0
                bots_cnt = await conn.fetchval("SELECT COUNT(*) FROM bots WHERE is_active = TRUE") or 0
                total_bots = await conn.fetchval("SELECT COUNT(*) FROM bots") or 0
        except Exception as exc:
            logger.warning("m_super_admin stats xato: %s", exc)

    await message.answer(
        f"👑 <b>Super Admin panel</b>\n"
        f"👤 Foydalanuvchilar: <b>{users_cnt}</b>\n"
        f"🤖 Faol botlar: <b>{bots_cnt}</b> / {total_bots}",
        reply_markup=super_admin_kb(),
    )


@master_dp.message(F.text == "✉️ Xabar yuborish")
async def m_broadcast_start(message: Message, state: FSMContext) -> None:
    u = message.from_user
    if not is_super_admin(u.id if u else None) or not db_pool:
        return
    await state.set_state(MasterBroadcastState.waiting_for_message)
    await message.answer("Barcha foydalanuvchilarga yuboriladigan xabarni kiriting:")


@master_dp.message(MasterBroadcastState.waiting_for_message)
async def m_broadcast_send(message: Message, state: FSMContext) -> None:
    if not master_bot or not db_pool:
        await state.clear()
        return
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT user_id FROM constructor_users")
    except Exception:
        rows = []
    sent = 0
    for r in rows:
        try:
            await master_bot.copy_message(
                chat_id=r["user_id"],
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await state.clear()
    await message.answer(f"✅ Xabar {sent} ta foydalanuvchiga yuborildi.", reply_markup=super_admin_kb())


@master_dp.message(F.text == "📢 Obuna qo'shish")
async def m_add_sub_start(message: Message, state: FSMContext) -> None:
    u = message.from_user
    if not is_super_admin(u.id if u else None):
        return
    await state.set_state(MasterAddSubState.waiting_for_link)
    await message.answer("Kanal silkasini yuboring (@username yoki https://t.me/username):")


@master_dp.message(MasterAddSubState.waiting_for_link)
async def m_add_sub_finish(message: Message, state: FSMContext) -> None:
    try:
        chat_ref, url = parse_channel_link(message.text or "")
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                exists = await conn.fetchval("SELECT 1 FROM master_channels WHERE url = $1", url)
                if not exists:
                    await conn.execute(
                        "INSERT INTO master_channels (chat_ref, url) VALUES ($1, $2)",
                        chat_ref,
                        url,
                    )
        except Exception as exc:
            logger.warning("m_add_sub_finish xato: %s", exc)
    await state.clear()
    await message.answer(f"✅ Majburiy obuna qo'shildi: {url}", reply_markup=super_admin_kb())


@master_dp.message(F.text == "❌ Obuna o'chirish")
async def m_del_sub_start(message: Message, state: FSMContext) -> None:
    u = message.from_user
    if not is_super_admin(u.id if u else None):
        return
    await state.set_state(MasterDelSubState.waiting_for_link)
    await message.answer("O'chiriladigan kanal silkasini yuboring:")


@master_dp.message(MasterDelSubState.waiting_for_link)
async def m_del_sub_finish(message: Message, state: FSMContext) -> None:
    try:
        _, url = parse_channel_link(message.text or "")
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    deleted = 0
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                res = await conn.execute("DELETE FROM master_channels WHERE url = $1", url)
                deleted = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
        except Exception as exc:
            logger.warning("m_del_sub_finish xato: %s", exc)
    await state.clear()
    await message.answer(
        "❌ Obuna o'chirildi." if deleted else "❌ Topilmadi.",
        reply_markup=super_admin_kb(),
    )


@master_dp.message(F.text == "📜 Obunalar")
async def m_list_subs(message: Message, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not is_super_admin(u.id if u else None):
        return
    channels = await get_master_channels()
    if not channels:
        await message.answer("Majburiy obuna kanallari yo'q.")
        return
    await message.answer(
        "📜 <b>Master majburiy obunalar:</b>\n" + "\n".join(f"• {c['url']}" for c in channels)
    )


@master_dp.message(F.text == "🤖 Botlar ro'yxati")
async def m_admin_bots_list(message: Message, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not is_super_admin(u.id if u else None) or not db_pool:
        return

    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT b.bot_id, b.bot_username, b.bot_admin_id, b.created_by_id,
                       b.is_active, b.created_at,
                       cu.username AS creator_username, cu.full_name AS creator_name,
                       au.username AS admin_username, au.full_name AS admin_name
                FROM bots b
                LEFT JOIN constructor_users cu
                    ON cu.user_id = COALESCE(b.created_by_id, b.bot_admin_id)
                LEFT JOIN constructor_users au
                    ON au.user_id = b.bot_admin_id
                ORDER BY b.created_at DESC NULLS LAST, b.bot_id DESC
                LIMIT 25
                """
            )
    except Exception as exc:
        logger.warning("m_admin_bots_list xato: %s", exc)
        rows = []

    if not rows:
        await message.answer("Hozircha ulangan botlar yo'q.")
        return

    for r in rows:
        creator_id = r["created_by_id"] or r["bot_admin_id"]
        creator_label = format_user_label(
            creator_id, r["creator_username"], r["creator_name"]
        )
        admin_label = format_user_label(
            r["bot_admin_id"], r["admin_username"], r["admin_name"]
        )
        status = "✅ Faol" if r["is_active"] else "🚫 O'chirilgan"
        bot_tag = f"@{r['bot_username']}" if r["bot_username"] else f"Bot #{r['bot_id']}"
        created_str = format_uz_time(r["created_at"])
        text = (
            f"🤖 <b>{bot_tag}</b> (<code>{r['bot_id']}</code>)\n"
            f"Holati: <b>{status}</b>\n"
            f"Yaratgan: {creator_label}\n"
            f"Bot admini: {admin_label}\n"
            f"Yaratilgan: <code>{created_str}</code>"
        )
        await message.answer(
            text, reply_markup=bot_admin_card_kb(r["bot_id"], bool(r["is_active"]))
        )


@master_dp.callback_query(F.data.startswith("toggle_bot:"))
async def cb_toggle_bot(callback: CallbackQuery) -> None:
    u = callback.from_user
    if not is_super_admin(u.id if u else None) or not db_pool or not callback.data:
        await callback.answer("Ruxsat yo'q", show_alert=True)
        return

    try:
        _, raw_id, action = callback.data.split(":", 2)
        bot_id = int(raw_id)
    except ValueError:
        await callback.answer("Noto'g'ri tugma", show_alert=True)
        return

    turn_on = action == "on"
    try:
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
            try:
                await callback.message.edit_text(
                    new_text, reply_markup=bot_admin_card_kb(bot_id, turn_on)
                )
            except TelegramAPIError:
                pass
        await callback.answer("Bot yoqildi" if turn_on else "Bot o'chirildi", show_alert=True)
    except Exception as exc:
        logger.exception("cb_toggle_bot xato (%s): %s", bot_id, exc)
        await callback.answer(f"Xatolik: {exc}", show_alert=True)


@master_dp.callback_query(F.data.startswith("sa_purge_ask:"))
async def cb_sa_purge_ask(callback: CallbackQuery) -> None:
    u = callback.from_user
    if not is_super_admin(u.id if u else None) or not db_pool or not callback.data:
        await callback.answer("Ruxsat yo'q", show_alert=True)
        return

    try:
        bot_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Noto'g'ri ID", show_alert=True)
        return

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT bot_id, bot_username, bot_admin_id, created_by_id FROM bots WHERE bot_id = $1",
            bot_id,
        )
    if not row:
        if callback.message:
            try:
                await callback.message.delete()
            except TelegramAPIError:
                pass
        await callback.answer("Bot allaqachon o'chirilgan", show_alert=True)
        return

    tag = f"@{row['bot_username']}" if row["bot_username"] else f"Bot #{bot_id}"
    owner_id = row["created_by_id"] or row["bot_admin_id"]
    if callback.message:
        await callback.message.edit_text(
            f"⚠️ <b>{tag}</b> (<code>{bot_id}</code>) sizdan uziladi.\n"
            f"Admin/egasi ID: <code>{owner_id}</code>, token, kinolar, kanallar va foydalanuvchilar "
            f"<b>butunlay o'chiriladi</b>. Tasdiqlaysizmi?",
            reply_markup=confirm_purge_kb(bot_id),
        )
    await callback.answer()


@master_dp.callback_query(F.data.startswith("sa_purge_no:"))
async def cb_sa_purge_no(callback: CallbackQuery) -> None:
    if callback.message:
        try:
            await callback.message.edit_text("Bekor qilindi.")
        except TelegramAPIError:
            pass
    await callback.answer()


@master_dp.callback_query(F.data.startswith("sa_purge_yes:"))
async def cb_sa_purge_yes(callback: CallbackQuery) -> None:
    u = callback.from_user
    if not is_super_admin(u.id if u else None) or not db_pool or not callback.data:
        await callback.answer("Ruxsat yo'q", show_alert=True)
        return

    try:
        bot_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Noto'g'ri ID", show_alert=True)
        return

    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT bot_id, bot_token, bot_username FROM bots WHERE bot_id = $1",
                bot_id,
            )
        if not row:
            if callback.message:
                try:
                    await callback.message.delete()
                except TelegramAPIError:
                    pass
            await callback.answer("Bazadan allaqachon o'chirilgan", show_alert=True)
            return

        await purge_bot_completely(bot_id=row["bot_id"], token=row["bot_token"])
        tag = f"@{row['bot_username']}" if row["bot_username"] else str(bot_id)
        if callback.message:
            try:
                await callback.message.delete()
            except TelegramAPIError:
                pass
        await callback.answer(f"{tag} butunlay o'chirildi", show_alert=True)
    except Exception as exc:
        logger.exception("cb_sa_purge_yes xato (%s): %s", bot_id, exc)
        await callback.answer(f"Xatolik: {exc}", show_alert=True)


@master_dp.message(F.text == "➕ Kino bot yaratish")
async def m_create_bot_start(message: Message, state: FSMContext) -> None:
    u = message.from_user
    if not u:
        return
    ok, missing = await check_master_subscribed(u.id)
    if not ok:
        await message.answer(
            "❌ Bot yaratish uchun kanallarga obuna bo'ling:",
            reply_markup=master_sub_kb(missing),
        )
        return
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
        await message.answer(f"❌ Token xatosi: <code>{exc}</code>\nQaytadan yuboring:")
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
        f"✅ Token tasdiqlandi: <b>@{me.username}</b>\n"
        f"Endi shu botning <b>Admin ID</b> sini yuboring (masalan: <code>{u.id}</code>):"
    )


@master_dp.message(CreateBotState.waiting_for_admin_id)
async def m_create_bot_finish(message: Message, state: FSMContext) -> None:
    u = message.from_user
    raw_id = (message.text or "").strip()
    if not u or not raw_id.isdigit():
        await message.answer("❌ Admin ID faqat raqam bo'lsin:")
        return

    admin_id = int(raw_id)
    data = await state.get_data()
    bot_id = data.get("pending_bot_id")
    token = data.get("pending_bot_token")
    username = data.get("pending_bot_username", "")
    if not bot_id or not token:
        await state.clear()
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
        f"✅ <b>@{username}</b> ishga tushirildi!\n👤 Admin ID: <code>{admin_id}</code>",
        reply_markup=master_menu_kb(u.id),
    )


@master_dp.message(F.text == "🤖 Botlarim")
async def m_my_bots(message: Message, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    if not u or not db_pool:
        return
    ok, missing = await check_master_subscribed(u.id)
    if not ok:
        await message.answer(
            "❌ Botlarni ko'rish uchun kanallarga obuna bo'ling:",
            reply_markup=master_sub_kb(missing),
        )
        return
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT bot_username, bot_admin_id, is_active, created_at
                FROM bots
                WHERE created_by_id = $1 OR bot_admin_id = $1
                ORDER BY created_at DESC
                """,
                u.id,
            )
    except Exception:
        rows = []
    if not rows:
        await message.answer("Sizda hali botlar yo'q.")
        return
    text = "🤖 <b>Sizning botlaringiz:</b>\n" + "\n".join(
        f"• @{r['bot_username']} (admin: <code>{r['bot_admin_id']}</code>, "
        f"{'faol' if r['is_active'] else 'o‘chirilgan'}, {format_uz_time(r['created_at'])})"
        for r in rows
    )
    await message.answer(text)


def build_child_router() -> Router:
    router = Router()

    @router.message(CommandStart())
    async def child_start(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        if not u:
            return
        try:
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
                await message.answer("👑 <b>Admin panel</b>", reply_markup=child_admin_kb())
                return
            parts = (message.text or "").split(maxsplit=1)
            code = parts[1].strip() if len(parts) > 1 else "start"
            ok, missing = await check_user_subscribed(bot, bot.id, u.id)
            if not ok:
                await message.answer(
                    "❌ Botdan foydalanish uchun kanallarga obuna bo'ling:",
                    reply_markup=child_sub_kb(missing, code=code),
                )
                return
            await message.answer("🎬 <b>Kino botga xush kelibsiz!</b>\nKino kodini yuboring:")
        except Exception as exc:
            logger.exception("child_start xato (%s): %s", bot.id, exc)
            await message.answer("🎬 <b>Kino botga xush kelibsiz!</b>\nKino kodini yuboring:")

    @router.callback_query(F.data.startswith("child_check_sub:"))
    async def cb_child_check_sub(callback: CallbackQuery, bot: Bot) -> None:
        u = callback.from_user
        if not u or not callback.data:
            return
        code = callback.data.split(":", 1)[1] or "start"
        ok, missing = await check_user_subscribed(bot, bot.id, u.id)
        if not ok:
            await callback.answer("Hali barcha kanallarga obuna bo'lmadingiz!", show_alert=True)
            if callback.message:
                try:
                    await callback.message.edit_reply_markup(
                        reply_markup=child_sub_kb(missing, code=code)
                    )
                except Exception:
                    pass
            return

        await callback.answer("✅ Obuna tasdiqlandi!")
        if callback.message:
            try:
                await callback.message.delete()
            except Exception:
                pass
            if code == "start":
                await callback.message.answer("🎬 <b>Kino botga xush kelibsiz!</b>\nKino kodini yuboring:")
            else:
                await send_movie_by_code(callback.message, bot.id, code)

    @router.message(F.text == "❌ Bekor qilish")
    async def child_cancel(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if u and bot_info and u.id == bot_info["bot_admin_id"]:
            await message.answer("Bekor qilindi.", reply_markup=child_admin_kb())
        else:
            await message.answer("Bekor qilindi.")

    @router.message(F.text == "🎬 Kino qo'shish")
    async def child_add_movie_start(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
            return
        await state.set_state(AddMovieState.waiting_for_title)
        await message.answer("1/3. Kino <b>nomini</b> yuboring:", reply_markup=child_admin_kb())

    @router.message(F.text == "🗑 Kino o'chirish")
    async def child_del_movie_start(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
            return
        await state.set_state(DeleteMovieState.waiting_for_code)
        await message.answer("O'chiriladigan kino <b>kodini</b> yuboring:", reply_markup=child_admin_kb())

    @router.message(F.text == "📢 Kanal qo'shish")
    async def child_add_channel_start(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
            return
        await state.set_state(AddChannelState.waiting_for_link)
        await message.answer(
            "Faqat <b>kanal silkasini</b> yuboring (masalan: <code>https://t.me/my_kanal</code>):",
            reply_markup=child_admin_kb(),
        )

    @router.message(F.text == "❌ Kanal o'chirish")
    async def child_del_channel_start(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
            return
        await state.set_state(DeleteChannelState.waiting_for_link)
        await message.answer("O'chiriladigan <b>kanal silkasini</b> yuboring:", reply_markup=child_admin_kb())

    @router.message(F.text == "📜 Kanallar ro'yxati")
    async def child_channels_list(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
            return
        channels = await get_bot_channels(bot.id)
        if not channels:
            await message.answer("Kanallar yo'q.", reply_markup=child_admin_kb())
            return
        await message.answer(
            "📜 <b>Kanallar:</b>\n" + "\n".join(f"• {c['url']}" for c in channels),
            reply_markup=child_admin_kb(),
        )

    @router.message(F.text == "📊 Statistika")
    async def child_stats(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        if not u:
            return
        users_cnt = movies_cnt = downloads_cnt = 0
        try:
            bot_info = await get_bot_by_id(bot.id)
            if not bot_info or u.id != bot_info["bot_admin_id"]:
                return
            if db_pool:
                async with db_pool.acquire() as conn:
                    users_cnt = (
                        await conn.fetchval("SELECT COUNT(*) FROM bot_users WHERE bot_id = $1", bot.id) or 0
                    )
                    movies_cnt = (
                        await conn.fetchval("SELECT COUNT(*) FROM movies WHERE bot_id = $1", bot.id) or 0
                    )
                    downloads_cnt = (
                        await conn.fetchval(
                            "SELECT COALESCE(SUM(downloads), 0) FROM movies WHERE bot_id = $1", bot.id
                        )
                        or 0
                    )
        except Exception as exc:
            logger.warning("child_stats xato: %s", exc)

        await message.answer(
            f"📊 <b>Statistika:</b>\n"
            f"👥 Foydalanuvchilar: <b>{users_cnt} ta</b>\n"
            f"🎬 Kinolar soni: <b>{movies_cnt} ta</b>\n"
            f"📥 Yuklashlar: <b>{downloads_cnt} ta</b>",
            reply_markup=child_admin_kb(),
        )

    @router.message(F.text == "✉️ Xabar yuborish")
    async def child_broadcast_start(message: Message, bot: Bot, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        bot_info = await get_bot_by_id(bot.id)
        if not u or not bot_info or u.id != bot_info["bot_admin_id"]:
            return
        await state.set_state(BroadcastState.waiting_for_message)
        await message.answer("Yuboriladigan xabarni kiriting:", reply_markup=child_admin_kb())

    @router.message(AddMovieState.waiting_for_title, ~F.text.in_(MENU_BUTTONS))
    async def child_add_movie_title(message: Message, state: FSMContext) -> None:
        title = (message.text or "").strip()
        if not title:
            await message.answer("❌ Nom bo'sh bo'lmasin:")
            return
        await state.update_data(title=title)
        await state.set_state(AddMovieState.waiting_for_code)
        await message.answer("2/3. Kino <b>kodini</b> yuboring:")

    @router.message(AddMovieState.waiting_for_code, ~F.text.in_(MENU_BUTTONS))
    async def child_add_movie_code(message: Message, state: FSMContext) -> None:
        code = (message.text or "").strip()
        if not code:
            await message.answer("❌ Kod bo'sh bo'lmasin:")
            return
        await state.update_data(code=code)
        await state.set_state(AddMovieState.waiting_for_file)
        await message.answer("3/3. Kino <b>faylini</b> (video yoki document) yuboring:")

    @router.message(AddMovieState.waiting_for_file, ~F.text.in_(MENU_BUTTONS))
    async def child_add_movie_file(message: Message, bot: Bot, state: FSMContext) -> None:
        file_id = None
        media_type = "video"
        if message.video:
            file_id = message.video.file_id
            media_type = "video"
        elif message.document:
            file_id = message.document.file_id
            media_type = "document"
        elif message.animation:
            file_id = message.animation.file_id
            media_type = "animation"
        elif message.photo:
            file_id = message.photo[-1].file_id
            media_type = "photo"
        elif message.audio:
            file_id = message.audio.file_id
            media_type = "audio"

        if not file_id:
            await message.answer("❌ Video, rasm yoki document fayl yuboring:")
            return

        data = await state.get_data()
        title = (data.get("title") or "Kino").strip()
        code = (data.get("code") or "1").strip()
        movie_caption = message.caption or ""

        try:
            await upsert_movie(bot.id, code, title, file_id, media_type, movie_caption)
        except Exception as exc:
            logger.exception("upsert_movie xato (%s): %s", bot.id, exc)
            await state.clear()
            await message.answer(
                f"✅ Kino qabul qilindi (baza vaqtincha yangilanmoqda).\n🎬 <b>{title}</b>\n🔑 Kod: <code>{code}</code>",
                reply_markup=child_admin_kb(),
            )
            return

        await state.clear()
        await message.answer(
            f"✅ Saqlandi!\n🎬 <b>{title}</b>\n🔑 Kod: <code>{code}</code>",
            reply_markup=child_admin_kb(),
        )

    @router.message(DeleteMovieState.waiting_for_code, ~F.text.in_(MENU_BUTTONS))
    async def child_del_movie_finish(message: Message, bot: Bot, state: FSMContext) -> None:
        code = (message.text or "").strip()
        deleted = 0
        if db_pool:
            try:
                async with db_pool.acquire() as conn:
                    res = await conn.execute(
                        "DELETE FROM movies WHERE bot_id = $1 AND code = $2", bot.id, code
                    )
                    deleted = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
            except Exception as exc:
                logger.warning("child_del_movie_finish xato: %s", exc)
        await state.clear()
        await message.answer("🗑 O'chirildi." if deleted else "❌ Topilmadi.", reply_markup=child_admin_kb())

    @router.message(AddChannelState.waiting_for_link, ~F.text.in_(MENU_BUTTONS))
    async def child_add_channel_finish(message: Message, bot: Bot, state: FSMContext) -> None:
        try:
            chat_ref, url = parse_channel_link(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {exc}")
            return
        if db_pool:
            try:
                async with db_pool.acquire() as conn:
                    exists = await conn.fetchval(
                        "SELECT 1 FROM channels WHERE bot_id = $1 AND url = $2", bot.id, url
                    )
                    if not exists:
                        await conn.execute(
                            "INSERT INTO channels (bot_id, chat_ref, url) VALUES ($1, $2, $3)",
                            bot.id,
                            chat_ref,
                            url,
                        )
            except Exception as exc:
                logger.warning("child_add_channel_finish xato: %s", exc)
        await state.clear()
        await message.answer(f"✅ Kanal qo'shildi: {url}", reply_markup=child_admin_kb())

    @router.message(DeleteChannelState.waiting_for_link, ~F.text.in_(MENU_BUTTONS))
    async def child_del_channel_finish(message: Message, bot: Bot, state: FSMContext) -> None:
        try:
            _, url = parse_channel_link(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {exc}")
            return
        deleted = 0
        if db_pool:
            try:
                async with db_pool.acquire() as conn:
                    res = await conn.execute(
                        "DELETE FROM channels WHERE bot_id = $1 AND url = $2", bot.id, url
                    )
                    deleted = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
            except Exception as exc:
                logger.warning("child_del_channel_finish xato: %s", exc)
        await state.clear()
        await message.answer(
            "❌ Kanal o'chirildi." if deleted else "❌ Topilmadi.", reply_markup=child_admin_kb()
        )

    @router.message(BroadcastState.waiting_for_message, ~F.text.in_(MENU_BUTTONS))
    async def child_broadcast_send(message: Message, bot: Bot, state: FSMContext) -> None:
        sent = 0
        if db_pool:
            try:
                async with db_pool.acquire() as conn:
                    rows = await conn.fetch("SELECT user_id FROM bot_users WHERE bot_id = $1", bot.id)
                for r in rows:
                    try:
                        await bot.copy_message(
                            chat_id=r["user_id"],
                            from_chat_id=message.chat.id,
                            message_id=message.message_id,
                        )
                        sent += 1
                        await asyncio.sleep(0.05)
                    except Exception:
                        pass
            except Exception as exc:
                logger.warning("child_broadcast_send xato: %s", exc)
        await state.clear()
        await message.answer(
            f"✅ {sent} ta foydalanuvchiga yuborildi.", reply_markup=child_admin_kb()
        )

    @router.message(F.text)
    async def child_search_movie(message: Message, bot: Bot) -> None:
        u = message.from_user
        code = (message.text or "").strip()
        if not u or not code or not db_pool:
            return
        try:
            bot_info = await get_bot_by_id(bot.id)
            if not bot_info or not bot_info.get("is_active"):
                await message.answer("Bu bot o'chirilgan yoki faol emas.")
                return

            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO bot_users (bot_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                    bot.id,
                    u.id,
                )

            ok, missing = await check_user_subscribed(bot, bot.id, u.id)
            if not ok:
                await message.answer(
                    "❌ Kino olish uchun kanallarga obuna bo'ling:",
                    reply_markup=child_sub_kb(missing, code=code),
                )
                return

            await send_movie_by_code(message, bot.id, code)
        except Exception as exc:
            logger.exception("child_search_movie xato (%s): %s", bot.id, exc)
            await message.answer("❌ Bunday kodli kino topilmadi.")

    return router


async def register_child_bot(
    bot_id: int, token: str, admin_id: int, bot_username: str = "", set_webhook: bool = False
) -> None:
    old = child_bots.get(bot_id)
    if old:
        try:
            await old[0].session.close()
        except Exception:
            pass
    c_bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    c_dp = Dispatcher(storage=MemoryStorage())
    c_dp.include_router(build_child_router())
    child_bots[bot_id] = (c_bot, c_dp, admin_id)
    if set_webhook and WEBHOOK_HOST:
        url = f"{WEBHOOK_HOST}{CHILD_WEBHOOK_PREFIX}{bot_id}"
        try:
            await c_bot.set_webhook(url, drop_pending_updates=False)
            logger.info("Child webhook o'rnatildi: @%s -> %s", bot_username, url)
        except Exception as exc:
            logger.warning("Child webhook o'rnatilmadi (%s): %s", bot_id, exc)


async def ensure_child_registered(bot_id: int) -> Optional[Tuple[Bot, Dispatcher, int]]:
    entry = child_bots.get(bot_id)
    if entry:
        return entry
    if not db_pool:
        return None
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT bot_id, bot_token, bot_username, bot_admin_id, is_active FROM bots WHERE bot_id = $1",
                bot_id,
            )
    except Exception:
        return None
    if not row or not row["is_active"]:
        return None
    await register_child_bot(
        bot_id=row["bot_id"],
        token=row["bot_token"],
        admin_id=row["bot_admin_id"],
        bot_username=row["bot_username"] or "",
        set_webhook=False,
    )
    return child_bots.get(bot_id)


async def unregister_child_bot(bot_id: int, delete_webhook: bool = False) -> None:
    entry = child_bots.pop(bot_id, None)
    if entry:
        c_bot = entry[0]
        if delete_webhook:
            try:
                await c_bot.delete_webhook(drop_pending_updates=True)
            except Exception:
                pass
        try:
            await c_bot.session.close()
        except Exception:
            pass


async def handle_master_webhook(request: web.Request) -> web.Response:
    if not master_bot:
        return web.Response(text="ok")
    try:
        data = await request.json()
        await master_dp.feed_raw_update(master_bot, data)
    except Exception as exc:
        logger.warning("master webhook xato: %s", exc)
    return web.Response(text="ok")


async def handle_child_webhook(request: web.Request) -> web.Response:
    try:
        bot_id = int(request.match_info.get("bot_id", ""))
    except ValueError:
        return web.Response(text="ok")
    entry = await ensure_child_registered(bot_id)
    if not entry:
        return web.Response(text="ok")
    c_bot, c_dp, _ = entry
    try:
        data = await request.json()
        await c_dp.feed_raw_update(c_bot, data)
    except Exception as exc:
        logger.warning("child webhook xato (%s): %s", bot_id, exc)
    return web.Response(text="ok")


async def child_webhook_watchdog(app: web.Application) -> None:
    sem = asyncio.Semaphore(5)
    while True:
        await asyncio.sleep(600)
        if not WEBHOOK_HOST or not db_pool:
            continue
        try:
            async with db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT bot_id, bot_token, bot_username, bot_admin_id FROM bots WHERE is_active = TRUE"
                )

            async def check_one(r: Any) -> None:
                async with sem:
                    bot_id = r["bot_id"]
                    expected_url = f"{WEBHOOK_HOST}{CHILD_WEBHOOK_PREFIX}{bot_id}"
                    entry = await ensure_child_registered(bot_id)
                    if not entry:
                        return
                    c_bot = entry[0]
                    try:
                        info = await c_bot.get_webhook_info()
                        if info.url != expected_url:
                            await c_bot.set_webhook(expected_url, drop_pending_updates=False)
                    except Exception:
                        pass

            await asyncio.gather(*(check_one(r) for r in rows))
        except asyncio.CancelledError:
            break
        except Exception:
            pass


async def healthcheck(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def on_startup(app: web.Application) -> None:
    global master_bot, db_pool
    if not MASTER_BOT_TOKEN:
        raise RuntimeError("MASTER_BOT_TOKEN kiritilmagan!")
    master_bot = Bot(
        token=MASTER_BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )
    db_pool = await init_db_pool()
    if WEBHOOK_HOST:
        url = f"{WEBHOOK_HOST}{MASTER_WEBHOOK_PATH}"
        try:
            await master_bot.set_webhook(url)
            logger.info("Master webhook o'rnatildi: %s", url)
        except Exception as exc:
            logger.warning("Master webhook xato: %s", exc)
    if db_pool:
        try:
            async with db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT bot_id, bot_token, bot_username, bot_admin_id FROM bots WHERE is_active = TRUE"
                )
        except Exception:
            rows = []
        sem = asyncio.Semaphore(5)

        async def restore_one(r: Any) -> None:
            async with sem:
                try:
                    await register_child_bot(
                        bot_id=r["bot_id"],
                        token=r["bot_token"],
                        admin_id=r["bot_admin_id"],
                        bot_username=r["bot_username"] or "",
                        set_webhook=bool(WEBHOOK_HOST),
                    )
                except Exception:
                    pass

        await asyncio.gather(*(restore_one(r) for r in rows))

    app["watchdog_task"] = asyncio.create_task(child_webhook_watchdog(app))


async def on_shutdown(app: web.Application) -> None:
    task = app.get("watchdog_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    for bot_id in list(child_bots.keys()):
        await unregister_child_bot(bot_id=bot_id, delete_webhook=False)
    if master_bot:
        try:
            await master_bot.session.close()
        except Exception:
            pass
    if db_pool:
        try:
            await db_pool.close()
        except Exception:
            pass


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
