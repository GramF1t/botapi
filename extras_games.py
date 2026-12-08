"""Не казино: викторина (/quiz), ограбления (/rob), крестики-нолики (/ttt), виселица (/hangman)."""
import asyncio
import random
import time

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from extras_core import T, ctx, cooldown_left, first_arg, left_text, parse_amount, safe_edit

router = Router()

# =====================================================================
#                              ВИКТОРИНА
# =====================================================================

QUIZ_REWARD = 40
QUIZ_TTL = 30
QUIZ_CD = 60

# (вопрос, верный ответ, неверные варианты)
QUESTIONS = [
    ("Сколько сторон у шестиугольника?", "6", ["5", "7", "8"]),
    ("Столица Японии?", "Токио", ["Киото", "Осака", "Сеул"]),
    ("Какая планета ближе всех к Солнцу?", "Меркурий", ["Венера", "Марс", "Земля"]),
    ("Сколько континентов на Земле?", "7", ["5", "6", "8"]),
    ("Самый большой океан?", "Тихий", ["Атлантический", "Индийский", "Северный Ледовитый"]),
    ("Сколько карт в стандартной колоде для покера?", "52", ["36", "54", "48"]),
    ("Как называется самая высокая гора мира?", "Эверест", ["Монблан", "Эльбрус", "Килиманджаро"]),
    ("Химический символ золота?", "Au", ["Ag", "Fe", "Go"]),
    ("Сколько нот в октаве?", "7", ["5", "8", "12"]),
    ("Кто написал «Войну и мир»?", "Лев Толстой", ["Фёдор Достоевский", "Антон Чехов", "Александр Пушкин"]),
    ("Сколько игроков одной команды на поле в футболе?", "11", ["9", "10", "12"]),
    ("Самое большое млекопитающее?", "Синий кит", ["Слон", "Жираф", "Бегемот"]),
    ("Столица Украины?", "Киев", ["Харьков", "Львов", "Одесса"]),
    ("Сколько секунд в минуте?", "60", ["100", "30", "90"]),
    ("Каким газом мы дышим для жизни?", "Кислород", ["Азот", "Углекислый газ", "Гелий"]),
    ("Чему равна сумма очков на противоположных гранях кубика?", "7", ["6", "8", "10"]),
    ("Какое число зелёное в европейской рулетке?", "0", ["1", "36", "37"]),
    ("Столица Италии?", "Рим", ["Милан", "Венеция", "Неаполь"]),
    ("Сколько дней в високосном году?", "366", ["365", "364", "367"]),
    ("Какой природный материал самый твёрдый?", "Алмаз", ["Золото", "Железо", "Кварц"]),
    ("Кто создал теорию относительности?", "Альберт Эйнштейн", ["Исаак Ньютон", "Никола Тесла", "Галилео Галилей"]),
    ("Сколько цветов в радуге?", "7", ["5", "6", "8"]),
    ("Самое быстрое животное на суше?", "Гепард", ["Лев", "Антилопа", "Лошадь"]),
    ("Какая валюта в Японии?", "Иена", ["Юань", "Вона", "Рупия"]),
    ("Сколько лет в одном веке?", "100", ["10", "50", "1000"]),
    ("Столица Германии?", "Берлин", ["Мюнхен", "Гамбург", "Вена"]),
    ("Сколько градусов в прямом угле?", "90", ["45", "180", "60"]),
    ("Какая планета известна своими кольцами?", "Сатурн", ["Юпитер", "Марс", "Нептун"]),
]

quizzes = {}
quiz_counter = 0


def quiz_keyboard(qid: int, options: list):
    kb = InlineKeyboardBuilder()
    for i, option in enumerate(options):
        kb.button(text=option, callback_data=f"qz:{qid}:{i}")
    kb.adjust(2)
    return kb.as_markup()


@router.message(Command("quiz"))
async def quiz_cmd(message: Message):
    global quiz_counter
    u = ctx.ensure_user(message.from_user)
    left = cooldown_left(u, "cd_quiz", QUIZ_CD)
    if left > 0:
        await message.answer(T('⏳ Следующий вопрос через {0}', left_text(left)), reply_markup=ctx.del_kb(message.from_user.id))
        return
    u["cd_quiz"] = time.time()
    ctx.save_users()

    question, answer, wrong = random.choice(QUESTIONS)
    options = [answer] + list(wrong)
    random.shuffle(options)
    quiz_counter += 1
    qid = quiz_counter
    text = T('🧠 ВИКТОРИНА\n\n{0}\n\n⏱ {1} сек на ответ. Награда: {2} фишек', T(question), QUIZ_TTL, QUIZ_REWARD)
    sent = await message.answer(text, reply_markup=quiz_keyboard(qid, [T(o) for o in options]))
    quizzes[qid] = {
        "question": question,
        "answer": answer,
        "correct": options.index(answer),
        "owner": message.from_user.id,
        "private": message.chat.type == "private",
        "locked": set(),
        "chat_id": sent.chat.id,
        "msg_id": sent.message_id,
    }
    asyncio.create_task(quiz_expire(qid))


