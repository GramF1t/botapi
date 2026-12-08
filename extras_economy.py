"""Добыча (/mine, /fish), ферма и улучшения (/farm, /tools, /collect),
ежедневные задания (/quests) и достижения (/achievements)."""
import random
import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from extras_core import T, ctx, cooldown_left, left_text, safe_edit, today

router = Router()

MAX_TOOL = 3
PICK_COSTS = [500, 2000, 8000]   # цена улучшения кирки до уровня 1, 2, 3
ROD_COSTS = [500, 2000, 8000]    # то же для удочки
PLOT_BASE_COST = 300             # грядка №n стоит 300 * n
MAX_PLOTS = 10
PLOT_INCOME = 10                 # фишек в час с одной грядки
FARM_CAP_HOURS = 12              # дольше 12 часов урожай не копится
LOCK_COST = 400                  # замок от грабителей (см. /rob)

# (название находки, множитель награды, вес шанса)
GATHER = {
    "mine": {
        "cd": 120, "level": "pick", "count": "mined",
        "finds": [
            ("🪨 Камень", 1, 50), ("⚫ Уголь", 1.5, 30), ("🔩 Железо", 2.5, 15),
            ("🥇 Золото", 5, 4), ("💎 Алмаз", 15, 1),
        ],
    },
    "fish": {
        "cd": 90, "level": "rod", "count": "fished",
        "finds": [
            ("🥾 Старый ботинок", 0.2, 10), ("🐟 Карась", 1, 45), ("🐠 Окунь", 1.8, 28),
            ("🐡 Щука", 3, 14), ("🦈 Акула", 8, 3),
        ],
    },
}

# ---------- Ежедневные задания ----------
# (ключ, название, цель, награда)
QUESTS = [
    ("play", "🎮 Сыграй 5 игр", 5, 300),
    ("win", "🏅 Выиграй 2 раза", 2, 400),
    ("gather", "⛏ Добудь ресурсы 3 раза", 3, 200),
]


def quest_state(u: dict) -> dict:
    """Задания на сегодня; новый день — новый прогресс."""
    q = u.get("q")
    if not q or q.get("day") != today():
        q = {
            "day": today(),
            "gather": 0,
            "base_games": u.get("games", 0),
            "base_wins": u.get("wins", 0),
            "claimed": [],
        }
        u["q"] = q
    return q


def quest_value(u: dict, q: dict, key: str) -> int:
    if key == "play":
        return u.get("games", 0) - q["base_games"]
    if key == "win":
        return u.get("wins", 0) - q["base_wins"]
    return q["gather"]


def quests_text(u: dict, note: str = "") -> str:
    q = quest_state(u)
    lines = [T('📋 ЗАДАНИЯ НА СЕГОДНЯ'), ""]
    for key, title, target, reward in QUESTS:
        done = quest_value(u, q, key)
        if key in q["claimed"]:
            mark = "🏁"
        elif done >= target:
            mark = "✅"
        else:
            mark = "⬜"
        lines.append(T('{0} {1} — {2}/{3} (+{4})', mark, T(title), min(done, target), target, reward))
    lines.append("")
    lines.append(T('Игры и победы считаются в любых играх бота. Новые задания — каждый день.'))
    text = "\n".join(lines)
    return f"{text}\n\n{note}" if note else text


