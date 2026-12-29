import os
import logging
from aiohttp import web
from aiogram import Bot, Dispatcher, Router, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.webhook.aiohttp_server import (
    SimpleRequestHandler,
    TokenBasedRequestHandler,
    setup_application,
)
from dotenv import load_dotenv

import database as db

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _require_env(name: str, default: str = "") -> str:
    val = os.getenv(name, default).strip()
    if not val:
        raise RuntimeError(f"{name} environment variable topilmadi")
    return val


MASTER_TOKEN = _require_env(
    "MASTER_BOT_TOKEN",
    "8848656353:AAG4GMhkZaykJZ42I4ctkQlWir6GfPb_E7E",
)
SUPER_ADMIN_ID = int(_require_env("SUPER_ADMIN_ID", "8848656353"))
WEBHOOK_HOST = _require_env("WEBHOOK_HOST").rstrip("/")
if not WEBHOOK_HOST.startswith("https://"):
    raise RuntimeError("WEBHOOK_HOST https:// bilan boshlanishi shart")

MASTER_WEBHOOK_PATH = "/webhook/master"
CHILD_WEBHOOK_PATH = "/webhook/child/{bot_token}"


class CreateBotState(StatesGroup):
    waiting_for_token = State()
    waiting_for_admin_id = State()


class AddMovieState(StatesGroup):
    waiting_for_video = State()
    waiting_for_code = State()


