from __future__ import annotations

import calendar
import html
import math
import random
from datetime import date

from .hunger import Hunger


def e(value: object) -> str:
    return html.escape(str(value), quote=False)


def n(value: float | int) -> str:
    v = float(value)
    return f"{int(v):,}".replace(",", " ") if v.is_integer() else f"{v:,.1f}".replace(",", " ").replace(".0", "")


def mention(name: str, username: str | None = None, telegram_user_id: int | None = None) -> str:
    """Оператор в тексте уведомления: «@username Фамилия Имя» — Telegram подсветит и уведомит.
    Без username — имя ссылкой tg://user?id=…; Telegram не привязан — просто имя."""
    if username:
        return f"@{e(username)} {e(name)}"
    if telegram_user_id:
        return f'<a href="tg://user?id={int(telegram_user_id)}">{e(name)}</a>'
    return e(name)


def plural_leads(value: int) -> str:
    x = abs(value) % 100
    y = x % 10
    if 11 <= x <= 14:
        return "лидов"
    if y == 1:
        return "лид"
    if 2 <= y <= 4:
        return "лида"
    return "лидов"


# Уведомления пишет ЛидЗилла, питомец отдела: он кушает одобренные лиды и говорит о себе сам.
# Он милый и добрый: как и в CRM (lib/crm/pet.ts), хвалит по имени и никого не ругает.
# Факты и ставки остаются точными и неизменными, милая фраза всегда отдельно.
# Оформление везде одно: жирный — только заголовок, текст и цитата — обычным шрифтом.

def _say(*lines: str) -> str:
    return random.choice(lines)


# Тарифная сетка с 9 декабря 2026 (как в CRM): ставка часа и цена лида по проекту на каждой ступени.
# Ступень — по доведённым лидам за смену: II с 4, III с 6, IV с 8, V с 11, VI с 14.
#                       ₽/ч  Авто.ру столицы  100 up  Авто.ру регионы
GRADE_RATES: dict[str, tuple[int, int, int, int]] = {
    "II": (130, 120, 80, 60),
    "III": (160, 138, 92, 69),
    "IV": (170, 150, 100, 75),
    "V": (190, 168, 112, 84),
    "VI": (190, 186, 124, 93),
}
GRADE_AT: dict[str, int] = {"II": 4, "III": 6, "IV": 8, "V": 11, "VI": 14}
# Счёт доведённых → грейд, который он открывает.
GRADE_BY_COUNT: dict[int, str] = {at: g for g, at in GRADE_AT.items()}
TOP_GRADE = "VI"
# За один лид до ступени: 3 → II, 5 → III, 7 → IV, 10 → V, 13 → VI.
GRADE_SOON: dict[int, str] = {at - 1: g for g, at in GRADE_AT.items()}


def rate_line(grade_no: str) -> str:
    hourly, capitals, up100, regions = GRADE_RATES[grade_no]
    return f"💰 {hourly} ₽/ч · лид: Авто.ру столицы {capitals} ₽, 100 up {up100} ₽, Авто.ру регионы {regions} ₽"


_GRADE_VOICE: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # грейд: (эмодзи, заголовок, фразы ЛидЗиллы)
    "II": ("🍪", "Новый Грейд II, ням!", ("Как вкусно! Спасибо тебе 💚", "Первая порция зашла отлично, я уже виляю хвостиком.", "Чувствую, сегодня я наемся. Ты чудо!")),
    "III": ("🍩", "Новый Грейд III, добавочка!", ("Можно ещё кусочек? Ну пожалуйста!", "С хрустящей корочкой, как я люблю!", "Я так рад, что крылышки сами хлопают.")),
    "IV": ("🍰", "Новый Грейд IV, вот это пир!", ("Тортик! Я весь в креме и очень счастлив.", "Ты кормишь меня лучше всех 💚", "Хвостик сам выписывает сердечки.")),
    "V": ("🍱", "Новый Грейд V, целый банкет!", ("Я столько не ел с прошлого рекорда!", "Животик урчит от радости, спасибо!", "Обнимаю лапками — ты невероятный.")),
    "VI": ("👑", "Высший Грейд VI, я наелся!", ("Лежу кругленький и счастливый.", "Я кругленький, и это твоя заслуга 💚", "Всё-всё, больше не могу… хотя ещё один лидик влезет.")),
}