async def quiz_expire(qid: int):
    await asyncio.sleep(QUIZ_TTL)
    quiz = quizzes.pop(qid, None)
    if not quiz:
        return
    try:
        await ctx.bot.edit_message_text(
            T('🧠 {0}\n\n⌛ Время вышло. Правильный ответ: {1}', T(quiz["question"]), T(quiz["answer"])),
            chat_id=quiz["chat_id"], message_id=quiz["msg_id"],
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("qz:"))
async def quiz_callback(call: CallbackQuery):
    _, qid_text, idx_text = call.data.split(":")
    qid = int(qid_text)
    quiz = quizzes.get(qid)
    if not quiz:
        await call.answer(T('Вопрос уже закрыт'), show_alert=True)
        return
    uid = call.from_user.id
    if quiz["private"] and uid != quiz["owner"]:
        await call.answer(T('Это не твой вопрос 🙅'), show_alert=True)
        return
    if uid in quiz["locked"]:
        await call.answer(T('Ты уже отвечал на этот вопрос'), show_alert=True)
        return

    if int(idx_text) == quiz["correct"]:
        quizzes.pop(qid, None)
        u = ctx.ensure_user(call.from_user)
        u["balance"] += QUIZ_REWARD
        u["quiz_ok"] = u.get("quiz_ok", 0) + 1
        ctx.save_users()
        await call.answer(T('✅ Верно!'))
        await safe_edit(
            call.message,
            T('🧠 {0}\n\n✅ Верно! Ответ: {1}\n🏆 {2} получает {3} фишек', T(quiz["question"]), T(quiz["answer"]), u["name"], QUIZ_REWARD),
        )
        return

    quiz["locked"].add(uid)
    if quiz["private"]:
        quizzes.pop(qid, None)
        await call.answer(T('❌ Неверно'))
        await safe_edit(
            call.message,
            T('🧠 {0}\n\n❌ Неверно. Правильный ответ: {1}', T(quiz["question"]), T(quiz["answer"])),
        )
    else:
        await call.answer(T('❌ Неверно, второй попытки нет'), show_alert=True)


# =====================================================================
#                      ОГРАБЛЕНИЯ: /rob (ответом на сообщение)
# =====================================================================

ROB_CD = 600
ROB_MIN = 100
ROB_CHANCE = 0.4
ROB_MAX_STEAL = 2000


@router.message(Command("rob"))
async def rob_cmd(message: Message):
    thief = ctx.ensure_user(message.from_user)
    uid = message.from_user.id
    del_kb = ctx.del_kb(uid)
    if message.chat.type == "private":
        await message.answer(T('🦹 Грабить можно только в группе — ответь командой /rob на сообщение игрока.'), reply_markup=del_kb)
        return
    reply = message.reply_to_message
    if not reply or not reply.from_user or reply.from_user.is_bot or reply.from_user.id == uid:
        await message.answer(T('🦹 Ответь командой /rob на сообщение игрока, которого хочешь ограбить.'), reply_markup=del_kb)
        return
    victim = ctx.users.get(reply.from_user.id)
    if victim is None:
        await message.answer(T('Этот игрок ещё не в игре, грабить нечего 🤷'), reply_markup=del_kb)
        return
    if thief["balance"] < ROB_MIN:
        await message.answer(T('Нужно хотя бы {0} фишек, чтобы рисковать 😅', ROB_MIN), reply_markup=del_kb)
        return
    if victim["balance"] < ROB_MIN:
        await message.answer(T('У {0} почти нет фишек — не стоит связываться', victim["name"]), reply_markup=del_kb)
        return
    left = cooldown_left(thief, "cd_rob", ROB_CD)
    if left > 0:
        await message.answer(T('⏳ Полиция ещё ищет тебя. Подожди {0}', left_text(left)), reply_markup=del_kb)
        return

    thief["cd_rob"] = time.time()
    if victim.get("locks", 0) > 0:
        victim["locks"] -= 1
        ctx.save_users()
        await message.answer(
            T('🔒 У {0} стоял замок! Ограбление сорвалось, а замок сломался.', victim["name"]),
            reply_markup=del_kb,
        )
        return

    if random.random() < ROB_CHANCE:
        amount = int(victim["balance"] * random.uniform(0.1, 0.3))
        amount = min(max(amount, 1), ROB_MAX_STEAL)
        victim["balance"] -= amount
        thief["balance"] += amount
        thief["robbed"] = thief.get("robbed", 0) + 1
        text = T('🦹 {0} ограбил {1} и унёс {2} фишек!\n💰 Баланс вора: {3}', thief["name"], victim["name"], amount, thief["balance"])
    else:
        fine = min(thief["balance"], max(50, int(thief["balance"] * 0.1)))
        thief["balance"] -= fine
        victim["balance"] += fine
        text = T('🚨 {0} попался! Штраф {1} фишек уходит игроку {2}.\n💰 Баланс: {3}', thief["name"], fine, victim["name"], thief["balance"])
    ctx.save_users()
    await message.answer(text, reply_markup=del_kb)