def make_bot(token: str) -> Bot:
    return Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def main_menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text="➕ Bot yaratish"), KeyboardButton(text="🤖 Botim")]]
    if user_id == SUPER_ADMIN_ID:
        rows.append([KeyboardButton(text="👑 Admin panel")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def bot_type_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🎬 Kino bot", callback_data="type_kino")]]
    )


# ==========================================
# 1. ASOSIY KONSTRUKTOR BOT
# ==========================================
master_router = Router()


@master_router.message(CommandStart())
async def master_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = message.from_user
    await db.add_user(user.id, user.full_name, user.username)
    await message.answer(
        "Assalomu alaykum! Kino bot konstruktoriga xush kelibsiz.\nBo'limni tanlang:",
        reply_markup=main_menu(user.id),
    )


@master_router.message(F.text == "➕ Bot yaratish")
async def create_bot_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Qaysi turdagi bot yaratmoqchisiz?", reply_markup=bot_type_kb())


@master_router.callback_query(F.data == "type_kino")
async def ask_token(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await callback.message.edit_text(
        "🎬 <b>Kino bot yaratish</b>\n\n"
        "@BotFather dan olingan <b>Bot Token</b>ni yuboring:"
    )
    await state.set_state(CreateBotState.waiting_for_token)


@master_router.message(CreateBotState.waiting_for_token)
async def process_token(message: Message, state: FSMContext) -> None:
    token = (message.text or "").strip()
    if ":" not in token or len(token) < 20:
        await message.answer("❌ Token noto'g'ri. Qaytadan yuboring:")
        return

    test_bot = make_bot(token)
    try:
        me = await test_bot.get_me()
    except Exception:
        await message.answer("❌ Bu token bilan ulanib bo'lmadi. Tekshirib qaytadan yuboring:")
        return
    finally:
        await test_bot.session.close()

    if not me.username:
        await message.answer("❌ Botning username'i yo'q. @BotFather da username sozlang.")
        return

    await state.update_data(token=token, bot_id=me.id, bot_username=me.username)
    await state.set_state(CreateBotState.waiting_for_admin_id)
    await message.answer(
        f"✅ Bot topildi: @{me.username}\n\n"
        "Endi shu botning <b>Admin ID</b> raqamini yuboring:"
    )


@master_router.message(CreateBotState.waiting_for_admin_id)
async def process_admin_id(message: Message, state: FSMContext) -> None:
    raw_id = (message.text or "").strip()
    if not raw_id.isdigit():
        await message.answer("❌ Admin ID faqat raqam bo'lishi kerak. Qaytadan yuboring:")
        return

    admin_id = int(raw_id)
    data = await state.get_data()
    token = data["token"]
    bot_id = data["bot_id"]
    bot_username = data["bot_username"]

    owner = message.from_user
    await db.add_user(owner.id, owner.full_name, owner.username)

    child_bot = make_bot(token)
    try:
        await db.add_bot(owner.id, bot_id, bot_username, token, admin_id)
        webhook_url = f"{WEBHOOK_HOST}{CHILD_WEBHOOK_PATH.format(bot_token=token)}"
        await child_bot.set_webhook(webhook_url, drop_pending_updates=True)
    except Exception as exc:
        await state.clear()
        logger.exception("Botni qo'shishda xato: %s", exc)
        await message.answer(
            "❌ Botni saqlab bo'lmadi (balki bu bot avval bazaga qo'shilgan).",
            reply_markup=main_menu(owner.id),
        )
        return
    finally:
        await child_bot.session.close()

    await state.clear()
    await message.answer(
        "🎉 <b>Kino bot ishga tushdi!</b>\n\n"
        f"🤖 Bot: @{bot_username}\n"
        f"🛡 Admin ID: <code>{admin_id}</code>",
        reply_markup=main_menu(owner.id),
    )

    try:
        owner_label = f"@{owner.username}" if owner.username else owner.full_name
        await message.bot.send_message(
            SUPER_ADMIN_ID,
            "🆕 <b>Yangi bot ochildi</b>\n"
            f"👤 Egasi: {owner_label} (<code>{owner.id}</code>)\n"
            f"🤖 Bot: @{bot_username} (<code>{bot_id}</code>)\n"
            f"🛡 Bot Admin ID: <code>{admin_id}</code>",
        )
    except Exception:
        pass


@master_router.message(F.text == "🤖 Botim")
async def my_bots(message: Message) -> None:
    bots = await db.get_user_bots(message.from_user.id)
    if not bots:
        await message.answer("Sizda hali yaratilgan botlar yo'q.")
        return

    lines = ["🤖 <b>Sizning botlaringiz:</b>", ""]
    for b in bots:
        lines.append(f"• @{b['bot_username']} — Admin ID: <code>{b['bot_admin_id']}</code>")
    await message.answer("\n".join(lines))


@master_router.message(F.text == "👑 Admin panel", F.from_user.id == SUPER_ADMIN_ID)
async def super_admin_panel(message: Message) -> None:
    bots = await db.get_all_bots()
    if not bots:
        await message.answer("Hozircha faol botlar yo'q.")
        return

    lines = [f"📊 <b>Barcha botlar ({len(bots)} ta):</b>", ""]
    kb_rows = []
    for b in bots:
        owner = f"@{b['username']}" if b["username"] else (b["full_name"] or "Noma'lum")
        lines.append(f"• @{b['bot_username']} — {owner} (<code>{b['owner_id']}</code>)")
        kb_rows.append(
            [InlineKeyboardButton(text=f"🗑 O'chirish: @{b['bot_username']}", callback_data=f"delbot_{b['bot_id']}")]
        )

    await message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@master_router.callback_query(F.data.startswith("delbot_"), F.from_user.id == SUPER_ADMIN_ID)
async def admin_delete_bot(callback: CallbackQuery) -> None:
    bot_id = int(callback.data.split("_", 1)[1])
    bot_record = await db.get_bot_by_id(bot_id)
    if not bot_record:
        await callback.answer("Bu bot allaqachon o'chirilgan.", show_alert=True)
        return

    child_bot = make_bot(bot_record["bot_token"])
    try:
        await child_bot.delete_webhook(drop_pending_updates=True)
    except Exception:
        pass
    finally:
        await child_bot.session.close()

    await db.delete_bot_from_db(bot_id)
    await callback.answer(f"@{bot_record['bot_username']} o'chirildi.", show_alert=True)
    await callback.message.delete()


# ==========================================
# 2. YARATILGAN KINO BOTLAR
# ==========================================
child_router = Router()


@child_router.message(CommandStart())
async def child_start(message: Message, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    bot_info = await db.get_bot_by_id(bot.id)
    if not bot_info:
        await message.answer("Bu bot o'chirilgan yoki faol emas.")
        return

    kb = None
    if message.from_user.id == bot_info["bot_admin_id"]:
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="➕ Kino qo'shish")]],
            resize_keyboard=True,
        )

    await message.answer(
        "🎬 <b>Kino botga xush kelibsiz!</b>\nKino ko'rish uchun kodini yuboring:",
        reply_markup=kb,
    )