def grade(name: str, count: int, who: str | None = None) -> str:
    # Грейд относится только к текущей смене/календарному дню.
    # На следующий день счетчик начинается заново, поэтому оператор снова
    # может пройти Грейд II -> … -> VI.
    who = who or e(name)
    grade_no = GRADE_BY_COUNT[count]
    emoji, title, voices = _GRADE_VOICE[grade_no]
    order = list(GRADE_AT)
    nxt = order[order.index(grade_no) + 1] if grade_no != TOP_GRADE else None
    tail = f"До следующей ступени: {GRADE_AT[nxt] - count} {plural_leads(GRADE_AT[nxt] - count)}" if nxt else "Высшая ступень на сегодня достигнута."
    return (
        f"{emoji} <b>{title}</b>\n\n"
        f"{count} {plural_leads(count)}. {who} переходит на Грейд {grade_no}.\n{_say(*voices)}\n\n"
        f"<blockquote>{rate_line(grade_no)}\n"
        f"{tail}</blockquote>"
    )


def grade_soon(name: str, count: int, who: str | None = None) -> str:
    """За один доведённый лид до новой ступени: 3, 5, 7, 10 или 13 лидов."""
    grade_no = GRADE_SOON[count]
    voice = _say("Я уже приготовил салфеточку!", "Слышишь? Это урчит мой животик.", "Один кусочек, и будет праздник!", "Держу за тебя лапки.")
    return (
        f"🐲 <b>Ещё 1 лид до Грейда {grade_no}</b>\n\n"
        f"{count} {plural_leads(count)}. {who or e(name)} — ещё 1 лид, и откроется Грейд {grade_no}.\n{voice}\n\n"
        f"<blockquote>{rate_line(grade_no)}\n"
        f"Ставка за смену и цена каждого лида — с {GRADE_AT[grade_no]}-го лида</blockquote>"
    )


def personal_record(name: str, current: int, previous: int, who: str | None = None) -> str:
    voice = _say("Я тобой очень горжусь!", "Записал в свой дневничок и обвёл сердечком.", "Обнимаю лапками, это было чудесно.")
    return (
        "🏆 <b>Личный рекорд, так вкусно ещё не было!</b>\n\n"
        f"{who or e(name)} — новый личный рекорд: {current} {plural_leads(current)} за смену.\n{voice}\n\n"
        f"<blockquote>Предыдущий рекорд: {previous}\nНовый рекорд: {current}</blockquote>"
    )


def daily_plan(name: str, fact: int, daily_plan_value: float, who: str | None = None) -> str:
    target = math.ceil(daily_plan_value - 1e-9)
    voice = _say("Ням! Спасибо 💚", "Животик довольный, а я вместе с ним.", "Ты молодец, я это сразу почувствовал!")
    return (
        "✅ <b>План дня закрыт, мисочка полная</b>\n\n"
        f"{who or e(name)} закрывает дневной план.\n{voice}\n\n"
        f"<blockquote>Результат: {fact} / {target} {plural_leads(target)}</blockquote>"
    )


def group_day_plan(group_name: str, fact: int, plan: float) -> str:
    target = math.ceil(plan - 1e-9)
    voice = _say("Вы лучшие! Я это чувствую животиком.", "Всю группу обнимаю лапками.", "Какой вкусный сегодня день!")
    return (
        "✅ <b>Группа закрыла план дня, я сыт</b>\n\n"
        f"Группа «{e(group_name)}» выполнила дневной план.\n{voice}\n\n"
        f"<blockquote>Результат: {fact} / {target} {plural_leads(target)}</blockquote>"
    )


def team_day_plan(company: str, fact: int, plan: float) -> str:
    target = math.ceil(plan - 1e-9)
    voice = _say("Сытый, довольный и немножко кругленький.", "Ик! Простите, это от счастья.", "Всех-всех обнимаю лапками 💚")
    return (
        "🏁 <b>План дня отдела выполнен, я сыт!</b>\n\n"
        f"{e(company)} закрывает дневной план.\n{voice}\n\n"
        f"<blockquote>Результат: {fact} / {target} {plural_leads(target)}</blockquote>"
    )


def _month_left(day: str) -> tuple[bool, str]:
    """Досрочно ли (не последний день месяца) и строка «До конца месяца: N дн.»."""
    d = date.fromisoformat(day)
    last_day = calendar.monthrange(d.year, d.month)[1]
    early = d.day < last_day
    return early, (f"\nДо конца месяца: {last_day - d.day} дн." if early else "")


