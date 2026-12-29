import logging
import os
from typing import Dict, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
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
    Update,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from database import create_pool, init_db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _require_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"{name} environment variable topilmadi")
    return val


MASTER_BOT_TOKEN = os.getenv(
    "MASTER_BOT_TOKEN",
    "8848656353:AAG4GMhkZaykJZ42I4ctkQlWir6GfPb_E7E",
).strip()
SUPER_ADMIN_ID = int(os.getenv("SUPER_ADMIN_ID", "8848656353").strip())
DATABASE_URL = _require_env("DATABASE_URL")
WEBHOOK_HOST = _require_env("WEBHOOK_HOST").rstrip("/")
PORT = int(os.getenv("PORT", "10000"))

WEBHOOK_PATH = "/webhook/master"
CHILD_WEBHOOK_PREFIX = "/webhook/bot/"

master_bot = Bot(
    token=MASTER_BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
master_dp = Dispatcher(storage=MemoryStorage())

child_bots: Dict[int, Tuple[Bot, Dispatcher, int]] = {}
db_pool = None


class CreateBotFSM(StatesGroup):
    waiting_token = State()
    waiting_admin_id = State()


class BroadcastFSM(StatesGroup):
    waiting_master_msg = State()
    waiting_child_msg = State()


class MovieFSM(StatesGroup):
    waiting_title = State()
    waiting_code = State()
    waiting_video = State()
    waiting_delete_code = State()


class ChannelFSM(StatesGroup):
    waiting_add_channel = State()
    waiting_add_link = State()
    waiting_del_channel = State()


def master_menu_kb(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="➕ Bot yaratish"), KeyboardButton(text="🤖 Botim")],
    ]
    if user_id == SUPER_ADMIN_ID:
        rows.append([KeyboardButton(text="👑 Super Admin")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def child_menu_kb(user_id: int, admin_id: int) -> ReplyKeyboardMarkup:
    rows = []
    if user_id == admin_id:
        rows = [
            [
                KeyboardButton(text="🎬 Kino qo'shish"),
                KeyboardButton(text="🗑 Kino o'chirish"),
            ],
            [
                KeyboardButton(text="📢 Kanal qo'shish"),
                KeyboardButton(text="❌ Kanal o'chirish"),
            ],
            [
                KeyboardButton(text="📊 Statistika"),
                KeyboardButton(text="✉️ Xabar yuborish"),
            ],
            [KeyboardButton(text="📜 Kanallar ro'yxati")],
        ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def super_admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📋 Barcha botlar", callback_data="sa:bots")],
            [InlineKeyboardButton(text="📣 Hammaga xabar", callback_data="sa:broadcast")],
        ]
    )


async def _check_subscriptions(bot: Bot, bot_id: int, user_id: int) -> list:
    async with db_pool.acquire() as conn:
        channels = await conn.fetch(
            """
            SELECT channel_id, title, invite_link
            FROM bot_channels WHERE bot_id = $1 ORDER BY id
            """,
            bot_id,
        )
    missing = []
    for ch in channels:
        ch_id = ch["channel_id"]
        try:
            chat_id = int(ch_id) if ch_id.lstrip("-").isdigit() else ch_id
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            if member.status not in ("creator", "administrator", "member"):
                missing.append(ch)
        except Exception:
            missing.append(ch)
    return missing


def _channels_kb(missing: list) -> InlineKeyboardMarkup:
    buttons = []
    for ch in missing:
        link = (ch["invite_link"] or "").strip()
        if not link:
            raw = ch["channel_id"].strip()
            link = f"https://t.me/{raw[1:]}" if raw.startswith("@") else "https://t.me/"
        buttons.append([InlineKeyboardButton(text=f"➕ {ch['title']}", url=link)])
    buttons.append([InlineKeyboardButton(text="✅ Tekshirish", callback_data="sub:check")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def register_child_bot(
    bot_id: int,
    bot_username: str,
    bot_token: str,
    admin_id: int,
    set_webhook: bool = True,
) -> None:
    if bot_id in child_bots:
        old_bot, _, _ = child_bots[bot_id]
        await old_bot.session.close()

    bot = Bot(
        token=bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    @dp.message(CommandStart())
    async def c_start(message: Message, state: FSMContext) -> None:
        await state.clear()
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO bot_users (bot_id, user_id)
                VALUES ($1, $2) ON CONFLICT DO NOTHING
                """,
                bot_id,
                message.from_user.id,
            )

        if message.from_user.id != admin_id:
            missing = await _check_subscriptions(bot, bot_id, message.from_user.id)
            if missing:
                await message.answer(
                    "📢 Botdan foydalanish va kino ko‘rish uchun quyidagi kanallarga obuna bo‘ling:",
                    reply_markup=_channels_kb(missing),
                )
                return

        await message.answer(
            "🎬 <b>Kino botga xush kelibsiz!</b>\nKino ko‘rish uchun kodini yuboring:",
            reply_markup=child_menu_kb(message.from_user.id, admin_id),
        )

    @dp.message(F.text == "🎬 Kino qo'shish")
    async def c_add_movie(message: Message, state: FSMContext) -> None:
        if message.from_user.id != admin_id:
            return
        await state.set_state(MovieFSM.waiting_title)
        await message.answer("Kino nomini yuboring:")

    @dp.message(MovieFSM.waiting_title)
    async def c_movie_title(message: Message, state: FSMContext) -> None:
        title = (message.text or "").strip()
        if not title:
            await message.answer("Nom bo‘sh bo‘lmasin.")
            return
        await state.update_data(title=title)
        await state.set_state(MovieFSM.waiting_code)
        await message.answer("Kino kodini yuboring (masalan: <code>4</code>):")

    @dp.message(MovieFSM.waiting_code)
    async def c_movie_code(message: Message, state: FSMContext) -> None:
        code = (message.text or "").strip()
        if not code:
            await message.answer("Kod bo‘sh bo‘lmasin.")
            return
        await state.update_data(code=code)
        await state.set_state(MovieFSM.waiting_video)
        await message.answer("Endi kino videosini yuboring:")

    @dp.message(MovieFSM.waiting_video, F.video)
    async def c_movie_video(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        title = data["title"]
        code = data["code"]
        file_id = message.video.file_id
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO movies (bot_id, code, title, file_id, downloads)
                VALUES ($1, $2, $3, $4, 0)
                ON CONFLICT (bot_id, code)
                DO UPDATE SET title = EXCLUDED.title, file_id = EXCLUDED.file_id
                """,
                bot_id,
                code,
                title,
                file_id,
            )
        await state.clear()
        await message.answer(
            f"🎉 <b>Saqlandi!</b>\n\n🎬 Nom: {title}\n🔑 Kod: <code>{code}</code>"
        )

    @dp.message(MovieFSM.waiting_video)
    async def c_movie_not_video(message: Message) -> None:
        await message.answer("❌ Iltimos, video fayl yuboring.")

    @dp.message(F.text == "🗑 Kino o'chirish")
    async def c_del_movie_ask(message: Message, state: FSMContext) -> None:
        if message.from_user.id != admin_id:
            return
        await state.set_state(MovieFSM.waiting_delete_code)
        await message.answer("O‘chiriladigan kino kodini yuboring:")

    @dp.message(MovieFSM.waiting_delete_code)
    async def c_del_movie_do(message: Message, state: FSMContext) -> None:
        code = (message.text or "").strip()
        async with db_pool.acquire() as conn:
            res = await conn.execute(
                "DELETE FROM movies WHERE bot_id = $1 AND code = $2",
                bot_id,
                code,
            )
        await state.clear()
        await message.answer(
            "🗑 Kino o‘chirildi." if res.endswith("1") else "❌ Bunday kod topilmadi."
        )

    @dp.message(F.text == "📢 Kanal qo'shish")
    async def c_add_ch_ask(message: Message, state: FSMContext) -> None:
        if message.from_user.id != admin_id:
            return
        await state.set_state(ChannelFSM.waiting_add_channel)
        await message.answer(
            "Kanal <b>@username</b> yoki <b>ID</b> sini yuboring "
            "(masalan: <code>@kino_kanal</code> yoki <code>-1001234567890</code>):"
        )

    @dp.message(ChannelFSM.waiting_add_channel)
    async def c_add_ch_id(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").strip()
        try:
            chat_id = int(raw) if raw.lstrip("-").isdigit() else raw
            chat = await bot.get_chat(chat_id)
            title = chat.title or raw
            channel_key = str(chat.id) if str(chat.id).startswith("-100") else raw
            default_link = f"https://t.me/{chat.username}" if chat.username else ""
        except Exception:
            await message.answer(
                "❌ Kanal topilmadi yoki bot kanalga admin qilinmagan. Qaytadan yuboring:"
            )
            return

        await state.update_data(
            channel_key=channel_key,
            title=title,
            default_link=default_link,
        )
        await state.set_state(ChannelFSM.waiting_add_link)
        hint = f"\nAvto link: <code>{default_link}</code>" if default_link else ""
        await message.answer(
            f"Endi kanal <b>linkini</b> yuboring (masalan: <code>https://t.me/...</code>):{hint}"
        )

    @dp.message(ChannelFSM.waiting_add_link)
    async def c_add_ch_link(message: Message, state: FSMContext) -> None:
        link = (message.text or "").strip()
        data = await state.get_data()
        if link == "-" and data.get("default_link"):
            link = data["default_link"]
        if not link.startswith(("https://t.me/", "http://t.me/")):
            await message.answer("❌ Link <code>https://t.me/...</code> ko‘rinishida bo‘lsin:")
            return

        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO bot_channels (bot_id, channel_id, title, invite_link)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (bot_id, channel_id)
                DO UPDATE SET title = EXCLUDED.title, invite_link = EXCLUDED.invite_link
                """,
                bot_id,
                data["channel_key"],
                data["title"],
                link,
            )
        await state.clear()
        await message.answer(
            f"✅ Kanal qo‘shildi!\n📢 <b>{data['title']}</b>\n🔗 {link}"
        )

    @dp.message(F.text == "❌ Kanal o'chirish")
    async def c_del_ch_ask(message: Message, state: FSMContext) -> None:
        if message.from_user.id != admin_id:
            return
        await state.set_state(ChannelFSM.waiting_del_channel)
        await message.answer("O‘chiriladigan kanal ID yoki @username’ini yuboring:")

    @dp.message(ChannelFSM.waiting_del_channel)
    async def c_del_ch_do(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").strip()
        async with db_pool.acquire() as conn:
            res = await conn.execute(
                "DELETE FROM bot_channels WHERE bot_id = $1 AND channel_id = $2",
                bot_id,
                raw,
            )
        await state.clear()
        await message.answer(
            "❌ Kanal o‘chirildi." if res.endswith("1") else "❌ Bunday kanal topilmadi."
        )

    @dp.message(F.text == "📜 Kanallar ro'yxati")
    async def c_list_channels(message: Message) -> None:
        if message.from_user.id != admin_id:
            return
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT channel_id, title, invite_link
                FROM bot_channels WHERE bot_id = $1 ORDER BY id
                """,
                bot_id,
            )
        if not rows:
            await message.answer("📜 Hozircha majburiy kanallar yo‘q.")
            return
        lines = ["📜 <b>Kanallar ro'yxati:</b>"]
        for i, r in enumerate(rows, 1):
            link_part = f" — {r['invite_link']}" if r["invite_link"] else ""
            lines.append(f"{i}. {r['title']} (<code>{r['channel_id']}</code>){link_part}")
        await message.answer("\n".join(lines))

    @dp.message(F.text == "📊 Statistika")
    async def c_stats(message: Message) -> None:
        if message.from_user.id != admin_id:
            return
        async with db_pool.acquire() as conn:
            users_cnt = await conn.fetchval(
                "SELECT COUNT(*) FROM bot_users WHERE bot_id = $1", bot_id
            )
            movies_cnt = await conn.fetchval(
                "SELECT COUNT(*) FROM movies WHERE bot_id = $1", bot_id
            )
            downloads_cnt = await conn.fetchval(
                "SELECT COALESCE(SUM(downloads), 0) FROM movies WHERE bot_id = $1",
                bot_id,
            )
        text = (
            "📊 <b>Statistika:</b>\n\n"
            f"👥 Foydalanuvchilar: {users_cnt} ta\n"
            f"🎬 Kinolar soni: {movies_cnt} ta\n"
            f"📥 Yuklashlar: {downloads_cnt} ta"
        )
        if downloads_cnt == 0:
            text += "\n\n📩 Hozircha hech kim kino yuklamagan."
        await message.answer(text)

    @dp.message(F.text == "✉️ Xabar yuborish")
    async def c_broadcast_ask(message: Message, state: FSMContext) -> None:
        if message.from_user.id != admin_id:
            return
        await state.set_state(BroadcastFSM.waiting_child_msg)
        await message.answer("Bot foydalanuvchilariga yuboriladigan xabarni yozing:")

    @dp.message(BroadcastFSM.waiting_child_msg)
    async def c_broadcast_send(message: Message, state: FSMContext) -> None:
        await state.clear()
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT user_id FROM bot_users WHERE bot_id = $1", bot_id
            )
        sent = 0
        for r in rows:
            try:
                await bot.copy_message(
                    chat_id=r["user_id"],
                    from_chat_id=message.chat.id,
                    message_id=message.message_id,
                )
                sent += 1
            except Exception:
                pass
        await message.answer(f"✅ Xabar {sent} ta foydalanuvchiga yuborildi.")

    @dp.callback_query(F.data == "sub:check")
    async def c_sub_check(call: CallbackQuery) -> None:
        missing = await _check_subscriptions(bot, bot_id, call.from_user.id)
        if missing:
            await call.answer(
                "Hali barcha kanallarga obuna bo‘lmadingiz!", show_alert=True
            )
            await call.message.edit_reply_markup(reply_markup=_channels_kb(missing))
            return
        try:
            await call.message.delete()
        except Exception:
            pass
        await bot.send_message(
            chat_id=call.from_user.id,
            text="✅ Obuna tasdiqlandi! Endi kino kodini yuboring.",
        )
        await call.answer()

    @dp.message(F.text)
    async def c_watch_movie(message: Message) -> None:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO bot_users (bot_id, user_id)
                VALUES ($1, $2) ON CONFLICT DO NOTHING
                """,
                bot_id,
                message.from_user.id,
            )

        if message.from_user.id != admin_id:
            missing = await _check_subscriptions(bot, bot_id, message.from_user.id)
            if missing:
                await message.answer(
                    "📢 Kino ko‘rish uchun quyidagi kanallarga obuna bo‘ling:",
                    reply_markup=_channels_kb(missing),
                )
                return

        code = message.text.strip()
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE movies
                SET downloads = downloads + 1
                WHERE bot_id = $1 AND code = $2
                RETURNING title, file_id, downloads
                """,
                bot_id,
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

    child_bots[bot_id] = (bot, dp, admin_id)

    if set_webhook:
        url = f"{WEBHOOK_HOST}{CHILD_WEBHOOK_PREFIX}{bot_id}"
        await bot.set_webhook(url)
        logger.info("Child webhook o'rnatildi: @%s -> %s", bot_username, url)


@master_dp.message(CommandStart())
async def m_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    u = message.from_user
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO constructor_users (user_id, username, full_name)
            VALUES ($1, $2, $3)
            ON CONFLICT (user_id) DO UPDATE
            SET username = EXCLUDED.username, full_name = EXCLUDED.full_name
            """,
            u.id,
            u.username,
            u.full_name,
        )
    await message.answer(
        "Assalomu alaykum! Kino bot konstruktoriga xush kelibsiz.\nBo‘limni tanlang:",
        reply_markup=master_menu_kb(u.id),
    )


@master_dp.message(Command("admin"))
@master_dp.message(F.text == "👑 Super Admin")
async def m_super_admin(message: Message) -> None:
    if message.from_user.id != SUPER_ADMIN_ID:
        await message.answer("❌ Siz Super Admin emassiz.")
        return
    async with db_pool.acquire() as conn:
        users_cnt = await conn.fetchval("SELECT COUNT(*) FROM constructor_users")
        bots_cnt = await conn.fetchval("SELECT COUNT(*) FROM bots WHERE is_active = TRUE")
    await message.answer(
        f"👑 <b>Super Admin panel</b>\n"
        f"👤 Konstruktor foydalanuvchilari: <b>{users_cnt}</b>\n"
        f"🤖 Faol kino botlar: <b>{bots_cnt}</b>",
        reply_markup=super_admin_kb(),
    )


@master_dp.callback_query(F.data == "sa:bots")
async def sa_list_bots(call: CallbackQuery) -> None:
    if call.from_user.id != SUPER_ADMIN_ID:
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT bot_id, bot_username, owner_id, admin_id
            FROM bots WHERE is_active = TRUE ORDER BY id DESC LIMIT 30
            """
        )
    if not rows:
        await cal
