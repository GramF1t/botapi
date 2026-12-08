"""Питомцы: /pet (уход, охота на монстров) и бои питомцев /petbattle в группах."""
import asyncio
import random
import time

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from extras_core import T, ctx, cooldown_left, first_arg, left_text, parse_amount, safe_edit

router = Router()

PET_TYPES = {
    "dog": ("🐶", "Пёс"),
    "cat": ("🐱", "Кот"),
    "fox": ("🦊", "Лиса"),
    "dragon": ("🐲", "Дракон"),
}
ADOPT_COST = 500
FEED_COST = 50
FEED_CD = 3600     # кормить можно раз в час
PLAY_CD = 600      # играть — раз в 10 минут
HUNT_CD = 300      # охота — раз в 5 минут
XP_PER_LEVEL = 50
PB_TTL = 60        # сколько секунд вызов на бой ждёт соперника


def pet_level(pet: dict) -> int:
    return 1 + pet.get("xp", 0) // XP_PER_LEVEL


def add_xp(pet: dict, amount: int) -> bool:
    """Добавляет опыт. Возвращает True, если питомец получил новый уровень."""
    before = pet_level(pet)
    pet["xp"] = pet.get("xp", 0) + amount
    return pet_level(pet) > before


def pet_title(pet: dict) -> str:
    emoji, name = PET_TYPES[pet["type"]]
    return f"{emoji} {T(name)}"


def pet_text(u: dict, note: str = "") -> str:
    pet = u["pet"]
    level = pet_level(pet)
    text = T(
        '{0} | уровень {1}\n✨ Опыт: {2}/{3}\n💪 Сила: {4}\n💰 Баланс: {5}',
        pet_title(pet), level, pet["xp"] % XP_PER_LEVEL, XP_PER_LEVEL, level * 10, u["balance"],
    )
    return f"{text}\n\n{note}" if note else text


def adopt_text() -> str:
    return T('🐾 У тебя ещё нет питомца. Выбери себе друга — это стоит {0} фишек:', ADOPT_COST)


def pet_keyboard(u: dict, owner: int):
    kb = InlineKeyboardBuilder()
    if not u.get("pet"):
        for key, (emoji, name) in PET_TYPES.items():
            kb.button(text=f"{emoji} {T(name)}", callback_data=f"pet:{owner}:adopt:{key}")
        kb.adjust(2)
    else:
        kb.button(text=T('🍖 Покормить — {0}', FEED_COST), callback_data=f"pet:{owner}:feed")
        kb.button(text=T('🎾 Играть'), callback_data=f"pet:{owner}:play")
        kb.button(text=T('⚔️ На охоту'), callback_data=f"pet:{owner}:hunt")
        kb.adjust(1)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


@router.message(Command("pet"))
async def pet_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    text = pet_text(u) if u.get("pet") else adopt_text()
    await message.answer(text, reply_markup=pet_keyboard(u, message.from_user.id))