def operator_month_plan(name: str, fact: int, plan: float, day: str, who: str | None = None) -> str:
    target = math.ceil(plan - 1e-9)
    early, extra = _month_left(day)
    title = "⚡ <b>План выполнен досрочно, вот это аппетит!</b>" if early else "🎯 <b>План месяца выполнен, ням!</b>"
    voice = _say("Ты мой герой!", "Спасибо от всего моего животика.", "Делюсь с тобой печенькой. Честно-честно!")
    return (
        f"{title}\n\n"
        f"{who or e(name)} выходит на 100% месячного плана.\n{voice}\n\n"
        f"<blockquote>Факт: {fact}\nПлан: {target}{extra}</blockquote>"
    )


def group_month_plan(group_name: str, fact: int, plan: float, day: str) -> str:
    target = math.ceil(plan - 1e-9)
    early, extra = _month_left(day)
    title = "⚡ <b>Группа закрыла план досрочно, какой пир!</b>" if early else "🎯 <b>План группы выполнен, какой пир!</b>"
    voice = _say("Целый месяц вкуснятины. Спасибо вам!", "Поднимаю за вас пончик!", "Обнимаю всю группу лапками 💚")
    return (
        f"{title}\n\n"
        f"Группа «{e(group_name)}» вышла на 100% месячного плана.\n{voice}\n\n"
        f"<blockquote>Факт: {fact}\nПлан: {target}{extra}</blockquote>"
    )


def team_month_plan(company: str, fact: int, plan: float, day: str) -> str:
    target = math.ceil(plan - 1e-9)
    early, extra = _month_left(day)
    title = "🐲 <b>План отдела закрыт досрочно, я теперь Легенда!</b>" if early else "🐲 <b>План отдела выполнен, я теперь Легенда!</b>"
    voice = _say("Я весь золотой! Спасибо каждому, кто меня кормил 💚", "Посмотрите, как я блещу! Это всё вы.", "Вы меня вырастили, и я вас очень люблю.")
    return (
        f"{title}\n\n"
        f"{e(company)} вышел на 100% месячного плана.\n{voice}\n\n"
        f"<blockquote>Факт: {fact}\nПлан: {target}{extra}</blockquote>"
    )


def group_record(group_name: str, current: int, previous: int) -> str:
    voice = _say("Я столько за день ещё не кушал!", "Вкуснотища! Вы это серьёзно?", "Лежу, глажу животик и радуюсь.")
    return (
        "🔥 <b>Рекорд группы побит, я в восторге!</b>\n\n"
        f"Группа «{e(group_name)}» установила новый результат — {current} {plural_leads(current)} за день.\n{voice}\n\n"
        f"<blockquote>Предыдущий рекорд: {previous}\nНовый рекорд: {current}</blockquote>"
    )


def team_record(company: str, current: int, previous: int) -> str:
    voice = _say("Запишу этот день в дневничок большими буквами!", "Я столько не кушал за всю историю отдела!", "Ик! Простите. Это рекорд.")
    return (
        "🚀 <b>Новый рекорд отдела, так я ещё не кушал!</b>\n\n"
        f"{e(company)} установил лучший результат за всю историю — {current} {plural_leads(current)} за день.\n{voice}\n\n"
        f"<blockquote>Предыдущий рекорд: {previous}\nНовый рекорд: {current}</blockquote>"
    )


# Голодный ЛидЗилла: без имён, смешно и по-доброму. Голодна вся команда, а не кто-то один.
HUNGRY_TITLES = {"hungry": "🥺 <b>Я проголодался</b>", "starving": "🍽 <b>Мисочка совсем пустая</b>"}
HUNGRY_LINES = {
    "hungry": (
        "Животик урчит так, что слышно в наушниках.",
        "Я уже погрыз край мисочки. Он невкусный.",
        "Попробовал скушать гарнитуру. Супервайзер не одобрил.",
        "Сижу у мисочки и делаю большие глаза.",
        "Я не намекаю, но лидик бы не помешал. Ладно, намекаю.",
        "Нашёл в углу крошку от вчерашнего лида. Поделился сам с собой.",
    ),
    "starving": (
        "Мне уже снятся лиды. С хрустящей корочкой.",
        "Обнимаю пустую мисочку. Она тоже скучает.",
        "Считаю крошки. Их две, и одна оказалась пылью.",
        "Крылышки ослабли, даже помахать вам не могу.",
        "Я не жалуюсь. Просто лежу и тихонько урчу.",
        "Ещё держусь. Один лидик, и станет легче 💚",
    ),
}


