import asyncio
import html
import logging
import os

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv

from database import get_user, init_db, process_coffee_stamp, upsert_user

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
BARISTA_CHAT_ID = int(os.getenv("BARISTA_CHAT_ID", "0"))

if not TOKEN or BARISTA_CHAT_ID == 0:
    raise ValueError("Проверь файл .env: должны быть заполнены BOT_TOKEN и BARISTA_CHAT_ID")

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


def get_main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="☕️ Заказать кофе"), KeyboardButton(text="💳 Моя карта")]
        ],
        resize_keyboard=True,
    )


def get_menu_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=drink, callback_data=f"drink:{drink}")]
        for drink in MENU_ITEMS
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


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

    is_free = user["stamps_count"] >= 5
    prefs = html.escape(user["preferences"]) if user["preferences"] else "нет"
    safe_comment = html.escape(comment) if comment else "без комментариев"
    safe_name = html.escape(user["name"])

    if is_free:
        payment_info = "🎁 <b>БЕСПЛАТНЫЙ 6-й КОФЕ</b> (списать 5 штампов)"
        button_text = "🎁 Выдан бесплатный кофе"
    else:
        payment_info = f"💵 Оплата на кассе (+1 штамп, сейчас {user['stamps_count']}/5)"
        button_text = "✅ Оплачено (+1 штамп)"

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
            [InlineKeyboardButton(text=button_text, callback_data=f"stamp:{user_id}")]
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
            await message.answer("Выбери напиток из меню:", reply_markup=get_menu_keyboard())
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

    await message.answer(
        f"💳 <b>Карта гостя #{user['id']}</b> ({html.escape(user['name'])})\n"
        f"Прогресс: {filled}{empty} ({user['stamps_count']} из 5)\n"
        f"Постоянные пожелания: {html.escape(prefs)}"
        f"{status_note}",
        parse_mode="HTML",
    )


@dp.message(F.text == "☕️ Заказать кофе")
async def start_order(message: types.Message, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала нажми /start для быстрого знакомства.")
        return

    await message.answer("Выбери напиток из меню:", reply_markup=get_menu_keyboard())
    await state.set_state(OrderState.choosing_drink)


@dp.callback_query(OrderState.choosing_drink, F.data.startswith("drink:"))
async def process_drink_choice(callback: types.CallbackQuery, state: FSMContext):
    drink = callback.data.split(":", 1)[1]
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


@dp.callback_query(OrderState.waiting_for_comment, F.data == "send_order_now")
async def confirm_order_without_comment(
    callback: types.CallbackQuery, state: FSMContext, bot: Bot
):
    data = await state.get_data()
    drink = data.get("drink", "Кофе")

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


@dp.message(OrderState.waiting_for_comment)
async def confirm_order_with_comment(
    message: types.Message, state: FSMContext, bot: Bot
):
    if not message.text:
        await message.answer("Напиши комментарий текстом или нажми кнопку «Отправить заказ сразу».")
        return

    data = await state.get_data()
    drink = data.get("drink", "Кофе")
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


@dp.callback_query(F.data.startswith("stamp:"))
async def handle_barista_stamp(callback: types.CallbackQuery, bot: Bot):
    client_id = int(callback.data.split(":")[1])
    result = await process_coffee_stamp(client_id)

    if not result:
        await callback.answer("Клиент не найден в базе данных", show_alert=True)
        return

    barista_name = html.escape(callback.from_user.first_name)
    await callback.message.edit_text(
        f"{callback.message.html_text}\n\n✅ <b>Подтверждено</b> (бариста: {barista_name})",
        parse_mode="HTML",
    )
    await callback.answer("Готово!")

    if result["was_free"]:
        client_msg = (
            "🎁 Приятного аппетита! Ты забрал свой бесплатный 6-й кофе.\n"
            "Счетчик штампов обнулен (0 из 5) — копим заново!"
        )
    else:
        stamps = result["new_stamps"]
        client_msg = f"✅ Оплата подтверждена! Начислен +1 штамп (теперь {stamps} из 5)."
        if stamps == 4:
            client_msg += "\n🔥 Остался всего 1 кофе до бесплатного — следующий (6-й) напиток будет за наш счет!"
        elif stamps == 5:
            client_msg += "\n🎉 У тебя накоплено 5 штампов! Следующий (6-й) кофе — бесплатный!"

    await bot.send_message(chat_id=client_id, text=client_msg)


async def main():
    logging.basicConfig(level=logging.INFO)
    await init_db()

    bot = Bot(token=TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())