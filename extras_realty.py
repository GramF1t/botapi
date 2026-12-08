"""Недвижимость: покупка, аренда, улучшения, ремонт, ипотека, ежедневный рынок цен,
случайные события, вечеринки, карта города и рейтинг владельцев.

Команды: /realty (главный экран), /rent (быстро собрать аренду), /city (твой город или ответом — чужой),
/party (вечеринка), /toprealty (рейтинг).
"""
import random
import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from extras_core import T, ctx, cooldown_left, left_text, safe_edit, today

router = Router()

# (ключ, эмодзи, название, цена, доход в час)
TYPES = [
    ("cellar", "🏚", "Подвал", 300, 6),
    ("studio", "🏠", "Студия", 1500, 35),
    ("flat", "🏢", "Квартира", 5000, 130),
    ("house", "🏡", "Дом с садом", 15000, 420),
    ("villa", "🏖", "Вилла", 50000, 1500),
    ("pent", "🌆", "Пентхаус", 150000, 4800),
    ("castle", "🏰", "Замок", 500000, 17000),
    ("island", "🏝", "Частный остров", 2000000, 72000),
    ("station", "🛰", "Космическая станция", 10000000, 400000),
]
TYPE = {t[0]: t for t in TYPES}

MAX_PROPS = 12
CAP_HOURS = 24            # аренда копится максимум сутки
TAX = 0.05                # налог на собранную аренду
UP_BONUS = 0.25           # +25% к доходу за каждое улучшение
MAX_UP = 3
UP_NAMES = ["🛋 Дизайнерская мебель", "🛁 Джакузи и сауна", "🤖 Умный дом и охрана"]
MORT_DOWN = 0.3           # первый взнос по ипотеке
MORT_SHARE = 0.5          # половина дохода объекта идёт в счёт долга
DECAY_PER_HOUR = 0.25     # состояние падает на 0.25% в час
EVENT_CHANCE = 0.3        # шанс случайного события при сборе аренды
PARTY_CD = 4 * 3600

TAGS = [
    "на Центральной", "у метро", "с видом на море", "у парка", "с привидением 👻",
    "над пекарней 🥐", "рядом с цирком 🎪", "на крыше", "у озера", "с говорящим попугаем 🦜",
    "в тихом дворе", "возле стадиона",
]


# ---------- Расчёты ----------


def market_mult(key: str) -> float:
    """Рыночный коэффициент цены на сегодня (меняется каждый день, одинаков для всех)."""
    return round(random.Random(f"{today()}-{key}").uniform(0.85, 1.2), 2)


def buy_price(key: str) -> int:
    return max(1, int(TYPE[key][3] * market_mult(key)))


def cond_now(p: dict) -> float:
    return max(0.0, p["cond"] - (time.time() - p["cond_t"]) / 3600 * DECAY_PER_HOUR)


def rate_now(p: dict) -> float:
    """Доход объекта в час с учётом улучшений и износа."""
    base = TYPE[p["k"]][4]
    return base * (1 + UP_BONUS * p["up"]) * (0.5 + 0.5 * cond_now(p) / 100)


def accrued(p: dict) -> int:
    hours = min((time.time() - p["t"]) / 3600, CAP_HOURS)
    return int(rate_now(p) * hours)


def ready(p: dict) -> int:
    return p.get("pending", 0) + accrued(p)


def settle(p: dict):
    """Фиксирует накопленное и текущее состояние (перед улучшением, ремонтом, событием)."""
    now = time.time()
    p["pending"] = ready(p)
    p["cond"] = cond_now(p)
    p["cond_t"] = now
    p["t"] = now


def sell_price(p: dict) -> int:
    base = TYPE[p["k"]][3]
    return int(base * market_mult(p["k"]) * 0.9 * (0.5 + 0.5 * cond_now(p) / 100) * (1 + 0.1 * p["up"]))


def prop_title(p: dict) -> str:
    _, emoji, name, _, _ = TYPE[p["k"]]
    return f"{emoji} {T(name)} {T(p['tag'])}"