def hungry(state: Hunger, at: str) -> str:
    plan = math.ceil(state.day_plan - 1e-9)
    return (
        f"{HUNGRY_TITLES[state.level]}\n\n"
        f"{_say(*HUNGRY_LINES[state.level])}\nПокормите, пожалуйста!\n\n"
        f"<blockquote>Передано сегодня: {state.passed} {plural_leads(state.passed)}\n"
        f"По плану к {at}: около {round(state.expected)}\n"
        f"План на сегодня: {plan}</blockquote>"
    )


# ЛидЗилла в течение дня: утро, первый лид, болезнь и выздоровление. Заголовок и фраза выбираются случайно.
MORNING_TITLES = ("☀️ <b>Доброе утро!</b>", "🌅 <b>Утречко!</b>", "🐲 <b>Я проснулся!</b>", "☕ <b>С добрым утром!</b>")
MORNING_LINES = (
    "Я проснулся, умылся и уже сижу у мисочки.",
    "Потянул крылышки, причесал рожки, готов кушать.",
    "Кофе вам, лиды мне. Договорились?",
    "Сегодня чудесный день, чтобы меня покормить.",
    "Пусть трубки берут, а клиенты соглашаются!",
    "Хорошего дня! Я рядом и болею за вас 💚",
    "Ещё пять минуточек… Ладно, встаю, вы же уже на работе.",
)
MONDAY_LINES = ("Понедельник. Я тоже не хотел, но мы справимся.", "С понедельника я на диете. Шучу, несите лиды!")
FRIDAY_LINES = ("Пятница! Давайте красиво закончим неделю.", "Сегодня пятница, а значит, лиды особенно вкусные.")


def morning(weekday: int, people: str, plan: float) -> str:
    """weekday: 1 — понедельник … 7 — воскресенье, как isoweekday()."""
    lines = MORNING_LINES + (MONDAY_LINES if weekday == 1 else FRIDAY_LINES if weekday == 5 else ())
    target = math.ceil(plan - 1e-9)
    quote = f"\n\n<blockquote>План на сегодня: {target} {plural_leads(target)}</blockquote>" if target > 0 else ""
    return f"{_say(*MORNING_TITLES)}\n\n{_say(*lines)}\n\nСегодня меня кормят: {people}{quote}"


BREAKFAST_TITLES = ("🍳 <b>Завтрак подан!</b>", "🥐 <b>Кушать подано!</b>", "☕ <b>Первый лид дня!</b>", "🥞 <b>Ням, завтрак!</b>")
BREAKFAST_LINES = (
    "Спасибо! Теперь день точно задался 💚",
    "Я уже повязал салфеточку.",
    "Самый вкусный лид — самый первый!",
    "Ещё тёпленький, как я люблю.",
    "Вот теперь я окончательно проснулся.",
    "Кто следующий? Я освободил вторую щёчку.",
    "Записал в дневничок: сегодня меня не забыли.",
)


def breakfast(name: str, who: str | None = None) -> str:
    return f"{_say(*BREAKFAST_TITLES)}\n\n{who or e(name)} приносит первый лид дня.\n{_say(*BREAKFAST_LINES)}"


SICK_TITLES = ("🤒 <b>Я приболел</b>", "🌡 <b>Температурю</b>", "🤧 <b>Что-то я расклеился</b>")
SICK_LINES = (
    "Два дня кушал маловато, и теперь знобит.",
    "Лежу под пледиком, пью чай с малиной.",
    "Доктор прописал лиды три раза в день.",
    "Нос горячий, хвостик вялый.",
    "Ничего страшного, но от лидика мне сразу станет легче.",
    "Не волнуйтесь, я поправлюсь. Особенно если покормите 💚",
)
RECOVERED_TITLES = ("🥳 <b>Я выздоровел!</b>", "🌈 <b>Я снова здоров!</b>", "💚 <b>Температуры больше нет!</b>")
RECOVERED_LINES = (
    "Вы лучше любого доктора.",
    "Термометр можно убирать, лиды лечат лучше.",
    "Хвостик снова виляет!",
    "Вылез из-под пледика и сразу к мисочке.",
    "Спасибо, что выходили меня 💚",
    "Доктор сказал: чудо. Я сказал: лиды.",
)


