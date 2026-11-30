import asyncio
import html
import logging
import os

from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv

from database import (
    DB_NAME,
    get_all_user_ids,
    get_inactive_users,
    get_stats,
    get_user,
    get_user_by_card_id,
    init_db,
    mark_inactive_notified,
    process_coffee_stamp,
    update_last_drink,
    update_preferences,
    upsert_user,
)

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
BARISTA_CHAT_ID = int(os.getenv("BARISTA_CHAT_ID") or "0")

raw_admins = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = [int(x.strip()) for x in raw_admins.split(",") if x.strip().isdigit()]

if not TOKEN or BARISTA_CHAT_ID == 0 or not ADMIN_IDS:
    raise ValueError(
        "Проверь файл .env: должны быть заполнены BOT_TOKEN, BARISTA_CHAT_ID и ADMIN_IDS"
    )

INACTIVE_DAYS = 14
REMINDER_CHECK_INTERVAL = 6 * 60 * 60   # проверка спящих гостей каждые 6 часов
BACKUP_INTERVAL = 24 * 60 * 60          # автобэкап базы каждые 24 часа

dp = Dispatcher()

MENU_ITEMS = [
    "Эспрессо",
    "Американо",
    "Капучино",
    "Латте",
    "Флэт Уайт",
    "Раф",
]


class Registration(StatesGroup):
    waiting_for_name = State()
    waiting_for_preferences = State()


class OrderState(StatesGroup):
    choosing_drink = State()
    waiting_for_comment = State()


class EditProfile(StatesGroup):
    waiting_for_preferences = State()


class BroadcastState(StatesGroup):
    waiting_for_content = State()


# --- Клавиатуры и вспомогательные функции ---

def get_main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="☕️ Заказать кофе"), KeyboardButton(text="💳 Моя карта")]
        ],
        resize_keyboard=True,
    )


def get_menu_keyboard(last_drink: str = "") -> InlineKeyboardMarkup:
    buttons = []
    if last_drink:
        buttons.append(
            [InlineKeyboardButton(text=f"🔁 Как обычно: {last_drink}", callback_data=f"drink:{last_drink}")]
        )
    for drink in MENU_ITEMS:
        buttons.append([InlineKeyboardButton(text=drink, callback_data=f"drink:{drink}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def remove_buttons_by_prefix(
    markup: InlineKeyboardMarkup | None,
    prefixes: tuple[str, ...],
) -> InlineKeyboardMarkup | None:
    if not markup:
        return None
    new_rows = []
    for row in markup.inline_keyboard:
        filtered = [
            btn for btn in row
            if not (btn.callback_data and btn.callback_data.startswith(prefixes))
        ]
        if filtered:
            new_rows.append(filtered)
    return InlineKeyboardMarkup(inline_keyboard=new_rows) if new_rows else None


async def notify_client_about_stamp(bot: Bot, client_id: int, result: dict) -> None:
    if result["was_free"]:
        client_msg = (
            "🎁 Приятного аппетита! Ты забрал свой бесплатный 6-й кофе.\n"
            "Счетчик штампов обнулен (0 из 5) — копим заново!"
        )
    else:
        stamps = result["new_stamps"]
        client_msg = f"✅ Оплата подтверждена! Начислен +1 штамп (теперь {stamps} из 5)."
        if stamps == 4:
            client_msg += "\n🔥 Остался всего 1 кофе до бесплатного — 6-й напиток будет за наш счет!"
        elif stamps == 5:
            client_msg += "\n🎉 Накоплено 5 штампов! Следующий (6-й) кофе — бесплатный!"

    try:
        await bot.send_message(chat_id=client_id, text=client_msg)
    except (TelegramForbiddenError, TelegramBadRequest):
        logging.warning("Не удалось отправить уведомление о штампе клиенту %s", client_id)


async def send_order_to_barista(
    bot: Bot,
    user_id: int,
    drink: str,
    comment: str,
    state: FSMContext,
) -> bool:
    user = await get_user(user_id)
    if not user:
        await state.clear()
        return False

    await update_last_drink(user_id, drink)

    is_free = user["stamps_count"] >= 5
    prefs = html.escape(user["preferences"]) if user["preferences"] else "нет"
    safe_comment = html.escape(comment) if comment else "без комментариев"
    safe_name = html.escape(user["name"])

    if is_free:
        payment_info = "🎁 <b>БЕСПЛАТНЫЙ 6-й КОФЕ</b> (списать 5 штампов)"
        stamp_btn_text = "🎁 Выдан бесплатный кофе"
    else:
        payment_info = f"💵 Оплата на кассе (+1 штамп, сейчас {user['stamps_count']}/5)"
        stamp_btn_text = "✅ Оплачено (+1 штамп)"

    barista_text = (
        f"☕️ <b>Новый заказ!</b>\n"
        f"Гость: <b>{safe_name}</b> (карта #{user['id']})\n"
        f"Напиток: <b>{html.escape(drink)}</b>\n"
        f"Постоянные предпочтения: {prefs}\n"
        f"Комментарий к заказу: {safe_comment}\n"
        f"{payment_info}"
    )

    barista_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=stamp_btn_text, callback_data=f"stamp:{user_id}")],
            [
                InlineKeyboardButton(text="🔔 Готово!", callback_data=f"ready:{user_id}"),
                InlineKeyboardButton(text="❌ Отменить", callback_data=f"cancel:{user_id}"),
            ],
        ]
    )

    await bot.send_message(
        chat_id=BARISTA_CHAT_ID,
        text=barista_text,
        reply_markup=barista_kb,
        parse_mode="HTML",
    )
    await state.clear()
    return True