def props_of(u: dict) -> list:
    return u.setdefault("realty", [])


def portfolio_value(u: dict) -> int:
    return sum(sell_price(p) for p in u.get("realty", []))


def total_debt(u: dict) -> int:
    return sum(p.get("debt", 0) for p in u.get("realty", []))


def net_worth(u: dict) -> int:
    return max(0, portfolio_value(u) - total_debt(u))


def hourly(u: dict) -> int:
    return int(sum(rate_now(p) for p in u.get("realty", [])))


def ready_total(u: dict) -> int:
    return sum(ready(p) for p in u.get("realty", []))


def rank_of(worth: int) -> str:
    ranks = [
        (1000, "🧺 Бездомный"), (5000, "🛏 Квартирант"), (20000, "🏠 Домовладелец"),
        (100000, "🏘 Риелтор"), (1000000, "🏙 Магнат"), (10000000, "👑 Король недвижимости"),
    ]
    for limit, title in ranks:
        if worth < limit:
            return T(title)
    return T("🌌 Император галактики")


def find_prop(u: dict, pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    for p in u.get("realty", []):
        if p["id"] == pid:
            return p
    return None


def new_property(u: dict, key: str, price: int, debt: int = 0) -> dict:
    u["realty_seq"] = u.get("realty_seq", 0) + 1
    now = time.time()
    p = {
        "id": u["realty_seq"], "k": key, "tag": random.choice(TAGS), "up": 0,
        "cond": 100.0, "cond_t": now, "t": now, "pending": 0, "debt": debt, "paid": price,
    }
    props_of(u).append(p)
    return p


# ---------- Сбор аренды и события ----------


def roll_event(props: list, total: int):
    """Случайное событие при сборе аренды. Возвращает (новая сумма, текст или None)."""
    if not props or total <= 0 or random.random() > EVENT_CHANCE:
        return total, None
    p = random.choice(props)
    title = prop_title(p)
    _, _, _, base_price, rate = TYPE[p["k"]]
    now = time.time()
    kind = random.choice(["tip", "pipe", "thief", "rats", "treasure"])
    if kind == "tip":
        bonus = max(1, int(total * 0.1))
        return total + bonus, T('🎉 Жильцы в «{0}» устроили праздник и оставили чаевые: +{1}', title, bonus)
    if kind == "pipe":
        fee = min(total, max(10, int(base_price * 0.03)))
        p["cond"] = max(0.0, cond_now(p) - 20)
        p["cond_t"] = now
        return total - fee, T('🔧 В «{0}» прорвало трубу: ремонт −{1}, состояние упало', title, fee)
    if kind == "thief":
        if p["up"] >= MAX_UP:
            return total, T('🤖 Умный дом в «{0}» поймал воришек и вызвал охрану!', title)
        loss = int(total * 0.1)
        return total - loss, T('🕵 Воришки залезли в «{0}» и унесли {1}', title, loss)
    if kind == "rats":
        p["cond"] = max(0.0, cond_now(p) - 15)
        p["cond_t"] = now
        return total, T('🐀 В «{0}» завелись крысы — состояние ухудшилось', title)
    bonus = max(1, int(rate * random.randint(2, 8)))
    return total + bonus, T('💎 В стене «{0}» нашли клад: +{1}!', title, bonus)


def do_collect(u: dict):
    """Собирает аренду со всех объектов. Возвращает текст результата."""
    props = props_of(u)
    gross = 0
    paid_debt = 0
    for p in props:
        settle(p)
        income = p["pending"]
        p["pending"] = 0
        if p.get("debt", 0) > 0 and income > 0:
            pay = min(p["debt"], int(income * MORT_SHARE))
            p["debt"] -= pay
            paid_debt += pay
            income -= pay
        gross += income
    tax = int(gross * TAX)
    total = gross - tax
    total, event = roll_event(props, total)
    u["balance"] += total
    ctx.save_users()
    text = T('📦 Собрано аренды: {0} фишек\n(налог −{1}, ипотека −{2})\n💰 Баланс: {3}', total, tax, paid_debt, u["balance"])
    return f"{text}\n\n{event}" if event else text


# ---------- Вечеринка ----------


def do_party(u: dict):
    props = props_of(u)
    if not props:
        return False, T('🏘 Для вечеринки нужна хоть какая-то недвижимость: /realty')
    left = cooldown_left(u, "cd_party", PARTY_CD)
    if left > 0:
        return False, T('⏳ Гости ещё отсыпаются. Следующая вечеринка через {0}', left_text(left))
    p = max(props, key=lambda x: TYPE[x["k"]][3])
    cost = max(50, int(TYPE[p["k"]][3] * 0.03))
    if u["balance"] < cost:
        return False, T('Не хватает фишек 😕 Нужно {0}', cost)
    u["balance"] -= cost
    u["cd_party"] = time.time()
    title = prop_title(p)
    roll = random.random()
    if roll < 0.6:
        tip = int(cost * random.uniform(0.8, 2.6))
        u["balance"] += tip
        text = T('🎉 Вечеринка в «{0}» удалась! Гости скинулись на {1} (затраты {2})', title, tip, cost)
    elif roll < 0.8:
        fine = min(int(cost * 0.5), u["balance"])
        u["balance"] -= fine
        text = T('🚔 Соседи вызвали полицию! Штраф {0} (плюс затраты {1})', fine, cost)
    else:
        settle(p)
        p["cond"] = max(0.0, p["cond"] - 25)
        text = T('💥 Гости разнесли «{0}»! Состояние −25% (затраты {1})', title, cost)
    ctx.save_users()
    return True, text


# ---------- Экраны ----------


def back_button(owner: int, view: str = "main"):
    return InlineKeyboardButton(text=T('⬅️ Назад'), callback_data=f"rl:{owner}:{view}")


def with_note(text: str, note: str) -> str:
    return f"{text}\n\n{note}" if note else text


def main_text(u: dict, note: str = "") -> str:
    props = props_of(u)
    lines = [
        T('🏙 НЕДВИЖИМОСТЬ — {0}', rank_of(net_worth(u))),
        T('🏘 Объектов: {0}/{1}', len(props), MAX_PROPS),
        T('💎 Чистая стоимость: {0}', net_worth(u)),
        T('💵 Доход: ~{0} фишек в час (налог {1}%)', hourly(u), int(TAX * 100)),
        T('📦 К сбору: {0}', ready_total(u)),
    ]
    if total_debt(u):
        lines.append(T('💳 Долг по ипотеке: {0}', total_debt(u)))
    lines.append(T('💰 Баланс: {0}', u["balance"]))
    return with_note("\n".join(lines), note)


def main_keyboard(u: dict, owner: int):
    kb = InlineKeyboardBuilder()
    if ready_total(u) > 0:
        kb.button(text=T('📦 Собрать аренду ({0})', ready_total(u)), callback_data=f"rl:{owner}:col")
    kb.button(text=T('🏘 Рынок: купить'), callback_data=f"rl:{owner}:mkt")
    if props_of(u):
        kb.button(text=T('🔑 Мои объекты'), callback_data=f"rl:{owner}:mine")
        kb.button(text=T('🎉 Вечеринка'), callback_data=f"rl:{owner}:party")
        kb.button(text=T('🗺 Мой город'), callback_data=f"rl:{owner}:city")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


def market_text(u: dict, note: str = "") -> str:
    lines = [T('🏘 РЫНОК НЕДВИЖИМОСТИ (цены меняются каждый день)'), T('💰 Баланс: {0}', u["balance"]), ""]
    for key, emoji, name, base, rate in TYPES:
        mult = market_mult(key)
        trend = "📈" if mult > 1.02 else "📉" if mult < 0.98 else "➖"
        lines.append(T('{0} {1} {2} — {3} (доход {4}/ч)', emoji, T(name), trend, buy_price(key), rate))
    return with_note("\n".join(lines), note)


def market_keyboard(owner: int):
    kb = InlineKeyboardBuilder()
    for key, emoji, name, _, _ in TYPES:
        kb.button(text=f"{emoji} {T(name)} — {buy_price(key)}", callback_data=f"rl:{owner}:b:{key}")
    kb.adjust(1)
    kb.row(back_button(owner))
    return kb.as_markup()


def confirm_text(u: dict, key: str) -> str:
    _, emoji, name, base, rate = TYPE[key]
    price = buy_price(key)
    down = int(price * MORT_DOWN)
    return T(
        '{0} {1}\n💵 Доход: {2} фишек в час\n🏷 Цена сегодня: {3}\n💳 Ипотека: взнос {4}, остальное гасится с дохода\n💰 Баланс: {5}',
        emoji, T(name), rate, price, down, u["balance"],
    )


def confirm_keyboard(owner: int, key: str):
    price = buy_price(key)
    kb = InlineKeyboardBuilder()
    kb.button(text=T('💰 Купить за {0}', price), callback_data=f"rl:{owner}:buy:{key}")
    kb.button(text=T('💳 В ипотеку (взнос {0})', int(price * MORT_DOWN)), callback_data=f"rl:{owner}:mort:{key}")
    kb.adjust(1)
    kb.row(back_button(owner, "mkt"))
    return kb.as_markup()


def mine_text(u: dict, note: str = "") -> str:
    lines = [T('🔑 МОИ ОБЪЕКТЫ'), ""]
    for p in props_of(u):
        debt = T(' 💳{0}', p["debt"]) if p.get("debt") else ""
        lines.append(T('{0} — {1}/ч, 🔧{2}%{3}', prop_title(p), int(rate_now(p)), int(cond_now(p)), debt))
    return with_note("\n".join(lines), note)


def mine_keyboard(u: dict, owner: int):
    kb = InlineKeyboardBuilder()
    for p in props_of(u):
        kb.button(text=prop_title(p), callback_data=f"rl:{owner}:p:{p['id']}")
    kb.adjust(1)
    kb.row(back_button(owner))
    return kb.as_markup()


def upgrade_cost(p: dict) -> int:
    return int(TYPE[p["k"]][3] * 0.2 * (p["up"] + 1))


def repair_cost(p: dict) -> int:
    return max(10, int(TYPE[p["k"]][3] * 0.08 * (100 - cond_now(p)) / 100))


def prop_text(p: dict, note: str = "") -> str:
    lines = [
        prop_title(p),
        T('💵 Доход: {0}/ч (база {1}, улучшений {2}/{3})', int(rate_now(p)), TYPE[p["k"]][4], p["up"], MAX_UP),
        T('🔧 Состояние: {0}%', int(cond_now(p))),
        T('📦 Накоплено: {0}', ready(p)),
        T('🏷 Продать сейчас: {0}', sell_price(p)),
    ]
    if p.get("debt"):
        lines.append(T('💳 Долг по ипотеке: {0}', p["debt"]))
    return with_note("\n".join(lines), note)


def prop_keyboard(p: dict, owner: int):
    kb = InlineKeyboardBuilder()
    if p["up"] < MAX_UP:
        kb.button(text=T('⬆️ {0} — {1}', T(UP_NAMES[p["up"]]), upgrade_cost(p)), callback_data=f"rl:{owner}:up:{p['id']}")
    if cond_now(p) < 95:
        kb.button(text=T('🔧 Ремонт — {0}', repair_cost(p)), callback_data=f"rl:{owner}:rep:{p['id']}")
    kb.button(text=T('💸 Продать'), callback_data=f"rl:{owner}:sell:{p['id']}")
    kb.adjust(1)
    kb.row(back_button(owner, "mine"))
    return kb.as_markup()


def sell_text(p: dict) -> str:
    proceeds = max(0, sell_price(p) - p.get("debt", 0)) + ready(p)
    return T('💸 Продать «{0}»?\n🏷 Цена: {1}\n💳 Долг банку: {2}\n📦 Накопленная аренда: {3}\n💰 Ты получишь: {4}', prop_title(p), sell_price(p), p.get("debt", 0), ready(p), proceeds)


def sell_keyboard(p: dict, owner: int):
    kb = InlineKeyboardBuilder()
    kb.button(text=T('✅ Да, продать'), callback_data=f"rl:{owner}:sellok:{p['id']}")
    kb.button(text=T('❌ Нет'), callback_data=f"rl:{owner}:p:{p['id']}")
    kb.adjust(2)
    return kb.as_markup()


def city_text(u: dict, owner_name: str) -> str:
    props = props_of(u)
    slots = max(MAX_PROPS, len(props))
    filler = ["🌳", "🌲", "🌳", "🌷", "⛲", "🚏"]
    cells = [TYPE[p["k"]][1] for p in props]
    cells += [filler[i % len(filler)] for i in range(len(cells), slots)]
    rows = ["".join(cells[i:i + 6]) for i in range(0, len(cells), 6)]
    return T('🗺 ГОРОД «{0}»\n{1}\n\n{2}\n🏘 Объектов: {3} | 💎 {4}', owner_name, rank_of(net_worth(u)), "\n".join(rows), len(props), net_worth(u))


def city_keyboard(owner: int):
    kb = InlineKeyboardBuilder()
    kb.row(back_button(owner))
    return kb.as_markup()


# ---------- Команды ----------


@router.message(Command("realty"))
async def realty_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    await message.answer(main_text(u), reply_markup=main_keyboard(u, message.from_user.id))


@router.message(Command("rent"))
async def rent_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    if ready_total(u) <= 0:
        await message.answer(T('🏘 Пока нечего собирать. Купи недвижимость: /realty'), reply_markup=ctx.del_kb(message.from_user.id))
        return
    await message.answer(do_collect(u), reply_markup=ctx.del_kb(message.from_user.id))


@router.message(Command("party"))
async def party_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    _, text = do_party(u)
    await message.answer(text, reply_markup=ctx.del_kb(message.from_user.id))


@router.message(Command("city"))
async def city_cmd(message: Message):
    me = ctx.ensure_user(message.from_user)
    reply = message.reply_to_message
    target, name = me, me["name"]
    if reply and reply.from_user and not reply.from_user.is_bot and reply.from_user.id != message.from_user.id:
        other = ctx.users.get(reply.from_user.id)
        if other is None or not other.get("realty"):
            await message.answer(T('У этого игрока пока нет недвижимости 🏚'), reply_markup=ctx.del_kb(message.from_user.id))
            return
        target, name = other, other["name"]
    elif not me.get("realty"):
        await message.answer(T('🏚 Твой город пока пуст. Начни с /realty'), reply_markup=ctx.del_kb(message.from_user.id))
        return
    await message.answer(city_text(target, name), reply_markup=ctx.del_kb(message.from_user.id))


@router.message(Command("toprealty"))
async def toprealty_cmd(message: Message):
    ctx.ensure_user(message.from_user)
    ranking = sorted(
        ((net_worth(u), u) for u in ctx.users.values() if u.get("realty")),
        key=lambda x: x[0], reverse=True,
    )[:10]
    if not ranking:
        await message.answer(T('Пока ни у кого нет недвижимости. Стань первым: /realty'), reply_markup=ctx.del_kb(message.from_user.id))
        return
    medals = ["🥇", "🥈", "🥉"]
    lines = [T('🏙 ТОП ВЛАДЕЛЬЦЕВ НЕДВИЖИМОСТИ'), ""]
    for i, (worth, u) in enumerate(ranking):
        place = medals[i] if i < 3 else f"{i + 1}."
        name = f"{u['title']} {u['name']}" if u.get("title") else u["name"]
        lines.append(T('{0} {1} — {2} 💎 ({3} объектов)', place, name, worth, len(u["realty"])))
    await message.answer("\n".join(lines), reply_markup=ctx.del_kb(message.from_user.id))


# ---------- Кнопки ----------


@router.callback_query(F.data.startswith("rl:"))
async def realty_callback(call: CallbackQuery):
    parts = call.data.split(":")
    owner, action = int(parts[1]), parts[2]
    arg = parts[3] if len(parts) > 3 else None
    if call.from_user.id != owner:
        await call.answer(T('Это не твоя недвижимость, напиши /realty 🙂'), show_alert=True)
        return
    u = ctx.ensure_user(call.from_user)
    props = props_of(u)
    note = ""
    view, view_arg = "main", None

    if action == "main":
        pass
    elif action == "mkt":
        view = "mkt"
    elif action == "mine":
        view = "mine"
    elif action == "city":
        view = "city"
    elif action == "b":
        if arg not in TYPE:
            await call.answer()
            return
        view, view_arg = "confirm", arg
    elif action in ("buy", "mort"):
        if arg not in TYPE:
            await call.answer()
            return
        if len(props) >= MAX_PROPS:
            await call.answer(T('Больше {0} объектов не поместится в городе', MAX_PROPS), show_alert=True)
            return
        price = buy_price(arg)
        down = price if action == "buy" else int(price * MORT_DOWN)
        if u["balance"] < down:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', down), show_alert=True)
            return
        u["balance"] -= down
        p = new_property(u, arg, price, debt=price - down)
        note = T('🎉 Поздравляем с покупкой: {0}!', prop_title(p))
        ctx.save_users()
    elif action == "col":
        if ready_total(u) <= 0:
            await call.answer(T('Пока нечего собирать'), show_alert=True)
            return
        note = do_collect(u)
    elif action == "party":
        _, note = do_party(u)
    elif action in ("p", "up", "rep", "sell", "sellok"):
        p = find_prop(u, arg)
        if p is None:
            await call.answer(T('Такого объекта уже нет'), show_alert=True)
            return
        view, view_arg = "prop", p
        if action == "up":
            if p["up"] >= MAX_UP:
                await call.answer(T('Уже максимальное улучшение'), show_alert=True)
                return
            cost = upgrade_cost(p)
            if u["balance"] < cost:
                await call.answer(T('Не хватает фишек 😕 Нужно {0}', cost), show_alert=True)
                return
            settle(p)
            u["balance"] -= cost
            p["up"] += 1
            note = T('✅ Готово: {0}', T(UP_NAMES[p["up"] - 1]))
        elif action == "rep":
            cost = repair_cost(p)
            if cond_now(p) >= 95:
                await call.answer(T('Ремонт не нужен'), show_alert=True)
                return
            if u["balance"] < cost:
                await call.answer(T('Не хватает фишек 😕 Нужно {0}', cost), show_alert=True)
                return
            settle(p)
            u["balance"] -= cost
            p["cond"] = 100.0
            note = T('🔧 Объект как новенький!')
        elif action == "sell":
            view = "sell"
        elif action == "sellok":
            proceeds = max(0, sell_price(p) - p.get("debt", 0)) + ready(p)
            title = prop_title(p)
            props.remove(p)
            u["balance"] += proceeds
            note = T('💸 «{0}» продан. Получено: {1} фишек', title, proceeds)
            view, view_arg = "main", None
    else:
        await call.answer()
        return

    ctx.save_users()
    await call.answer()
    if view == "mkt":
        text, markup = market_text(u, note), market_keyboard(owner)
    elif view == "confirm":
        text, markup = confirm_text(u, view_arg), confirm_keyboard(owner, view_arg)
    elif view == "mine":
        text, markup = (mine_text(u, note), mine_keyboard(u, owner)) if props else (main_text(u, note), main_keyboard(u, owner))
    elif view == "prop":
        text, markup = prop_text(view_arg, note), prop_keyboard(view_arg, owner)
    elif view == "sell":
        text, markup = sell_text(view_arg), sell_keyboard(view_arg, owner)
    elif view == "city":
        text, markup = city_text(u, u["name"]), city_keyboard(owner)
    else:
        text, markup = main_text(u, note), main_keyboard(u, owner)
    await safe_edit(call.message, text, markup)