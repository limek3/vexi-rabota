"""«Я проголодался»: ЛидЗилла пишет в чат команды, если лидов к этому часу передали мало.

Правила те же, что у сытости питомца в CRM (lib/crm/pet.ts):
  • план берём на сегодня: личные планы тех, кто в смене (см. daily.Summary.today_plan), а не долю от плана месяца;
  • сравниваем не со всем этим планом, а с тем, сколько обычно успевают к этому часу:
    долю берём из лидов за 30 дней, поэтому утром он не голодает зря;
  • меньше 45% от ожидаемого — голоден, меньше 20% — очень голоден;
  • никого не называет по имени: голодный — значит, голодна вся команда.

В отличие от сытости считаем всё, что передали: и доведённые лиды, и те, что ещё на проверке.
Супервайзеры часто проверяют после обеда, и это не повод говорить, что лидов мало.

Не спамит: проверка только в HUNGER_TIMES (по умолчанию 13:00 и 17:00), не больше одного сообщения
на проверку и чат. После долгого простоя бота устаревшую проверку не догоняет.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

# Пороги настроения из CRM: fullness < 45 — hungry, fullness < 20 — starving.
HUNGRY_BELOW = 0.45
STARVING_BELOW = 0.20
# К этому часу по плану ожидается совсем мало: о таком молчим, разница может быть случайной.
MIN_EXPECTED = 3.0
# Сколько лидов нужно в истории, чтобы верить доле по часам; меньше — равномерно с 10 до 20.
PROFILE_MIN = 60
# Бот перезапустился позже этого времени после проверки — она уже неактуальна.
CHECK_WINDOW_MINUTES = 45
# Слабый день, как в CRM (WEAK в lib/crm/pet.ts): меньше 70% плана. Два таких подряд — приболел.
WEAK = 0.7
SICK_AFTER = 2


@dataclass(frozen=True, slots=True)
class Hunger:
    level: str  # "hungry" или "starving"
    passed: int
    expected: float
    day_plan: float


def share_by(hour: int, minute: int, stamps: Iterable[str]) -> float:
    """Какая доля дневных лидов обычно передана к этому времени. stamps — поле at, «ГГГГ-ММ-ДДTЧЧ:ММ»."""
    now = f"{hour:02d}:{minute:02d}"
    times = [s[11:16] for s in stamps]
    if len(times) < PROFILE_MIN:
        return max(0.0, min(1.0, (hour + minute / 60 - 10) / 10))
    return sum(1 for t in times if t < now) / len(times)


def assess(passed: int, day_plan: float, share: float, on_shift: bool) -> Hunger | None:
    """Голоден ли он сейчас. None — всё хорошо, плана нет или сегодня никто не работает."""
    expected = day_plan * share
    if not on_shift or day_plan <= 0 or expected < MIN_EXPECTED:
        return None
    ratio = passed / expected
    if ratio >= HUNGRY_BELOW:
        return None
    return Hunger("starving" if ratio < STARVING_BELOW else "hungry", passed, expected, day_plan)


def due_check(hour: int, minute: int, times: Iterable[tuple[int, int]]) -> tuple[int, int] | None:
    """Какая проверка идёт сейчас: самая поздняя из наступивших за последние CHECK_WINDOW_MINUTES."""
    now = hour * 60 + minute
    fresh = [t for t in times if 0 <= now - (t[0] * 60 + t[1]) < CHECK_WINDOW_MINUTES]
    return max(fresh) if fresh else None


def is_weak(fact: int, plan: float) -> bool:
    return plan > 0 and fact / plan < WEAK


def cure_target(plan: float) -> int:
    """Сколько лидов нужно за день, чтобы он перестал быть слабым."""
    return math.ceil(plan * WEAK - 1e-9)


def previous_workdays(day: date, is_workday: Callable[[date], bool], count: int = SICK_AFTER, look_back: int = 21) -> list[date]:
    """Прошлые рабочие дни, от свежего к старому. Выходные и праздники болезнь не прерывают и не вызывают."""
    out: list[date] = []
    for i in range(1, look_back + 1):
        d = day - timedelta(days=i)
        if is_workday(d):
            out.append(d)
            if len(out) == count:
                break
    return out
