import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, types
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from dotenv import load_dotenv

from database import get_user, init_db, upsert_user

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")

dp = Dispatcher()


class Registration(StatesGroup):
    waiting_for_name = State()
    waiting_for_preferences = State()


@dp.message(CommandStart())
async def cmd_start(message: types.Message, command: CommandObject, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)

    if user:
        prefs_text = user["preferences"] if user["preferences"] else "не указаны"
        await message.answer(
            f"С возвращением, {user['name']}!\n"
            f"Твои штампы: {user['stamps_count']} из 5\n"
            f"Предпочтения: {prefs_text}"
        )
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
        "Теперь при каждом заказе мы будем учитывать твои пожелания."
    )


async def main():
    logging.basicConfig(level=logging.INFO)
    await init_db()

    bot = Bot(token=TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())