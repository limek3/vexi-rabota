"""Грейды, теги и привязка Telegram.

Telegram и Supabase подменены фейками с тем же интерфейсом (TagApi / LinkStore),
логика — настоящая: MetricsCache, TagSync, EventEngine, обработчики /link и /start.
SQL-часть привязки (коды, сроки, повторное использование, уникальность Telegram ID)
проверяется на настоящем Postgres: `npm run test:telegram-sql` в корне репозитория.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from telegram.error import BadRequest, Forbidden

from leadup_bot.chats import TEAM, Chats, chat_target, group_target
from leadup_bot.config import Config
from leadup_bot.events import EventEngine, ReferenceData
from leadup_bot.grades import grade_for, grade_tag, local_today
from leadup_bot.metrics import MetricsCache
from leadup_bot.models import Lead, Operator, PendingUnlink, Settings, TelegramLink
from leadup_bot.tag_sync import TagSync
from leadup_bot.tags import MemberInfo, TagError, classify

MSK = ZoneInfo("Europe/Moscow")
CHAT = -100500
DAY = "2026-09-23"


def at_msk(day: str, hh: int = 12, mm: int = 0) -> datetime:
    y, m, d = map(int, day.split("-"))
    return datetime(y, m, d, hh, mm, tzinfo=MSK)


def op(op_id: str = "op1", name: str = "Мария Соколова", **kw: Any) -> Operator:
    base: dict[str, Any] = {"id": op_id, "name": name, "group_id": "g1", "status": "active", "hire_date": "2026-09-01",
                            "fire_date": "", "monthly_plan": None, "deleted_at": None}
    base.update(kw)
    return Operator(**base)


def lead(i: int, status: str = "done", day: str = DAY, operator_id: str = "op1") -> Lead:
    return Lead(f"L{i}", f"{day}T10:{i % 60:02d}", operator_id, "g1", status, f"{day}T10:{i % 60:02d}:00Z")


class FakeStore:
    def __init__(self, links: list[TelegramLink] | None = None) -> None:
        self.rows = {x.operator_id: x for x in (links or [])}
        self.state: dict[str, str] = {}
        self.updates: list[tuple[str, dict[str, Any]]] = []
        self.unlinks: list[PendingUnlink] = []
        self.finished: dict[int, str] = {}
        self.chat_id: int | None = CHAT
        self.shop_tags: dict[str, str] = {}

    async def load_links(self) -> list[TelegramLink]:
        # копии, как из базы: TagSync не должен зависеть от общих объектов
        return [TelegramLink(**{k: getattr(x, k) for k in TelegramLink.__slots__}) for x in self.rows.values()]

    async def update_link_state(self, operator_id: str, telegram_user_id: int, fields: dict[str, Any]) -> None:
        row = self.rows.get(operator_id)
        if row and row.telegram_user_id == telegram_user_id:
            for k, v in fields.items():
                if hasattr(row, k):
                    setattr(row, k, v)
        self.updates.append((operator_id, fields))

    async def pending_unlinks(self, limit: int = 50) -> list[PendingUnlink]:
        return [u for u in self.unlinks if u.id not in self.finished]

    async def finish_unlink(self, unlink_id: int, result: str) -> None:
        self.finished[unlink_id] = result

    async def get_state(self, key: str) -> str | None:
        return self.state.get(key)

    async def set_state(self, key: str, value: str) -> None:
        self.state[key] = value

    async def load_shop_tags(self) -> dict[str, str]:
        return dict(self.shop_tags)

    async def get_chat_id(self) -> int | None:
        return self.chat_id

    async def load_chats(self) -> Chats:
        return Chats(main=self.chat_id)

    # EventEngine: журнал поздравлений
    async def claim_event(self, key: str, typ: str, payload: dict) -> bool:
        if key in self.state:
            return False
        self.state[key] = typ
        return True

    async def release_event(self, key: str) -> None:
        self.state.pop(key, None)


class FakeTelegram:
    """Рабочий чат: участники, их теги и права бота."""

    def __init__(self, rights: str = "ok") -> None:
        self.rights_status = rights
        self.members: dict[int, MemberInfo] = {}
        self.calls: list[tuple] = []
        self.chat_sets: list[tuple[int, int, str]] = []  # (чат, пользователь, тег)
        self.log: list[tuple[str, Any]] | None = None
        self.fail_set: Exception | None = None

    def join(self, user_id: int, tag: str = "", status: str = "member") -> None:
        self.members[user_id] = MemberInfo(status, tag)

    def tag(self, user_id: int) -> str | None:
        m = self.members.get(user_id)
        return m.tag if m else None

    async def bot_rights(self, chat_id: int) -> str:
        self.calls.append(("rights", chat_id))
        return self.rights_status

    async def member(self, chat_id: int, user_id: int) -> MemberInfo:
        self.calls.append(("member", user_id))
        return self.members.get(user_id, MemberInfo("absent"))

    async def set_tag(self, chat_id: int, user_id: int, tag: str) -> None:
        self.calls.append(("set", user_id, tag))
        self.chat_sets.append((chat_id, user_id, tag))
        if self.fail_set:
            raise classify(self.fail_set)
        m = self.members.get(user_id)
        if not m or not m.in_chat:
            raise TagError("not_member")
        if m.status == "admin":
            raise TagError("admin")
        self.members[user_id] = MemberInfo(m.status, tag)
        if self.log is not None:
            self.log.append(("tag", tag))

    def sets(self) -> list[tuple]:
        return [c for c in self.calls if c[0] == "set"]


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.t = 0.0

    def __call__(self) -> datetime:
        return self.now


def _legacy_tag(done_today: int) -> str:
    """Прежний тег грейда (до шести грейдов) — только чтобы гонять механику тегов."""
    return "Грейд IV" if done_today >= 11 else "Грейд III" if done_today >= 8 else "Грейд II" if done_today >= 6 else "Грейд I"


def make_sync(store: FakeStore, tg: FakeTelegram, cache: MetricsCache, ops: dict[str, Operator],
              clock: Clock, alerts: list[str] | None = None) -> TagSync:
    async def on_problem(status: str, chat_id: int | None = None) -> None:
        if alerts is not None:
            alerts.append(status)

    # механика синхронизации не зависит от того, откуда тег: эти тесты гоняют её на прежних тегах грейдов
    # (четыре ступени: 6 → II, 8 → III, 11 → IV). Настоящие теги из Лавки и «не трогать чужое» — в test_shop_tags.py
    return TagSync(
        store, tg, cache, lambda: ops, lambda _op: store.get_chat_id(), MSK,
        now=clock, clock=lambda: clock.t, on_rights_problem=on_problem, pause=0,
        tag_for=lambda op_id: _legacy_tag(cache.op_day_count(op_id, local_today(MSK, clock.now))),
    )


def linked(op_id: str = "op1", tg_id: int = 777, **kw: Any) -> TelegramLink:
    return TelegramLink(operator_id=op_id, telegram_user_id=tg_id, username="maria", **kw)


def run(coro):
    return asyncio.run(coro)


# ── 7–10. Пороги грейдов ────────────────────────────────────────────────────

@pytest.mark.parametrize("count,tag", [
    (0, "Грейд I"), (3, "Грейд I"),               # 0–3
    (4, "Грейд II"), (5, "Грейд II"),             # 4–5
    (6, "Грейд III"), (7, "Грейд III"),           # 6–7
    (8, "Грейд IV"), (10, "Грейд IV"),            # 8–10
    (11, "Грейд V"), (13, "Грейд V"),             # 11–13
    (14, "Грейд VI"), (25, "Грейд VI"),           # 14+
])
def test_grade_thresholds(count: int, tag: str) -> None:
    assert grade_tag(count) == tag


def test_tags_fit_telegram_limits() -> None:
    for n in range(1, 7):
        tag = grade_tag({1: 0, 2: 4, 3: 6, 4: 8, 5: 11, 6: 14}[n])
        assert tag == f"Грейд {['I', 'II', 'III', 'IV', 'V', 'VI'][n - 1]}"
        assert len(tag) <= 16
        assert all(ord(ch) < 0x2000 for ch in tag), "без эмодзи"
    assert grade_for(3) == 1 and grade_for(4) == 2 and grade_for(13) == 5 and grade_for(14) == 6


def test_today_uses_app_timezone_not_utc() -> None:
    # 23:30 UTC 22 сентября — в Москве уже 23 сентября
    utc_late = datetime.fromisoformat("2026-09-22T23:30:00+00:00")
    assert local_today(MSK, utc_late) == "2026-09-23"


# ── 11–13. Что входит в расчёт ──────────────────────────────────────────────

def _desired(leads: list[Lead]) -> str:
    cache = MetricsCache()
    cache.load(leads)
    sync = make_sync(FakeStore(), FakeTelegram(), cache, {"op1": op()}, Clock(at_msk(DAY)))
    return sync.desired_tag("op1")


def test_work_leads_do_not_count() -> None:                      # 11
    assert _desired([lead(i, "work") for i in range(12)]) == "Грейд I"


def test_failed_leads_do_not_count() -> None:                    # 12
    assert _desired([lead(i, "failed") for i in range(12)]) == "Грейд I"


def test_done_leads_count() -> None:                             # 13
    mixed = [lead(i, "done") for i in range(6)] + [lead(100 + i, "work") for i in range(5)] + [lead(200, "failed")]
    assert _desired(mixed) == "Грейд II"


def test_other_days_do_not_count() -> None:
    assert _desired([lead(i, "done", day="2026-09-22") for i in range(11)]) == "Грейд I"


def test_fired_operator_gets_no_tag() -> None:
    cache = MetricsCache()
    cache.load([lead(i) for i in range(8)])
    sync = make_sync(FakeStore(), FakeTelegram(), cache, {"op1": op(status="fired")}, Clock(at_msk(DAY)))
    assert sync.desired_tag("op1") == ""


# ── 14. Рост и понижение через поток изменений лидов ────────────────────────

def _engine(store: FakeStore, sync: TagSync, cache: MetricsCache, ops: dict[str, Operator], sent: list) -> EventEngine:
    async def sender(text: str, target: Any = None) -> None:
        sent.append(("msg", text))

    async def hook(op_id: str) -> None:
        await sync.sync_operator(op_id, reason="lead_change")

    ref = ReferenceData(ops, {}, {}, Settings())
    return EventEngine(store, cache, ref, sender, on_operator_change=hook)  # type: ignore[arg-type]


def test_tag_changes_before_grade_message_and_goes_down() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        tg.join(777)
        ops = {"op1": op()}
        order: list = []
        tg.log = order
        cache.load([lead(i) for i in range(5)] + [lead(5, "work")])
        sync = make_sync(store, tg, cache, ops, Clock(at_msk(DAY)))
        await sync.load()
        engine = _engine(store, sync, cache, ops, order)

        await sync.reconcile_all("startup", verify=True)
        assert tg.tag(777) == "Грейд I"

        # 5 → 6: сначала тег, потом поздравление
        await engine.process_lead_change(lead(5, "done"))
        assert tg.tag(777) == "Грейд II"
        kinds = [k for k, _ in order]
        assert kinds.index("tag") < kinds.index("msg")
        assert "Грейд III" in order[-1][1] and "6 лидов" in order[-1][1]

        for i in (6, 7):                                   # 7 → 8
            await engine.process_lead_change(lead(i, "done"))
        assert tg.tag(777) == "Грейд III"

        # супервайзер поменял доведённый лид на «не доведён»: 8 → 7
        await engine.process_lead_change(lead(7, "failed"))
        assert tg.tag(777) == "Грейд II"

        # 6 → 5 и лид «вернули в работу»
        await engine.process_lead_change(lead(6, "failed"))
        await engine.process_lead_change(lead(5, "work"))
        assert tg.tag(777) == "Грейд I"
        # в базе записан фактический тег
        assert store.rows["op1"].tag_synced == "Грейд I"

    run(scenario())


def test_reassigned_lead_updates_both_operators() -> None:
    async def scenario() -> None:
        store = FakeStore([linked("op1", 777), linked("op2", 888)])
        tg, cache = FakeTelegram(), MetricsCache()
        tg.join(777)
        tg.join(888)
        ops = {"op1": op("op1"), "op2": op("op2", "Иван Петров")}
        cache.load([lead(i) for i in range(6)])
        sync = make_sync(store, tg, cache, ops, Clock(at_msk(DAY)))
        await sync.load()
        engine = _engine(store, sync, cache, ops, [])
        await sync.reconcile_all("startup", verify=True)
        assert (tg.tag(777), tg.tag(888)) == ("Грейд II", "Грейд I")
        await engine.process_lead_change(lead(0, "done", operator_id="op2"))
        assert tg.tag(777) == "Грейд I"

    run(scenario())


# ── 15. Новый день ──────────────────────────────────────────────────────────

def test_new_day_returns_grade_one_without_messages() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        tg.join(777)
        cache.load([lead(i) for i in range(11)])
        clock = Clock(at_msk(DAY, 23, 50))
        sync = make_sync(store, tg, cache, {"op1": op()}, clock)
        await sync.load()
        await sync.reconcile_all("startup", verify=True)
        assert tg.tag(777) == "Грейд IV"

        clock.now = at_msk("2026-09-24", 0, 1)
        assert sync.today() == "2026-09-24"
        summary = await sync.reconcile_all("new_day")
        assert summary.changed == 1
        assert tg.tag(777) == "Грейд I"

    run(scenario())


# ── 16. Рестарт: сверка восстанавливает правильный тег ──────────────────────

def test_restart_reconcile_restores_tag() -> None:
    async def scenario() -> None:
        # бот лежал всю ночь: в базе и в чате остался вчерашний «Грейд IV»
        store = FakeStore([linked(tag_synced="Грейд IV", tag_chat_id=CHAT, chat_status="member")])
        tg, cache = FakeTelegram(), MetricsCache()
        tg.join(777, tag="Грейд IV")
        cache.load([lead(i, day="2026-09-22") for i in range(12)] + [lead(50 + i) for i in range(8)])
        sync = make_sync(store, tg, cache, {"op1": op()}, Clock(at_msk(DAY, 9)))
        await sync.load()
        await sync.reconcile_all("startup", verify=True)
        assert tg.tag(777) == "Грейд III"
        assert store.rows["op1"].tag_synced == "Грейд III"

        # участника вручную «переименовали» в чате — ежечасная проверка это найдёт
        tg.join(777, tag="Грейд I")
        await sync.reconcile_all("periodic")
        assert tg.tag(777) == "Грейд I", "без verify чат не трогаем"
        await sync.reconcile_all("verify", verify=True)
        assert tg.tag(777) == "Грейд III"

    run(scenario())


# ── 17. Нет прав у бота — процесс не падает ────────────────────────────────

def test_missing_rights_do_not_crash_and_alert_once() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(rights="no_manage_tags"), MetricsCache()
        tg.join(777)
        alerts: list[str] = []
        clock = Clock(at_msk(DAY))
        sync = make_sync(store, tg, cache, {"op1": op()}, clock, alerts)
        await sync.load()
        r1 = await sync.reconcile_all("startup", verify=True)
        assert r1.failed == 1 and not tg.sets()
        assert store.rows["op1"].chat_status == "no_rights"
        assert store.state["tag_rights"] == "no_manage_tags"
        clock.t += 120
        await sync.reconcile_all("periodic")
        assert alerts == ["no_manage_tags"], "предупреждение одно, без спама"

        # права выдали — тег встаёт при следующей сверке
        tg.rights_status = "ok"
        clock.t += 120
        await sync.reconcile_all("periodic")
        assert tg.tag(777) == "Грейд I"

    run(scenario())


def test_rights_revoked_mid_flight_is_logged_not_raised() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        tg.join(777)
        tg.fail_set = BadRequest("Not enough rights to manage chat member tags")
        sync = make_sync(store, tg, cache, {"op1": op()}, Clock(at_msk(DAY)))
        await sync.load()
        assert await sync.sync_operator("op1", verify=True) == "failed:no_rights"
        tg.fail_set = Forbidden("Forbidden: bot was kicked from the supergroup chat")
        assert (await sync.sync_operator("op1", verify=True)).startswith("failed:")

    run(scenario())


def test_error_classification() -> None:
    assert classify(BadRequest("Not enough rights")).kind == "no_rights"
    assert classify(BadRequest("Bad Request: user not found")).kind == "not_member"
    assert classify(BadRequest("PARTICIPANT_ID_INVALID")).kind == "not_member"
    assert classify(BadRequest("Chat not found")).kind == "no_chat"
    assert classify(BadRequest("TAG_INVALID")).kind == "invalid_tag"
    assert classify(Forbidden("Forbidden: not enough rights")).kind == "no_rights"


# ── 18. Идемпотентность ─────────────────────────────────────────────────────

def test_same_event_twice_is_idempotent() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        tg.join(777)
        ops = {"op1": op()}
        sent: list = []
        cache.load([lead(i) for i in range(5)])
        sync = make_sync(store, tg, cache, ops, Clock(at_msk(DAY)))
        await sync.load()
        engine = _engine(store, sync, cache, ops, sent)
        await sync.reconcile_all("startup", verify=True)
        tg.calls.clear()

        await engine.process_lead_change(lead(5, "done"))
        await engine.process_lead_change(lead(5, "done"))   # повтор того же изменения
        assert len(tg.sets()) == 1
        assert len([m for m in sent if "Новый Грейд" in m[1]]) == 1

        # тег уже правильный — сверка не шлёт в Telegram ни одного запроса
        tg.calls.clear()
        await sync.reconcile_all("periodic")
        await sync.reconcile_all("periodic")
        assert tg.calls == []

    run(scenario())


# ── Состояния участника ─────────────────────────────────────────────────────

def test_member_not_in_chat_then_joins() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        cache.load([lead(i) for i in range(8)])
        sync = make_sync(store, tg, cache, {"op1": op()}, Clock(at_msk(DAY)))
        await sync.load()
        assert await sync.sync_operator("op1") == "skipped:not_member"
        assert store.rows["op1"].chat_status == "not_member"   # CRM покажет «не найдены в чате»

        tg.join(777)
        await sync.reconcile_all("periodic")                    # not_member перепроверяется каждый раз
        assert tg.tag(777) == "Грейд III"
        assert store.rows["op1"].chat_status == "member"

        tg.members[777] = MemberInfo("left")                    # вышел из чата
        assert await sync.sync_operator("op1", verify=True) == "skipped:not_member"

    run(scenario())


def test_chat_admin_is_not_tagged() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        tg.join(777, status="admin")
        sync = make_sync(store, tg, cache, {"op1": op()}, Clock(at_msk(DAY)))
        await sync.load()
        assert await sync.sync_operator("op1") == "skipped:admin"
        assert not tg.sets()

    run(scenario())


def test_chat_not_connected_defers_tag() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        store.chat_id = None
        tg.join(777)
        sync = make_sync(store, tg, cache, {"op1": op()}, Clock(at_msk(DAY)))
        await sync.load()
        assert await sync.sync_operator("op1") == "skipped:no_chat"
        assert tg.calls == []
        store.chat_id = CHAT                                    # /connect
        await sync.reconcile_all("connect", verify=True)
        assert tg.tag(777) == "Грейд I"

    run(scenario())


def test_unlink_clears_tag_unless_relinked() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked("op2", 888)]), FakeTelegram(), MetricsCache()
        tg.join(777, tag="Грейд II")
        tg.join(888, tag="Грейд I")
        store.unlinks = [
            PendingUnlink(1, "op1", 777, "2026-09-23T09:00:00+00:00"),
            PendingUnlink(2, "op9", 888, "2026-09-23T09:00:00+00:00"),  # этот Telegram уже у op2
        ]
        sync = make_sync(store, tg, cache, {"op2": op("op2")}, Clock(at_msk(DAY)))
        await sync.load()
        assert await sync.process_unlinks() == 2
        assert store.finished == {1: "cleared", 2: "relinked"}
        assert tg.tag(777) == ""
        assert tg.tag(888) == "Грейд I"

    run(scenario())


# ── 5–6. Команды /link и /start link_XXXXXX ─────────────────────────────────

class LinkDB(FakeStore):
    def __init__(self) -> None:
        super().__init__()
        self.consumed: list[tuple] = []
        self.codes = {"482913": "op1"}

    async def consume_link_code(self, code: str, tg_id: int, username, first, last) -> dict:
        self.consumed.append((code, tg_id, username))
        op_id = self.codes.pop(code, None)
        if not op_id:
            return {"ok": False, "reason": "used"}
        self.rows[op_id] = TelegramLink(op_id, tg_id, username, first, last)
        return {"ok": True, "operator_id": op_id, "operator_name": "Мария Соколова"}


def _bot(db: LinkDB, tg: FakeTelegram, cache: MetricsCache):
    from leadup_bot.main import LeadupBot

    cfg = Config(
        telegram_token="123456:TEST-TOKEN", supabase_url="https://example.supabase.co", supabase_service_key="x",
        setup_secret="s", admin_ids=frozenset(), poll_interval=4, reference_refresh=30, log_level="INFO",
        app_timezone=MSK, bot_username="VexiTestBot", tag_reconcile_interval=300, tag_verify_interval=3600,
        daily_summary_at=None,
    )
    bot = LeadupBot(cfg)
    bot.db = db  # type: ignore[assignment]
    ops = {"op1": op()}
    bot.ref = ReferenceData(ops, {}, {}, Settings())
    bot.tag_sync = make_sync(db, tg, cache, ops, Clock(at_msk(DAY)))
    return bot


def _update(chat_type: str = "private"):
    replies: list[str] = []

    async def reply_text(text: str, **kw: Any) -> None:
        replies.append(text)

    upd = SimpleNamespace(
        effective_message=SimpleNamespace(reply_text=reply_text),
        effective_user=SimpleNamespace(id=777, username="maria", first_name="Мария", last_name="Соколова"),
        effective_chat=SimpleNamespace(type=chat_type, id=777),
    )
    return upd, replies


def test_link_command_links_and_sets_tag() -> None:                 # 5
    async def scenario() -> None:
        db, tg, cache = LinkDB(), FakeTelegram(), MetricsCache()
        tg.join(777)
        cache.load([lead(i) for i in range(6)])
        bot = _bot(db, tg, cache)
        upd, replies = _update()
        await bot.cmd_link(upd, SimpleNamespace(args=["482913"]))
        assert db.consumed == [("482913", 777, "maria")]
        assert tg.tag(777) == "Грейд II"
        assert "TELEGRAM ПОДКЛЮЧЕН" in replies[-1]
        assert "Мария Соколова" in replies[-1] and "Грейд II" in replies[-1]

        # код одноразовый: второй раз — отказ
        await bot.cmd_link(upd, SimpleNamespace(args=["482913"]))
        assert "уже использован" in replies[-1]

    run(scenario())


def test_start_deeplink_payload_links() -> None:                   # 6
    async def scenario() -> None:
        db, tg, cache = LinkDB(), FakeTelegram(), MetricsCache()
        bot = _bot(db, tg, cache)
        upd, replies = _update()
        await bot.cmd_start(upd, SimpleNamespace(args=["link_482913"]))
        assert db.consumed == [("482913", 777, "maria")]
        assert "TELEGRAM ПОДКЛЮЧЕН" in replies[-1]
        # человека ещё нет в рабочем чате — подтверждение честно об этом говорит
        assert "не найдены в рабочем чате" in replies[-1]

        await bot.cmd_start(upd, SimpleNamespace(args=[]))
        assert "ЛидЗилла · LEADUP" in replies[-1]
        assert len(db.consumed) == 1

    run(scenario())


def test_link_in_group_is_refused_without_consuming() -> None:
    async def scenario() -> None:
        db = LinkDB()
        bot = _bot(db, FakeTelegram(), MetricsCache())
        upd, replies = _update("supergroup")
        await bot.cmd_link(upd, SimpleNamespace(args=["482913"]))
        assert db.consumed == []
        assert "личные сообщения" in replies[-1]

    run(scenario())


def test_link_without_code_shows_help() -> None:
    async def scenario() -> None:
        bot = _bot(LinkDB(), FakeTelegram(), MetricsCache())
        upd, replies = _update()
        await bot.cmd_link(upd, SimpleNamespace(args=[]))
        assert "/link 482913" in replies[-1]

    run(scenario())


# ── Старт процесса: bootstrap целиком ───────────────────────────────────────

class BootDB(LinkDB):
    """Supabase на старте: лиды, справочники, журнал, привязки."""

    def __init__(self, leads: list[Lead], links: list[TelegramLink]) -> None:
        super().__init__()
        self.leads = leads
        self.rows = {x.operator_id: x for x in links}
        self.state["initialized_done_v2"] = "1"
        self.available = True

    async def healthcheck(self) -> None:
        return None

    async def load_leads(self) -> list[Lead]:
        return self.leads

    async def load_reference(self):
        return {"op1": op()}, {}, {}, Settings()

    async def seed_events(self, items) -> int:
        return 0

    async def telegram_links_available(self) -> bool:
        return self.available


def test_bootstrap_restores_tags_before_missed_congratulations(monkeypatch: pytest.MonkeyPatch) -> None:  # 16
    import leadup_bot.main as main_mod

    async def scenario() -> None:
        tg = FakeTelegram()
        tg.join(777, tag="Старый тег")         # старый тег пережил ночь
        order: list = []
        tg.log = order
        today = local_today(MSK)
        db = BootDB([lead(i, day=today) for i in range(6)],
                    [linked(tag_synced="Старый тег", tag_chat_id=CHAT, chat_status="member")])
        db.shop_tags = {"op1": "Лидоруб"}      # в Лавке надет новый
        monkeypatch.setattr(main_mod, "TelegramTagApi", lambda bot: tg)
        bot = _bot(db, tg, MetricsCache())
        bot.tag_sync = None
        bot.cache = MetricsCache()

        async def send(text: str, target: Any = None) -> None:
            order.append(("msg", text))

        monkeypatch.setattr(bot, "send_event", send)
        await bot.bootstrap()
        assert tg.tag(777) == "Лидоруб"
        assert db.rows["op1"].tag_synced == "Лидоруб"
        kinds = [k for k, _ in order]
        assert kinds and kinds[0] == "tag", "сначала тег, потом пропущенные поздравления"
        assert any("Грейд II" in t for k, t in order if k == "msg")

    run(scenario())


def test_bootstrap_without_migration_keeps_old_behaviour(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        db = BootDB([lead(i) for i in range(3)], [])
        db.available = False
        bot = _bot(db, FakeTelegram(), MetricsCache())
        bot.tag_sync = None
        bot.cache = MetricsCache()
        await bot.bootstrap()
        assert bot.tag_sync is None and bot.engine is not None
        upd, replies = _update()
        await bot.cmd_link(upd, SimpleNamespace(args=["482913"]))
        assert "ещё не включена" in replies[-1]
        assert db.consumed == []

    run(scenario())


# ── Упоминание оператора в уведомлениях ─────────────────────────────────────

def test_mention_formats() -> None:
    from leadup_bot import messages

    assert messages.mention("Диникаев Айнур", "ainur_d", 777) == "@ainur_d Диникаев Айнур"
    assert messages.mention("Диникаев Айнур", None, 777) == '<a href="tg://user?id=777">Диникаев Айнур</a>'
    assert messages.mention("<Иван>", None, None) == "&lt;Иван&gt;"


def test_grade_notification_mentions_linked_operator() -> None:
    async def scenario() -> None:
        db, tg, cache = LinkDB(), FakeTelegram(), MetricsCache()
        tg.join(777)
        cache.load([lead(i) for i in range(5)])
        bot = _bot(db, tg, cache)
        bot.cache = cache
        db.rows["op1"] = linked(tag_synced="Грейд I", tag_chat_id=CHAT, chat_status="member")
        await bot.tag_sync.load()
        sent: list[str] = []

        async def sender(text: str, target: Any = None) -> None:
            sent.append(text)

        engine = EventEngine(db, cache, bot.ref, sender, on_operator_change=bot.on_operator_change, mention=bot.mention)  # type: ignore[arg-type]
        await engine.process_lead_change(lead(5, "done"))
        grade_msg = next(t for t in sent if "Новый Грейд" in t)
        assert "@maria Мария Соколова переходит на Грейд III" in grade_msg

        # не привязан — просто имя, без @
        bot.tag_sync.links.clear()
        assert bot.mention(op()) == "Мария Соколова"

    run(scenario())


# ── «Ещё 1 лид до грейда» и оформление ─────────────────────────────────────

def test_grade_soon_text() -> None:
    from leadup_bot import messages

    t = messages.grade_soon("Оленчук Борис", 3, who="@boris Оленчук Борис")
    assert t.startswith("🐲 <b>Ещё 1 лид до Грейда II</b>")
    assert "3 лида. @boris Оленчук Борис — ещё 1 лид, и откроется Грейд II." in t
    assert "💰 130 ₽/ч · лид: Авто.ру столицы 120 ₽, 100 up 80 ₽, Авто.ру регионы 60 ₽" in t
    assert "Ещё 1 лид до Грейда III" in messages.grade_soon("x", 5) and "160 ₽/ч" in messages.grade_soon("x", 5)
    assert "Ещё 1 лид до Грейда IV" in messages.grade_soon("x", 7) and "столицы 150 ₽" in messages.grade_soon("x", 7)
    assert "Ещё 1 лид до Грейда V" in messages.grade_soon("x", 10) and "190 ₽/ч" in messages.grade_soon("x", 10)
    assert "Ещё 1 лид до Грейда VI" in messages.grade_soon("x", 13) and "столицы 186 ₽" in messages.grade_soon("x", 13)


def test_grade_messages_for_all_six_grades() -> None:
    from leadup_bot import messages

    assert "4 лида. Иван переходит на Грейд II." in messages.grade("Иван", 4) and "До следующей ступени: 2 лида" in messages.grade("Иван", 4)
    assert "До следующей ступени: 3 лида" in messages.grade("Иван", 8)
    assert "11 лидов. Иван переходит на Грейд V." in messages.grade("Иван", 11)
    top = messages.grade("Иван", 14)
    assert top.startswith("👑 <b>Высший Грейд VI") and "Высшая ступень на сегодня достигнута." in top


def test_only_title_is_bold_everywhere() -> None:
    from leadup_bot import messages

    texts = [
        messages.grade("Иван", 4), messages.grade("Иван", 6), messages.grade("Иван", 8), messages.grade("Иван", 11), messages.grade("Иван", 14),
        messages.grade_soon("Иван", 5), messages.personal_record("Иван", 9, 7), messages.daily_plan("Иван", 6, 5.2),
        messages.operator_month_plan("Иван", 120, 110, "2026-09-23"), messages.group_month_plan("Альфа", 500, 480, "2026-09-30"),
        messages.team_month_plan("Отдел", 900, 880, "2026-09-23"), messages.group_record("Альфа", 60, 55),
        messages.team_record("Отдел", 140, 130), messages.link_success("Иван", "Грейд I"),
    ]
    for t in texts:
        first, _, rest = t.partition("\n")
        assert t.count("<b>") == 1 and "<b>" in first, t
        assert "<b>" not in rest, t


def _soon_engine(today: str | None):
    store, cache, sent = FakeStore(), MetricsCache(), []

    async def sender(text: str, target: Any = None) -> None:
        sent.append(text)

    ops = {"op1": op(name="Оленчук Борис")}
    engine = EventEngine(
        store, cache, ReferenceData(ops, {}, {}, Settings()), sender,  # type: ignore[arg-type]
        mention=lambda o: f"@boris {o.name}", today=(lambda: today) if today else None,
    )
    return engine, cache, sent


def test_third_done_lead_announces_one_more_to_grade_two() -> None:
    async def scenario() -> None:
        engine, cache, sent = _soon_engine(DAY)
        cache.load([lead(i) for i in range(2)] + [lead(2, "work")])
        await engine.process_lead_change(lead(2, "done"))            # 2 → 3
        assert len(sent) == 1 and "Ещё 1 лид до Грейда II" in sent[0] and "@boris Оленчук Борис" in sent[0]
        await engine.process_lead_change(lead(2, "done"))            # повтор — без дубля
        assert len(sent) == 1
        await engine.process_lead_change(lead(3, "done"))            # 3 → 4 — уже сам грейд
        assert "Новый Грейд II" in sent[-1] and len(sent) == 2
        for i in range(4, 14):                                        # 5, 7, 10, 13 — подсказки к III–VI; 14 — высший
            await engine.process_lead_change(lead(i, "done"))
        titles = [t.split("\n")[0] for t in sent]
        for g in ("III", "IV", "V", "VI"):
            assert f"🐲 <b>Ещё 1 лид до Грейда {g}</b>" in titles
        assert any(t.startswith("👑 <b>Высший Грейд VI") for t in titles)

    run(scenario())


def test_grade_soon_not_for_other_days_or_downgrade() -> None:
    async def scenario() -> None:
        # лид вчерашнего дня подтвердили сегодня — «ещё 1 лид» вчера уже бессмысленно
        engine, cache, sent = _soon_engine(DAY)
        cache.load([lead(i, day="2026-09-22") for i in range(4)] + [lead(4, "work", day="2026-09-22")])
        await engine.process_lead_change(lead(4, "done", day="2026-09-22"))
        assert not any("Ещё 1 лид" in t for t in sent)

        # 6 → 5 (доведённый стал «не доведён») — подсказку не шлём
        engine, cache, sent = _soon_engine(DAY)
        cache.load([lead(i) for i in range(6)])
        await engine.process_lead_change(lead(5, "failed"))
        assert sent == []

    run(scenario())


def test_grade_soon_reconciled_after_restart_only_if_still_actual() -> None:
    async def scenario() -> None:
        engine, cache, sent = _soon_engine(DAY)
        cache.load([lead(i) for i in range(3)])
        await engine.reconcile_day(DAY)
        assert len([t for t in sent if "Ещё 1 лид до Грейда II" in t]) == 1

        engine, cache, sent = _soon_engine(DAY)
        cache.load([lead(i) for i in range(4)])                        # уже 4 — подсказка устарела
        await engine.reconcile_day(DAY)
        assert not any("Ещё 1 лид" in t for t in sent)

    run(scenario())


# ── Чаты команд: каждой группе — свой чат ───────────────────────────────────

CHAT2 = -200600


def test_chats_routing() -> None:
    teams = Chats(main=None, groups={"g1": CHAT, "g2": CHAT2})
    assert teams.for_group("g2") == CHAT2
    assert teams.for_group("g3") is None, "у группы нет чата и общего нет — в чужую команду не шлём"
    assert teams.resolve(TEAM) == [CHAT, CHAT2]
    assert teams.resolve(group_target("g1")) == [CHAT]
    assert teams.resolve(chat_target(CHAT2)) == [CHAT2]
    assert teams.group_of(CHAT2) == "g2"
    with_main = Chats(main=-9, groups={"g1": CHAT})
    assert with_main.for_group("g2") == -9 and with_main.for_group(None) == -9
    assert with_main.resolve(TEAM) == [-9, CHAT]
    assert Chats.from_state({"telegram_chat_id": "-9", "telegram_chat_id:group:g2": str(CHAT2), "telegram_chat_id:group:": "1",
                             "telegram_chat_id:group:bad": "x"}) == Chats(-9, {"g2": CHAT2})


def test_operator_events_go_to_his_team_and_team_events_to_all() -> None:
    async def scenario() -> None:
        store, cache = FakeStore(), MetricsCache()
        sent: list[tuple[str, Any]] = []

        async def sender(text: str, target: Any = None) -> None:
            sent.append((text.split("\n")[0], target))

        # Усанин — во второй команде; лиды записаны с группой g2
        ops = {"op1": op(name="Усанин Дмитрий", group_id="g2", monthly_plan=66)}
        engine = EventEngine(store, cache, ReferenceData(ops, {}, {}, Settings()), sender)  # type: ignore[arg-type]
        for i in range(6):
            await engine.process_lead_change(Lead(f"L{i}", f"{DAY}T10:{i:02d}", "op1", "g2", "done", f"{DAY}T10:{i:02d}:00Z"))
        grade = [t for title, t in sent if "Новый Грейд" in title]
        plan = [t for title, t in sent if "План дня закрыт" in title]
        assert grade == [group_target("g2")] * 2, "Грейд II на 4-м лиде и Грейд III на 6-м"
        assert plan == [group_target("g2")]
        assert engine.target_of({"day": DAY}) == TEAM, "события отдела — во все чаты"
        assert engine.target_of({"group_id": "g1"}) == group_target("g1")

    run(scenario())


def test_tag_in_team_chat_and_moves_with_operator() -> None:
    async def scenario() -> None:
        store, tg, cache = FakeStore([linked()]), FakeTelegram(), MetricsCache()
        store.shop_tags = {"op1": "Лидоруб"}
        tg.join(777)
        ops = {"op1": op(group_id="g1")}
        teams = Chats(groups={"g1": CHAT, "g2": CHAT2})

        async def chat_for(op_id: str) -> int | None:
            return teams.for_group(ops[op_id].group_id)

        sync = TagSync(store, tg, cache, lambda: ops, chat_for, MSK, now=Clock(at_msk(DAY)), clock=lambda: 0.0, pause=0)
        await sync.load()
        await sync.sync_operator("op1", verify=True)
        assert tg.chat_sets[-1] == (CHAT, 777, "Лидоруб")
        assert store.rows["op1"].tag_chat_id == CHAT

        ops["op1"] = op(group_id="g2")                 # перевели во вторую команду
        await sync.sync_operator("op1")
        assert (CHAT, 777, "") in tg.chat_sets, "в прежнем чате тег снят"
        assert tg.chat_sets[-1] == (CHAT2, 777, "Лидоруб")
        assert store.rows["op1"].tag_chat_id == CHAT2

    run(scenario())


def test_rights_are_checked_per_chat() -> None:
    async def scenario() -> None:
        store, cache = FakeStore([linked(), linked("op2", 778)]), MetricsCache()
        store.shop_tags = {"op1": "Лидоруб", "op2": "Лидоруб"}
        tg = FakeTelegram()
        tg.join(777)
        tg.join(778)
        rights = {CHAT: "ok", CHAT2: "no_manage_tags"}

        async def bot_rights(chat_id: int) -> str:
            return rights[chat_id]

        tg.bot_rights = bot_rights  # type: ignore[method-assign]
        ops = {"op1": op(group_id="g1"), "op2": op("op2", "Второй Оператор", group_id="g2")}
        teams = Chats(groups={"g1": CHAT, "g2": CHAT2})
        alerts: list[tuple[str, int]] = []

        async def chat_for(op_id: str) -> int | None:
            return teams.for_group(ops[op_id].group_id)

        async def on_problem(status: str, chat_id: int) -> None:
            alerts.append((status, chat_id))

        sync = TagSync(store, tg, cache, lambda: ops, chat_for, MSK, now=Clock(at_msk(DAY)), clock=lambda: 0.0,
                       on_rights_problem=on_problem, pause=0)
        await sync.load()
        await sync.reconcile_all("startup", verify=True)
        assert tg.tag(777) == "Лидоруб", "в первой команде права есть — тег стоит"
        assert store.rows["op2"].chat_status == "no_rights"
        assert alerts == [("no_manage_tags", CHAT2)], "предупреждение — только в чат, где нет прав"
        assert store.state[f"tag_rights:{CHAT2}"] == "no_manage_tags" and store.state[f"tag_rights:{CHAT}"] == "ok"

    run(scenario())


def test_send_event_routes_by_team(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        db = LinkDB()
        bot = _bot(db, FakeTelegram(), MetricsCache())
        sent: list[int] = []

        async def send_message(chat_id: int, text: str, **kw: Any) -> None:
            if chat_id == CHAT2 and "сломан" in text:
                raise RuntimeError("chat is down")
            sent.append(chat_id)

        bot._chat_cache = (Chats(groups={"g1": CHAT, "g2": CHAT2}), 1e18)
        fake = SimpleNamespace(send_message=send_message)
        monkeypatch.setattr(type(bot.app), "bot", property(lambda self: fake))
        await bot.send_event("x", group_target("g2"))
        assert sent == [CHAT2]
        sent.clear()
        await bot.send_event("x", TEAM)
        assert sent == [CHAT, CHAT2]
        sent.clear()
        await bot.send_event("x", group_target("g3"))      # у команды нет чата — молча пропускаем
        assert sent == []
        sent.clear()
        await bot.send_event("сломан", TEAM)                # один чат недоступен — в остальные ушло
        assert sent == [CHAT]

    run(scenario())