def quests_keyboard(u: dict, owner: int):
    q = quest_state(u)
    kb = InlineKeyboardBuilder()
    for key, title, target, reward in QUESTS:
        if key not in q["claimed"] and quest_value(u, q, key) >= target:
            kb.button(text=T('🎁 Забрать +{0}', reward), callback_data=f"exq:{owner}:{key}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


@router.message(Command("quests"))
async def quests_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    owner = message.from_user.id
    await message.answer(quests_text(u), reply_markup=quests_keyboard(u, owner))


@router.callback_query(F.data.startswith("exq:"))
async def quests_callback(call: CallbackQuery):
    _, owner_text, key = call.data.split(":")
    if call.from_user.id != int(owner_text):
        await call.answer(T('Это не твои задания, напиши /quests 🙂'), show_alert=True)
        return
    u = ctx.ensure_user(call.from_user)
    q = quest_state(u)
    quest = next((x for x in QUESTS if x[0] == key), None)
    if quest is None or key in q["claimed"] or quest_value(u, q, key) < quest[2]:
        await call.answer(T('Награда недоступна'), show_alert=True)
        return
    u["balance"] += quest[3]
    q["claimed"].append(key)
    ctx.save_users()
    note = T('🎁 Получено {0} фишек!', quest[3])
    await call.answer(note)
    await safe_edit(call.message, quests_text(u, note), quests_keyboard(u, call.from_user.id))


# ---------- Добыча: /mine и /fish ----------


def count_gather(u: dict):
    quest_state(u)["gather"] += 1


async def do_gather(message: Message, kind: str):
    cfg = GATHER[kind]
    u = ctx.ensure_user(message.from_user)
    cd_key = f"cd_{kind}"
    left = cooldown_left(u, cd_key, cfg["cd"])
    if left > 0:
        await message.answer(T('⏳ Подожди ещё {0}', left_text(left)), reply_markup=ctx.del_kb(message.from_user.id))
        return
    level = min(u.get(cfg["level"], 0), MAX_TOOL)
    name, mult, _ = random.choices(cfg["finds"], weights=[f[2] for f in cfg["finds"]])[0]
    reward = max(1, int(random.randint(15, 40) * (1 + level) * mult))
    u["balance"] += reward
    u[cd_key] = time.time()
    u[cfg["count"]] = u.get(cfg["count"], 0) + 1
    count_gather(u)
    ctx.save_users()
    await message.answer(
        T('{0}\n💰 +{1} фишек\nБаланс: {2}', T(name), reward, u["balance"]),
        reply_markup=ctx.del_kb(message.from_user.id),
    )


@router.message(Command("mine"))
async def mine_cmd(message: Message):
    await do_gather(message, "mine")


@router.message(Command("fish"))
async def fish_cmd(message: Message):
    await do_gather(message, "fish")


# ---------- Ферма и улучшения: /farm, /tools, /collect ----------


def farm_accrued(u: dict) -> int:
    plots = u.get("plots", 0)
    last = u.get("farm_last", 0)
    if not plots or not last:
        return 0
    hours = min((time.time() - last) / 3600, FARM_CAP_HOURS)
    return int(plots * PLOT_INCOME * hours)


def farm_ready(u: dict) -> int:
    return u.get("farm_pending", 0) + farm_accrued(u)


def farm_settle(u: dict):
    """Переносит накопленное в «ожидающее» (перед покупкой грядки) и сбрасывает таймер."""
    u["farm_pending"] = farm_ready(u)
    u["farm_last"] = time.time()


def tools_text(u: dict, note: str = "") -> str:
    lines = [
        T('🛠 ИНВЕНТАРЬ И ФЕРМА'),
        T('💰 Баланс: {0}', u["balance"]),
        "",
        T('⛏ Кирка: ур. {0}/{1}', u.get("pick", 0), MAX_TOOL),
        T('🎣 Удочка: ур. {0}/{1}', u.get("rod", 0), MAX_TOOL),
        T('🌾 Грядок: {0}/{1} (по {2} фишек в час, копится до {3} ч)', u.get("plots", 0), MAX_PLOTS, PLOT_INCOME, FARM_CAP_HOURS),
        T('📦 Готово к сбору: {0}', farm_ready(u)),
        T('🔒 Замков от грабителей: {0}', u.get("locks", 0)),
    ]
    text = "\n".join(lines)
    return f"{text}\n\n{note}" if note else text


def tools_keyboard(u: dict, owner: int):
    kb = InlineKeyboardBuilder()
    ready = farm_ready(u)
    if ready > 0:
        kb.button(text=T('📦 Собрать урожай ({0})', ready), callback_data=f"exe:{owner}:collect")
    pick = u.get("pick", 0)
    if pick < MAX_TOOL:
        kb.button(text=T('⛏ Кирка → ур.{0} — {1}', pick + 1, PICK_COSTS[pick]), callback_data=f"exe:{owner}:pick")
    rod = u.get("rod", 0)
    if rod < MAX_TOOL:
        kb.button(text=T('🎣 Удочка → ур.{0} — {1}', rod + 1, ROD_COSTS[rod]), callback_data=f"exe:{owner}:rod")
    plots = u.get("plots", 0)
    if plots < MAX_PLOTS:
        kb.button(text=T('🌾 Грядка — {0}', PLOT_BASE_COST * (plots + 1)), callback_data=f"exe:{owner}:plot")
    kb.button(text=T('🔒 Замок — {0}', LOCK_COST), callback_data=f"exe:{owner}:lock")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


async def show_tools(message: Message):
    u = ctx.ensure_user(message.from_user)
    await message.answer(tools_text(u), reply_markup=tools_keyboard(u, message.from_user.id))


@router.message(Command("farm"))
async def farm_cmd(message: Message):
    await show_tools(message)


@router.message(Command("tools"))
async def tools_cmd(message: Message):
    await show_tools(message)


@router.message(Command("collect"))
async def collect_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    total = farm_ready(u)
    if total <= 0:
        await message.answer(T('🌾 Пока нечего собирать. Купи грядки в /farm и подожди немного.'), reply_markup=ctx.del_kb(message.from_user.id))
        return
    u["balance"] += total
    u["farm_pending"] = 0
    u["farm_last"] = time.time()
    ctx.save_users()
    await message.answer(T('📦 Собрано: {0} фишек\nБаланс: {1}', total, u["balance"]), reply_markup=ctx.del_kb(message.from_user.id))


@router.callback_query(F.data.startswith("exe:"))
async def tools_callback(call: CallbackQuery):
    _, owner_text, key = call.data.split(":")
    if call.from_user.id != int(owner_text):
        await call.answer(T('Это не твоё меню, напиши /farm 🙂'), show_alert=True)
        return
    u = ctx.ensure_user(call.from_user)

    if key in ("pick", "rod"):
        costs = PICK_COSTS if key == "pick" else ROD_COSTS
        level = u.get(key, 0)
        if level >= MAX_TOOL:
            await call.answer(T('Уже максимальный уровень'), show_alert=True)
            return
        cost = costs[level]
        if u["balance"] < cost:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', cost), show_alert=True)
            return
        u["balance"] -= cost
        u[key] = level + 1
        note = T('✅ Улучшено! Теперь уровень {0}', level + 1)
    elif key == "plot":
        plots = u.get("plots", 0)
        if plots >= MAX_PLOTS:
            await call.answer(T('Больше грядок не поместится'), show_alert=True)
            return
        cost = PLOT_BASE_COST * (plots + 1)
        if u["balance"] < cost:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', cost), show_alert=True)
            return
        farm_settle(u)
        u["balance"] -= cost
        u["plots"] = plots + 1
        note = T('🌾 Новая грядка куплена!')
    elif key == "lock":
        if u["balance"] < LOCK_COST:
            await call.answer(T('Не хватает фишек 😕 Нужно {0}', LOCK_COST), show_alert=True)
            return
        u["balance"] -= LOCK_COST
        u["locks"] = u.get("locks", 0) + 1
        note = T('🔒 Замок куплен! Он остановит одну попытку ограбления.')
    elif key == "collect":
        total = farm_ready(u)
        if total <= 0:
            await call.answer(T('Пока нечего собирать'), show_alert=True)
            return
        u["balance"] += total
        u["farm_pending"] = 0
        u["farm_last"] = time.time()
        note = T('📦 Собрано: {0} фишек', total)
    else:
        await call.answer()
        return

    ctx.save_users()
    await call.answer(note)
    await safe_edit(call.message, tools_text(u, note), tools_keyboard(u, call.from_user.id))


# ---------- Достижения ----------

ACHIEVEMENTS = [
    ("🎮 Новичок: 10 игр", lambda u: u.get("games", 0) >= 10),
    ("🔥 Игроман: 100 игр", lambda u: u.get("games", 0) >= 100),
    ("💰 Богач: 10 000 фишек", lambda u: u.get("balance", 0) >= 10000),
    ("💎 Везунчик: выигрыш 1000+", lambda u: u.get("best", 0) >= 1000),
    ("⛏ Шахтёр: 50 раз копал", lambda u: u.get("mined", 0) >= 50),
    ("🎣 Рыбак: 50 раз рыбачил", lambda u: u.get("fished", 0) >= 50),
    ("🌾 Фермер: 5 грядок", lambda u: u.get("plots", 0) >= 5),
    ("🐾 Хозяин питомца", lambda u: bool(u.get("pet"))),
    ("🏢 Бизнесмен: свой бизнес с доходом", lambda u: bool((u.get("biz") or {}).get("income"))),
    ("🏘 Домовладелец: 3 объекта недвижимости", lambda u: len(u.get("realty", [])) >= 3),
    ("🏝 Магнат: свой частный остров", lambda u: any(p.get("k") == "island" for p in u.get("realty", []))),
    ("🦹 Вор: 3 удачных ограбления", lambda u: u.get("robbed", 0) >= 3),
    ("🧠 Умник: 10 верных ответов", lambda u: u.get("quiz_ok", 0) >= 10),
]


@router.message(Command("achievements"))
async def achievements_cmd(message: Message):
    u = ctx.ensure_user(message.from_user)
    got = [bool(check(u)) for _, check in ACHIEVEMENTS]
    lines = [T('🏅 ДОСТИЖЕНИЯ ({0}/{1})', sum(got), len(ACHIEVEMENTS)), ""]
    for (title, _), ok in zip(ACHIEVEMENTS, got):
        lines.append(f"{'✅' if ok else '🔒'} {T(title)}")
    await message.answer("\n".join(lines), reply_markup=ctx.del_kb(message.from_user.id))