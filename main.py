import asyncio
import contextvars
import datetime
import itertools
import json
import logging
import os
import random
import time
from collections import Counter

from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("TOKEN")

if not TOKEN:
    raise RuntimeError("Не найден TOKEN в .env")

# Твой Telegram ID — только у этого аккаунта будет доступ к /starton и админ-командам.
# Узнать свой ID можно у бота @userinfobot. Впиши его в .env: OWNER_ID=123456789
OWNER_ID = int(os.getenv("OWNER_ID", "0") or "0")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

# =====================================================================
#                 ЯЗЫКИ (автоопределение по настройкам Telegram)
# =====================================================================
# Исходные тексты в коде написаны по-русски. Переводы лежат в translations.py.
# T("русский текст", ...) возвращает текст на языке текущего пользователя.

from translations import CATALOG  # noqa: E402

LANG = contextvars.ContextVar("lang", default="ru")
SUPPORTED_LANGS = ("ru", "uk", "en")
LANG_TITLES = {"ru": "🇷🇺 Русский", "uk": "🇺🇦 Українська", "en": "🇬🇧 English"}
LANG_PROMPT = "🌐 Язык / Мова / Language"
RU_CODES = ("ru", "be", "kk", "ky", "tg", "tk", "uz", "tt")


def code_to_lang(code) -> str:
    """Telegram language_code -> один из наших языков."""
    code = (code or "").lower()
    if code.startswith("uk"):
        return "uk"
    if code.split("-")[0] in RU_CODES:
        return "ru"
    return "en"


def lang_of_user_id(user_id: int, code=None) -> str:
    """Язык игрока: сначала его ручной выбор (/lang), иначе язык Telegram."""
    u = users.get(user_id) or {}
    if u.get("lang_choice") in SUPPORTED_LANGS:
        return u["lang_choice"]
    return code_to_lang(code or u.get("tg_lang"))


def T(text: str, *args) -> str:
    """Перевод на язык текущего пользователя. Нет перевода — остаётся русский текст."""
    lang = LANG.get()
    if lang != "ru":
        text = CATALOG.get(lang, {}).get(text, text)
    return text.format(*args) if args else text


class LangMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        tg_user = data.get("event_from_user")
        if tg_user is not None:
            LANG.set(lang_of_user_id(tg_user.id, tg_user.language_code))
        return await handler(event, data)


dp.message.outer_middleware(LangMiddleware())
dp.callback_query.outer_middleware(LangMiddleware())


def is_owner(uid: int) -> bool:
    return OWNER_ID != 0 and uid == OWNER_ID


class BanMiddleware(BaseMiddleware):
    """Полностью игнорирует сообщения и нажатия кнопок от забаненных игроков."""

    async def __call__(self, handler, event, data):
        tg_user = data.get("event_from_user")
        if tg_user is not None and not is_owner(tg_user.id):
            u = users.get(tg_user.id)
            if u and u.get("banned"):
                return
        return await handler(event, data)


dp.message.outer_middleware(BanMiddleware())
dp.callback_query.outer_middleware(BanMiddleware())

START_BALANCE = 1000
DEFAULT_BET = 10
POKER_BETS = [10, 50, 100, 500]
DB_FILE = "users.json"
DAILY_COOLDOWN = 24 * 60 * 60

# Звуки лежат в папке sounds рядом с main.py (формат .ogg).
# Хочешь свои звуки — просто замени файлы с теми же именами.
SOUNDS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sounds")


async def play_sound(chat_id: int, name, u: dict = None):
    """Отправляет звук голосовым сообщением. Если файла нет или звук выключен — молча пропускает."""
    if not name:
        return
    if u is not None and not u.get("sound", True):
        return
    path = os.path.join(SOUNDS_DIR, f"{name}.ogg")
    if not os.path.exists(path):
        return
    try:
        await bot.send_voice(chat_id, FSInputFile(path), reply_markup=del_kb())
    except Exception:
        logging.exception("Не удалось отправить звук %s", name)


def sound_for(payout: int, bet: int, jackpot: bool = False):
    """Какой звук проиграть по результату одиночной игры."""
    if jackpot:
        return "jackpot"
    if payout > bet:
        return "win"
    if payout < bet:
        return "lose"
    return None

# =====================================================================
#                           ХРАНИЛИЩЕ ИГРОКОВ
# =====================================================================

try:
    with open(DB_FILE, "r", encoding="utf-8") as f:
        users = {int(k): v for k, v in json.load(f).items()}
except (FileNotFoundError, json.JSONDecodeError):
    users = {}


def save_users():
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False)


def ensure_user(tg_user) -> dict:
    name = tg_user.full_name or tg_user.username or str(tg_user.id)
    u = users.get(tg_user.id)
    if u is None:
        u = {
            "balance": START_BALANCE,
            "name": name,
            "games": 0,
            "wins": 0,
            "best": 0,
            "last_daily": 0,
            "sound": True,
            "tg_lang": tg_user.language_code,
        }
        users[tg_user.id] = u
        save_users()
    elif u.get("name") != name or u.get("tg_lang") != tg_user.language_code:
        u["name"] = name
        u["tg_lang"] = tg_user.language_code
        save_users()
    return u


def take_bet(u: dict, bet: int):
    u["balance"] -= bet
    save_users()


def give_payout(u: dict, bet: int, payout: int):
    """Начисляет выигрыш (payout — вся сумма, которую получает игрок) и пишет статистику."""
    if payout == 0 and bet > 0 and u.get("insurance", 0) > 0:
        u["insurance"] -= 1  # сработала страховка
        payout = bet // 2
    u["balance"] += payout
    u["games"] += 1
    if payout > bet:
        u["wins"] += 1
        u["best"] = max(u["best"], payout - bet)
    save_users()


def parse_bet(text, u: dict):
    """Возвращает (ставка, ошибка)."""
    if not text:
        bet = DEFAULT_BET
    elif text.lower() in ("all", "allin", "all-in", "max", "всё", "все", "усе", "ва-банк", "вабанк", "макс"):
        bet = u["balance"]
    else:
        try:
            bet = int(text)
        except ValueError:
            return None, T('Ставка должна быть числом, например: 50 (или «всё»)')
    if bet <= 0:
        return None, T('Ставка должна быть больше нуля 🙃')
    if bet > u["balance"]:
        return None, T('Не хватает фишек 😕 У тебя {0}', u['balance'])
    return bet, None


# =====================================================================
#                              КАРТЫ
# =====================================================================

RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
SUITS = ["♠️", "♥️", "♦️", "♣️"]


def new_deck():
    deck = [(r, s) for r in RANKS for s in SUITS]
    random.shuffle(deck)
    return deck


def format_hand(hand):
    return "  ".join(f"{r}{s}" for r, s in hand)


# =====================================================================
#                         СПРАВКА И ПРОФИЛЬ
# =====================================================================

HELP_TEXT = (
    "🎰 КАЗИНО-БОТ 🎰\n\n"
    "🎮 Игры (ставка необязательна, по умолчанию 10; можно писать «всё»):\n"
    "/slot 50 — игровой автомат 🎰\n"
    "/dice 50 — кубики против бота 🎲\n"
    "/darts 50 — дартс 🎯\n"
    "/basket 50 — баскетбол 🏀\n"
    "/football 50 — футбол ⚽\n"
    "/bowling 50 — боулинг 🎳\n"
    "/coin 50 орёл — монетка 🪙\n"
    "/roulette 50 красное — рулетка (красное, чёрное или число 0-36)\n"
    "/wheel 50 — колесо фортуны 🎡\n"
    "/blackjack 50 — блэкджек (21) 🃏\n"
    "/poker — видеопокер ♠️\n\n"
    "⚔️ Дуэли 1 на 1 (в группе; можно ответить на сообщение игрока, чтобы вызвать именно его):\n"
    "/duel 50 — кубики 🎲\n"
    "/rps 50 — камень-ножницы-бумага ✂️\n"
    "/shoot 50 — дуэль на револьверах 🤠 (кто быстрее нажмёт)\n"
    "/higher 50 — кто вытянет старшую карту 🃏\n"
    "/dartsduel 50 — дуэль в дартс 🎯\n"
    "/basketduel 50 — дуэль в баскетбол 🏀\n"
    "/arm 50 — армрестлинг 💪 (кто быстрее нажмёт, когда начнётся раунд)\n\n"
    "🃏 Дурак онлайн (2–4 игрока, в группе; карты приходят каждому в личку от бота):\n"
    "/durak 50 — создать игру со ставкой\n\n"
    "🎲 Техасский холдем (2–6 игроков, в группе; карты и ходы — в личке от бота):\n"
    "/texas 200 — создать игру с бай-ином\n\n"
    "💰 Фишки:\n"
    "/balance — баланс\n"
    "/daily — ежедневный бонус 🎁\n"
    "/bonus — помощь, когда всё проиграл\n"
    "/give 100 — перевести фишки (ответом на сообщение игрока)\n"
    "/shop — магазин за фишки 🛒\n"
    "/code — ввести секретный код 🔢\n"
    "/top — таблица лидеров 🏆\n"
    "/profile — твоя статистика\n"
    "/sound — включить или выключить звуки 🔊\n"
    "/lang — сменить язык 🌐\n\n"
    "⛏ Добыча и ферма:\n"
    "/mine — копать ⛏\n"
    "/fish — рыбачить 🎣\n"
    "/farm — ферма, грядки и улучшения 🌾\n"
    "/collect — собрать урожай 📦\n"
    "/business Название — свой бизнес 🏢 (доход каждые 12 часов)\n"
    "/quests — задания на день 📋\n"
    "/achievements — достижения 🏅\n\n"
    "🐾 Питомец и мини-игры:\n"
    "/pet — твой питомец\n"
    "/petbattle 50 — бой питомцев (в группе)\n"
    "/quiz — викторина 🧠\n"
    "/hangman — виселица 🔤\n"
    "/ttt 50 — крестики-нолики (в группе) ❌⭕\n"
    "/rob — ограбить игрока (ответом на сообщение) 🦹\n\n"
    "😄 Приколюхи:\n"
    "/luck — твоя удача сегодня 🍀\n"
    "/8ball вопрос — магический шар 🎱\n"
    "/joke — шутка про казино\n"
    "/choose пицца, суши, шаурма — выбрать за тебя\n"
    "/roll 1 100 — случайное число\n"
    "/fortune — предсказание 🥠\n"
    "/compliment — комплимент 💐 (можно ответом на сообщение)\n"
    "/roast — дружеская подколка 😈 (можно ответом на сообщение)\n"
    "/rate что-то — оценка от 0 до 10 ⭐\n"
    "/iq — твой IQ сегодня 🧠\n"
    "/ship имя1 имя2 — совместимость 💘\n"
    "/who вопрос — угадаю, кто это 🔮\n"
    "/fact — интересный факт про казино 🎓"
)


@dp.message(CommandStart())
async def start_handler(message: Message):
    u = ensure_user(message.from_user)
    await message.answer_dice(emoji="🎰")
    await message.answer(T('Привет, {0}! У тебя {1} фишек 💰\n\n{2}', u['name'], u['balance'], T(HELP_TEXT)), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("help"))
async def help_handler(message: Message):
    await message.answer(T(HELP_TEXT), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("balance"))
async def balance_handler(message: Message):
    u = ensure_user(message.from_user)
    await message.answer(T('💰 Твой баланс: {0} фишек', u['balance']), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("profile"))
async def profile_handler(message: Message):
    u = ensure_user(message.from_user)
    rate = round(u["wins"] / u["games"] * 100) if u["games"] else 0
    await message.answer(
        T('👤 {0}\n\n💰 Баланс: {1}\n🎮 Игр сыграно: {2}\n🏅 Побед: {3} ({4}%)\n💎 Лучший выигрыш: {5}', display_name(u), u['balance'], u['games'], u['wins'], rate, u['best']), reply_markup=del_kb(message.from_user.id)
    )


@dp.message(Command("sound"))
async def sound_handler(message: Message):
    u = ensure_user(message.from_user)
    u["sound"] = not u.get("sound", True)
    save_users()
    await message.answer(T('🔊 Звуки включены') if u["sound"] else T('🔇 Звуки выключены'), reply_markup=del_kb(message.from_user.id))


def del_kb(owner_id: int = 0) -> InlineKeyboardMarkup:
    """Кнопка «Удалить» под сообщением бота. owner_id=0 — удалить может любой."""
    kb = InlineKeyboardBuilder()
    kb.button(text=T('🗑 Удалить'), callback_data=f"del:{owner_id}")
    return kb.as_markup()


@dp.callback_query(F.data.startswith("del:"))
async def delete_callback(call: CallbackQuery):
    owner = int(call.data.split(":")[1])
    in_private = call.message.chat.type == "private"
    if not in_private and owner and call.from_user.id != owner:
        await call.answer(T('Удалить может только тот, кто вызвал команду'), show_alert=True)
        return
    try:
        await call.message.delete()
    except TelegramBadRequest:
        await call.answer(T('Не получилось удалить сообщение'), show_alert=True)
        return
    await call.answer()


@dp.message(Command("lang"))
async def lang_handler(message: Message):
    ensure_user(message.from_user)
    kb = InlineKeyboardBuilder()
    for code, title in LANG_TITLES.items():
        kb.button(text=title, callback_data=f"lang:{code}")
    kb.button(text=T('🔄 Авто (как в Telegram)'), callback_data="lang:auto")
    kb.adjust(1)
    await message.answer(LANG_PROMPT, reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("lang:"))
async def lang_callback(call: CallbackQuery):
    u = ensure_user(call.from_user)
    code = call.data.split(":")[1]
    if code == "auto":
        u.pop("lang_choice", None)
    elif code in SUPPORTED_LANGS:
        u["lang_choice"] = code
    else:
        await call.answer()
        return
    save_users()
    LANG.set(lang_of_user_id(call.from_user.id, call.from_user.language_code))
    await call.message.edit_text(T('✅ Язык установлен: {0}', LANG_TITLES[LANG.get()]))
    await call.answer()


@dp.message(Command("top"))
async def top_handler(message: Message):
    ensure_user(message.from_user)
    ranking = sorted(users.values(), key=lambda x: x["balance"], reverse=True)[:10]
    medals = ["🥇", "🥈", "🥉"]
    lines = [T('🏆 ТОП ИГРОКОВ 🏆\n')]
    for i, u in enumerate(ranking):
        place = medals[i] if i < 3 else f"{i + 1}."
        lines.append(f"{place} {display_name(u)} — {u['balance']} 💰")
    await message.answer("\n".join(lines), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("daily"))