# =====================================================================
#                   КРЕСТИКИ-НОЛИКИ: /ttt [ставка] (в группе)
# =====================================================================

TTT_OPEN_TTL = 60
TTT_IDLE_TTL = 120
TTT_LINES = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]
TTT_MARK = {"": "▫️", "x": "❌", "o": "⭕"}

ttt_games = {}
ttt_counter = 0


def ttt_winner(board: list):
    """Возвращает 'x' / 'o' / None."""
    for a, b, c in TTT_LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return None


def ttt_board_text(board: list) -> str:
    return "\n".join("".join(TTT_MARK[board[r * 3 + c]] for c in range(3)) for r in range(3))


def ttt_busy(uid: int) -> bool:
    return any(uid in (g["x"], g.get("o")) for g in ttt_games.values())


def ttt_keyboard(gid: int, board: list):
    kb = InlineKeyboardBuilder()
    for i, cell in enumerate(board):
        kb.button(text=TTT_MARK[cell], callback_data=f"tt:{gid}:{i}")
    kb.adjust(3)
    return kb.as_markup()


def ttt_open_keyboard(gid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text=T('⚔️ Принять вызов'), callback_data=f"ttc:{gid}:accept")
    kb.button(text=T('❌ Отмена'), callback_data=f"ttc:{gid}:cancel")
    kb.adjust(2)
    return kb.as_markup()


def ttt_name(uid: int) -> str:
    return ctx.users[uid]["name"]


def ttt_turn_text(g: dict) -> str:
    current = g["x"] if g["turn"] == "x" else g["o"]
    return T(
        '❌⭕ КРЕСТИКИ-НОЛИКИ | Банк: {0}\n❌ {1}  vs  ⭕ {2}\n\nХодит: {3} {4}',
        g["bet"] * 2, ttt_name(g["x"]), ttt_name(g["o"]), TTT_MARK[g["turn"]], ttt_name(current),
    )


async def ttt_edit(g: dict, text: str, markup=None):
    try:
        await ctx.bot.edit_message_text(text, chat_id=g["chat_id"], message_id=g["msg_id"], reply_markup=markup)
    except Exception:
        pass


@router.message(Command("ttt"))
async def ttt_cmd(message: Message, command: CommandObject):
    global ttt_counter
    u = ctx.ensure_user(message.from_user)
    uid = message.from_user.id
    del_kb = ctx.del_kb(uid)
    if message.chat.type == "private":
        await message.answer(T('❌⭕ Крестики-нолики играются в группе: напиши /ttt там, где есть друг.'), reply_markup=del_kb)
        return
    if ttt_busy(uid):
        await message.answer(T('Ты уже в незаконченной партии ❌⭕'), reply_markup=del_kb)
        return
    bet, err = parse_amount(first_arg(command), u["balance"], default=0)
    if err:
        await message.answer(err, reply_markup=del_kb)
        return

    target = None
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot and reply.from_user.id != uid:
        target = reply.from_user

    u["balance"] -= bet
    ctx.save_users()
    ttt_counter += 1
    gid = ttt_counter
    who = T('игроку {0}', target.full_name) if target else T('всем в чате')
    bet_text = T('💰 Ставка: {0} с каждого', bet) if bet else T('💰 Без ставки, просто для удовольствия')
    sent = await message.answer(
        T('❌⭕ КРЕСТИКИ-НОЛИКИ\n\n👤 {0} бросает вызов {1}!\n{2}\n\nЖми «Принять вызов» — ждём {3} сек ⏳', u["name"], who, bet_text, TTT_OPEN_TTL),
        reply_markup=ttt_open_keyboard(gid),
    )
    ttt_games[gid] = {
        "id": gid, "bet": bet, "x": uid, "o": None, "target": target.id if target else None,
        "board": [""] * 9, "turn": "x", "status": "open", "last": time.monotonic(),
        "chat_id": sent.chat.id, "msg_id": sent.message_id,
    }
    asyncio.create_task(ttt_watch(gid))


