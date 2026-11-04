"""«Я проголодался»: когда ЛидЗилла пишет в чат, когда молчит и что не повторяется."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from leadup_bot import hunger, messages
from leadup_bot.chats import Chats
from leadup_bot.events import EventEngine
from leadup_bot.hunger import assess, due_check, share_by
from leadup_bot.metrics import MetricsCache
from leadup_bot.models import Group
from test_telegram_tags import CHAT, CHAT2, FakeTelegram, LinkDB, _bot, run

DAY = "2026-11-04"


def test_share_uses_real_hours_or_falls_back_to_ten_to_twenty() -> None:
    assert share_by(15, 0, []) == 0.5, "истории мало — равномерно с 10 до 20"
    assert share_by(9, 0, []) == 0.0
    assert share_by(21, 0, []) == 1.0
    # обычно весь день передают после обеда: к 13:00 ещё почти ничего и это нормально
    stamps = [f"2026-10-01T{h}:00" for h in (["12"] * 10 + ["16"] * 90)]
    assert share_by(13, 0, stamps) == pytest.approx(0.1)
    assert share_by(17, 0, stamps) == 1.0


def test_thresholds_match_crm_mood() -> None:
    # план 34, к этому часу половина: ожидается 17
    assert assess(8, 34, 0.5, True) is None, "47% от ожидаемого — ещё терпимо"
    h = assess(7, 34, 0.5, True)
    assert h and h.level == "hungry" and h.passed == 7 and h.expected == 17
    h = assess(3, 34, 0.5, True)
    assert h and h.level == "starving"
    h = assess(0, 34, 0.5, True)
    assert h and h.level == "starving"


def test_quiet_when_nothing_to_complain_about() -> None:
    assert assess(0, 34, 0.5, False) is None, "никого нет на смене"
    assert assess(0, 0, 0.5, True) is None, "выходной: плана нет"
    assert assess(0, 34, 0.05, True) is None, "утро: ожидается меньше трёх лидов"
    assert assess(40, 34, 0.5, True) is None, "перевыполняем"


def test_due_check_window() -> None:
    times = ((13, 0), (17, 0))
    assert due_check(12, 59, times) is None
    assert due_check(13, 0, times) == (13, 0)
    assert due_check(13, 44, times) == (13, 0)
    assert due_check(13, 45, times) is None, "после простоя старую проверку не догоняем"
    assert due_check(17, 30, times) == (17, 0)
    assert due_check(17, 30, ()) is None, "выключено"


def test_text_has_facts_and_no_extra_bold() -> None:
    for level in ("hungry", "starving"):
        t = messages.hungry(hunger.Hunger(level, 3, 10.4, 34), "13:00")
        first, _, rest = t.partition("\n")
        assert "<b>" in first and t.count("<b>") == 1 and "<b>" not in rest
        assert "Передано сегодня: 3 лида" in t
        assert "По плану к 13:00: около 10" in t
        assert "План на сегодня: 34" in t
    assert "Передано сегодня: 1 лид\n" in messages.hungry(hunger.Hunger("hungry", 1, 10, 34), "13:00")


def _hungry_bot(passed_by_group: dict[str, int]):
    db, tg, cache = LinkDB(), FakeTelegram(), MetricsCache()
    bot = _bot(db, tg, cache)
    sent: list[tuple[str, Any]] = []

    async def sender(text: str, target: Any = None) -> None:
        sent.append((text, target))

    groups = {
        g: Group(id=g, name=g, monthly_plan=0, active=True, deleted_at=None) for g in passed_by_group
    }
    bot.ref.groups.update(groups)
    bot.engine = EventEngine(db, cache, bot.ref, sender)  # type: ignore[arg-type]

    async def chats(force: bool = False) -> Chats:
        return Chats(groups={"g1": CHAT, "g2": CHAT2})

    async def summary(day: str, group_id: str | None = None):
        n = passed_by_group[group_id or ""]
        return SimpleNamespace(leads=n, pending=0, hours=8.0, day_plan=34.0, today_plan=34.0)

    async def day_leads(date_from: str, date_to: str) -> list[dict[str, Any]]:
        return []

    bot._chats = chats  # type: ignore[method-assign]
    bot.build_daily_summary = summary  # type: ignore[method-assign]
    db.day_leads = day_leads  # type: ignore[attr-defined]
    return bot, sent


def test_writes_only_to_hungry_team_and_only_once() -> None:
    async def scenario() -> None:
        bot, sent = _hungry_bot({"g1": 2, "g2": 30})
        await bot.send_hunger(DAY, (15, 0))                     # к 15:00 ожидается 17 лидов
        assert len(sent) == 1, "вторая команда сыта и молчит"
        text, target = sent[0]
        assert target == ("chat", str(CHAT))
        assert "Передано сегодня: 2 лида" in text

        await bot.send_hunger(DAY, (15, 0))                     # перезапуск в ту же проверку
        assert len(sent) == 1, "та же проверка не повторяется"

        await bot.send_hunger(DAY, (17, 0))                     # следующая проверка дня
        assert len(sent) == 2

    run(scenario())
