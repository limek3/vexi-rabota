"""ЛидЗилла в течение дня: утро, завтрак, болезнь и выздоровление, план на сегодня."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

from leadup_bot import hunger, messages
from leadup_bot.chats import Chats
from leadup_bot.daily import DayLead, DayShift, build_summary
from leadup_bot.events import EventEngine, ReferenceData
from leadup_bot.metrics import MetricsCache
from leadup_bot.models import Group, Operator, Settings
from test_telegram_tags import CHAT, FakeStore, FakeTelegram, LinkDB, _bot, lead, op, run

DAY = "2026-09-23"  # среда; как DAY в test_telegram_tags
GROUP = Group(id="g1", name="Группа 1", monthly_plan=0, active=True, deleted_at=None)


def _op(id: str, name: str, plan: float) -> Operator:
    return Operator(id=id, name=name, group_id="g1", status="active", hire_date="2026-01-01", fire_date="", monthly_plan=plan, deleted_at=None)


def _summary(on_shift: list[str]):
    ops = {"a": _op("a", "Первый Иван", 220), "b": _op("b", "Вторая Анна", 220), "c": _op("c", "Третий Пётр", 220)}
    shifts = [DayShift(DAY, x, 8, "work") for x in on_shift]
    return build_summary(DAY, [DayLead(f"{DAY}T10:00", "a", "g1", "done")], shifts, ops, {"g1": GROUP}, {}, Settings(), "g1")


def test_today_plan_follows_who_is_on_shift() -> None:
    all_three, one = _summary(["a", "b", "c"]), _summary(["a"])
    assert one.today_plan < all_three.today_plan, "на смене один человек — и ждём от него меньше"
    assert one.today_plan == one.shift_plan > 0
    assert [x.op.id for x in one.on_shift] == ["a"]


def test_today_plan_never_above_day_plan_and_falls_back() -> None:
    s = SimpleNamespace(shift_plan=50.0, day_plan=34.0)
    from leadup_bot.daily import Summary

    assert Summary.today_plan.fget(s) == 34.0  # type: ignore[attr-defined]
    assert Summary.today_plan.fget(SimpleNamespace(shift_plan=0.0, day_plan=34.0)) == 34.0  # type: ignore[attr-defined]
    assert Summary.today_plan.fget(SimpleNamespace(shift_plan=12.0, day_plan=0.0)) == 12.0  # type: ignore[attr-defined]


def test_weak_days_and_workdays() -> None:
    assert hunger.is_weak(23, 34) and not hunger.is_weak(24, 34) and not hunger.is_weak(0, 0)
    assert hunger.cure_target(34) == 24
    # среда: прошлые рабочие — вторник и понедельник; в понедельник прошлые — пятница и четверг
    weekdays = lambda d: d.isoweekday() <= 5  # noqa: E731
    assert hunger.previous_workdays(date(2026, 9, 23), weekdays) == [date(2026, 9, 22), date(2026, 9, 21)]
    assert hunger.previous_workdays(date(2026, 9, 21), weekdays) == [date(2026, 9, 18), date(2026, 9, 17)]


def test_every_message_has_variations_and_only_title_bold() -> None:
    for pool in (messages.MORNING_TITLES, messages.BREAKFAST_TITLES, messages.SICK_TITLES, messages.RECOVERED_TITLES):
        assert len(pool) >= 3 and len(set(pool)) == len(pool)
    for pool in (messages.MORNING_LINES, messages.BREAKFAST_LINES, messages.SICK_LINES, messages.RECOVERED_LINES):
        assert len(pool) >= 6 and len(set(pool)) == len(pool)
    texts = [
        messages.morning(3, "Иванов И. (8 ч)", 12.2), messages.breakfast("Иван"),
        messages.sick([("вт, 22 сентября", 3, 34), ("пн, 21 сентября", 5, 34)], 24), messages.recovered(30, 34),
    ]
    for t in texts:
        first, _, rest = t.partition("\n")
        assert t.count("<b>") == 1 and "<b>" in first and "<b>" not in rest, t


def test_message_facts() -> None:
    t = messages.morning(3, "Иванов И. (8 ч)", 12.2)
    assert "Сегодня меня кормят: Иванов И. (8 ч)" in t and "План на сегодня: 13 лидов" in t
    assert "План на сегодня" not in messages.morning(6, "Иванов И. (8 ч)", 0), "в выходной плана нет"
    t = messages.sick([("вт, 22 сентября", 3, 34), ("пн, 21 сентября", 5, 34)], 24)
    assert "вт, 22 сентября: 3 из 34" in t and "пн, 21 сентября: 5 из 34" in t and "сегодня нужно: 24 лида" in t
    assert "Сегодня: 30 из 34" in messages.recovered(30, 34)
    assert "@ivan Иван приносит первый лид дня." in messages.breakfast("Иван", who="@ivan Иван")
    monday = messages.morning(1, "x", 1)
    assert any(x in monday for x in messages.MORNING_LINES + messages.MONDAY_LINES)


def _engine(today: str | None = DAY):
    store, cache, sent = FakeStore(), MetricsCache(), []

    async def sender(text: str, target: Any = None) -> None:
        sent.append(text)

    ops = {"op1": op(name="Оленчук Борис")}
    engine = EventEngine(
        store, cache, ReferenceData(ops, {}, {}, Settings()), sender,  # type: ignore[arg-type]
        mention=lambda o: f"@boris {o.name}", today=(lambda: today) if today else None,
    )
    return engine, cache, sent


def _breakfasts(sent: list[str]) -> list[str]:
    return [t for t in sent if "приносит первый лид дня" in t]


def test_breakfast_only_on_first_lead_of_today() -> None:
    async def scenario() -> None:
        engine, cache, sent = _engine()
        await engine.process_lead_change(lead(0, "work"))           # передан и ещё на проверке — уже завтрак
        assert len(_breakfasts(sent)) == 1 and "@boris Оленчук Борис" in sent[0]
        await engine.process_lead_change(lead(0, "done"))           # тот же лид одобрили — без повтора
        await engine.process_lead_change(lead(1, "work"))           # второй лид
        assert len(_breakfasts(sent)) == 1

        engine, cache, sent = _engine()
        await engine.process_lead_change(lead(0, "failed"))         # не доведён — не повод
        assert sent == []

        engine, cache, sent = _engine()
        cache.load([lead(i, "work") for i in range(3)])             # бот простаивал, а лиды уже шли
        await engine.process_lead_change(lead(3, "work"))
        assert _breakfasts(sent) == []

        engine, cache, sent = _engine()
        await engine.process_lead_change(lead(0, "work", day="2026-09-22"))  # вчерашний лид
        assert _breakfasts(sent) == []

    run(scenario())


def _day_bot(rows: list[dict[str, Any]], summary_kw: dict[str, Any] | None = None):
    db, tg, cache = LinkDB(), FakeTelegram(), MetricsCache()
    bot = _bot(db, tg, cache)
    sent: list[str] = []

    async def sender(text: str, target: Any = None) -> None:
        sent.append(text)

    bot.ref = ReferenceData({"op1": op()}, {"g1": GROUP}, {}, Settings(team_plan=1000))
    bot.engine = EventEngine(db, cache, bot.ref, sender)  # type: ignore[arg-type]

    async def chats(force: bool = False) -> Chats:
        return Chats(groups={"g1": CHAT})

    async def summary(day: str, group_id: str | None = None):
        kw: dict[str, Any] = dict(leads=0, day_plan=34.0, today_plan=20.0, on_shift=[], pending=0, hours=8.0)
        kw.update(summary_kw or {})
        return SimpleNamespace(**kw)

    async def day_leads(date_from: str, date_to: str) -> list[dict[str, Any]]:
        return rows

    async def plan_of(group_id: str | None, day: str) -> float:
        return 34.0

    async def delete_state(key: str) -> None:
        db.state.pop(key, None)

    bot._chats = chats  # type: ignore[method-assign]
    bot.build_daily_summary = summary  # type: ignore[method-assign]
    bot._day_plan_of = plan_of  # type: ignore[method-assign]
    db.day_leads = day_leads  # type: ignore[attr-defined]
    db.delete_state = delete_state  # type: ignore[attr-defined]
    return bot, db, sent


def _rows(day: str, n: int) -> list[dict[str, Any]]:
    return [{"at": f"{day}T10:00", "operator_id": "op1", "group_id": "g1", "status": "done"} for _ in range(n)]


def test_sick_after_two_weak_days_once_then_recovers() -> None:
    async def scenario() -> None:
        person = SimpleNamespace(op=op(name="Оленчук Борис"), leads=0, hours=8.0)
        rows = _rows("2026-09-22", 5) + _rows("2026-09-21", 3)
        bot, db, sent = _day_bot(rows, {"on_shift": [person]})
        await bot.send_morning(DAY)
        assert len(sent) == 2, "утро и болезнь"
        assert "Сегодня меня кормят: Оленчук Б. (8 ч)" in sent[0] and "План на сегодня: 20 лидов" in sent[0]
        assert "вт, 22 сентября: 5 из 34" in sent[1] and "пн, 21 сентября: 3 из 34" in sent[1]
        assert db.state["pet_sick:g1"] == DAY

        # на следующее утро он всё ещё болен: не повторяет
        await bot.send_morning("2026-09-24")
        assert not any("из 34" in t for t in sent[2:]), "о болезни говорит один раз"

        # вечером день всё ещё слабый — не выздоровел
        weak = SimpleNamespace(leads=23, day_plan=34.0)
        await bot._check_recovered("2026-09-24", "g1", CHAT, weak)
        assert "pet_sick:g1" in db.state

        before = len(sent)
        good = SimpleNamespace(leads=24, day_plan=34.0)
        await bot._check_recovered("2026-09-24", "g1", CHAT, good)
        assert len(sent) == before + 1 and "Сегодня: 24 из 34" in sent[-1]
        assert "pet_sick:g1" not in db.state

    run(scenario())


def test_no_sick_when_one_day_was_fine_and_no_morning_without_shifts() -> None:
    async def scenario() -> None:
        person = SimpleNamespace(op=op(name="Оленчук Борис"), leads=0, hours=8.0)
        bot, db, sent = _day_bot(_rows("2026-09-22", 30) + _rows("2026-09-21", 3), {"on_shift": [person]})
        await bot.send_morning(DAY)
        assert len(sent) == 1 and "pet_sick:g1" not in db.state

        bot, db, sent = _day_bot(_rows("2026-09-22", 1), {"on_shift": []})
        await bot.send_morning(DAY)
        assert sent == [], "смен нет: никого не будим и о болезни не пишем"

    run(scenario())