@router.callback_query(F.data.startswith("pet:"))
async def pet_callback(call: CallbackQuery):
    parts = call.data.split(":")
    owner, action = int(parts[1]), parts[2]
    arg = parts[3] if len(parts) > 3 else None
    if call.from_user.id != owner:
        await call.answer(T('Это не твой питомец, напиши /pet 🙂'), show_alert=True)
        return
    u = ctx.ensure_user(call.from_user)

    if action == "adopt":
        if u.get("pet"):
            await call.answer(T('У тебя уже есть питомец'), show_alert=True)
            return
        if arg not in PET_TYPES:
            await call.answer()
            return
        if u["balance"] < ADOPT_COST:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', ADOPT_COST), show_alert=True)
            return
        u["balance"] -= ADOPT_COST
        u["pet"] = {"type": arg, "xp": 0}
        ctx.save_users()
        await call.answer(T('🎉 У тебя новый питомец!'))
        await safe_edit(call.message, pet_text(u), pet_keyboard(u, owner))
        return

    pet = u.get("pet")
    if not pet:
        await call.answer(T('Сначала заведи питомца: /pet'), show_alert=True)
        return

    leveled = False
    if action == "feed":
        left = cooldown_left(u, "cd_feed", FEED_CD)
        if left > 0:
            await call.answer(T('⏳ Он ещё сыт. Подожди {0}', left_text(left)), show_alert=True)
            return
        if u["balance"] < FEED_COST:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', FEED_COST), show_alert=True)
            return
        u["balance"] -= FEED_COST
        u["cd_feed"] = time.time()
        leveled = add_xp(pet, 20)
        note = T('🍖 Питомец сыт и доволен! +20 опыта')
    elif action == "play":
        left = cooldown_left(u, "cd_play", PLAY_CD)
        if left > 0:
            await call.answer(T('⏳ Питомец устал. Подожди {0}', left_text(left)), show_alert=True)
            return
        u["cd_play"] = time.time()
        leveled = add_xp(pet, 5)
        note = T('🎾 Вы отлично поиграли! +5 опыта')
    elif action == "hunt":
        left = cooldown_left(u, "cd_hunt", HUNT_CD)
        if left > 0:
            await call.answer(T('⏳ Питомец отдыхает после боя. Подожди {0}', left_text(left)), show_alert=True)
            return
        u["cd_hunt"] = time.time()
        level = pet_level(pet)
        monster = random.randint(max(1, level - 1), level + 2)
        chance = min(0.9, max(0.15, 0.5 + 0.12 * (level - monster)))
        if random.random() < chance:
            reward = 20 * monster + random.randint(0, 30)
            u["balance"] += reward
            leveled = add_xp(pet, 15)
            note = T('⚔️ Победа над монстром ур. {0}! +{1} фишек, +15 опыта', monster, reward)
        else:
            leveled = add_xp(pet, 3)
            note = T('💥 Монстр ур. {0} оказался сильнее... +3 опыта за храбрость', monster)
    else:
        await call.answer()
        return

    if leveled:
        note += "\n" + T('🎉 Новый уровень: {0}!', pet_level(pet))
    ctx.save_users()
    await call.answer()
    await safe_edit(call.message, pet_text(u, note), pet_keyboard(u, owner))


# ---------- Бои питомцев 1 на 1: /petbattle ----------

pet_battles = {}
pb_counter = 0


def pb_keyboard(pid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text=T('⚔️ Принять бой'), callback_data=f"pb:{pid}:accept")
    kb.button(text=T('❌ Отмена'), callback_data=f"pb:{pid}:cancel")
    kb.adjust(2)
    return kb.as_markup()


def in_pet_battle(uid: int) -> bool:
    return any(b["creator"] == uid for b in pet_battles.values())


@router.message(Command("petbattle"))
async def petbattle_cmd(message: Message, command: CommandObject):
    global pb_counter
    u = ctx.ensure_user(message.from_user)
    uid = message.from_user.id
    del_kb = ctx.del_kb(uid)
    if message.chat.type == "private":
        await message.answer(T('⚔️ Бои питомцев работают в группах: добавь бота в чат с друзьями!'), reply_markup=del_kb)
        return
    if not u.get("pet"):
        await message.answer(T('Сначала заведи питомца: /pet'), reply_markup=del_kb)
        return
    if in_pet_battle(uid):
        await message.answer(T('У тебя уже есть незавершённый вызов ⚔️'), reply_markup=del_kb)
        return
    bet, err = parse_amount(first_arg(command), u["balance"], default=10)
    if err:
        await message.answer(err, reply_markup=del_kb)
        return
    if bet <= 0:
        await message.answer(T('Ставка должна быть больше нуля 🙃'), reply_markup=del_kb)
        return

    target = None
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot and reply.from_user.id != uid:
        target = reply.from_user

    u["balance"] -= bet
    ctx.save_users()
    pb_counter += 1
    pid = pb_counter
    who = T('игроку {0}', target.full_name) if target else T('всем в чате')
    text = T(
        '🐾 БОЙ ПИТОМЦЕВ\n\n👤 {0} со своим питомцем ({1}) бросает вызов {2}!\n💰 Ставка: {3} с каждого (банк {4})\n\nЖми «Принять бой» — ждём {5} сек ⏳',
        u["name"], pet_title(u["pet"]), who, bet, bet * 2, PB_TTL,
    )
    sent = await message.answer(text, reply_markup=pb_keyboard(pid))
    pet_battles[pid] = {
        "creator": uid,
        "target": target.id if target else None,
        "bet": bet,
        "chat_id": sent.chat.id,
        "msg_id": sent.message_id,
    }
    asyncio.create_task(pb_expire(pid))