# =========================================================
# 1. ГЛОБАЛЬНЫЕ КОМАНДЫ (всегда выше состояний FSM)
# =========================================================

@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=get_main_keyboard())


@dp.message(CommandStart())
async def cmd_start(message: types.Message, command: CommandObject, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)

    if user:
        await message.answer(
            f"С возвращением, {user['name']}!",
            reply_markup=get_main_keyboard(),
        )
        if command.args == "order":
            await message.answer(
                "Выбери напиток из меню:",
                reply_markup=get_menu_keyboard(user.get("last_drink", "")),
            )
            await state.set_state(OrderState.choosing_drink)
        return

    greeting = (
        "Привет! Вижу, ты отсканировал QR на кассе.\n"
        if command.args == "order"
        else "Привет! Добро пожаловать в нашу кофейню.\n"
    )
    await message.answer(
        f"{greeting}Давай быстро познакомимся, чтобы бариста знал, как подписать стаканчик.\n"
        "Как тебя зовут?"
    )
    await state.set_state(Registration.waiting_for_name)


@dp.message(Command("stats"))
async def cmd_stats(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return

    await state.clear()
    stats = await get_stats()
    await message.answer(
        f"📊 <b>Сводка кофейни:</b>\n"
        f"• Всего гостей в базе: <b>{stats['total_users']}</b>\n"
        f"• Заходили за последние 7 дней: <b>{stats['active_7d']}</b>\n"
        f"• Всего выдано напитков: <b>{stats['total_coffees']}</b>\n"
        f"• Ждут свой бесплатный 6-й кофе: <b>{stats['ready_for_free']}</b>",
        parse_mode="HTML",
    )


@dp.message(Command("broadcast"))
async def cmd_broadcast_start(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return

    await state.clear()
    await message.answer(
        "📣 Отправь сообщение для рассылки всем гостям (можно текст или фото с подписью).\n"
        "Чтобы передумать, введи /cancel."
    )
    await state.set_state(BroadcastState.waiting_for_content)


@dp.message(Command("stamp"))
async def cmd_manual_stamp(message: types.Message, command: CommandObject, bot: Bot):
    if message.chat.id != BARISTA_CHAT_ID:
        return

    if not command.args or not command.args.strip().isdigit():
        await message.reply(
            "Формат команды: <code>/stamp 14</code> (где 14 — номер карты гостя)",
            parse_mode="HTML",
        )
        return

    card_id = int(command.args.strip())
    user = await get_user_by_card_id(card_id)
    if not user:
        await message.reply(f"Гость с картой #{card_id} не найден.")
        return

    result = await process_coffee_stamp(user["telegram_id"])
    await notify_client_about_stamp(bot, user["telegram_id"], result)

    status = (
        "🎁 выдан бесплатный 6-й кофе (сброс в 0/5)"
        if result["was_free"]
        else f"+1 штамп (теперь {result['new_stamps']}/5)"
    )
    await message.reply(
        f"✅ Гость <b>{html.escape(user['name'])}</b> (#{card_id}): {status}",
        parse_mode="HTML",
    )


# =========================================================
# 2. НИЖНИЕ КНОПКИ ГЛАВНОГО МЕНЮ (выше состояний FSM)
# =========================================================

@dp.message(F.text == "💳 Моя карта")
async def show_card(message: types.Message, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала нажми /start, чтобы создать карту.")
        return

    filled = "☕️ " * user["stamps_count"]
    empty = "⚪️ " * (5 - user["stamps_count"])
    prefs = user["preferences"] if user["preferences"] else "не указаны"

    status_note = (
        "\n🎁 <b>У тебя накоплено 5 штампов — следующий кофе бесплатный!</b>"
        if user["stamps_count"] >= 5
        else f"\nДо бесплатного напитка осталось: <b>{5 - user['stamps_count']}</b>"
    )

    edit_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Изменить предпочтения", callback_data="edit_prefs")]
        ]
    )

    await message.answer(
        f"💳 <b>Карта гостя #{user['id']}</b> ({html.escape(user['name'])})\n"
        f"Прогресс: {filled}{empty} ({user['stamps_count']} из 5)\n"
        f"Постоянные пожелания: {html.escape(prefs)}"
        f"{status_note}",
        parse_mode="HTML",
        reply_markup=edit_kb,
    )


@dp.message(F.text == "☕️ Заказать кофе")
async def start_order(message: types.Message, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала нажми /start для быстрого знакомства.")
        return

    await message.answer(
        "Выбери напиток из меню:",
        reply_markup=get_menu_keyboard(user.get("last_drink", "")),
    )
    await state.set_state(OrderState.choosing_drink)


# =========================================================
# 3. ШАГИ ДИАЛОГОВ (FSM)
# =========================================================

@dp.message(BroadcastState.waiting_for_content)
async def cmd_broadcast_send(message: types.Message, state: FSMContext, bot: Bot):
    if message.from_user.id not in ADMIN_IDS:
        return

    await state.clear()
    user_ids = await get_all_user_ids()
    sent, failed = 0, 0

    status_msg = await message.answer(f"Начинаю рассылку по {len(user_ids)} гостям...")

    for uid in user_ids:
        try:
            await bot.copy_message(
                chat_id=uid,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            sent += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            failed += 1
        await asyncio.sleep(0.05)

    await status_msg.edit_text(
        f"✅ Рассылка завершена.\nДоставлено: <b>{sent}</b>\nЗаблокировали бота / ошибки: <b>{failed}</b>",
        parse_mode="HTML",
    )


@dp.message(Registration.waiting_for_name)
async def process_name(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши, пожалуйста, имя текстом.")
        return

    name = message.text.strip()
    await state.update_data(name=name)
    await message.answer(
        f"Приятно познакомиться, {name}!\n"
        "Есть ли у тебя постоянные пожелания к кофе? (например: «на овсяном молоке», «без сахара» или напиши «нет»)"
    )
    await state.set_state(Registration.waiting_for_preferences)


@dp.message(Registration.waiting_for_preferences)
async def process_preferences(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши пожелания текстом или отправь «нет».")
        return

    raw_prefs = message.text.strip()
    preferences = "" if raw_prefs.lower() in ("нет", "-", "неа") else raw_prefs

    data = await state.get_data()
    name = data["name"]

    await upsert_user(
        telegram_id=message.from_user.id,
        name=name,
        preferences=preferences,
    )
    await state.clear()

    await message.answer(
        f"Готово, {name}! Твоя карта лояльности активирована (0 из 5 штампов).\n"
        "Теперь можешь сразу выбрать напиток:",
        reply_markup=get_main_keyboard(),
    )
    await message.answer("Меню кофейни:", reply_markup=get_menu_keyboard())
    await state.set_state(OrderState.choosing_drink)


@dp.message(EditProfile.waiting_for_preferences)
async def save_edited_prefs(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши пожелания текстом или отправь «нет».")
        return

    raw = message.text.strip()
    new_prefs = "" if raw.lower() in ("нет", "-", "неа") else raw
    await update_preferences(message.from_user.id, new_prefs)
    await state.clear()

    display = new_prefs if new_prefs else "не указаны"
    await message.answer(
        f"✅ Пожелания обновлены: <b>{html.escape(display)}</b>",
        parse_mode="HTML",
        reply_markup=get_main_keyboard(),
    )


@dp.message(OrderState.waiting_for_comment)
async def confirm_order_with_comment(
    message: types.Message, state: FSMContext, bot: Bot
):
    if not message.text:
        await message.answer("Напиши комментарий текстом или нажми кнопку «Отправить заказ сразу».")
        return

    data = await state.get_data()
    drink = data.get("drink")
    if not drink:
        await state.clear()
        await message.answer(
            "Выбери напиток заново через кнопку «☕️ Заказать кофе».",
            reply_markup=get_main_keyboard(),
        )
        return

    comment = message.text.strip()

    success = await send_order_to_barista(
        bot=bot,
        user_id=message.from_user.id,
        drink=drink,
        comment=comment,
        state=state,
    )
    if success:
        await message.answer(
            f"Отлично, передали заказ баристе! ☕️\n"
            f"Напиток: <b>{html.escape(drink)}</b> ({html.escape(comment)})",
            parse_mode="HTML",
            reply_markup=get_main_keyboard(),
        )


# =========================================================
# 4. INLINE-КНОПКИ (клиент и бариста)
# =========================================================

@dp.callback_query(F.data == "edit_prefs")
async def start_edit_prefs(callback: types.CallbackQuery, state: FSMContext):
    await callback.message.answer(
        "Напиши новые постоянные пожелания к кофе (или отправь «нет», чтобы очистить). "
        "Для отмены введи /cancel."
    )
    await state.set_state(EditProfile.waiting_for_preferences)
    await callback.answer()


@dp.callback_query(F.data.startswith("drink:"))
async def process_drink_choice(callback: types.CallbackQuery, state: FSMContext):
    user = await get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала нажми /start для регистрации.", show_alert=True)
        return

    drink = callback.data.split(":", 1)[1]
    await state.clear()
    await state.update_data(drink=drink)

    skip_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Отправить заказ сразу", callback_data="send_order_now")]
        ]
    )

    await callback.message.edit_text(
        f"Выбран напиток: <b>{html.escape(drink)}</b>.\n\n"
        "Напиши комментарий к этому стакану (например: «погорячее», «без сахара») "
        "или нажми кнопку ниже, чтобы передать заказ бариста сразу:",
        reply_markup=skip_kb,
        parse_mode="HTML",
    )
    await state.set_state(OrderState.waiting_for_comment)
    await callback.answer()


@dp.callback_query(F.data == "send_order_now")
async def confirm_order_without_comment(
    callback: types.CallbackQuery, state: FSMContext, bot: Bot
):
    data = await state.get_data()
    drink = data.get("drink")
    if not drink:
        await callback.answer(
            "Этот заказ устарел. Нажми «☕️ Заказать кофе» и выбери напиток заново.",
            show_alert=True,
        )
        return

    success = await send_order_to_barista(
        bot=bot,
        user_id=callback.from_user.id,
        drink=drink,
        comment="",
        state=state,
    )
    if success:
        await callback.message.edit_text(
            f"Отлично, передали заказ баристе! ☕️\nНапиток: <b>{html.escape(drink)}</b>",
            parse_mode="HTML",
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("stamp:"))
async def handle_barista_stamp(callback: types.CallbackQuery, bot: Bot):
    if callback.message.chat.id != BARISTA_CHAT_ID:
        await callback.answer("Начислять штампы можно только из чата бариста.", show_alert=True)
        return

    client_id = int(callback.data.split(":")[1])
    result = await process_coffee_stamp(client_id)
    if not result:
        await callback.answer("Клиент не найден в базе", show_alert=True)
        return

    barista_name = html.escape(callback.from_user.first_name)
    new_markup = remove_buttons_by_prefix(callback.message.reply_markup, ("stamp:", "cancel:"))

    try:
        await callback.message.edit_text(
            f"{callback.message.html_text}\n\n✅ <b>Оплачено</b> (бариста: {barista_name})",
            parse_mode="HTML",
            reply_markup=new_markup,
        )
    except TelegramBadRequest:
        pass

    await callback.answer("Штамп обработан!")
    await notify_client_about_stamp(bot, client_id, result)


@dp.callback_query(F.data.startswith("ready:"))
async def handle_barista_ready(callback: types.CallbackQuery, bot: Bot):
    if callback.message.chat.id != BARISTA_CHAT_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    client_id = int(callback.data.split(":")[1])
    barista_name = html.escape(callback.from_user.first_name)
    new_markup = remove_buttons_by_prefix(callback.message.reply_markup, ("ready:",))

    try:
        await callback.message.edit_text(
            f"{callback.message.html_text}\n🔔 <b>Напиток готов</b> ({barista_name})",
            parse_mode="HTML",
            reply_markup=new_markup,
        )
    except TelegramBadRequest:
        pass

    await callback.answer("Гость уведомлен!")

    try:
        await bot.send_message(
            chat_id=client_id,
            text="☕️ Твой кофе готов! Ждет тебя на стойке.",
        )
    except (TelegramForbiddenError, TelegramBadRequest):
        pass


@dp.callback_query(F.data.startswith("cancel:"))
async def handle_barista_cancel(callback: types.CallbackQuery, bot: Bot):
    if callback.message.chat.id != BARISTA_CHAT_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    client_id = int(callback.data.split(":")[1])
    barista_name = html.escape(callback.from_user.first_name)

    try:
        await callback.message.edit_text(
            f"{callback.message.html_text}\n\n❌ <b>Заказ отменен</b> (бариста: {barista_name})",
            parse_mode="HTML",
            reply_markup=None,
        )
    except TelegramBadRequest:
        pass

    await callback.answer("Заказ отменен")

    try:
        await bot.send_message(
            chat_id=client_id,
            text="❌ Твой заказ был отменен бариста. Если это ошибка — просто подойди на стойку.",
        )
    except (TelegramForbiddenError, TelegramBadRequest):
        pass


# =========================================================
# 5. ФОНОВЫЕ ЗАДАЧИ И ЗАПУСК
# =========================================================

async def inactive_reminder_loop(bot: Bot) -> None:
    while True:
        try:
            users = await get_inactive_users(days=INACTIVE_DAYS)
            for user in users:
                stamps = user["stamps_count"]
                hint = (
                    "У тебя как раз накоплено 5 штампов — ждет бесплатный кофе!"
                    if stamps >= 5
                    else f"На твоей карте уже {stamps} из 5 штампов — до бесплатного кофе совсем немного."
                )
                text = (
                    f"Привет, {html.escape(user['name'])}! Давно не виделись в нашей кофейне ☕️\n"
                    f"{hint}\nЗаглядывай на чашечку!"
                )
                try:
                    await bot.send_message(
                        chat_id=user["telegram_id"],
                        text=text,
                        parse_mode="HTML",
                    )
                except (TelegramForbiddenError, TelegramBadRequest):
                    pass
                await mark_inactive_notified(user["telegram_id"])
                await asyncio.sleep(0.05)
        except Exception as exc:
            logging.error("Ошибка в цикле напоминаний: %s", exc)

        await asyncio.sleep(REMINDER_CHECK_INTERVAL)


async def daily_backup_loop(bot: Bot) -> None:
    while True:
        await asyncio.sleep(BACKUP_INTERVAL)
        if not os.path.exists(DB_NAME):
            continue
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_document(
                    chat_id=admin_id,
                    document=FSInputFile(DB_NAME),
                    caption="🗄 Ежедневный автобэкап базы данных кофейни.",
                )
            except Exception as exc:
                logging.error("Ошибка автобэкапа БД для %s: %s", admin_id, exc)


async def main():
    logging.basicConfig(level=logging.INFO)
    await init_db()

    bot = Bot(token=TOKEN)
    reminder_task = asyncio.create_task(inactive_reminder_loop(bot))
    backup_task = asyncio.create_task(daily_backup_loop(bot))

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        reminder_task.cancel()
        backup_task.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен.")