@child_router.message(F.text == "➕ Kino qo'shish")
async def child_add_movie_start(message: Message, bot: Bot, state: FSMContext) -> None:
    bot_info = await db.get_bot_by_id(bot.id)
    if not bot_info or message.from_user.id != bot_info["bot_admin_id"]:
        return

    await state.set_state(AddMovieState.waiting_for_video)
    await message.answer("Kino videosini yuboring:")


@child_router.message(AddMovieState.waiting_for_video, F.video)
async def child_receive_video(message: Message, state: FSMContext) -> None:
    await state.update_data(file_id=message.video.file_id, caption=message.caption or "")
    await state.set_state(AddMovieState.waiting_for_code)
    await message.answer("Endi kino kodini yuboring (masalan: <code>101</code>):")


@child_router.message(AddMovieState.waiting_for_video)
async def child_receive_video_invalid(message: Message) -> None:
    await message.answer("❌ Iltimos, video fayl yuboring.")


@child_router.message(AddMovieState.waiting_for_code)
async def child_receive_code(message: Message, bot: Bot, state: FSMContext) -> None:
    code = (message.text or "").strip()
    if not code:
        await message.answer("❌ Kod bo'sh bo'lmasin. Qaytadan yuboring:")
        return

    data = await state.get_data()
    await db.add_movie(bot.id, code, data["file_id"], data["caption"])
    await state.clear()
    await message.answer(f"✅ Kino <b>{code}</b> kodi bilan saqlandi.")


@child_router.message(F.text)
async def child_search_movie(message: Message, bot: Bot) -> None:
    code = (message.text or "").strip()
    movie = await db.get_movie(bot.id, code)
    if movie:
        await message.answer_video(movie["file_id"], caption=movie["caption"] or None)
    else:
        await message.answer("❌ Bunday kodli kino topilmadi.")


# ==========================================
# 3. SERVER VA WEBHOOK
# ==========================================
async def on_startup(bot: Bot) -> None:
    await db.init_db()
    await bot.set_webhook(f"{WEBHOOK_HOST}{MASTER_WEBHOOK_PATH}", drop_pending_updates=True)
    logger.info("Master webhook o'rnatildi.")


async def on_shutdown(bot: Bot) -> None:
    await close_db_safe()


async def close_db_safe() -> None:
    try:
        await db.close_db()
    except Exception:
        pass


def main() -> None:
    master_bot = make_bot(MASTER_TOKEN)
    master_dp = Dispatcher()
    master_dp.include_router(master_router)
    master_dp.startup.register(on_startup)
    master_dp.shutdown.register(on_shutdown)

    child_dp = Dispatcher()
    child_dp.include_router(child_router)

    app = web.Application()

    SimpleRequestHandler(dispatcher=master_dp, bot=master_bot).register(app, path=MASTER_WEBHOOK_PATH)
    TokenBasedRequestHandler(
        dispatcher=child_dp,
        bot_settings={"default": DefaultBotProperties(parse_mode=ParseMode.HTML)},
    ).register(app, path=CHILD_WEBHOOK_PATH)

    setup_application(app, master_dp, bot=master_bot)
    setup_application(app, child_dp)

    port = int(os.getenv("PORT", "8080"))
    web.run_app(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