async def ttt_watch(gid: int):
    """Закрывает партию, если никто не принял вызов или долго нет ходов, и возвращает ставки."""
    while True:
        await asyncio.sleep(10)
        g = ttt_games.get(gid)
        if not g:
            return
        limit = TTT_OPEN_TTL if g["status"] == "open" else TTT_IDLE_TTL
        if time.monotonic() - g["last"] > limit:
            ttt_games.pop(gid, None)
            ctx.users[g["x"]]["balance"] += g["bet"]
            if g["o"]:
                ctx.users[g["o"]]["balance"] += g["bet"]
            ctx.save_users()
            note = T('⌛ Вызов никто не принял. Ставка возвращена.') if g["status"] == "open" else T('⌛ Партия закрыта: долго не было ходов. Ставки возвращены.')
            await ttt_edit(g, note)
            return


@router.callback_query(F.data.startswith("ttc:"))
async def ttt_challenge_callback(call: CallbackQuery):
    _, gid_text, action = call.data.split(":")
    g = ttt_games.get(int(gid_text))
    if not g or g["status"] != "open":
        await call.answer(T('Этот вызов уже неактуален'), show_alert=True)
        return
    uid = call.from_user.id

    if action == "cancel":
        if uid != g["x"]:
            await call.answer(T('Отменить может только автор вызова'), show_alert=True)
            return
        ttt_games.pop(g["id"], None)
        ctx.users[uid]["balance"] += g["bet"]
        ctx.save_users()
        await call.answer()
        await safe_edit(call.message, T('❌ Вызов отменён. Ставка возвращена.'))
        return

    if uid == g["x"]:
        await call.answer(T('Нельзя принять свой же вызов 😄'), show_alert=True)
        return
    if g["target"] and uid != g["target"]:
        await call.answer(T('Этот вызов брошен другому игроку'), show_alert=True)
        return
    if ttt_busy(uid):
        await call.answer(T('Ты уже в другой партии'), show_alert=True)
        return
    opp = ctx.ensure_user(call.from_user)
    if opp["balance"] < g["bet"]:
        await call.answer(T('Не хватает фишек: нужно {0}', g["bet"]), show_alert=True)
        return

    opp["balance"] -= g["bet"]
    ctx.save_users()
    g["o"] = uid
    g["status"] = "play"
    g["last"] = time.monotonic()
    await call.answer(T('Вызов принят!'))
    await safe_edit(call.message, ttt_turn_text(g), ttt_keyboard(g["id"], g["board"]))


def ttt_pay(g: dict, winner_mark):
    """Раздаёт банк. winner_mark: 'x', 'o' или None (ничья)."""
    bet = g["bet"]
    ux, uo = ctx.users[g["x"]], ctx.users[g["o"]]
    if winner_mark is None:
        ctx.give_payout(ux, bet, bet)
        ctx.give_payout(uo, bet, bet)
    else:
        win, lose = (ux, uo) if winner_mark == "x" else (uo, ux)
        ctx.give_payout(win, bet, bet * 2)
        ctx.give_payout(lose, bet, 0)
    ctx.save_users()


@router.callback_query(F.data.startswith("tt:"))
async def ttt_move_callback(call: CallbackQuery):
    _, gid_text, cell_text = call.data.split(":")
    g = ttt_games.get(int(gid_text))
    if not g or g["status"] != "play":
        await call.answer(T('Эта партия уже закончилась'), show_alert=True)
        return
    uid = call.from_user.id
    if uid not in (g["x"], g["o"]):
        await call.answer(T('Ты не участвуешь в этой партии 🙅'), show_alert=True)
        return
    current = g["x"] if g["turn"] == "x" else g["o"]
    if uid != current:
        await call.answer(T('Сейчас не твой ход'), show_alert=True)
        return
    cell = int(cell_text)
    if g["board"][cell]:
        await call.answer(T('Эта клетка занята'), show_alert=True)
        return

    g["board"][cell] = g["turn"]
    g["last"] = time.monotonic()
    win = ttt_winner(g["board"])
    full = all(g["board"])
    if win or full:
        ttt_games.pop(g["id"], None)
        ttt_pay(g, win)
        board = ttt_board_text(g["board"])
        if win:
            winner_uid = g["x"] if win == "x" else g["o"]
            result = T('🏆 Победитель: {0}! Забирает {1}', ttt_name(winner_uid), g["bet"] * 2)
        else:
            result = T('🤝 Ничья! Ставки возвращены.')
        await call.answer()
        await safe_edit(call.message, T('❌⭕ КРЕСТИКИ-НОЛИКИ\n\n{0}\n\n{1}', board, result))
        return

    g["turn"] = "o" if g["turn"] == "x" else "x"
    await call.answer()
    await safe_edit(call.message, ttt_turn_text(g), ttt_keyboard(g["id"], g["board"]))


