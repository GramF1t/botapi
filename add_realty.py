"""Подключает недвижимость (extras_realty.py) к main.py и дополняет списки команд.

Положи этот файл и extras_realty.py рядом с main.py и запусти:
    python add_realty.py

Что меняется (только эти места, админ-панель и остальной код не трогаются):
  1. импорт и подключение модуля extras_realty;
  2. список команд в /start и /help (HELP_TEXT);
  3. меню команд Telegram (кнопка «/» у поля ввода) — добавляются все недостающие команды.
Каждый шаг делается, только если его ещё нет, так что скрипт можно запускать повторно.
Старый файл сохраняется как main.py.bak
"""
import shutil
import sys

PATH = sys.argv[1] if len(sys.argv) > 1 else "main.py"

with open(PATH, "r", encoding="utf-8") as f:
    src = f.read()
original = src


def replace_once(text, old, new, what):
    n = text.count(old)
    if n != 1:
        sys.exit(f"Не получилось: «{what}» (нужное место найдено {n} раз, ожидалось 1). Ничего не изменено.")
    return text.replace(old, new)


# 1. импорт и роутер
if "import extras_realty" not in src:
    src = replace_once(
        src,
        "import extras_pets  # noqa: E402\n",
        "import extras_pets  # noqa: E402\nimport extras_realty  # noqa: E402\n",
        "импорт",
    )
if "extras_realty)" not in src:
    src = replace_once(
        src,
        "for _module in (extras_economy, extras_business, extras_pets, extras_games):",
        "for _module in (extras_economy, extras_business, extras_pets, extras_games, extras_realty):",
        "список модулей",
    )

# 2. справка (/start и /help)
biz_help = r'    "/business Название — свой бизнес 🏢 (доход каждые 12 часов)\n"' + "\n"
if '"/realty' not in src:
    src = replace_once(
        src,
        biz_help,
        biz_help
        + r'    "/realty — недвижимость 🏙 (покупка, аренда, ипотека, рынок)\n"' + "\n"
        + r'    "/rent — быстро собрать аренду 📦\n"' + "\n"
        + r'    "/city — карта твоего города 🗺 (ответом — чужого)\n"' + "\n"
        + r'    "/party — вечеринка в твоей недвижимости 🎉\n"' + "\n"
        + r'    "/toprealty — рейтинг владельцев 🏆\n"' + "\n",
        "справка",
    )

# 3. меню команд Telegram: добавляем всё, чего там ещё нет
MENU = [
    ("realty", "Недвижимость", "Нерухомість", "Real estate"),
    ("rent", "Собрать аренду", "Зібрати оренду", "Collect rent"),
    ("city", "Карта города", "Мапа міста", "City map"),
    ("party", "Вечеринка", "Вечірка", "Party"),
    ("toprealty", "Топ владельцев", "Топ власників", "Top owners"),
    ("collect", "Собрать урожай", "Зібрати врожай", "Collect harvest"),
    ("achievements", "Достижения", "Досягнення", "Achievements"),
    ("petbattle", "Бой питомцев", "Бій улюбленців", "Pet battle"),
    ("hangman", "Виселица", "Шибениця", "Hangman"),
    ("ttt", "Крестики-нолики", "Хрестики-нулики", "Tic-tac-toe"),
    ("rob", "Ограбить игрока", "Пограбувати гравця", "Rob a player"),
    ("darts", "Дартс", "Дартс", "Darts"),
    ("basket", "Баскетбол", "Баскетбол", "Basketball"),
    ("football", "Футбол", "Футбол", "Football"),
    ("bowling", "Боулинг", "Боулінг", "Bowling"),
    ("bonus", "Бонус банкроту", "Бонус банкруту", "Bankruptcy bonus"),
    ("give", "Перевести фишки", "Переказати фішки", "Send chips"),
    ("sound", "Звуки вкл/выкл", "Звуки вкл/викл", "Sounds on/off"),
    ("luck", "Моя удача", "Моя удача", "My luck"),
    ("joke", "Шутка", "Жарт", "Joke"),
    ("8ball", "Магический шар", "Магічна куля", "Magic 8-ball"),
    ("roll", "Случайное число", "Випадкове число", "Random number"),
    ("fact", "Факт про казино", "Факт про казино", "Casino fact"),
]
lang_line = '    ("lang", "Сменить язык", "Змінити мову", "Change language"),\n'
new_lines = "".join(
    f'    ("{cmd}", "{ru}", "{uk}", "{en}"),\n'
    for cmd, ru, uk, en in MENU
    if f'("{cmd}",' not in src
)
if new_lines:
    src = replace_once(src, lang_line, lang_line + new_lines, "меню команд")

if src == original:
    sys.exit("Всё уже на месте — ничего менять не нужно.")

shutil.copyfile(PATH, PATH + ".bak")
with open(PATH, "w", encoding="utf-8") as f:
    f.write(src)
print(f"Готово! Старый файл сохранён как {PATH}.bak. Теперь запускай бота как обычно.")