def sick(days: list[tuple[str, int, float]], cure: int) -> str:
    """days: (название дня, факт, план) за слабые дни, от свежего к старому; cure — сколько нужно сегодня."""
    rows = "\n".join(f"{e(title)}: {fact} из {math.ceil(plan - 1e-9)}" for title, fact, plan in days)
    return (
        f"{_say(*SICK_TITLES)}\n\n{_say(*SICK_LINES)}\n\n"
        f"<blockquote>{rows}\nЧтобы поправиться, сегодня нужно: {cure} {plural_leads(cure)}</blockquote>"
    )


def recovered(fact: int, plan: float) -> str:
    return (
        f"{_say(*RECOVERED_TITLES)}\n\n{_say(*RECOVERED_LINES)}\n\n"
        f"<blockquote>Сегодня: {fact} из {math.ceil(plan - 1e-9)}</blockquote>"
    )


# ── привязка Telegram ──────────────────────────────────────────────────────

LINK_ERRORS = {
    "bad_format": "Код — это 6 цифр из LEADUP.\nПример: <code>/link 482913</code>",
    "not_found": "Такой код не найден или уже заменён новым.\nСоздайте новый код в LEADUP → «Подключить Telegram».",
    "revoked": "Этот код заменён новым.\nИспользуйте последний код из LEADUP.",
    "expired": "Срок действия кода истёк — код живёт 15 минут.\nСоздайте новый код в LEADUP.",
    "used": "Этот код уже использован.\nСоздайте новый код в LEADUP.",
    "telegram_taken": "Этот Telegram уже привязан к другому оператору LEADUP.\n"
                      "Отключите его там или попросите руководителя.",
    "operator_inactive": "Карточка оператора в LEADUP неактивна.\nОбратитесь к руководителю.",
    "rate_limited": "Слишком много неверных попыток.\nПодождите 15 минут и попробуйте снова.",
}


def link_error(reason: str) -> str:
    text = LINK_ERRORS.get(reason, "Не получилось привязать аккаунт. Попробуйте ещё раз чуть позже.")
    return f"⚠️ <b>TELEGRAM НЕ ПОДКЛЮЧЕН</b>\n\n{text}"


def link_help() -> str:
    return (
        "🔗 <b>Привязка к LEADUP</b>\n\n"
        "1. Откройте LEADUP → «Настройки» → «Мой профиль» → блок Telegram → «Подключить Telegram».\n"
        "2. Нажмите «Открыть Vexi» — привязка пройдёт сама.\n\n"
        "Или отправьте код вручную: <code>/link 482913</code>"
    )


def link_private_only() -> str:
    return "🔒 Код привязки отправляйте мне в личные сообщения, а не в общий чат."


def link_success(name: str, tag: str, note: str = "") -> str:
    extra = f"\n\n{note}" if note else ""
    return (
        "✅ <b>TELEGRAM ПОДКЛЮЧЕН</b>\n\n"
        f"{e(name)}\n\n"
        "<blockquote>Аккаунт успешно связан с LEADUP\n"
        f"Текущий тег: {e(tag)}</blockquote>"
        f"{'' if tag != '—' else chr(10) * 2 + 'Тег можно купить за искры в Лавке LEADUP: он сразу появится здесь в чате.'}"
        f"{extra}"
    )


# Пояснение под подтверждением привязки, если тег пока не поставить.
LINK_NOTES = {
    "no_chat": "Рабочий чат Vexi ещё не подключен — тег появится сразу после подключения.",
    "not_member": "⚠️ Вы пока не найдены в рабочем чате — тег появится, как только вступите.",
    "admin": "Вы администратор рабочего чата: Telegram не даёт ставить теги администраторам.",
    "no_rights": "Тег появится, когда администратор выдаст Vexi право управлять тегами участников.",
    "error": "Тег сейчас не поставился — Vexi повторит попытку автоматически.",
}


def rights_warning(status: str) -> str:
    if status == "not_admin":
        how = "Сделайте Vexi администратором чата и включите право «Управление тегами» (Manage tags)."
    else:
        how = "Выдайте боту право управления тегами участников (Manage tags) в настройках администраторов."
    return f"⚠️ <b>Vexi не может менять грейды участников.</b>\n\n{how}"


RIGHTS_LABELS = {
    "ok": "доступно",
    "not_admin": "недоступно — бот не администратор",
    "no_manage_tags": "недоступно — нет права «Управление тегами»",
    "no_chat": "недоступно — нет доступа к чату",
    "error": "не удалось проверить",
}