async def pb_expire(pid: int):
    await asyncio.sleep(PB_TTL)
    battle = pet_battles.pop(pid, None)
    if not battle:
        return
    ctx.users[battle["creator"]]["balance"] += battle["bet"]
    ctx.save_users()
    try:
        await ctx.bot.edit_message_text(
            T('⌛ Никто не принял вызов. Ставка возвращена.'),
            chat_id=battle["chat_id"], message_id=battle["msg_id"],
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("pb:"))
async def pb_callback(call: CallbackQuery):
    _, pid_text, action = call.data.split(":")
    battle = pet_battles.get(int(pid_text))
    if not battle:
        await call.answer(T('Этот вызов уже неактуален'), show_alert=True)
        return
    uid = call.from_user.id

    if action == "cancel":
        if uid != battle["creator"]:
            await call.answer(T('Отменить может только автор вызова'), show_alert=True)
            return
        pet_battles.pop(int(pid_text), None)
        ctx.users[uid]["balance"] += battle["bet"]
        ctx.save_users()
        await call.answer()
        await safe_edit(call.message, T('❌ Вызов отменён. Ставка возвращена.'))
        return

    if uid == battle["creator"]:
        await call.answer(T('Нельзя принять свой же вызов 😄'), show_alert=True)
        return
    if battle["target"] and uid != battle["target"]:
        await call.answer(T('Этот вызов брошен другому игроку'), show_alert=True)
        return
    opp = ctx.ensure_user(call.from_user)
    if not opp.get("pet"):
        await call.answer(T('Сначала заведи питомца: /pet'), show_alert=True)
        return
    if opp["balance"] < battle["bet"]:
        await call.answer(T('Не хватает фишек: нужно {0}', battle["bet"]), show_alert=True)
        return

    # забираем вызов из списка до любых await, чтобы второй раз его принять было нельзя
    pet_battles.pop(int(pid_text), None)
    me = ctx.users[battle["creator"]]
    bet = battle["bet"]
    opp["balance"] -= bet

    power_me = pet_level(me["pet"]) * 10 + random.randint(0, 40)
    power_opp = pet_level(opp["pet"]) * 10 + random.randint(0, 40)
    header = T(
        '🐾 БОЙ ПИТОМЦЕВ\n{0} ({1}): {2}\n{3} ({4}): {5}',
        me["name"], pet_title(me["pet"]), power_me, opp["name"], pet_title(opp["pet"]), power_opp,
    )
    if power_me == power_opp:
        ctx.give_payout(me, bet, bet)
        ctx.give_payout(opp, bet, bet)
        result = T('🤝 Ничья! Ставки возвращены.')
    else:
        win, lose = (me, opp) if power_me > power_opp else (opp, me)
        ctx.give_payout(win, bet, bet * 2)
        ctx.give_payout(lose, bet, 0)
        leveled = add_xp(win["pet"], 20)
        add_xp(lose["pet"], 5)
        result = T('🏆 Побеждает {0} — забирает {1} (+{2})!', win["name"], bet * 2, bet)
        if leveled:
            result += "\n" + T('🎉 Питомец победителя получил уровень {0}!', pet_level(win["pet"]))
    ctx.save_users()
    await call.answer(T('Бой начался!'))
    await safe_edit(call.message, f"{header}\n\n{result}")