# =====================================================================
#                           ВИСЕЛИЦА: /hangman
# =====================================================================

HG_WORDS = [
    "казино", "рулетка", "фишка", "покер", "джекпот", "колода", "крупье", "ставка", "выигрыш",
    "удача", "дракон", "питомец", "рыбалка", "ферма", "урожай", "алмаз", "сокровище", "кубик",
    "монета", "дурак", "блэкджек", "король", "валет", "азарт", "победа", "турнир", "сейф", "банк",
]
HG_ALPHABET = "абвгдежзийклмнопрстуфхцчшщъыьэюя"
HG_STAGES = ["😀", "🙂", "😐", "😟", "😨", "😱", "💀"]
HG_MAX_WRONG = 6
HG_REWARD = 40
HG_CD = 60

hg_games = {}
hg_counter = 0


def hg_text(g: dict, note: str = "") -> str:
    shown = " ".join(ch.upper() if ch in g["good"] else "_" for ch in g["word"])
    used = " ".join(sorted(g["good"] | g["bad"])) or "—"
    wrong = len(g["bad"])
    text = T(
        '🔤 ВИСЕЛИЦА\n\n{0}\n\n{1} Ошибок: {2}/{3}\nБуквы: {4}\nНаграда за победу: {5} фишек',
        shown, HG_STAGES[wrong], wrong, HG_MAX_WRONG, used, HG_REWARD,
    )
    return f"{text}\n\n{note}" if note else text


def hg_keyboard(g: dict):
    kb = InlineKeyboardBuilder()
    used = g["good"] | g["bad"]
    for letter in HG_ALPHABET:
        if letter not in used:
            kb.button(text=letter.upper(), callback_data=f"hg:{g['id']}:{letter}")
    kb.adjust(8)
    return kb.as_markup()


@router.message(Command("hangman"))
async def hangman_cmd(message: Message):
    global hg_counter
    u = ctx.ensure_user(message.from_user)
    uid = message.from_user.id
    left = cooldown_left(u, "cd_hg", HG_CD)
    if left > 0:
        await message.answer(T('⏳ Следующая игра через {0}', left_text(left)), reply_markup=ctx.del_kb(uid))
        return
    u["cd_hg"] = time.time()
    ctx.save_users()
    for old in [gid for gid, g in hg_games.items() if g["owner"] == uid]:
        hg_games.pop(old, None)
    hg_counter += 1
    g: dict = {"id": hg_counter, "owner": uid, "word": random.choice(HG_WORDS), "good": set(), "bad": set()}
    hg_games[hg_counter] = g
    await message.answer(hg_text(g), reply_markup=hg_keyboard(g))


@router.callback_query(F.data.startswith("hg:"))
async def hangman_callback(call: CallbackQuery):
    _, gid_text, letter = call.data.split(":")
    g = hg_games.get(int(gid_text))
    if not g:
        await call.answer(T('Эта игра уже закончилась'), show_alert=True)
        return
    if call.from_user.id != g["owner"]:
        await call.answer(T('Это не твоя игра, напиши /hangman 🙂'), show_alert=True)
        return
    if letter not in HG_ALPHABET or letter in g["good"] or letter in g["bad"]:
        await call.answer()
        return

    if letter in g["word"]:
        g["good"].add(letter)
    else:
        g["bad"].add(letter)

    if all(ch in g["good"] for ch in g["word"]):
        hg_games.pop(g["id"], None)
        u = ctx.ensure_user(call.from_user)
        u["balance"] += HG_REWARD
        ctx.save_users()
        await call.answer(T('🎉 Победа!'))
        await safe_edit(call.message, hg_text(g, T('🎉 Слово угадано! +{0} фишек\nБаланс: {1}', HG_REWARD, u["balance"])))
        return
    if len(g["bad"]) >= HG_MAX_WRONG:
        hg_games.pop(g["id"], None)
        await call.answer(T('💀 Проигрыш'))
        await safe_edit(call.message, hg_text(g, T('💀 Не угадал. Это было слово: {0}', g["word"].upper())))
        return

    await call.answer()
    await safe_edit(call.message, hg_text(g), hg_keyboard(g))