async def daily_handler(message: Message):
    u = ensure_user(message.from_user)
    passed = time.time() - u["last_daily"]
    if passed < DAILY_COOLDOWN:
        left = int(DAILY_COOLDOWN - passed)
        await message.answer(
            T('⏳ Бонус уже получен. Приходи через {0} ч {1} мин.', left // 3600, left % 3600 // 60), reply_markup=del_kb(message.from_user.id)
        )
        return
    amount = random.choice([100, 200, 300, 500, 500, 777, 1000])
    u["balance"] += amount
    u["last_daily"] = time.time()
    save_users()
    extra = T(' 🎉 ДЖЕКПОТ!') if amount == 777 else ""
    await message.answer(T('🎁 Ежедневный бонус: +{0} фишек!{1}\n💰 Баланс: {2}', amount, extra, u['balance']), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("bonus"))
async def bonus_handler(message: Message):
    u = ensure_user(message.from_user)
    if u["balance"] >= 10:
        await message.answer(T('Бонус доступен, только когда фишек почти не осталось 😉'), reply_markup=del_kb(message.from_user.id))
        return
    u["balance"] = START_BALANCE
    save_users()
    await message.answer(T('🆘 Банкрот? Держи {0} фишек от казино!', START_BALANCE), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("give"))
async def give_handler(message: Message, command: CommandObject):
    u = ensure_user(message.from_user)
    target_msg = message.reply_to_message
    if not target_msg or not target_msg.from_user:
        await message.answer(T('Ответь командой /give 100 на сообщение игрока, которому хочешь перевести фишки.'), reply_markup=del_kb(message.from_user.id))
        return
    target_user = target_msg.from_user
    if target_user.is_bot or target_user.id == message.from_user.id:
        await message.answer(T('Так нельзя 🙅'), reply_markup=del_kb(message.from_user.id))
        return
    bet, err = parse_bet(command.args, u) if command.args else (None, T('Укажи сумму: /give 100'))
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    t = ensure_user(target_user)
    u["balance"] -= bet
    t["balance"] += bet
    save_users()
    await message.answer(T('💸 {0} перевёл {1} фишек игроку {2}!', u['name'], bet, t['name']), reply_markup=del_kb(message.from_user.id))


# =====================================================================
#                 ИГРЫ НА АНИМИРОВАННЫХ ЭМОДЗИ TELEGRAM
# =====================================================================


def slot_result(value: int):
    v = value - 1
    left, mid, right = v % 4, (v // 4) % 4, v // 16
    if left == mid == right:
        if value == 64:
            return 10, T('🎰 ТРИ СЕМЁРКИ! ДЖЕКПОТ ×10 🔥🔥🔥')
        return 5, T('🎰 Три одинаковых! ×5 🎉')
    if left == mid or mid == right or left == right:
        return 1, T('🎰 Две одинаковых — ставка возвращается')
    return 0, T('🎰 Мимо...')


def darts_result(value: int):
    if value == 6:
        return 4, T('🎯 В ЯБЛОЧКО! ×4 🎯')
    if value == 5:
        return 2, T('🎯 Почти в центр! ×2')
    return 0, T('🎯 Не попал...')


def basket_result(value: int):
    if value == 5:
        return 3, T('🏀 ЧИСТЫЙ ТРЁХОЧКОВЫЙ! ×3 🔥')
    if value == 4:
        return 2, T('🏀 Попал! ×2')
    return 0, T('🏀 Мимо кольца...')


def football_result(value: int):
    if value == 5:
        return 3, T('⚽ ГОООЛ В ДЕВЯТКУ! ×3 🔥')
    if value == 4:
        return 2, T('⚽ Гол! ×2')
    if value == 3:
        return 1, T('⚽ Еле-еле забил — ставка возвращается')
    return 0, T('⚽ Вратарь поймал...')


def bowling_result(value: int):
    if value == 6:
        return 4, T('🎳 СТРАЙК! ×4 🎳')
    if value == 5:
        return 2, T('🎳 Почти страйк! ×2')
    return 0, T('🎳 Кегли устояли...')


async def play_throw(message: Message, command: CommandObject, emoji: str, result_fn, wait: float):
    u = ensure_user(message.from_user)
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    take_bet(u, bet)
    dice_msg = await message.answer_dice(emoji=emoji)
    await asyncio.sleep(wait)
    mult, label = result_fn(dice_msg.dice.value)
    payout = int(bet * mult)
    give_payout(u, bet, payout)
    if payout > bet:
        outcome = T('✅ Выигрыш: +{0}', payout - bet)
    elif payout == bet:
        outcome = T('➖ Ставка возвращена')
    else:
        outcome = T('❌ Проигрыш: -{0}', bet)
    await message.answer(T('{0}\n{1}\n💰 Баланс: {2}', label, outcome, u['balance']), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, sound_for(payout, bet, mult >= 10), u)


@dp.message(Command("slot"))
async def slot_cmd(message: Message, command: CommandObject):
    await play_throw(message, command, "🎰", slot_result, 2.5)


@dp.message(Command("darts"))
async def darts_cmd(message: Message, command: CommandObject):
    await play_throw(message, command, "🎯", darts_result, 3)


@dp.message(Command("basket"))
async def basket_cmd(message: Message, command: CommandObject):
    await play_throw(message, command, "🏀", basket_result, 4)


@dp.message(Command("football"))
async def football_cmd(message: Message, command: CommandObject):
    await play_throw(message, command, "⚽", football_result, 4)


@dp.message(Command("bowling"))
async def bowling_cmd(message: Message, command: CommandObject):
    await play_throw(message, command, "🎳", bowling_result, 4)


@dp.message(Command("dice"))
async def dice_cmd(message: Message, command: CommandObject):
    u = ensure_user(message.from_user)
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    take_bet(u, bet)
    await message.answer(T('🎲 Твой бросок:'))
    mine = await message.answer_dice(emoji="🎲")
    await message.answer(T('🤖 Бросок бота:'))
    theirs = await message.answer_dice(emoji="🎲")
    await asyncio.sleep(4)
    a, b = mine.dice.value, theirs.dice.value
    if a > b:
        give_payout(u, bet, bet * 2)
        text = T('🏆 {0} против {1} — ты выиграл +{2}!', a, b, bet)
    elif a == b:
        give_payout(u, bet, bet)
        text = T('🤝 {0} против {1} — ничья, ставка возвращена', a, b)
    else:
        give_payout(u, bet, 0)
        text = T('😭 {0} против {1} — бот выиграл, -{2}', a, b, bet)
    await message.answer(T('{0}\n💰 Баланс: {1}', text, u['balance']), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, "win" if a > b else "draw" if a == b else "lose", u)


# =====================================================================
#                      МОНЕТКА, РУЛЕТКА, КОЛЕСО ФОРТУНЫ
# =====================================================================


@dp.message(Command("coin"))
async def coin_cmd(message: Message, command: CommandObject):
    u = ensure_user(message.from_user)
    parts = (command.args or "").split()
    side = None
    bet_text = None
    for p in parts:
        low = p.lower()
        if low in ("орел", "орёл", "heads", "head", "h", "о"):
            side = T('орёл')
        elif low in ("решка", "tails", "tail", "t", "р"):
            side = T('решка')
        else:
            bet_text = p
    if side is None:
        await message.answer(T('Пример: /coin 50 орёл  (или решка)'), reply_markup=del_kb(message.from_user.id))
        return
    bet, err = parse_bet(bet_text, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    take_bet(u, bet)
    msg = await message.answer(T('🪙 Подбрасываем монетку...'), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, "coin", u)
    await asyncio.sleep(1.5)
    result = random.choice([T('орёл'), T('решка')])
    if result == side:
        give_payout(u, bet, bet * 2)
        text = T('🪙 Выпал {0}! Ты выиграл +{1} 🎉', result, bet)
    else:
        give_payout(u, bet, 0)
        text = T('🪙 Выпал {0}... Ты проиграл -{1} 😢', result, bet)
    await msg.edit_text(T('{0}\n💰 Баланс: {1}', text, u['balance']), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, "win" if result == side else "lose", u)


RED_NUMBERS = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


@dp.message(Command("roulette"))
async def roulette_cmd(message: Message, command: CommandObject):
    u = ensure_user(message.from_user)
    parts = (command.args or "").split()
    choice = None
    bet_text = None
    for p in parts:
        low = p.lower()
        if low in ("красное", "красный", "червоне", "червоний", "red", "к"):
            choice = "red"
        elif low in ("черное", "чёрное", "черный", "чёрный", "чорне", "чорний", "black", "b", "ч"):
            choice = "black"
        elif low.isdigit() and 0 <= int(low) <= 36 and choice is None and bet_text is not None:
            choice = int(low)
        elif bet_text is None:
            bet_text = p
        elif low.isdigit() and 0 <= int(low) <= 36:
            choice = int(low)
    if choice is None:
        await message.answer(
            T('Пример:\n/roulette 50 красное\n/roulette 50 чёрное\n/roulette 50 17  (число от 0 до 36)'), reply_markup=del_kb(message.from_user.id)
        )
        return
    bet, err = parse_bet(bet_text, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    take_bet(u, bet)
    msg = await message.answer(T('🎡 Крутим рулетку...'), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, "spin", u)
    await asyncio.sleep(2)
    number = random.randint(0, 36)
    if number == 0:
        color, emoji = None, "🟢"
    elif number in RED_NUMBERS:
        color, emoji = "red", "🔴"
    else:
        color, emoji = "black", "⚫"

    if isinstance(choice, int):
        win = number == choice
        mult = 36
    else:
        win = color == choice
        mult = 2
    if win:
        give_payout(u, bet, bet * mult)
        text = T('Выпало: {0} {1}\n🎉 Победа! +{2}', emoji, number, bet * mult - bet)
    else:
        give_payout(u, bet, 0)
        text = T('Выпало: {0} {1}\n😢 Проигрыш -{2}', emoji, number, bet)
    await msg.edit_text(T('{0}\n💰 Баланс: {1}', text, u['balance']), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, "win" if win else "lose", u)


WHEEL = [
    ("💀 Пусто", 0, 35),
    ("😬 ×0.5", 0.5, 22),
    ("😐 ×1", 1, 16),
    ("🙂 ×1.5", 1.5, 10),
    ("😎 ×2", 2, 8),
    ("🤑 ×3", 3, 5),
    ("🔥 ×5", 5, 3),
    ("💎 ×10", 10, 1),
]


@dp.message(Command("wheel"))
async def wheel_cmd(message: Message, command: CommandObject):
    u = ensure_user(message.from_user)
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    take_bet(u, bet)
    msg = await message.answer(T('🎡 Крутим колесо фортуны'), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, "spin", u)
    for i in range(6):
        await asyncio.sleep(0.6)
        label = T(random.choice(WHEEL)[0])
        try:
            await msg.edit_text(f"🎡 {label}{'.' * (i + 1)}", reply_markup=del_kb(message.from_user.id))
        except TelegramBadRequest:
            pass
    label, mult, _ = random.choices(WHEEL, weights=[w[2] for w in WHEEL])[0]
    payout = int(bet * mult)
    give_payout(u, bet, payout)
    if payout > bet:
        outcome = f"✅ +{payout - bet}"
    elif payout == bet:
        outcome = T('➖ Ставка возвращена')
    else:
        outcome = f"❌ -{bet - payout}"
    await msg.edit_text(T('🎡 Выпало: {0}\n{1}\n💰 Баланс: {2}', T(label), outcome, u['balance']), reply_markup=del_kb(message.from_user.id))
    await play_sound(message.chat.id, sound_for(payout, bet, mult >= 10), u)


# =====================================================================
#                            БЛЭКДЖЕК (21)
# =====================================================================

bj_games = {}


def card_value(rank: str) -> int:
    if rank in ("J", "Q", "K"):
        return 10
    if rank == "A":
        return 11
    return int(rank)


def hand_total(hand) -> int:
    total = sum(card_value(r) for r, _ in hand)
    aces = sum(1 for r, _ in hand if r == "A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def bj_text(game, reveal: bool = False, footer: str = "") -> str:
    if reveal:
        dealer = f"{format_hand(game['dealer'])} ({hand_total(game['dealer'])})"
    else:
        r, s = game["dealer"][0]
        dealer = f"{r}{s}  🂠"
    return (
        T('🃏 Блэкджек | Ставка: {0}\n\nДилер: {1}\nТы: {2} ({3})\n\n{4}', game['bet'], dealer, format_hand(game['player']), hand_total(game['player']), footer)
    )


def bj_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('➕ Ещё карту'), callback_data="bj:hit")
    kb.button(text=T('✋ Хватит'), callback_data="bj:stand")
    kb.adjust(2)
    return kb.as_markup()


def bj_resolve(u: dict, game, natural: bool = False) -> str:
    """Доигрывает дилера, начисляет выигрыш, возвращает финальный текст."""
    bet = game["bet"]
    player_total = hand_total(game["player"])

    if not natural and player_total <= 21:
        while hand_total(game["dealer"]) < 17:
            game["dealer"].append(game["deck"].pop())
    dealer_total = hand_total(game["dealer"])

    if player_total > 21:
        payout, result = 0, T('💥 Перебор! Проигрыш -{0}', bet)
    elif natural and dealer_total != 21:
        payout, result = bet * 5 // 2, T('🔥 БЛЭКДЖЕК! Выплата 3 к 2!')
    elif dealer_total > 21:
        payout, result = bet * 2, T('🎉 У дилера перебор! +{0}', bet)
    elif player_total > dealer_total:
        payout, result = bet * 2, T('🏆 Ты победил! +{0}', bet)
    elif player_total == dealer_total:
        payout, result = bet, T('🤝 Ничья, ставка возвращена')
    else:
        payout, result = 0, T('😭 Дилер выиграл -{0}', bet)

    game["payout"] = payout
    give_payout(u, bet, payout)
    return bj_text(game, reveal=True, footer=T('{0}\n💰 Баланс: {1}', result, u['balance']))


@dp.message(Command("blackjack"))
async def blackjack_cmd(message: Message, command: CommandObject):
    u = ensure_user(message.from_user)
    user_id = message.from_user.id
    if user_id in bj_games:
        await message.answer(T('У тебя уже идёт партия! Доиграй её 🃏'), reply_markup=del_kb(message.from_user.id))
        return
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    take_bet(u, bet)
    deck = new_deck()
    game = {
        "deck": deck,
        "player": [deck.pop(), deck.pop()],
        "dealer": [deck.pop(), deck.pop()],
        "bet": bet,
    }
    if hand_total(game["player"]) == 21:
        await message.answer(bj_resolve(u, game, natural=True), reply_markup=del_kb(message.from_user.id))
        await play_sound(message.chat.id, sound_for(game["payout"], bet, game["payout"] > bet), u)
        return
    bj_games[user_id] = game
    await message.answer(
        bj_text(game, footer=T('Берёшь ещё карту или останавливаешься?')),
        reply_markup=bj_keyboard(),
    )


@dp.callback_query(F.data == "bj:hit")
async def bj_hit(call: CallbackQuery):
    user_id = call.from_user.id
    game = bj_games.get(user_id)
    if not game:
        await call.answer(T('Нет активной партии. Начни с /blackjack'), show_alert=True)
        return
    u = ensure_user(call.from_user)
    game["player"].append(game["deck"].pop())
    total = hand_total(game["player"])
    if total >= 21:
        del bj_games[user_id]
        await call.message.edit_text(bj_resolve(u, game))
        await play_sound(call.message.chat.id, sound_for(game["payout"], game["bet"]), u)
    else:
        await call.message.edit_text(
            bj_text(game, footer=T('Берёшь ещё карту или останавливаешься?')),
            reply_markup=bj_keyboard(),
        )
    await call.answer()


@dp.callback_query(F.data == "bj:stand")
async def bj_stand(call: CallbackQuery):
    user_id = call.from_user.id
    game = bj_games.pop(user_id, None)
    if not game:
        await call.answer(T('Нет активной партии. Начни с /blackjack'), show_alert=True)
        return
    u = ensure_user(call.from_user)
    await call.message.edit_text(bj_resolve(u, game))
    await call.answer()
    await play_sound(call.message.chat.id, sound_for(game["payout"], game["bet"]), u)


# =====================================================================
#                           ВИДЕОПОКЕР
# =====================================================================

poker_games = {}


def evaluate(hand):
    """Возвращает (название комбинации, множитель выигрыша)."""
    values = sorted(RANKS.index(r) for r, _ in hand)
    suits = [s for _, s in hand]
    counter = Counter(values)
    counts = sorted(counter.values(), reverse=True)

    is_flush = len(set(suits)) == 1
    is_straight = (
        len(set(values)) == 5 and values[-1] - values[0] == 4
    ) or values == [0, 1, 2, 3, 12]  # A-2-3-4-5

    if is_straight and is_flush:
        if values == [8, 9, 10, 11, 12]:
            return T('Роял-флеш 👑'), 250
        return T('Стрит-флеш'), 50
    if counts == [4, 1]:
        return T('Каре'), 25
    if counts == [3, 2]:
        return T('Фулл-хаус'), 9
    if is_flush:
        return T('Флеш'), 6
    if is_straight:
        return T('Стрит'), 4
    if counts == [3, 1, 1]:
        return T('Тройка'), 3
    if counts == [2, 2, 1]:
        return T('Две пары'), 2
    if counts == [2, 1, 1, 1]:
        pair_rank = next(v for v, c in counter.items() if c == 2)
        if pair_rank >= RANKS.index("J"):
            return T('Пара (валеты или выше)'), 1
        return T('Пара ниже валетов'), 0
    return T('Старшая карта'), 0


PAYTABLE = (
    "Таблица выплат (множитель ставки):\n"
    "Роял-флеш ×250 · Стрит-флеш ×50 · Каре ×25\n"
    "Фулл-хаус ×9 · Флеш ×6 · Стрит ×4 · Тройка ×3\n"
    "Две пары ×2 · Пара валетов и выше ×1"
)


def poker_bet_keyboard(balance: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for bet in POKER_BETS:
        if bet <= balance:
            kb.button(text=f"💰 {bet}", callback_data=f"bet:{bet}")
    kb.adjust(2)
    return kb.as_markup()


def poker_hand_keyboard(game) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for i, (r, s) in enumerate(game["hand"]):
        mark = "🔒 " if i in game["held"] else ""
        kb.button(text=f"{mark}{r}{s}", callback_data=f"hold:{i}")
    kb.adjust(5)
    kb.row(InlineKeyboardButton(text=T('🔄 Заменить карты'), callback_data="draw"))
    return kb.as_markup()


def poker_again_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('🔁 Играть ещё'), callback_data="again")
    return kb.as_markup()


def poker_menu_text(balance: int) -> str:
    if balance < POKER_BETS[0]:
        return (
            T('💰 Баланс: {0}\n\nНе хватает фишек даже на минимальную ставку. Забери бонус: /bonus или /daily', balance)
        )
    return T('🃏 Покер\n💰 Баланс: {0}\n\nВыбери ставку:\n\n{1}', balance, T(PAYTABLE))


@dp.message(Command("poker"))
async def poker_handler(message: Message):
    u = ensure_user(message.from_user)
    await message.answer(
        poker_menu_text(u["balance"]), reply_markup=poker_bet_keyboard(u["balance"])
    )


@dp.callback_query(F.data == "again")
async def poker_again(call: CallbackQuery):
    u = ensure_user(call.from_user)
    await call.message.edit_text(
        poker_menu_text(u["balance"]), reply_markup=poker_bet_keyboard(u["balance"])
    )
    await call.answer()


@dp.callback_query(F.data.startswith("bet:"))
async def poker_bet(call: CallbackQuery):
    u = ensure_user(call.from_user)
    user_id = call.from_user.id
    bet = int(call.data.split(":")[1])

    if user_id in poker_games:
        await call.answer(T('У тебя уже идёт раздача!'), show_alert=True)
        return
    if bet not in POKER_BETS or u["balance"] < bet:
        await call.answer(T('Не хватает фишек 😕'), show_alert=True)
        return

    take_bet(u, bet)
    deck = new_deck()
    game = {"deck": deck, "hand": [deck.pop() for _ in range(5)], "held": set(), "bet": bet}
    poker_games[user_id] = game

    name, _ = evaluate(game["hand"])
    await call.message.edit_text(
        T('🃏 Ставка: {0}  |  💰 Баланс: {1}\n\n{2}\nСейчас: {3}\n\nНажми на карты, которые хочешь оставить 🔒, потом «Заменить карты».', bet, u['balance'], format_hand(game['hand']), name),
        reply_markup=poker_hand_keyboard(game),
    )
    await call.answer()


@dp.callback_query(F.data.startswith("hold:"))
async def poker_hold(call: CallbackQuery):
    game = poker_games.get(call.from_user.id)
    if not game:
        await call.answer(T('Нет активной раздачи. Начни с /poker'), show_alert=True)
        return
    index = int(call.data.split(":")[1])
    if index in game["held"]:
        game["held"].remove(index)
    else:
        game["held"].add(index)
    await call.message.edit_reply_markup(reply_markup=poker_hand_keyboard(game))
    await call.answer()


@dp.callback_query(F.data == "draw")
async def poker_draw(call: CallbackQuery):
    u = ensure_user(call.from_user)
    game = poker_games.pop(call.from_user.id, None)
    if not game:
        await call.answer(T('Нет активной раздачи. Начни с /poker'), show_alert=True)
        return

    hand = game["hand"]
    for i in range(5):
        if i not in game["held"]:
            hand[i] = game["deck"].pop()

    name, mult = evaluate(hand)
    bet = game["bet"]
    win = bet * mult
    give_payout(u, bet, win)
    if win:
        result = T('🎉 Выигрыш: {0} фишек (×{1})', win, mult)
    else:
        result = T('😔 Ставка {0} проиграна', bet)

    await call.message.edit_text(
        T('{0}\n\nКомбинация: {1}\n{2}\n💰 Баланс: {3}', format_hand(hand), name, result, u['balance']),
        reply_markup=poker_again_keyboard(),
    )
    await call.answer()
    await play_sound(call.message.chat.id, sound_for(win, bet, mult >= 50), u)


# =====================================================================
#                              ПРИКОЛЮХИ
# =====================================================================

BALL_ANSWERS = [
    "Бесспорно ✅",
    "Определённо да 👍",
    "Можешь быть уверен 😎",
    "Скорее да 🙂",
    "Знаки говорят — да ✨",
    "Пока не ясно, спроси ещё раз 🌀",
    "Лучше не рассказывать 🤐",
    "Сейчас нельзя предсказать 🔮",
    "Даже не думай 🚫",
    "Мой ответ — нет ❌",
    "Весьма сомнительно 🤨",
    "Звёзды против 🌑",
]

JOKES = [
    "Казино всегда в выигрыше. Даже когда ты выиграл — это оно просто даёт тебе шанс вернуть всё обратно 🎰",
    "— Я бросил играть в казино! — И как? — Выиграл у себя в голове все деньги, которые проиграл там 😅",
    "Игрок говорит: «Я знаю, как обыграть рулетку!» Рулетка: «Забавно, все так говорят» 🎡",
    "Счастье — это когда выпало 777. Реальность — это когда выпало 7 лимонов 🍋",
    "Азарт — это когда ты ставишь на красное, а выпадает зелёное, и ты всё равно говоришь «ещё разок» 🟢",
    "Единственный надёжный способ удвоить деньги в казино — сложить их пополам и убрать в карман 💸",
    "Программист зашёл в казино. Сделал ставку на «true». Выпало «null» 🤖",
    "Покер — это игра, где у тебя флеш-рояль, а у соседа почему-то «каре из блефа» 🃏",
]


@dp.message(Command("8ball"))
async def ball_handler(message: Message, command: CommandObject):
    if not command.args:
        await message.answer(T('Задай вопрос: /8ball я стану богатым?'), reply_markup=del_kb(message.from_user.id))
        return
    await message.answer(f"🎱 {T(random.choice(BALL_ANSWERS))}", reply_markup=del_kb(message.from_user.id))


@dp.message(Command("joke"))
async def joke_handler(message: Message):
    await message.answer(T(random.choice(JOKES)), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("choose"))
async def choose_handler(message: Message, command: CommandObject):
    if not command.args:
        await message.answer(T('Напиши варианты через запятую: /choose пицца, суши, шаурма'), reply_markup=del_kb(message.from_user.id))
        return
    options = [o.strip() for o in command.args.split(",") if o.strip()]
    if len(options) < 2:
        await message.answer(T('Нужно хотя бы два варианта через запятую 🙂'), reply_markup=del_kb(message.from_user.id))
        return
    await message.answer(T('🎯 Я выбираю: {0}', random.choice(options)), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("roll"))
async def roll_handler(message: Message, command: CommandObject):
    low, high = 1, 100
    if command.args:
        try:
            nums = [int(x) for x in command.args.split()]
            if len(nums) == 1:
                high = nums[0]
            elif len(nums) >= 2:
                low, high = nums[0], nums[1]
        except ValueError:
            await message.answer(T('Пример: /roll 1 100'), reply_markup=del_kb(message.from_user.id))
            return
    if low > high:
        low, high = high, low
    await message.answer(T('🎲 Выпало число: {0} (от {1} до {2})', random.randint(low, high), low, high), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("luck"))
async def luck_handler(message: Message):
    seed = f"{message.from_user.id}-{datetime.date.today()}"
    percent = random.Random(seed).randint(0, 100)
    if percent >= 90:
        comment = T('Сегодня твой день, беги в казино! 🤑')
    elif percent >= 60:
        comment = T('Удача на твоей стороне 🍀')
    elif percent >= 30:
        comment = T('Средненько, играй осторожно 😐')
    else:
        comment = T('Сегодня лучше не рисковать... 🙈')
    await message.answer(T('🍀 Твоя удача сегодня: {0}%\n{1}', percent, comment), reply_markup=del_kb(message.from_user.id))


# =====================================================================
# =====================================================================
#                      ДУЭЛИ 1 НА 1 (PvP, в группах)
# =====================================================================

challenges = {}
challenge_counter = 0
CHALLENGE_TTL = 60  # сколько секунд вызов ждёт соперника
GAME_TTL = 90  # сколько секунд даётся на саму игру

DUEL_TITLES = {
    "dice": "🎲 Дуэль на кубиках",
    "rps": "✂️ Камень-ножницы-бумага",
    "shoot": "🤠 Дуэль на револьверах",
    "higher": "🃏 Кто вытянет старшую карту",
    "darts_duel": "🎯 Дуэль в дартс",
    "basket_duel": "🏀 Дуэль в баскетбол",
    "arm": "💪 Армрестлинг",
}

RPS_NAMES = {"rock": "🪨 Камень", "scissors": "✂️ Ножницы", "paper": "📄 Бумага"}
RPS_BEATS = {"rock": "scissors", "scissors": "paper", "paper": "rock"}


def refund(user_id: int, bet: int):
    users[user_id]["balance"] += bet
    save_users()


def in_duel(user_id: int) -> bool:
    return any(
        user_id in (c["creator_id"], c.get("opponent_id")) for c in challenges.values()
    )


async def edit_duel(ch: dict, text: str, markup=None):
    try:
        await bot.edit_message_text(
            text,
            chat_id=ch["chat_id"],
            message_id=ch["msg_id"],
            reply_markup=markup,
        )
    except TelegramBadRequest:
        pass


def challenge_keyboard(cid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('⚔️ Принять вызов'), callback_data=f"ch:accept:{cid}")
    kb.button(text=T('❌ Отмена'), callback_data=f"ch:cancel:{cid}")
    kb.adjust(2)
    return kb.as_markup()


def finish_duel(cid: int, winner_id, body: str) -> str:
    """Закрывает дуэль, раздаёт банк и возвращает итоговый текст. winner_id=None — ничья."""
    ch = challenges.pop(cid)
    ch["status"] = "done"
    bet = ch["bet"]
    a = users[ch["creator_id"]]
    b = users[ch["opponent_id"]]
    if winner_id is None:
        give_payout(a, bet, bet)
        give_payout(b, bet, bet)
        result = T('🤝 Ничья! Ставки возвращены.')
    else:
        winner = users[winner_id]
        loser = b if winner_id == ch["creator_id"] else a
        give_payout(winner, bet, bet * 2)
        give_payout(loser, bet, 0)
        result = T('🏆 Победитель: {0} — забирает {1} (+{2})!', winner['name'], bet * 2, bet)
    return f"{body}\n\n{result}\n💰 {a['name']}: {a['balance']}  |  {b['name']}: {b['balance']}"


async def create_challenge(message: Message, command: CommandObject, kind: str):
    global challenge_counter
    u = ensure_user(message.from_user)
    if message.chat.type == "private":
        await message.answer(
            T('⚔️ Дуэли работают в группах: добавь бота в чат с другом и брось вызов там!'), reply_markup=del_kb(message.from_user.id)
        )
        return
    if in_duel(message.from_user.id):
        await message.answer(T('У тебя уже есть незавершённая дуэль ⚔️'), reply_markup=del_kb(message.from_user.id))
        return
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return

    target = None
    reply = message.reply_to_message
    if (
        reply
        and reply.from_user
        and not reply.from_user.is_bot
        and reply.from_user.id != message.from_user.id
    ):
        target = reply.from_user

    take_bet(u, bet)
    challenge_counter += 1
    cid = challenge_counter
    who = T('игроку {0}', target.full_name) if target else T('всем в чате')
    text = (
        T('{0}\n\n👤 {1} бросает вызов {2}!\n💰 Ставка: {3} с каждого (банк {4})\n\nЖми «Принять вызов» — ждём {5} сек ⏳', T(DUEL_TITLES[kind]), u['name'], who, bet, bet * 2, CHALLENGE_TTL)
    )
    sent = await message.answer(text, reply_markup=challenge_keyboard(cid))
    challenges[cid] = {
        "kind": kind,
        "bet": bet,
        "creator_id": message.from_user.id,
        "opponent_id": None,
        "target_id": target.id if target else None,
        "status": "open",
        "chat_id": sent.chat.id,
        "msg_id": sent.message_id,
    }
    asyncio.create_task(challenge_expire(cid))


async def challenge_expire(cid: int):
    await asyncio.sleep(CHALLENGE_TTL)
    ch = challenges.get(cid)
    if ch and ch["status"] == "open":
        challenges.pop(cid)
        refund(ch["creator_id"], ch["bet"])
        await edit_duel(ch, T('⌛ Никто не принял вызов. Ставка возвращена.'))


async def game_timeout(cid: int):
    await asyncio.sleep(GAME_TTL)
    ch = challenges.get(cid)
    if ch and ch["status"] == "playing":
        challenges.pop(cid)
        refund(ch["creator_id"], ch["bet"])
        refund(ch["opponent_id"], ch["bet"])
        await edit_duel(ch, T('⌛ Время вышло. Ставки возвращены обоим игрокам.'))


@dp.message(Command("duel"))
async def duel_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "dice")


@dp.message(Command("rps"))
async def rps_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "rps")


@dp.message(Command("shoot"))
async def shoot_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "shoot")


@dp.callback_query(F.data.startswith("ch:"))
async def challenge_callback(call: CallbackQuery):
    _, action, cid_text = call.data.split(":")
    cid = int(cid_text)
    ch = challenges.get(cid)
    if not ch or ch["status"] != "open":
        await call.answer(T('Этот вызов уже неактуален'), show_alert=True)
        return
    uid = call.from_user.id

    if action == "cancel":
        if uid != ch["creator_id"]:
            await call.answer(T('Отменить может только автор вызова'), show_alert=True)
            return
        challenges.pop(cid)
        refund(ch["creator_id"], ch["bet"])
        await edit_duel(ch, T('❌ Вызов отменён. Ставка возвращена.'))
        await call.answer()
        return

    # accept
    if uid == ch["creator_id"]:
        await call.answer(T('Нельзя принять свой же вызов 😄'), show_alert=True)
        return
    if ch["target_id"] and uid != ch["target_id"]:
        await call.answer(T('Этот вызов брошен другому игроку'), show_alert=True)
        return
    if in_duel(uid):
        await call.answer(T('Ты уже участвуешь в другой дуэли'), show_alert=True)
        return
    opponent = ensure_user(call.from_user)
    if opponent["balance"] < ch["bet"]:
        await call.answer(T('Не хватает фишек: нужно {0}', ch['bet']), show_alert=True)
        return

    take_bet(opponent, ch["bet"])
    ch["opponent_id"] = uid
    ch["status"] = "playing"
    await call.answer(T('Вызов принят!'))

    runner = {
        "dice": run_dice,
        "rps": run_rps,
        "shoot": run_shoot,
        "higher": run_higher,
        "darts_duel": run_darts_duel,
        "basket_duel": run_basket_duel,
        "arm": run_arm,
    }[ch["kind"]]
    asyncio.create_task(runner(cid))


async def duel_sound(ch: dict, name: str):
    """Звук в дуэли: играет, если хотя бы у одного из игроков звуки включены."""
    players = [users[ch["creator_id"]], users[ch["opponent_id"]]]
    if any(p.get("sound", True) for p in players):
        await play_sound(ch["chat_id"], name)


def duel_header(ch: dict) -> str:
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    return T('{0}\n{1} ⚔️ {2}\n💰 Банк: {3}', T(DUEL_TITLES[ch['kind']]), a, b, ch['bet'] * 2)


# ---------- Кубики ----------


async def run_dice(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    chat = ch["chat_id"]
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    await edit_duel(ch, T('{0}\n\nБросаем кубики... 🎲', duel_header(ch)))

    await bot.send_message(chat, T('🎲 Бросает {0}:', a))
    d1 = await bot.send_dice(chat, emoji="🎲")
    await bot.send_message(chat, T('🎲 Бросает {0}:', b))
    d2 = await bot.send_dice(chat, emoji="🎲")
    await asyncio.sleep(4)

    va, vb = d1.dice.value, d2.dice.value
    if va > vb:
        winner = ch["creator_id"]
    elif vb > va:
        winner = ch["opponent_id"]
    else:
        winner = None
    text = finish_duel(cid, winner, T('🎲 Дуэль на кубиках\n{0}: {1}\n{2}: {3}', a, va, b, vb))
    await bot.send_message(chat, text)
    await edit_duel(ch, T('⚔️ Дуэль на кубиках сыграна!'))
    await duel_sound(ch, "draw" if winner is None else "win")


# ---------- Камень-ножницы-бумага ----------


def rps_keyboard(cid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, name in RPS_NAMES.items():
        kb.button(text=T(name), callback_data=f"rps:{cid}:{key}")
    kb.adjust(3)
    return kb.as_markup()


async def run_rps(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    ch["picks"] = {}
    await edit_duel(
        ch,
        T('{0}\n\nОба игрока выбирают втайне — жмите кнопки! 🤫', duel_header(ch)),
        rps_keyboard(cid),
    )
    asyncio.create_task(game_timeout(cid))


@dp.callback_query(F.data.startswith("rps:"))
async def rps_callback(call: CallbackQuery):
    _, cid_text, choice = call.data.split(":")
    cid = int(cid_text)
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing" or ch["kind"] != "rps":
        await call.answer(T('Эта дуэль уже закончилась'), show_alert=True)
        return
    uid = call.from_user.id
    if uid not in (ch["creator_id"], ch["opponent_id"]):
        await call.answer(T('Ты не участвуешь в этой дуэли 🙅'), show_alert=True)
        return
    if uid in ch["picks"]:
        await call.answer(T('Ты уже сделал выбор!'), show_alert=True)
        return

    ch["picks"][uid] = choice
    await call.answer(T('Ты выбрал: {0}', T(RPS_NAMES[choice])))

    if len(ch["picks"]) < 2:
        waiting = users[uid]["name"]
        await edit_duel(
            ch,
            T('{0}\n\n✅ {1} уже выбрал. Ждём второго игрока...', duel_header(ch), waiting),
            rps_keyboard(cid),
        )
        return

    pa = ch["picks"][ch["creator_id"]]
    pb = ch["picks"][ch["opponent_id"]]
    if pa == pb:
        winner = None
    elif RPS_BEATS[pa] == pb:
        winner = ch["creator_id"]
    else:
        winner = ch["opponent_id"]
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    text = finish_duel(
        cid, winner, T('✂️ Камень-ножницы-бумага\n{0}: {1}\n{2}: {3}', a, T(RPS_NAMES[pa]), b, T(RPS_NAMES[pb]))
    )
    await edit_duel(ch, text)
    await duel_sound(ch, "draw" if winner is None else "win")


# ---------- Дуэль на револьверах ----------


def shoot_keyboard(cid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('🔫 ОГОНЬ!'), callback_data=f"qd:{cid}")
    return kb.as_markup()


async def run_shoot(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    ch["phase"] = "wait"
    asyncio.create_task(game_timeout(cid))
    await edit_duel(
        ch,
        T('{0}\n\nПриготовьтесь... 🤠\nЖми кнопку только когда увидишь «ОГОНЬ»!\nКто выстрелит раньше времени — проиграл 😈', duel_header(ch)),
        shoot_keyboard(cid),
    )
    await asyncio.sleep(random.uniform(2.5, 6))
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing" or ch["phase"] != "wait":
        return
    ch["phase"] = "fire"
    ch["fire_time"] = time.monotonic()
    await edit_duel(
        ch,
        T('{0}\n\n🔥🔥🔥 ОГОНЬ!!! 🔥🔥🔥\nЖМИ СКОРЕЕ!', duel_header(ch)),
        shoot_keyboard(cid),
    )
    await duel_sound(ch, "fire")


@dp.callback_query(F.data.startswith("qd:"))
async def shoot_callback(call: CallbackQuery):
    cid = int(call.data.split(":")[1])
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing" or ch["kind"] != "shoot":
        await call.answer(T('Эта дуэль уже закончилась'), show_alert=True)
        return
    uid = call.from_user.id
    if uid not in (ch["creator_id"], ch["opponent_id"]):
        await call.answer(T('Ты не участвуешь в этой дуэли 🙅'), show_alert=True)
        return

    other = ch["opponent_id"] if uid == ch["creator_id"] else ch["creator_id"]
    name = users[uid]["name"]
    if ch["phase"] == "wait":
        body = T('🤠 Дуэль на револьверах\n⚠️ {0} выстрелил раньше времени!', name)
        text = finish_duel(cid, other, body)
    else:
        ms = int((time.monotonic() - ch["fire_time"]) * 1000)
        body = T('🤠 Дуэль на револьверах\n🔫 {0} выстрелил первым — за {1} мс!', name, ms)
        text = finish_duel(cid, uid, body)
    await edit_duel(ch, text)
    await call.answer()
    await duel_sound(ch, "shot")


# ---------- Кто вытянет старшую карту ----------


async def run_higher(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    await edit_duel(ch, T('{0}\n\nТянем карты... 🃏', duel_header(ch)))
    await asyncio.sleep(2)
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing":
        return
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    ca = (random.choice(RANKS), random.choice(SUITS))
    cb = (random.choice(RANKS), random.choice(SUITS))
    ra, rb = RANKS.index(ca[0]), RANKS.index(cb[0])
    if ra > rb:
        winner = ch["creator_id"]
    elif rb > ra:
        winner = ch["opponent_id"]
    else:
        winner = None
    text = finish_duel(
        cid, winner,
        T('🃏 Кто вытянет старшую карту\n{0}: {1}{2}\n{3}: {4}{5}', a, ca[0], ca[1], b, cb[0], cb[1]),
    )
    await edit_duel(ch, text)
    await duel_sound(ch, "draw" if winner is None else "win")


# ---------- Дуэль в дартс ----------


async def run_darts_duel(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    chat = ch["chat_id"]
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    await edit_duel(ch, T('{0}\n\nБросаем дротики... 🎯', duel_header(ch)))

    await bot.send_message(chat, T('🎯 Бросает {0}:', a))
    d1 = await bot.send_dice(chat, emoji="🎯")
    await bot.send_message(chat, T('🎯 Бросает {0}:', b))
    d2 = await bot.send_dice(chat, emoji="🎯")
    await asyncio.sleep(3)

    va, vb = d1.dice.value, d2.dice.value
    if va > vb:
        winner = ch["creator_id"]
    elif vb > va:
        winner = ch["opponent_id"]
    else:
        winner = None
    text = finish_duel(cid, winner, T('🎯 Дуэль в дартс\n{0}: {1}\n{2}: {3}', a, va, b, vb))
    await bot.send_message(chat, text)
    await edit_duel(ch, T('⚔️ Дуэль в дартс сыграна!'))
    await duel_sound(ch, "draw" if winner is None else "win")


# ---------- Дуэль в баскетбол ----------


async def run_basket_duel(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    chat = ch["chat_id"]
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    await edit_duel(ch, T('{0}\n\nБросаем мяч... 🏀', duel_header(ch)))

    await bot.send_message(chat, T('🏀 Бросает {0}:', a))
    d1 = await bot.send_dice(chat, emoji="🏀")
    await bot.send_message(chat, T('🏀 Бросает {0}:', b))
    d2 = await bot.send_dice(chat, emoji="🏀")
    await asyncio.sleep(3)

    va, vb = d1.dice.value, d2.dice.value
    if va > vb:
        winner = ch["creator_id"]
    elif vb > va:
        winner = ch["opponent_id"]
    else:
        winner = None
    text = finish_duel(cid, winner, T('🏀 Дуэль в баскетбол\n{0}: {1}\n{2}: {3}', a, va, b, vb))
    await bot.send_message(chat, text)
    await edit_duel(ch, T('⚔️ Дуэль в баскетбол сыграна!'))
    await duel_sound(ch, "draw" if winner is None else "win")


# ---------- Армрестлинг (кто быстрее нажимает) ----------

ARM_COUNTDOWN = 3  # сколько секунд длится "приготовьтесь"
ARM_DURATION = 5  # сколько секунд длится сам раунд


def arm_keyboard(cid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('💪 Жми!'), callback_data=f"arm:{cid}")
    return kb.as_markup()


async def run_arm(cid: int):
    ch = challenges.get(cid)
    if not ch:
        return
    ch["clicks"] = {ch["creator_id"]: 0, ch["opponent_id"]: 0}
    ch["arm_active"] = False
    await edit_duel(
        ch,
        T(
            '{0}\n\nПриготовьтесь тянуть канат... 💪\n'
            'Жми кнопку как можно быстрее, когда начнётся раунд!',
            duel_header(ch),
        ),
        arm_keyboard(cid),
    )
    await asyncio.sleep(ARM_COUNTDOWN)
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing":
        return
    ch["arm_active"] = True
    await edit_duel(
        ch,
        T('{0}\n\n💪💪💪 ТЯНИ!!! 💪💪💪\nЖми кнопку быстрее соперника!', duel_header(ch)),
        arm_keyboard(cid),
    )
    await asyncio.sleep(ARM_DURATION)
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing":
        return
    ch["arm_active"] = False
    ca = ch["clicks"][ch["creator_id"]]
    co = ch["clicks"][ch["opponent_id"]]
    a = users[ch["creator_id"]]["name"]
    b = users[ch["opponent_id"]]["name"]
    if ca > co:
        winner = ch["creator_id"]
    elif co > ca:
        winner = ch["opponent_id"]
    else:
        winner = None
    text = finish_duel(
        cid, winner,
        T('💪 Армрестлинг\n{0}: {1} нажатий\n{2}: {3} нажатий', a, ca, b, co),
    )
    await edit_duel(ch, text)
    await duel_sound(ch, "draw" if winner is None else "win")


@dp.callback_query(F.data.startswith("arm:"))
async def arm_callback(call: CallbackQuery):
    cid = int(call.data.split(":")[1])
    ch = challenges.get(cid)
    if not ch or ch["status"] != "playing" or ch["kind"] != "arm":
        await call.answer(T('Эта дуэль уже закончилась'), show_alert=True)
        return
    uid = call.from_user.id
    if uid not in (ch["creator_id"], ch["opponent_id"]):
        await call.answer(T('Ты не участвуешь в этой дуэли 🙅'), show_alert=True)
        return
    if not ch.get("arm_active"):
        await call.answer(T('⏳ Жди сигнала «ТЯНИ!» или раунд уже закончился'))
        return
    ch["clicks"][uid] = ch["clicks"].get(uid, 0) + 1
    await call.answer(str(ch["clicks"][uid]))


@dp.message(Command("higher"))
async def higher_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "higher")


@dp.message(Command("dartsduel"))
async def dartsduel_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "darts_duel")


@dp.message(Command("basketduel"))
async def basketduel_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "basket_duel")


@dp.message(Command("arm"))
async def arm_cmd(message: Message, command: CommandObject):
    await create_challenge(message, command, "arm")


# =====================================================================
#                          ДУРАК ОНЛАЙН 🃏
# =====================================================================
# Подкидной дурак, 36 карт, 2–4 игрока. Руки у каждого игрока в личке с ботом,
# общий стол и статус обновляются у всех одновременно.

DURAK_RANKS = RANKS[4:]  # 6, 7, 8, 9, 10, J, Q, K, A
DURAK_MAX_PLAYERS = 4
DURAK_LOBBY_TTL = 180  # сколько секунд лобби ждёт игроков
DURAK_IDLE_TTL = 180  # через сколько секунд без ходов игра отменяется

durak = {}  # id -> лобби / игра
durak_counter = 0


def dk_rank(card) -> int:
    return DURAK_RANKS.index(card[0])


def dk_code(card) -> str:
    return f"{dk_rank(card)}{SUITS.index(card[1])}"


def dk_decode(code: str):
    return (DURAK_RANKS[int(code[0])], SUITS[int(code[1])])


def dk_beats(defense, attack, trump) -> bool:
    if defense[1] == attack[1]:
        return dk_rank(defense) > dk_rank(attack)
    return defense[1] == trump and attack[1] != trump


def dk_show(card) -> str:
    return f"{card[0]}{card[1]}"


def in_durak(user_id: int) -> bool:
    return any(user_id in g["players"] for g in durak.values())


def dk_defender(g: dict) -> int:
    order = g["order"]
    return order[(order.index(g["att"]) + 1) % len(order)]


def dk_uncovered(g: dict) -> list:
    return [i for i, (_, d) in enumerate(g["table"]) if d is None]


def dk_all_covered(g: dict) -> bool:
    return bool(g["table"]) and all(d is not None for _, d in g["table"])


def dk_table_ranks(g: dict) -> set:
    ranks = set()
    for a, d in g["table"]:
        ranks.add(dk_rank(a))
        if d:
            ranks.add(dk_rank(d))
    return ranks


# ---------- Лобби ----------


def durak_lobby_text(g: dict) -> str:
    names = "\n".join(f"• {users[p]['name']}" for p in g["players"])
    return (
        T('🃏 ДУРАК ОНЛАЙН\n💰 Ставка: {0} с каждого\n👥 Игроки ({1}/{2}):\n{3}\n\nНужно минимум 2 игрока. Дурак теряет ставку, остальные делят банк.\nПеред игрой каждому нужно хотя бы раз написать боту в личку /start — карты приходят туда.', g['bet'], len(g['players']), DURAK_MAX_PLAYERS, names)
    )


def durak_lobby_keyboard(gid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('🙋 Присоединиться'), callback_data=f"dkl:{gid}:join")
    kb.button(text=T('🚪 Выйти'), callback_data=f"dkl:{gid}:leave")
    kb.button(text=T('▶️ Старт'), callback_data=f"dkl:{gid}:start")
    kb.button(text=T('❌ Отмена'), callback_data=f"dkl:{gid}:cancel")
    kb.adjust(2)
    return kb.as_markup()


async def dk_edit_lobby(g: dict, text: str, markup=None):
    try:
        await bot.edit_message_text(
            text, chat_id=g["chat_id"], message_id=g["msg_id"], reply_markup=markup
        )
    except TelegramBadRequest:
        pass


async def durak_open_dm(uid: int, bet: int):
    """Пишет игроку в личку. Возвращает id сообщения или None, если бот не может ему писать."""
    try:
        m = await bot.send_message(
            uid, T('🃏 Ты в лобби «Дурака» (ставка {0}). Жди старта — карты придут сюда!', bet)
        )
        return m.message_id
    except (TelegramForbiddenError, TelegramBadRequest):
        return None


@dp.message(Command("durak"))
async def durak_cmd(message: Message, command: CommandObject):
    global durak_counter
    u = ensure_user(message.from_user)
    uid = message.from_user.id
    if message.chat.type == "private":
        await message.answer(T('🃏 Дурак играется в группе: добавь бота в чат с друзьями и напиши там /durak 50'), reply_markup=del_kb(message.from_user.id))
        return
    if in_durak(uid):
        await message.answer(T('Ты уже в игре или лобби «Дурака» 🃏'), reply_markup=del_kb(message.from_user.id))
        return
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(message.from_user.id))
        return
    dm = await durak_open_dm(uid, bet)
    if dm is None:
        me = await bot.get_me()
        await message.answer(
            T('Сначала открой личный чат с ботом: @{0} → нажми /start. Потом повтори команду.', me.username), reply_markup=del_kb(message.from_user.id)
        )
        return

    take_bet(u, bet)
    durak_counter += 1
    g: dict = {
        "id": durak_counter,
        "status": "lobby",
        "bet": bet,
        "creator_id": uid,
        "players": [uid],
        "dm": {uid: dm},
        "chat_id": message.chat.id,
    }
    sent = await message.answer(durak_lobby_text(g), reply_markup=durak_lobby_keyboard(g["id"]))
    g["msg_id"] = sent.message_id
    durak[g["id"]] = g
    asyncio.create_task(durak_lobby_expire(g["id"]))


async def durak_lobby_expire(gid: int):
    await asyncio.sleep(DURAK_LOBBY_TTL)
    g = durak.get(gid)
    if g and g["status"] == "lobby":
        durak.pop(gid)
        for p in g["players"]:
            refund(p, g["bet"])
        await dk_edit_lobby(g, T('⌛ Игроки не собрались. Ставки возвращены.'))


@dp.callback_query(F.data.startswith("dkl:"))
async def durak_lobby_callback(call: CallbackQuery):
    _, gid_text, action = call.data.split(":")
    g = durak.get(int(gid_text))
    if not g or g["status"] != "lobby":
        await call.answer(T('Это лобби уже неактуально'), show_alert=True)
        return
    uid = call.from_user.id

    if action == "join":
        if uid in g["players"]:
            await call.answer(T('Ты уже в лобби'), show_alert=True)
            return
        if len(g["players"]) >= DURAK_MAX_PLAYERS:
            await call.answer(T('Лобби заполнено'), show_alert=True)
            return
        if in_durak(uid):
            await call.answer(T('Ты уже в другой игре «Дурака»'), show_alert=True)
            return
        u = ensure_user(call.from_user)
        if u["balance"] < g["bet"]:
            await call.answer(T('Не хватает фишек: нужно {0}', g['bet']), show_alert=True)
            return
        dm = await durak_open_dm(uid, g["bet"])
        if dm is None:
            me = await bot.get_me()
            await call.answer(
                T('Сначала напиши боту в личку (@{0}) /start, потом снова жми «Присоединиться»', me.username),
                show_alert=True,
            )
            return
        take_bet(u, g["bet"])
        g["players"].append(uid)
        g["dm"][uid] = dm
        await dk_edit_lobby(g, durak_lobby_text(g), durak_lobby_keyboard(g["id"]))
        await call.answer(T('Ты в игре! 🃏'))

    elif action == "leave":
        if uid not in g["players"] or uid == g["creator_id"]:
            await call.answer(T('Создатель может только отменить игру'), show_alert=True)
            return
        g["players"].remove(uid)
        g["dm"].pop(uid, None)
        refund(uid, g["bet"])
        await dk_edit_lobby(g, durak_lobby_text(g), durak_lobby_keyboard(g["id"]))
        await call.answer(T('Ты вышел, ставка возвращена'))

    elif action == "cancel":
        if uid != g["creator_id"]:
            await call.answer(T('Отменить может только создатель'), show_alert=True)
            return
        durak.pop(g["id"])
        for p in g["players"]:
            refund(p, g["bet"])
        await dk_edit_lobby(g, T('❌ Игра отменена. Ставки возвращены.'))
        await call.answer()

    elif action == "start":
        if uid != g["creator_id"]:
            await call.answer(T('Начать может только создатель'), show_alert=True)
            return
        if len(g["players"]) < 2:
            await call.answer(T('Нужно минимум 2 игрока'), show_alert=True)
            return
        await call.answer(T('Поехали! 🃏'))
        await dk_start(g)


# ---------- Старт и раздача ----------


async def dk_start(g: dict):
    deck = [(r, s) for r in DURAK_RANKS for s in SUITS]
    random.shuffle(deck)
    g["deck"] = deck
    g["trump_card"] = deck[0]  # нижняя карта колоды открыта, добирается последней
    g["trump"] = deck[0][1]
    g["hands"] = {p: [deck.pop() for _ in range(6)] for p in g["players"]}
    g["order"] = g["players"][:]

    best = None
    for p in g["players"]:
        for c in g["hands"][p]:
            if c[1] == g["trump"] and (best is None or dk_rank(c) < best[0]):
                best = (dk_rank(c), p)
    g["att"] = best[1] if best else random.choice(g["players"])

    g["table"] = []
    g["taking"] = False
    g["pending"] = {}
    g["limit"] = min(6, len(g["hands"][dk_defender(g)]))
    g["lock"] = asyncio.Lock()
    g["last_action"] = time.monotonic()
    g["status"] = "playing"

    names = ", ".join(users[p]["name"] for p in g["players"])
    await dk_edit_lobby(
        g,
        T('🃏 Игра в дурака идёт!\n💰 Ставка: {0}\n👥 {1}\n\nКарты и стол — в личных сообщениях с ботом. Результат появится здесь.', g['bet'], names),
    )
    await dk_refresh(g)
    asyncio.create_task(dk_watch(g))


# ---------- Отображение ----------


def dk_text(g: dict, uid: int) -> str:
    trump_card = g["trump_card"]
    lines = [
        T('🃏 ДУРАК | 💰 {0} | Козырь: {1} | В колоде: {2}', g['bet'], dk_show(trump_card), len(g['deck'])),
        "",
    ]
    defender = dk_defender(g)
    for p in g["order"]:
        role = "⚔️" if p == g["att"] else "🛡️" if p == defender else "🤝"
        you = T(' (ты)') if p == uid else ""
        lines.append(T('{0} {1}{2}: {3} карт', role, users[p]['name'], you, len(g['hands'][p])))
    lines.append("")

    if g["table"]:
        lines.append(T('На столе:'))
        for a, d in g["table"]:
            lines.append(f"  {dk_show(a)}  ←  {dk_show(d) if d else '?'}")
    else:
        lines.append(T('Стол пуст'))
    lines.append("")

    if uid not in g["order"]:
        lines.append(T('🎉 Ты вышел из игры! Смотри, кто останется дураком.'))
    elif g["pending"].get(uid):
        lines.append(T('Чем бьём {0}? Выбери карту на столе:', dk_show(g['pending'][uid])))
    elif uid == defender:
        if g["taking"]:
            lines.append(T('Ты берёшь карты — ждём, пока подкинут 😬'))
        elif dk_uncovered(g):
            lines.append(T('🛡️ Бей карты со стола (жми на свою карту) или жми «Беру».'))
        else:
            lines.append(T('🛡️ Ты отбился. Ждём, подкинут ли ещё...'))
    elif uid == g["att"]:
        if not g["table"]:
            lines.append(T('⚔️ Твой ход: выбери карту для атаки.'))
        elif g["taking"]:
            lines.append(T('⚔️ Защитник берёт. Подкинь ещё карты и жми «Готово».'))
        elif dk_all_covered(g):
            lines.append(T('⚔️ Всё отбито. Подкинь ещё или жми «Бито».'))
        else:
            lines.append(T('⚔️ Ждём, пока защитник ответит.'))
    else:
        if not g["table"]:
            lines.append(T('🤝 Ждём первый ход атакующего.'))
        else:
            lines.append(T('🤝 Можешь подкинуть карту с тем же значением, что уже на столе.'))
    return "\n".join(lines)


def dk_keyboard(g: dict, uid: int):
    if uid not in g["order"]:
        return None
    gid = g["id"]
    trump = g["trump"]
    defender = dk_defender(g)
    kb = InlineKeyboardBuilder()

    pend = g["pending"].get(uid)
    if pend:
        for i in dk_uncovered(g):
            attack = g["table"][i][0]
            if dk_beats(pend, attack, trump):
                kb.button(text=f"🎯 {dk_show(attack)}", callback_data=f"dk:{gid}:tgt:{i}")
        kb.adjust(3)
        kb.row(InlineKeyboardButton(text=T('↩️ Отмена'), callback_data=f"dk:{gid}:cancel"))
        return kb.as_markup()

    hand = sorted(
        g["hands"][uid], key=lambda c: (c[1] == trump, SUITS.index(c[1]), dk_rank(c))
    )
    for c in hand:
        kb.button(text=dk_show(c), callback_data=f"dk:{gid}:p:{dk_code(c)}")
    kb.adjust(5)

    actions = []
    if uid == defender and not g["taking"] and dk_uncovered(g):
        actions.append((T('🤲 Беру'), "take"))
    if uid == g["att"] and g["table"] and (g["taking"] or dk_all_covered(g)):
        actions.append((T('✅ Готово') if g["taking"] else T('✅ Бито'), "done"))
    actions.append((T('🏳️ Сдаюсь'), "resign"))
    kb.row(*[InlineKeyboardButton(text=t, callback_data=f"dk:{gid}:{a}") for t, a in actions])
    return kb.as_markup()


async def dk_refresh(g: dict):
    async def update(p: int):
        LANG.set(lang_of_user_id(p))
        try:
            await bot.edit_message_text(
                dk_text(g, p),
                chat_id=p,
                message_id=g["dm"][p],
                reply_markup=dk_keyboard(g, p),
            )
        except TelegramBadRequest:
            pass

    await asyncio.gather(*(update(p) for p in g["players"]), return_exceptions=True)


async def dk_broadcast(g: dict, make_text):
    """Финальное сообщение всем игрокам в личку и в лобби-чат (каждому на его языке)."""
    await dk_edit_lobby(g, make_text())

    async def update(p: int):
        LANG.set(lang_of_user_id(p))
        try:
            await bot.edit_message_text(make_text(), chat_id=p, message_id=g["dm"][p])
        except TelegramBadRequest:
            pass

    await asyncio.gather(*(update(p) for p in g["players"]), return_exceptions=True)


# ---------- Правила ----------


def dk_end_round(g: dict, defended: bool):
    defender = dk_defender(g)
    att = g["att"]
    old = g["order"][:]
    cards = [c for pair in g["table"] for c in pair if c]
    if not defended:
        g["hands"][defender].extend(cards)
    g["table"] = []
    g["taking"] = False
    g["pending"].clear()

    # добор: сначала атакующий, потом остальные по кругу, защитник последним
    i = old.index(att)
    rot = old[i:] + old[:i]
    for p in [rot[0]] + rot[2:] + [rot[1]]:
        while len(g["hands"][p]) < 6 and g["deck"]:
            g["hands"][p].append(g["deck"].pop())

    nxt = defender if defended else rot[2 % len(rot)]
    alive = [p for p in old if g["hands"][p]]
    if len(alive) <= 1:
        g["order"] = alive
        g["over"] = {"loser": alive[0] if alive else None, "note": ""}
        return

    j = old.index(nxt)
    for k in range(len(old)):
        cand = old[(j + k) % len(old)]
        if cand in alive:
            nxt = cand
            break
    g["order"] = alive
    g["att"] = nxt
    g["limit"] = min(6, len(g["hands"][dk_defender(g)]))


def dk_after(g: dict):
    """Проверяет, не пора ли закончить раунд автоматически."""
    defender = dk_defender(g)
    if g["taking"]:
        if len(g["table"]) >= g["limit"]:
            dk_end_round(g, False)
        return
    if dk_all_covered(g) and (len(g["table"]) >= g["limit"] or not g["hands"][defender]):
        dk_end_round(g, True)


def dk_apply(g: dict, uid: int, action: str, arg=None):
    """Применяет действие игрока. Возвращает текст ошибки или None."""
    if uid not in g["order"]:
        return T('Ты уже вышел из игры 🎉')
    trump = g["trump"]
    defender = dk_defender(g)

    if action == "resign":
        g["over"] = {"loser": uid, "resigned": True}
        return None

    if action == "cancel":
        g["pending"].pop(uid, None)
        return None

    if action == "tgt":
        card = g["pending"].pop(uid, None)
        if card is None or uid != defender or g["taking"] or card not in g["hands"][uid]:
            return T('Выбор уже неактуален')
        idx = int(arg)
        if (
            idx >= len(g["table"])
            or g["table"][idx][1] is not None
            or not dk_beats(card, g["table"][idx][0], trump)
        ):
            return T('Так бить нельзя')
        g["hands"][uid].remove(card)
        g["table"][idx][1] = card
        dk_after(g)
        return None

    if action == "take":
        if uid != defender or g["taking"] or not dk_uncovered(g):
            return T('Сейчас это недоступно')
        g["pending"].pop(uid, None)
        g["taking"] = True
        dk_after(g)
        return None

    if action == "done":
        if uid != g["att"] or not g["table"]:
            return T('Сейчас это недоступно')
        if g["taking"]:
            dk_end_round(g, False)
        elif dk_all_covered(g):
            dk_end_round(g, True)
        else:
            return T('Защитник ещё не отбился')
        return None

    if action == "p":
        g["pending"].pop(uid, None)
        card = dk_decode(arg)
        hand = g["hands"][uid]
        if card not in hand:
            return T('Этой карты у тебя уже нет')

        if uid == defender:
            if g["taking"]:
                return T('Ты уже берёшь карты')
            unc = dk_uncovered(g)
            if not unc:
                return T('Сейчас нечего бить')
            targets = [i for i in unc if dk_beats(card, g["table"][i][0], trump)]
            if not targets:
                return T('Эта карта ничего не бьёт')
            if len(targets) == 1:
                hand.remove(card)
                g["table"][targets[0]][1] = card
                dk_after(g)
            else:
                g["pending"][uid] = card
            return None

        # атака или подкидывание
        if not g["table"]:
            if uid != g["att"]:
                return T('Первым ходит атакующий ⚔️')
        elif dk_rank(card) not in dk_table_ranks(g):
            return T('Подкидывать можно только карты с тем же значением')
        if len(g["table"]) >= g["limit"]:
            return T('Больше карт подкинуть нельзя')
        hand.remove(card)
        g["table"].append([card, None])
        dk_after(g)
        return None

    return T('Неизвестное действие')


@dp.callback_query(F.data.startswith("dk:"))
async def durak_callback(call: CallbackQuery):
    parts = call.data.split(":")
    g = durak.get(int(parts[1]))
    if not g or g["status"] != "playing":
        await call.answer(T('Игра уже закончилась'), show_alert=True)
        return
    uid = call.from_user.id
    if uid not in g["players"]:
        await call.answer(T('Ты не участвуешь в этой игре'), show_alert=True)
        return

    action = parts[2]
    arg = parts[3] if len(parts) > 3 else None
    async with g["lock"]:
        if g["status"] != "playing":
            await call.answer(T('Игра уже закончилась'), show_alert=True)
            return
        g["last_action"] = time.monotonic()
        error = dk_apply(g, uid, action, arg)
        if error:
            await call.answer(error)
            return
        await call.answer()
        if g.get("over"):
            await dk_end(g)
        else:
            await dk_refresh(g)


# ---------- Конец игры ----------


async def dk_end(g: dict):
    g["status"] = "done"
    durak.pop(g["id"], None)
    loser = g["over"]["loser"]
    bet = g["bet"]
    n = len(g["players"])

    share = 0
    if loser is None:
        for p in g["players"]:
            give_payout(users[p], bet, bet)
    else:
        share = bet * n // (n - 1)
        for p in g["players"]:
            give_payout(users[p], bet, 0 if p == loser else share)
    resigned = bool(g["over"].get("resigned"))

    def final_text() -> str:
        if loser is None:
            head = T('🤝 Ничья — все избавились от карт! Ставки возвращены.')
        else:
            head = T('🤡 Дурак: {0}!', users[loser]['name'])
            if resigned:
                head += "\n" + T('🏳️ {0} сдался.', users[loser]['name'])
            head += T('\n🏆 Остальные получают по {0} (+{1})', share, share - bet)
        balances = "\n".join(f"💰 {users[p]['name']}: {users[p]['balance']}" for p in g["players"])
        return T('🃏 Игра в дурака окончена!\n\n{0}\n\n{1}', head, balances)

    await dk_broadcast(g, final_text)
    if any(users[p].get("sound", True) for p in g["players"]):
        await play_sound(g["chat_id"], "draw" if loser is None else "win")


async def dk_watch(g: dict):
    """Отменяет игру, если долго никто ничего не делает."""
    while g["status"] == "playing":
        await asyncio.sleep(20)
        if g["status"] != "playing":
            return
        if time.monotonic() - g["last_action"] > DURAK_IDLE_TTL:
            async with g["lock"]:
                if g["status"] != "playing":
                    return
                g["status"] = "done"
                durak.pop(g["id"], None)
                for p in g["players"]:
                    refund(p, g["bet"])
                await dk_broadcast(g, lambda: T('⌛ Игра в дурака отменена: долго не было ходов. Ставки возвращены.'))
            return


# =====================================================================
#                    ТЕХАССКИЙ ХОЛДЕМ ОНЛАЙН 🎲
# =====================================================================
# Настоящий No-Limit Hold'em: блайнды, префлоп/флоп/тёрн/ривер, рейзы,
# олл-ины с правильными сайд-потами. 2–6 игроков, одна раздача за команду.
# Карты и кнопки действий — в личке с ботом (как в Дураке), общий стол
# с банком и стеками — в чате.

TEXAS_MAX_PLAYERS = 6
TEXAS_LOBBY_TTL = 180
TEXAS_IDLE_TTL = 90

texas = {}  # id -> лобби / раздача
texas_counter = 0

TEXAS_STREET_NAMES = {"flop": "Флоп", "turn": "Тёрн", "river": "Ривер"}


def in_texas(user_id: int) -> bool:
    return any(user_id in g["players"] for g in texas.values())


# ---------- Сила руки (лучшие 5 из 7 карт) ----------


def tx_eval5(cards5):
    """Возвращает сравнимый кортеж (категория, кикеры...) — чем больше, тем сильнее рука."""
    ranks = sorted((RANKS.index(r) for r, _ in cards5), reverse=True)
    suits = [s for _, s in cards5]
    counts = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    is_flush = len(set(suits)) == 1
    uniq = sorted(set(ranks), reverse=True)
    is_straight = False
    straight_high = None
    if len(uniq) == 5:
        if uniq[0] - uniq[4] == 4:
            is_straight, straight_high = True, uniq[0]
        elif uniq == [12, 3, 2, 1, 0]:
            is_straight, straight_high = True, 3  # колесо A-2-3-4-5, старшая — "5"

    if is_straight and is_flush:
        return (8, straight_high)
    groups = sorted(counts.items(), key=lambda kv: (-kv[1], -kv[0]))
    gc = [c for _, c in groups]
    if gc[0] == 4:
        quad = groups[0][0]
        kicker = max(r for r in ranks if r != quad)
        return (7, quad, kicker)
    if gc[0] == 3 and gc[1] == 2:
        return (6, groups[0][0], groups[1][0])
    if is_flush:
        return (5, *ranks)
    if is_straight:
        return (4, straight_high)
    if gc[0] == 3:
        trip = groups[0][0]
        kickers = sorted([r for r in ranks if r != trip], reverse=True)[:2]
        return (3, trip, *kickers)
    if gc[0] == 2 and gc[1] == 2:
        hi, lo = sorted([groups[0][0], groups[1][0]], reverse=True)
        kicker = max(r for r in ranks if r != hi and r != lo)
        return (2, hi, lo, kicker)
    if gc[0] == 2:
        pair = groups[0][0]
        kickers = sorted([r for r in ranks if r != pair], reverse=True)[:3]
        return (1, pair, *kickers)
    return (0, *ranks)


def tx_best_hand(cards7):
    best, best_combo = None, None
    for combo in itertools.combinations(cards7, 5):
        v = tx_eval5(combo)
        if best is None or v > best:
            best, best_combo = v, combo
    return best, best_combo


def tx_hand_name(value) -> str:
    cat = value[0]
    if cat == 8 and value[1] == 12:
        return T('Роял-флеш 👑')
    return {
        8: T('Стрит-флеш'), 7: T('Каре'), 6: T('Фулл-хаус'), 5: T('Флеш'),
        4: T('Стрит'), 3: T('Тройка'), 2: T('Две пары'), 1: T('Пара'),
        0: T('Старшая карта'),
    }[cat]


# ---------- Движок торгов ----------


def tx_active(g) -> list:
    return [p for p in g["players"] if p not in g["folded"]]


def tx_can_act(g) -> list:
    return [p for p in tx_active(g) if p not in g["all_in"]]


def tx_rotate_from(players, after_uid):
    idx = players.index(after_uid)
    return players[idx + 1:] + players[:idx + 1]


def tx_post_bet(g, uid, amount):
    amount = min(amount, g["stacks"][uid])
    g["stacks"][uid] -= amount
    g["contrib_street"][uid] += amount
    g["contrib_total"][uid] += amount
    g["pot"] += amount
    if g["stacks"][uid] == 0:
        g["all_in"].add(uid)
    return amount


def tx_action_options(g, uid):
    to_call = g["current_bet"] - g["contrib_street"][uid]
    stack = g["stacks"][uid]
    opts = []
    if to_call <= 0:
        opts.append(("check", 0))
    else:
        opts.append(("fold", 0))
        opts.append(("call", min(to_call, stack)))
    raise_to = (g["current_bet"] * 2) if g["current_bet"] > 0 else g["bb_amount"]
    raise_to = max(raise_to, g["current_bet"] + g["min_raise"])
    needed = raise_to - g["contrib_street"][uid]
    if stack > to_call and needed < stack:
        opts.append(("raise", raise_to))
    if stack > 0:
        opts.append(("allin", stack))
    return opts


def tx_apply_action(g, uid, action: str, amount=None):
    to_call = g["current_bet"] - g["contrib_street"][uid]
    raised = False

    if action == "fold":
        g["folded"].add(uid)
    elif action == "check":
        pass
    elif action == "call":
        tx_post_bet(g, uid, to_call)
    elif action == "raise":
        prev_bet = g["current_bet"]
        add = (amount or 0) - g["contrib_street"][uid]
        tx_post_bet(g, uid, add)
        if g["contrib_street"][uid] > prev_bet:
            g["min_raise"] = max(g["min_raise"], g["contrib_street"][uid] - prev_bet)
            g["current_bet"] = g["contrib_street"][uid]
            raised = True
    elif action == "allin":
        prev_bet = g["current_bet"]
        tx_post_bet(g, uid, g["stacks"][uid])
        if g["contrib_street"][uid] > prev_bet:
            g["min_raise"] = max(g["min_raise"], g["contrib_street"][uid] - prev_bet)
            g["current_bet"] = g["contrib_street"][uid]
            raised = True

    if uid in g["to_act"]:
        g["to_act"].remove(uid)
    if raised:
        g["to_act"] = [p for p in tx_rotate_from(g["players"], uid) if p in tx_can_act(g)]
    g["turn"] = g["to_act"][0] if g["to_act"] else None


def tx_deal_street(g):
    if g["street"] == "preflop":
        g["deck"].pop()
        g["board"] += [g["deck"].pop() for _ in range(3)]
        g["street"] = "flop"
    elif g["street"] == "flop":
        g["deck"].pop()
        g["board"].append(g["deck"].pop())
        g["street"] = "turn"
    elif g["street"] == "turn":
        g["deck"].pop()
        g["board"].append(g["deck"].pop())
        g["street"] = "river"
    else:
        g["street"] = "showdown"


def tx_start_round(g):
    g["current_bet"] = 0
    g["contrib_street"] = {p: 0 for p in g["players"]}
    g["min_raise"] = g["bb_amount"]
    g["to_act"] = [p for p in tx_rotate_from(g["players"], g["dealer"]) if p in tx_can_act(g)]
    g["turn"] = g["to_act"][0] if g["to_act"] else None


def tx_build_pots(g):
    contribs = {p: g["contrib_total"][p] for p in g["players"]}
    levels = sorted(set(contribs.values()))
    pots, prev = [], 0
    for level in levels:
        if level == prev:
            continue
        layer = level - prev
        eligible_all = [p for p, c in contribs.items() if c >= level]
        amount = layer * len(eligible_all)
        eligible_showdown = [p for p in eligible_all if p not in g["folded"]]
        if amount > 0:
            pots.append((amount, eligible_showdown))
        prev = level
    return pots


def tx_showdown(g):
    hands = {p: tx_best_hand(g["hole"][p] + g["board"]) for p in g["players"] if p not in g["folded"]}
    winnings = {p: 0 for p in g["players"]}
    for amount, eligible in tx_build_pots(g):
        if not eligible:
            continue
        if len(eligible) == 1:
            winnings[eligible[0]] += amount
            continue
        best_val = max(hands[p][0] for p in eligible)
        winners = [p for p in eligible if hands[p][0] == best_val]
        share, rem = divmod(amount, len(winners))
        for p in winners:
            winnings[p] += share
        if rem:
            for p in g["players"]:
                if p in winners:
                    winnings[p] += rem
                    break
    return winnings, hands


# ---------- Экран и кнопки ----------


def tx_card(c) -> str:
    return f"{c[0]}{c[1]}"


def tx_board_str(g) -> str:
    return " ".join(tx_card(c) for c in g["board"]) if g["board"] else T('— ещё закрыты —')


def tx_group_text(g) -> str:
    lines = [T('🎲 ТЕХАССКИЙ ХОЛДЕМ | Банк: {0}', g["pot"]), T('🃏 Стол: {0}', tx_board_str(g)), ""]
    for p in g["players"]:
        tags = []
        if p == g.get("dealer"):
            tags.append("D")
        if p == g.get("sb"):
            tags.append("SB")
        if p == g.get("bb"):
            tags.append("BB")
        tag_s = f" [{'/'.join(tags)}]" if tags else ""
        if p in g["folded"]:
            status = T('❌ сброс')
        elif p in g["all_in"]:
            status = T('🔥 ва-банк')
        elif p == g.get("turn"):
            status = T('👉 ходит')
        else:
            status = ""
        lines.append(f"{users[p]['name']}{tag_s}: {g['stacks'][p]}  {status}".rstrip())
    if g.get("log"):
        lines.append("")
        lines += g["log"][-6:]
    return "\n".join(lines)


def tx_dm_text(g, uid: int) -> str:
    hole = " ".join(tx_card(c) for c in g["hole"][uid])
    lines = [
        T('🎲 Техасский холдем | Банк: {0}', g["pot"]),
        T('🂠 Твои карты: {0}', hole),
        T('🃏 Стол: {0}', tx_board_str(g)),
        T('💰 Твой стек: {0}', g["stacks"][uid]),
    ]
    if uid in g["folded"]:
        lines.append(T('❌ Ты сбросил карты. Ждём конца раздачи...'))
    elif uid in g["all_in"]:
        lines.append(T('🔥 Ты ва-банк. Ждём, чем закончится раздача...'))
    elif g.get("turn") == uid:
        to_call = g["current_bet"] - g["contrib_street"][uid]
        if to_call > 0:
            lines.append(T('👉 Твой ход! Нужно уравнять {0} или сбросить.', to_call))
        else:
            lines.append(T('👉 Твой ход! Можешь чекнуть или поставить.'))
    else:
        lines.append(T('⏳ Ждём хода других игроков...'))
    return "\n".join(lines)


def tx_keyboard(g, uid: int):
    if g.get("turn") != uid or uid in g["folded"] or uid in g["all_in"]:
        return None
    kb = InlineKeyboardBuilder()
    for kind, amount in tx_action_options(g, uid):
        if kind == "fold":
            label = T('🏳️ Фолд')
        elif kind == "check":
            label = T('✅ Чек')
        elif kind == "call":
            label = T('📞 Колл {0}', amount)
        elif kind == "raise":
            label = T('📈 Рейз до {0}', amount) if g["current_bet"] > 0 else T('📈 Бет {0}', amount)
        else:
            label = T('🔥 Ва-банк ({0})', amount)
        kb.button(text=label, callback_data=f"tx:{g['id']}:{kind}:{amount}")
    kb.adjust(2)
    return kb.as_markup()


async def tx_edit_group(g, text: str, markup=None):
    try:
        await bot.edit_message_text(text, chat_id=g["chat_id"], message_id=g["msg_id"], reply_markup=markup)
    except TelegramBadRequest:
        pass


async def tx_open_dm(uid: int, buyin: int):
    try:
        m = await bot.send_message(
            uid, T('🎲 Ты в лобби «Техасского холдема» (бай-ин {0}). Жди старта — карты придут сюда!', buyin)
        )
        return m.message_id
    except (TelegramForbiddenError, TelegramBadRequest):
        return None


def tx_lobby_text(g) -> str:
    names = "\n".join(f"• {users[p]['name']}" for p in g["players"])
    return T(
        '🎲 ТЕХАССКИЙ ХОЛДЕМ\n💰 Бай-ин: {0} фишек с каждого\n👥 Игроки ({1}/{2}):\n{3}\n\n'
        'Нужно минимум 2 игрока. Карты и действия — в личке с ботом.\n'
        'Перед игрой каждому нужно хотя бы раз написать боту в личку /start.',
        g["buyin"], len(g["players"]), TEXAS_MAX_PLAYERS, names,
    )


def tx_lobby_keyboard(gid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=T('🙋 Присоединиться'), callback_data=f"txl:{gid}:join")
    kb.button(text=T('🚪 Выйти'), callback_data=f"txl:{gid}:leave")
    kb.button(text=T('▶️ Старт'), callback_data=f"txl:{gid}:start")
    kb.button(text=T('❌ Отмена'), callback_data=f"txl:{gid}:cancel")
    kb.adjust(2)
    return kb.as_markup()


@dp.message(Command("texas"))
async def texas_cmd(message: Message, command: CommandObject):
    global texas_counter
    u = ensure_user(message.from_user)
    uid = message.from_user.id
    if message.chat.type == "private":
        await message.answer(
            T('🎲 Холдем играется в группе: добавь бота в чат с друзьями и напиши там /texas 200'),
            reply_markup=del_kb(uid),
        )
        return
    if in_texas(uid):
        await message.answer(T('Ты уже в игре или лобби «Холдема» 🎲'), reply_markup=del_kb(uid))
        return
    bet, err = parse_bet(command.args, u)
    if err:
        await message.answer(err, reply_markup=del_kb(uid))
        return
    if bet < 10:
        await message.answer(T('Минимальный бай-ин — 10 фишек (нужно хватить на блайнды)'), reply_markup=del_kb(uid))
        return

    dm = await tx_open_dm(uid, bet)
    if dm is None:
        me = await bot.get_me()
        await message.answer(
            T('Сначала открой личный чат с ботом: @{0} → нажми /start. Потом повтори команду.', me.username),
            reply_markup=del_kb(uid),
        )
        return

    take_bet(u, bet)
    texas_counter += 1
    g: dict = {
        "id": texas_counter,
        "status": "lobby",
        "buyin": bet,
        "creator_id": uid,
        "players": [uid],
        "dm": {uid: dm},
        "chat_id": message.chat.id,
    }
    sent = await message.answer(tx_lobby_text(g), reply_markup=tx_lobby_keyboard(g["id"]))
    g["msg_id"] = sent.message_id
    texas[g["id"]] = g
    asyncio.create_task(texas_lobby_expire(g["id"]))


async def texas_lobby_expire(gid: int):
    await asyncio.sleep(TEXAS_LOBBY_TTL)
    g = texas.get(gid)
    if g and g["status"] == "lobby":
        texas.pop(gid)
        for p in g["players"]:
            refund(p, g["buyin"])
        await tx_edit_group(g, T('⌛ Игроки не собрались. Бай-ины возвращены.'))


@dp.callback_query(F.data.startswith("txl:"))
async def texas_lobby_callback(call: CallbackQuery):
    _, gid_text, action = call.data.split(":")
    g = texas.get(int(gid_text))
    if not g or g["status"] != "lobby":
        await call.answer(T('Это лобби уже неактуально'), show_alert=True)
        return
    uid = call.from_user.id

    if action == "join":
        if uid in g["players"]:
            await call.answer(T('Ты уже в лобби'), show_alert=True)
            return
        if len(g["players"]) >= TEXAS_MAX_PLAYERS:
            await call.answer(T('Лобби заполнено'), show_alert=True)
            return
        if in_texas(uid):
            await call.answer(T('Ты уже в другой игре «Холдема»'), show_alert=True)
            return
        u = ensure_user(call.from_user)
        if u["balance"] < g["buyin"]:
            await call.answer(T('Не хватает фишек: нужно {0}', g["buyin"]), show_alert=True)
            return
        dm = await tx_open_dm(uid, g["buyin"])
        if dm is None:
            me = await bot.get_me()
            await call.answer(
                T('Сначала напиши боту в личку (@{0}) /start, потом снова жми «Присоединиться»', me.username),
                show_alert=True,
            )
            return
        take_bet(u, g["buyin"])
        g["players"].append(uid)
        g["dm"][uid] = dm
        await tx_edit_group(g, tx_lobby_text(g), tx_lobby_keyboard(g["id"]))
        await call.answer(T('Ты в игре! 🎲'))

    elif action == "leave":
        if uid not in g["players"] or uid == g["creator_id"]:
            await call.answer(T('Создатель может только отменить игру'), show_alert=True)
            return
        g["players"].remove(uid)
        g["dm"].pop(uid, None)
        refund(uid, g["buyin"])
        await tx_edit_group(g, tx_lobby_text(g), tx_lobby_keyboard(g["id"]))
        await call.answer(T('Ты вышел, бай-ин возвращён'))

    elif action == "cancel":
        if uid != g["creator_id"]:
            await call.answer(T('Отменить может только создатель'), show_alert=True)
            return
        texas.pop(g["id"])
        for p in g["players"]:
            refund(p, g["buyin"])
        await tx_edit_group(g, T('❌ Игра отменена. Бай-ины возвращены.'))
        await call.answer()

    elif action == "start":
        if uid != g["creator_id"]:
            await call.answer(T('Начать может только создатель'), show_alert=True)
            return
        if len(g["players"]) < 2:
            await call.answer(T('Нужно минимум 2 игрока'), show_alert=True)
            return
        await call.answer(T('Поехали! 🎲'))
        await tx_start(g)


async def tx_refresh(g):
    await tx_edit_group(g, tx_group_text(g))

    async def update(p: int):
        LANG.set(lang_of_user_id(p))
        try:
            await bot.edit_message_text(
                tx_dm_text(g, p), chat_id=p, message_id=g["dm"][p], reply_markup=tx_keyboard(g, p)
            )
        except TelegramBadRequest:
            pass

    await asyncio.gather(*(update(p) for p in g["players"]), return_exceptions=True)


async def tx_start(g: dict):
    g["status"] = "playing"
    g["deck"] = new_deck()
    g["board"] = []
    g["pot"] = 0
    g["folded"] = set()
    g["all_in"] = set()
    g["hole"] = {p: [g["deck"].pop(), g["deck"].pop()] for p in g["players"]}
    g["stacks"] = {p: g["buyin"] for p in g["players"]}
    g["contrib_total"] = {p: 0 for p in g["players"]}
    g["contrib_street"] = {p: 0 for p in g["players"]}
    g["current_bet"] = 0
    g["street"] = "preflop"
    g["log"] = []
    g["lock"] = asyncio.Lock()
    g["last_action"] = time.monotonic()

    n = len(g["players"])
    if n == 2:
        g["dealer"] = g["sb"] = g["players"][0]
        g["bb"] = g["players"][1]
    else:
        g["dealer"] = g["players"][0]
        g["sb"] = g["players"][1]
        g["bb"] = g["players"][2 % n]
    g["bb_amount"] = max(2, g["buyin"] // 10)
    g["sb_amount"] = max(1, g["bb_amount"] // 2)
    tx_post_bet(g, g["sb"], g["sb_amount"])
    tx_post_bet(g, g["bb"], g["bb_amount"])
    g["current_bet"] = g["contrib_street"][g["bb"]]
    g["min_raise"] = g["bb_amount"]
    g["log"] = [
        T('{0} ставит смолл-блайнд {1}', users[g["sb"]]["name"], g["sb_amount"]),
        T('{0} ставит биг-блайнд {1}', users[g["bb"]]["name"], g["bb_amount"]),
    ]
    g["to_act"] = [p for p in tx_rotate_from(g["players"], g["bb"]) if p in tx_can_act(g)]
    g["turn"] = g["to_act"][0] if g["to_act"] else None

    await tx_refresh(g)
    asyncio.create_task(tx_watch(g))


@dp.callback_query(F.data.startswith("tx:"))
async def texas_action_callback(call: CallbackQuery):
    parts = call.data.split(":")
    g = texas.get(int(parts[1]))
    if not g or g["status"] != "playing":
        await call.answer(T('Игра уже закончилась'), show_alert=True)
        return
    uid = call.from_user.id
    if uid not in g["players"]:
        await call.answer(T('Ты не участвуешь в этой игре'), show_alert=True)
        return

    action = parts[2]
    amount = int(parts[3]) if len(parts) > 3 else None
    async with g["lock"]:
        if g["status"] != "playing":
            await call.answer(T('Игра уже закончилась'), show_alert=True)
            return
        if uid != g.get("turn"):
            await call.answer(T('Сейчас не твой ход'), show_alert=True)
            return
        g["last_action"] = time.monotonic()
        prev_contrib = g["contrib_street"][uid]
        tx_apply_action(g, uid, action, amount)
        tx_log_action(g, uid, action, prev_contrib)
        await call.answer()
        await tx_advance(g)


def tx_log_action(g, uid: int, action: str, prev_contrib: int):
    name = users[uid]["name"]
    added = g["contrib_street"][uid] - prev_contrib
    if action == "fold":
        line = T('🏳️ {0}: сброс', name)
    elif action == "check":
        line = T('✅ {0}: чек', name)
    elif action == "call":
        line = T('📞 {0}: колл {1}', name, added)
    elif action == "raise":
        line = T('📈 {0}: рейз до {1}', name, g["contrib_street"][uid])
    else:
        line = T('🔥 {0}: ва-банк ({1})', name, added)
    g["log"].append(line)
    g["log"] = g["log"][-8:]


async def tx_advance(g):
    if len(tx_active(g)) == 1:
        winner = tx_active(g)[0]
        winnings = {p: (g["pot"] if p == winner else 0) for p in g["players"]}
        await tx_end(g, winnings, None)
        return

    if g["to_act"]:
        await tx_refresh(g)
        return

    if len(tx_can_act(g)) <= 1:
        while g["street"] != "showdown":
            tx_deal_street(g)
        winnings, hands = tx_showdown(g)
        await tx_end(g, winnings, hands)
        return

    if g["street"] == "river":
        tx_deal_street(g)
        winnings, hands = tx_showdown(g)
        await tx_end(g, winnings, hands)
        return

    tx_deal_street(g)
    tx_start_round(g)
    g["log"].append(T('— {0}: {1} —', T(TEXAS_STREET_NAMES[g["street"]]), tx_board_str(g)))
    g["log"] = g["log"][-8:]
    await tx_refresh(g)


async def tx_end(g: dict, winnings: dict, hands):
    g["status"] = "done"
    texas.pop(g["id"], None)
    for p in g["players"]:
        g["stacks"][p] += winnings.get(p, 0)

    lines = [T('🎲 Раздача завершена!'), T('🃏 Стол: {0}', tx_board_str(g)), ""]
    if hands:
        for p in g["players"]:
            if p in hands:
                hole = " ".join(tx_card(c) for c in g["hole"][p])
                lines.append(T('{0}: {1} — {2}', users[p]["name"], hole, tx_hand_name(hands[p][0])))
        lines.append("")
    for p in g["players"]:
        if winnings.get(p, 0) > 0:
            lines.append(T('🏆 {0} выигрывает {1}', users[p]["name"], winnings[p]))
    lines.append("")
    lines.append("\n".join(f"💰 {users[p]['name']}: {g['stacks'][p]}" for p in g["players"]))
    final_text = "\n".join(lines)

    for p in g["players"]:
        give_payout(users[p], g["buyin"], g["stacks"][p])

    await tx_edit_group(g, final_text)

    async def update(p: int):
        LANG.set(lang_of_user_id(p))
        try:
            await bot.edit_message_text(final_text, chat_id=p, message_id=g["dm"][p])
        except TelegramBadRequest:
            pass

    await asyncio.gather(*(update(p) for p in g["players"]), return_exceptions=True)
    if any(users[p].get("sound", True) for p in g["players"]):
        await play_sound(g["chat_id"], "jackpot" if hands and len(hands) == 1 else "win")


async def tx_watch(g: dict):
    """Если долго никто не ходит — раздача отменяется, бай-ины возвращаются всем."""
    while g["status"] == "playing":
        await asyncio.sleep(15)
        if g["status"] != "playing":
            return
        if time.monotonic() - g["last_action"] > TEXAS_IDLE_TTL:
            async with g["lock"]:
                if g["status"] != "playing":
                    return
                g["status"] = "done"
                texas.pop(g["id"], None)
                for p in g["players"]:
                    refund(p, g["buyin"])
                text = T('⌛ Раздача отменена: долго не было хода. Бай-ины возвращены.')
                await tx_edit_group(g, text)

                async def update(p: int):
                    try:
                        await bot.edit_message_text(text, chat_id=p, message_id=g["dm"][p])
                    except TelegramBadRequest:
                        pass

                await asyncio.gather(*(update(p) for p in g["players"]), return_exceptions=True)
            return


# =====================================================================
#                          ЕЩЁ ПРИКОЛЮХИ 😄
# =====================================================================

FORTUNES = [
    "Скоро тебе повезёт — но не обязательно в казино 🍀",
    "Сегодня отличный день, чтобы поставить на себя 💪",
    "Тебя ждёт неожиданная встреча с хорошими новостями 📬",
    "Кто-то думает о тебе прямо сейчас 💭",
    "Лучшая ставка — улыбка. Она всегда в выигрыше 😊",
    "Через три дня случится что-то приятное. Или через четыре 🔮",
    "Твоя удача уже на подходе — просто не отвлекайся 🚀",
    "Сегодня стоит попробовать что-то новое 🌟",
]

COMPLIMENTS = [
    "ты сегодня выглядишь как джекпот 🎰",
    "у тебя лучшая удача в этом чате 🍀",
    "с тобой играть — одно удовольствие 😎",
    "ты настоящий везунчик, и это не шутка ✨",
    "у тебя отличное чувство юмора 😄",
    "ты делаешь этот чат лучше 💖",
]

ROASTS = [
    "ставит на красное и удивляется, что выпало зелёное 🟢",
    "умудряется проиграть даже в «орёл или решка» с шансом 50% 🪙",
    "думает, что у игрового автомата есть любимчики 🎰",
    "играет «ва-банк» и называет это планом 🧠",
    "всегда просит ещё один кон — и всегда последний 🙈",
    "уже третий час ждёт, что вот-вот повезёт ⏰",
]

CASINO_FACTS = [
    "Слово «казино» происходит от итальянского casa — «дом» 🏠",
    "На европейской рулетке 37 ячеек (0–36), а на американской — 38 🎡",
    "Сумма всех чисел на колесе европейской рулетки (от 0 до 36) равна 666 😈",
    "Число способов перемешать колоду из 52 карт больше, чем атомов на Земле 🃏",
    "Первый игровой автомат Liberty Bell придумал Чарльз Фей в 1895 году 🔔",
    "Если играть в орёл и решка долго, соотношение стремится к 50 на 50 — но кучность серий всё равно обманывает мозг 🪙",
]


def target_user(message: Message):
    """Если команда — ответ на сообщение другого человека, берём его, иначе автора."""
    r = message.reply_to_message
    if r and r.from_user and not r.from_user.is_bot:
        return r.from_user
    return message.from_user


@dp.message(Command("fortune"))
async def fortune_handler(message: Message):
    await message.answer(T('🥠 Твоё предсказание:\n{0}', T(random.choice(FORTUNES))), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("compliment"))
async def compliment_handler(message: Message):
    name = target_user(message).full_name
    await message.answer(f"💐 {name}, {T(random.choice(COMPLIMENTS))}", reply_markup=del_kb(message.from_user.id))


@dp.message(Command("roast"))
async def roast_handler(message: Message):
    name = target_user(message).full_name
    await message.answer(f"😈 {name} {T(random.choice(ROASTS))}", reply_markup=del_kb(message.from_user.id))


@dp.message(Command("rate"))
async def rate_handler(message: Message, command: CommandObject):
    if not command.args:
        await message.answer(T('Напиши, что оценить: /rate мой кот'), reply_markup=del_kb(message.from_user.id))
        return
    what = command.args.strip()[:60]
    score = random.Random(what.lower()).randint(0, 10)
    await message.answer(T('⭐ Оцениваю «{0}»: {1}/10', what, score), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("iq"))
async def iq_handler(message: Message):
    user = target_user(message)
    iq = random.Random(f"iq-{user.id}-{datetime.date.today()}").randint(70, 160)
    await message.answer(T('🧠 IQ игрока {0} сегодня: {1}', user.full_name, iq), reply_markup=del_kb(message.from_user.id))


@dp.message(Command("ship"))
async def ship_handler(message: Message, command: CommandObject):
    args = (command.args or "").split()
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot:
        a, b = message.from_user.full_name, reply.from_user.full_name
    elif len(args) >= 2:
        a, b = args[0], args[1]
    else:
        await message.answer(T('Пример: /ship Аня Вася (или ответь командой /ship на сообщение)'), reply_markup=del_kb(message.from_user.id))
        return
    pct = random.Random("|".join(sorted([a.lower(), b.lower()]))).randint(0, 100)
    if pct >= 80:
        comment = T('Идеальная пара! 💞')
    elif pct >= 50:
        comment = T('Шанс есть 😉')
    else:
        comment = T('Лучше остаться друзьями 🤝')
    await message.answer(f"💘 {a} + {b} = {pct}%\n{T(comment)}", reply_markup=del_kb(message.from_user.id))


@dp.message(Command("who"))
async def who_handler(message: Message, command: CommandObject):
    if not command.args:
        await message.answer(T('Задай вопрос: /who сегодня самый везучий?'), reply_markup=del_kb(message.from_user.id))
        return
    names = [u["name"] for u in users.values()] or [message.from_user.full_name]
    await message.answer(f"🔮 {command.args.strip()[:80]}\n👉 {random.choice(names)}", reply_markup=del_kb(message.from_user.id))


@dp.message(Command("fact"))
async def fact_handler(message: Message):
    await message.answer(T('🎓 Знаешь ли ты?\n{0}', T(random.choice(CASINO_FACTS))), reply_markup=del_kb(message.from_user.id))


# =====================================================================
#              КОД-КАЛЬКУЛЯТОР, ЧИТ-МЕНЮ И МАГАЗИН ЗА ФИШКИ
# =====================================================================

CHEAT_CODE = os.getenv("CHEAT_CODE", "1337")  # секретный код (лучше хранить в .env)
CODE_MAX_LEN = 8
code_inputs = {}         # user_id -> уже введённые цифры
cheat_unlocked = set()   # кто ввёл верный код (сбрасывается при перезапуске бота)


def display_name(u: dict) -> str:
    """Имя игрока с купленным титулом."""
    return f"{u['title']} {u['name']}" if u.get("title") else u["name"]


# ---------- /code: клавиатура как в калькуляторе ----------


def code_text(digits: str, note: str = "") -> str:
    screen = " ".join(digits) if digits else "_"
    text = T('🔢 Введи код\n\n▶ {0}', screen)
    return f"{text}\n\n{note}" if note else text


def code_keyboard(owner: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key in "123456789":
        kb.button(text=key, callback_data=f"cdk:{owner}:{key}")
    kb.button(text="⌫", callback_data=f"cdk:{owner}:back")
    kb.button(text="0", callback_data=f"cdk:{owner}:0")
    kb.button(text="✅", callback_data=f"cdk:{owner}:ok")
    kb.adjust(3)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


@dp.message(Command("code"))
async def code_cmd(message: Message):
    ensure_user(message.from_user)
    uid = message.from_user.id
    code_inputs[uid] = ""
    await message.answer(code_text(""), reply_markup=code_keyboard(uid))


@dp.callback_query(F.data.startswith("cdk:"))
async def code_callback(call: CallbackQuery):
    _, owner_text, key = call.data.split(":")
    owner = int(owner_text)
    if call.from_user.id != owner:
        await call.answer(T('Это не твоя клавиатура 🙅'), show_alert=True)
        return
    digits = code_inputs.get(owner, "")
    note = ""

    if key == "back":
        digits = digits[:-1]
    elif key == "ok":
        if digits == CHEAT_CODE:
            code_inputs.pop(owner, None)
            cheat_unlocked.add(owner)
            u = ensure_user(call.from_user)
            try:
                await call.message.edit_text(cheat_text(u), reply_markup=cheat_keyboard(owner))
            except TelegramBadRequest:
                pass
            await call.answer(T('✅ Код принят!'))
            return
        digits = ""
        note = T('❌ Неверный код')
    elif len(digits) < CODE_MAX_LEN:
        digits += key

    code_inputs[owner] = digits
    try:
        await call.message.edit_text(code_text(digits, note), reply_markup=code_keyboard(owner))
    except TelegramBadRequest:
        pass
    await call.answer()


# ---------- Чит-меню ----------

CHEAT_BUTTONS = [
    ("plus", "💰 +1000 фишек"),
    ("x2", "🤑 Удвоить баланс"),
    ("gift", "🎁 Случайный подарок"),
    ("spin", "🎰 Бесплатный спин"),
    ("fun", "🎱 Случайный приколюх"),
    ("title", "🕶 Титул «Хакер»"),
    ("fire", "🎆 Салют"),
    ("reset", "🧹 Сбросить баланс"),
    ("exit", "🚪 Закрыть"),
]


def cheat_text(u: dict, note: str = "") -> str:
    text = T('🕹 ЧИТ-МЕНЮ\n💰 Баланс: {0}', u["balance"])
    return f"{text}\n\n{note}" if note else text


def cheat_keyboard(owner: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, title in CHEAT_BUTTONS:
        kb.button(text=T(title), callback_data=f"cht:{owner}:{key}")
    kb.adjust(2)
    return kb.as_markup()


@dp.callback_query(F.data.startswith("cht:"))
async def cheat_callback(call: CallbackQuery):
    _, owner_text, key = call.data.split(":")
    uid = call.from_user.id
    if uid != int(owner_text) or uid not in cheat_unlocked:
        await call.answer(T('🔒 Сначала введи код: /code'), show_alert=True)
        return
    await call.answer()
    u = ensure_user(call.from_user)
    note = ""

    if key == "exit":
        cheat_unlocked.discard(uid)
        await call.message.edit_text(T('🔒 Чит-меню закрыто.'))
        return
    elif key == "plus":
        u["balance"] += 1000
        note = T('💰 +1000 фишек!')
    elif key == "x2":
        u["balance"] *= 2
        note = T('🤑 Баланс удвоен!')
    elif key == "gift":
        gift = random.randint(1, 3000)
        u["balance"] += gift
        note = T('🎁 Тебе подарили {0} фишек!', gift)
    elif key == "spin":
        dice_msg = await call.message.answer_dice(emoji="🎰")
        await asyncio.sleep(2.5)
        mult, label = slot_result(dice_msg.dice.value)
        win = 100 * mult
        u["balance"] += win
        note = T('{0}\nБесплатный спин: +{1}', label, win)
    elif key == "fun":
        note = random.choice([
            T(random.choice(FORTUNES)),
            T(random.choice(JOKES)),
            T(random.choice(CASINO_FACTS)),
        ])
    elif key == "title":
        u["title"] = "🕶 Хакер"
        note = T('🕶 Теперь ты «Хакер»!')
    elif key == "fire":
        note = "🎆🎇✨🎉🎊✨🎇🎆"
    elif key == "reset":
        u["balance"] = START_BALANCE
        note = T('🧹 Баланс сброшен до {0}', START_BALANCE)

    save_users()
    try:
        await call.message.edit_text(cheat_text(u, note), reply_markup=cheat_keyboard(uid))
    except TelegramBadRequest:
        pass


# ---------- Магазин за фишки ----------

# ключ: (название на кнопке, описание, цена)
SHOP_ITEMS = {
    "ins": ("🛡 Страховка", "следующий проигрыш вернёт 50% ставки", 300),
    "box": ("🎁 Лутбокс", "случайный приз от 0 до 5000 фишек", 500),
    "clown": ("🤡 Титул «Клоун»", "показывается рядом с именем", 500),
    "cool": ("😎 Титул «Крутой»", "показывается рядом с именем", 2000),
    "king": ("👑 Титул «Король казино»", "показывается рядом с именем", 10000),
}
SHOP_TITLES = {"clown": "🤡 Клоун", "cool": "😎 Крутой", "king": "👑 Король казино"}
# (приз, вес) — в среднем приз ≈ 440 при цене 500, так что казино в плюсе
LOOTBOX = [(0, 30), (200, 30), (500, 22), (1000, 12), (2000, 5), (5000, 1)]


def shop_text(u: dict, note: str = "") -> str:
    lines = [
        f"{T(name)} — {price} 💰\n   {T(desc)}"
        for name, desc, price in SHOP_ITEMS.values()
    ]
    text = T('🛒 МАГАЗИН\n💰 Баланс: {0}\n🛡 Страховок: {1}\n\n{2}', u["balance"], u.get("insurance", 0), "\n".join(lines))
    return f"{text}\n\n{note}" if note else text


def shop_keyboard(owner: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, (name, _, price) in SHOP_ITEMS.items():
        kb.button(text=f"{T(name)} — {price}", callback_data=f"shp:{owner}:{key}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text=T('🗑 Удалить'), callback_data=f"del:{owner}"))
    return kb.as_markup()


@dp.message(Command("shop"))
async def shop_cmd(message: Message):
    u = ensure_user(message.from_user)
    await message.answer(shop_text(u), reply_markup=shop_keyboard(message.from_user.id))


@dp.callback_query(F.data.startswith("shp:"))
async def shop_callback(call: CallbackQuery):
    _, owner_text, key = call.data.split(":")
    if call.from_user.id != int(owner_text):
        await call.answer(T('Это не твой магазин, напиши /shop 🙂'), show_alert=True)
        return
    item = SHOP_ITEMS.get(key)
    if not item:
        await call.answer()
        return
    u = ensure_user(call.from_user)
    price = item[2]
    if u["balance"] < price:
        await call.answer(T('Не хватает фишек 😕 Нужно {0}', price), show_alert=True)
        return
    if key in SHOP_TITLES and u.get("title") == SHOP_TITLES[key]:
        await call.answer(T('Этот титул у тебя уже есть'), show_alert=True)
        return

    u["balance"] -= price
    if key == "ins":
        u["insurance"] = u.get("insurance", 0) + 1
        note = T('🛡 Страховка куплена!')
    elif key == "box":
        prize = random.choices([p for p, _ in LOOTBOX], weights=[w for _, w in LOOTBOX])[0]
        u["balance"] += prize
        note = T('🎁 Из лутбокса выпало: {0} фишек', prize)
    else:
        u["title"] = SHOP_TITLES[key]
        note = T('✅ Теперь ты {0}', SHOP_TITLES[key])
    save_users()

    await call.answer(note, show_alert=True)
    try:
        await call.message.edit_text(shop_text(u, note), reply_markup=shop_keyboard(call.from_user.id))
    except TelegramBadRequest:
        pass


# =====================================================================
#     АДМИН-ПАНЕЛЬ (скрыта: видна и работает только у OWNER_ID из .env)
# =====================================================================

ADMIN_HELP = (
    "🛠 АДМИН-ПАНЕЛЬ\n\n"
    "🚫 /ban — забанить (ответом на сообщение игрока, или /ban ID)\n"
    "✅ /unban ID — разбанить (или ответом на сообщение)\n"
    "💰 /grant ID сумма — выдать фишки из ничего (или ответом: /grant сумма)\n"
    "📊 /adminstats — статистика бота\n"
    "📋 /banned — список забаненных\n"
    "📢 /broadcast текст — разослать сообщение всем игрокам бота\n"
    "✉️ /msg ID текст — написать конкретному игроку (или ответом: /msg текст)"
)


def _resolve_target(message: Message, args):
    """Кого затронуть: ответ на сообщение игрока или ID первым словом.
    Возвращает (user_id, остаток текста после ID) или (None, "")."""
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot:
        return reply.from_user.id, (args or "").strip()
    parts = (args or "").split(maxsplit=1)
    if parts and parts[0].isdigit():
        return int(parts[0]), (parts[1] if len(parts) > 1 else "")
    return None, ""


def admin_stats_text() -> str:
    total_users = len(users)
    total_chips = sum(u.get("balance", 0) for u in users.values())
    banned = sum(1 for u in users.values() if u.get("banned"))
    return f"📊 Игроков: {total_users}\n💰 Всего фишек в игре: {total_chips}\n🚫 Забанено: {banned}"


def admin_banned_text() -> str:
    names = [f"• {u['name']} (id {uid})" for uid, u in users.items() if u.get("banned")]
    return "🚫 Забаненные:\n" + "\n".join(names) if names else "Забаненных нет 🎉"


@dp.message(Command("starton"))
async def starton_cmd(message: Message):
    if not is_owner(message.from_user.id):
        return  # для всех остальных этой команды как будто не существует
    kb = InlineKeyboardBuilder()
    kb.button(text="📊 Статистика", callback_data="adm:stats")
    kb.button(text="📋 Забаненные", callback_data="adm:banned")
    kb.adjust(2)
    await message.answer(ADMIN_HELP, reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("adm:"))
async def admin_callback(call: CallbackQuery):
    if not is_owner(call.from_user.id):
        await call.answer()
        return
    action = call.data.split(":")[1]
    text = admin_stats_text() if action == "stats" else admin_banned_text()
    await call.answer()
    await call.message.answer(text)


@dp.message(Command("ban"))
async def ban_cmd(message: Message, command: CommandObject):
    if not is_owner(message.from_user.id):
        return
    uid, _ = _resolve_target(message, command.args)
    if uid is None:
        await message.answer("Ответь на сообщение игрока командой /ban, либо напиши /ban ID")
        return
    if is_owner(uid):
        await message.answer("Себя забанить нельзя 😄")
        return
    u = users.get(uid)
    if not u:
        await message.answer("Такого игрока не знаю (он ещё не писал боту)")
        return
    u["banned"] = True
    save_users()
    await message.answer(f"🚫 {u['name']} (id {uid}) заблокирован")


@dp.message(Command("unban"))
async def unban_cmd(message: Message, command: CommandObject):
    if not is_owner(message.from_user.id):
        return
    uid, _ = _resolve_target(message, command.args)
    if uid is None:
        await message.answer("Напиши /unban ID или ответь на сообщение игрока")
        return
    u = users.get(uid)
    if not u:
        await message.answer("Такого игрока не знаю")
        return
    u["banned"] = False
    save_users()
    await message.answer(f"✅ {u['name']} (id {uid}) разблокирован")


@dp.message(Command("grant"))
async def grant_cmd(message: Message, command: CommandObject):
    if not is_owner(message.from_user.id):
        return
    uid, rest = _resolve_target(message, command.args)
    if uid is None or not rest:
        await message.answer("Пример: /grant 123456789 500  (или ответом на сообщение: /grant 500)")
        return
    try:
        amount = int(rest.split()[0])
    except ValueError:
        await message.answer("Сумма должна быть числом")
        return
    u = users.get(uid)
    if not u:
        await message.answer("Такого игрока не знаю")
        return
    u["balance"] += amount
    save_users()
    await message.answer(f"💰 Выдано {amount} фишек игроку {u['name']} (баланс: {u['balance']})")


@dp.message(Command("adminstats"))
async def adminstats_cmd(message: Message):
    if not is_owner(message.from_user.id):
        return
    await message.answer(admin_stats_text())


@dp.message(Command("banned"))
async def banned_cmd(message: Message):
    if not is_owner(message.from_user.id):
        return
    await message.answer(admin_banned_text())


@dp.message(Command("broadcast"))
async def broadcast_cmd(message: Message, command: CommandObject):
    if not is_owner(message.from_user.id):
        return
    if not command.args:
        await message.answer("Напиши текст рассылки: /broadcast Всем привет!")
        return
    text = command.args
    await message.answer(f"📢 Рассылка запущена для {len(users)} игроков...")
    sent = failed = 0
    for uid in list(users.keys()):
        try:
            await bot.send_message(uid, text)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await message.answer(f"📢 Готово: доставлено {sent}, не доставлено {failed}")


@dp.message(Command("msg"))
async def admin_msg_cmd(message: Message, command: CommandObject):
    if not is_owner(message.from_user.id):
        return
    uid, text = _resolve_target(message, command.args)
    if uid is None or not text:
        await message.answer(
            "Пример: /msg 123456789 Привет!  (или ответом на сообщение игрока: /msg Привет!)"
        )
        return
    u = users.get(uid)
    if not u:
        await message.answer("Такого игрока не знаю (он ещё не писал боту)")
        return
    try:
        await bot.send_message(uid, f"✉️ Сообщение от администрации:\n\n{text}")
    except Exception:
        await message.answer(f"❌ Не получилось отправить: игрок мог заблокировать бота")
        return
    await message.answer(f"✅ Отправлено игроку {u['name']} (id {uid})")


# =====================================================================
#              ПОДСКАЗКА «НАПИШИ /start» И ПРОФИЛЬ БОТА
# =====================================================================


@dp.message(F.text & ~F.text.startswith("/"))
async def fallback_handler(message: Message):
    """Обычный текст в личке: новичку подсказываем /start, остальным — /help."""
    if message.chat.type != "private":
        return
    if message.from_user.id not in users:
        await message.answer(T('👋 Привет! Напиши /start, чтобы начать игру 🎰'), reply_markup=del_kb(message.from_user.id))
    else:
        await message.answer(T('🤔 Я понимаю только команды. Напиши /help — покажу список.'), reply_markup=del_kb(message.from_user.id))


# (команда, описание на ru, uk, en) — меню команд в Telegram, у каждого на его языке
COMMAND_MENU = [
    ("start", "Начать игру", "Почати гру", "Start the game"),
    ("help", "Список команд", "Список команд", "Command list"),
    ("balance", "Мой баланс", "Мій баланс", "My balance"),
    ("daily", "Ежедневный бонус", "Щоденний бонус", "Daily bonus"),
    ("shop", "Магазин", "Магазин", "Shop"),
    ("code", "Ввести код", "Ввести код", "Enter code"),
    ("mine", "Копать", "Копати", "Mine"),
    ("fish", "Рыбалка", "Риболовля", "Fishing"),
    ("farm", "Ферма", "Ферма", "Farm"),
    ("business", "Мой бизнес", "Мій бізнес", "My business"),
    ("quests", "Задания на день", "Завдання на день", "Daily quests"),
    ("pet", "Питомец", "Улюбленець", "Pet"),
    ("quiz", "Викторина", "Вікторина", "Quiz"),
    ("slot", "Игровой автомат", "Ігровий автомат", "Slot machine"),
    ("poker", "Видеопокер", "Відеопокер", "Video poker"),
    ("blackjack", "Блэкджек", "Блекджек", "Blackjack"),
    ("roulette", "Рулетка", "Рулетка", "Roulette"),
    ("dice", "Кубики против бота", "Кубики проти бота", "Dice vs the bot"),
    ("coin", "Монетка", "Монетка", "Coin flip"),
    ("wheel", "Колесо фортуны", "Колесо фортуни", "Wheel of fortune"),
    ("duel", "Дуэль на кубиках", "Дуель на кубиках", "Dice duel"),
    ("rps", "Камень-ножницы-бумага", "Камінь-ножиці-папір", "Rock-paper-scissors"),
    ("shoot", "Дуэль на револьверах", "Дуель на револьверах", "Revolver duel"),
    ("higher", "Кто вытянет старшую карту", "Хто витягне старшу карту", "Highest card duel"),
    ("dartsduel", "Дуэль в дартс", "Дуель в дартс", "Darts duel"),
    ("basketduel", "Дуэль в баскетбол", "Дуель в баскетбол", "Basketball duel"),
    ("arm", "Армрестлинг", "Армрестлінг", "Arm wrestling"),
    ("durak", "Дурак онлайн", "Дурень онлайн", "Durak online"),
    ("texas", "Техасский холдем", "Техаський холдем", "Texas Hold'em"),
    ("top", "Таблица лидеров", "Таблиця лідерів", "Leaderboard"),
    ("profile", "Моя статистика", "Моя статистика", "My stats"),
    ("fortune", "Предсказание", "Передбачення", "Fortune"),
    ("lang", "Сменить язык", "Змінити мову", "Change language"),
]

BOT_DESCRIPTIONS = {
    "ru": "🎰 Казино-бот: автоматы, покер, блэкджек, рулетка, дуэли и дурак онлайн!\n\nНажми «Старт» или напиши /start, чтобы начать.",
    "uk": "🎰 Казино-бот: автомати, покер, блекджек, рулетка, дуелі та дурень онлайн!\n\nНатисни «Старт» або напиши /start, щоб почати.",
    "en": "🎰 Casino bot: slots, poker, blackjack, roulette, duels and online Durak!\n\nPress “Start” or type /start to begin.",
}

BOT_SHORT = {
    "ru": "Казино-бот 🎰 Игры, дуэли и приколы. Напиши /start",
    "uk": "Казино-бот 🎰 Ігри, дуелі та жарти. Напиши /start",
    "en": "Casino bot 🎰 Games, duels and fun. Type /start",
}


async def setup_bot_profile():
    """Описание бота (экран «Что умеет этот бот?» с кнопкой Старт) и меню команд на трёх языках."""
    try:
        variants = [("ru", 1), ("uk", 2), ("en", 3)]
        for code, idx in variants:
            commands = [BotCommand(command=c[0], description=c[idx]) for c in COMMAND_MENU]
            await bot.set_my_commands(commands, language_code=code)
            await bot.set_my_description(BOT_DESCRIPTIONS[code], language_code=code)
            await bot.set_my_short_description(BOT_SHORT[code], language_code=code)
        # для остальных языков — английский
        await bot.set_my_commands([BotCommand(command=c[0], description=c[3]) for c in COMMAND_MENU])
        await bot.set_my_description(BOT_DESCRIPTIONS["en"])
        await bot.set_my_short_description(BOT_SHORT["en"])
    except Exception:
        logging.exception("Не удалось обновить описание и меню бота")


# =====================================================================
#        ДОПОЛНИТЕЛЬНЫЕ МОДУЛИ (лежат рядом с main.py: extras_*.py)
# =====================================================================

import extras_business  # noqa: E402
import extras_core  # noqa: E402
import extras_economy  # noqa: E402
import extras_games  # noqa: E402
import extras_pets  # noqa: E402

extras_core.init(
    bot=bot,
    users=users,
    save_users=save_users,
    ensure_user=ensure_user,
    T=T,
    del_kb=del_kb,
    give_payout=give_payout,
)
for _module in (extras_economy, extras_business, extras_pets, extras_games):
    dp.include_router(_module.router)


async def main():
    await setup_bot_profile()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())