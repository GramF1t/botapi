"""Общие вещи для дополнительных модулей (extras_*.py).

main.py один раз вызывает extras_core.init(...) и передаёт сюда свои функции,
а модули берут их через ctx — так нет циклических импортов.
"""
import datetime
import time
from types import SimpleNamespace

from aiogram.exceptions import TelegramBadRequest

# Заполняется из main.py: bot, users, save_users, ensure_user, T, del_kb, give_payout
ctx = SimpleNamespace()


def init(**kwargs):
    for key, value in kwargs.items():
        setattr(ctx, key, value)


def T(text, *args):
    """Перевод на язык текущего пользователя (берётся из main.py)."""
    return ctx.T(text, *args)


def today() -> str:
    return datetime.date.today().isoformat()


def left_text(seconds: float) -> str:
    seconds = int(max(0, seconds))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return T('{0} ч {1} мин', hours, minutes)
    if minutes:
        return T('{0} мин {1} сек', minutes, sec)
    return T('{0} сек', sec)


def cooldown_left(u: dict, key: str, seconds: float) -> float:
    """Сколько секунд осталось до конца кулдауна (0 — уже можно)."""
    return max(0.0, u.get(key, 0) + seconds - time.time())


def first_arg(command) -> str:
    args = (command.args or "").split()
    return args[0] if args else ""


def parse_amount(text, balance: int, default: int = 0):
    """Сумма/ставка для мини-игр. Возвращает (сумма, ошибка)."""
    if not text:
        amount = default
    elif text.lower() in ("all", "allin", "max", "всё", "все", "усе", "макс"):
        amount = balance
    else:
        try:
            amount = int(text)
        except ValueError:
            return None, T('Сумма должна быть числом, например: 50')
    if amount < 0:
        return None, T('Сумма не может быть отрицательной 🙃')
    if amount > balance:
        return None, T('Не хватает фишек 😕 У тебя {0}', balance)
    return amount, None


async def safe_edit(message, text: str, markup=None):
    """Редактирует сообщение и молча пропускает ошибку «ничего не изменилось»."""
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        pass