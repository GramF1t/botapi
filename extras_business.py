"""Свой бизнес: /business Название — создать или переименовать, дальше покупается уровень дохода.

Правило: хочешь доход N фишек за 12 часов — платишь N фишек (цену можно изменить в BUSINESS_PRICE_MULT).
"""
import time

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from extras_core import T, ctx, safe_edit

router = Router()

CYCLE_HOURS = 12
CAP_CYCLES = 2                 # дольше 24 часов доход не копится
INCOME_TIERS = [500, 1000, 2000, 5000, 10000]   # доход за 12 часов
BUSINESS_PRICE_MULT = 1.0      # цена = доход * множитель (1.0 = «заплати столько же, сколько хочешь получать»)
NAME_MAX_LEN = 30


def tier_price(income: int) -> int:
    return int(income * BUSINESS_PRICE_MULT)


def clean_name(raw: str):
    name = " ".join((raw or "").split())
    if not name:
        return None
    return name[:NAME_MAX_LEN]


def biz_accrued(biz: dict) -> int:
    income = biz.get("income", 0)
    last = biz.get("last", 0)
    if not income or not last:
        return 0
    cycles = min((time.time() - last) / (CYCLE_HOURS * 3600), CAP_CYCLES)
    return int(income * cycles)


def biz_ready(biz: dict) -> int:
    return biz.get("pending", 0) + biz_accrued(biz)


def biz_text(u: dict, note: str = "") -> str:
    biz = u["biz"]
    lines = [T('🏢 Бизнес «{0}»', biz["name"])]
    if biz.get("income"):
        lines.append(T('💵 Доход: {0} фишек за {1} ч', biz["income"], CYCLE_HOURS))
        lines.append(T('📦 Накоплено: {0} (копится до {1} ч)', biz_ready(biz), CYCLE_HOURS * CAP_CYCLES))
    else:
        lines.append(T('💤 Пока не приносит дохода — выбери уровень ниже.'))
    lines.append(T('💰 Баланс: {0}', u["balance"]))
    lines.append("")
    lines.append(T('✏️ Сменить название: /business Новое название'))
    text = "\n".join(lines)
    return f"{text}\n\n{note}" if note else text


def biz_keyboard(u: dict, owner: int):
    biz = u["biz"]
    kb = InlineKeyboardBuilder()
    if biz_ready(biz) > 0:
        kb.button(text=T('📦 Собрать ({0})', biz_ready(biz)), callback_data=f"biz:{owner}:collect")
    current = tier_price(biz.get("income", 0))
    for income in INCOME_TIERS:
        if income > biz.get("income", 0):
            cost = tier_price(income) - current
            kb.button(
                text=T('⬆️ {0} фишек / {1} ч — {2}', income, CYCLE_HOURS, cost),
                callback_data=f"biz:{owner}:t{income}",
            )
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


@router.message(Command("business"))
async def business_cmd(message: Message, command: CommandObject):
    u = ctx.ensure_user(message.from_user)
    owner = message.from_user.id
    name = clean_name(command.args)

    if name:
        biz = u.get("biz")
        if biz:
            biz["name"] = name
            note = T('✏️ Название изменено!')
        else:
            u["biz"] = {"name": name, "income": 0, "last": 0, "pending": 0}
            note = T('🎉 Бизнес создан! Теперь выбери, сколько он будет приносить.')
        ctx.save_users()
        await message.answer(biz_text(u, note), reply_markup=biz_keyboard(u, owner))
        return

    if not u.get("biz"):
        await message.answer(
            T('🏢 У тебя пока нет бизнеса.\n\nПридумай название и напиши:\n/business Моя пекарня\n\nПотом выберешь доход: хочешь {0} фишек за {1} часов — платишь столько же.', INCOME_TIERS[2], CYCLE_HOURS),
            reply_markup=ctx.del_kb(owner),
        )
        return
    await message.answer(biz_text(u), reply_markup=biz_keyboard(u, owner))


@router.callback_query(F.data.startswith("biz:"))
async def business_callback(call: CallbackQuery):
    _, owner_text, key = call.data.split(":")
    if call.from_user.id != int(owner_text):
        await call.answer(T('Это не твой бизнес, напиши /business 🙂'), show_alert=True)
        return
    u = ctx.ensure_user(call.from_user)
    biz = u.get("biz")
    if not biz:
        await call.answer(T('Сначала создай бизнес: /business Название'), show_alert=True)
        return

    if key == "collect":
        total = biz_ready(biz)
        if total <= 0:
            await call.answer(T('Пока нечего собирать'), show_alert=True)
            return
        u["balance"] += total
        biz["pending"] = 0
        biz["last"] = time.time()
        note = T('📦 Собрано: {0} фишек', total)
    elif key.startswith("t") and key[1:].isdigit() and int(key[1:]) in INCOME_TIERS:
        income = int(key[1:])
        if income <= biz.get("income", 0):
            await call.answer(T('У тебя уже такой или лучший уровень'), show_alert=True)
            return
        cost = tier_price(income) - tier_price(biz.get("income", 0))
        if u["balance"] < cost:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', cost), show_alert=True)
            return
        biz["pending"] = biz_ready(biz)   # то, что уже накопилось, не теряем
        biz["last"] = time.time()
        u["balance"] -= cost
        biz["income"] = income
        note = T('✅ Теперь бизнес приносит {0} фишек за {1} ч!', income, CYCLE_HOURS)
    else:
        await call.answer()
        return

    ctx.save_users()
    await call.answer(note)
    await safe_edit(call.message, biz_text(u, note), biz_keyboard(u, call.from_user.id))