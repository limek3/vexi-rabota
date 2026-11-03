"""Теги из Лавки CRM: бот ставит купленный, а чужое и пустое не трогает."""

from __future__ import annotations

from leadup_bot.metrics import MetricsCache
from leadup_bot.tag_sync import TagSync
from test_telegram_tags import CHAT, DAY, MSK, Clock, FakeStore, FakeTelegram, at_msk, lead, linked, op, run


def shop_sync(store: FakeStore, tg: FakeTelegram, cache: MetricsCache | None = None) -> TagSync:
    clock = Clock(at_msk(DAY))
    return TagSync(
        store, tg, cache or MetricsCache(), lambda: {"op1": op()}, lambda _op: store.get_chat_id(), MSK,
        now=clock, clock=lambda: clock.t, pause=0,
    )


def test_bought_tag_is_set_and_changes_on_refresh() -> None:
    async def scenario() -> None:
        store = FakeStore([linked()])
        tg = FakeTelegram()
        tg.join(777)
        sync = shop_sync(store, tg)
        await sync.load()
        await sync.reconcile_all("startup", verify=True)
        assert tg.sets() == [], "ничего не куплено — бот молчит"

        store.shop_tags = {"op1": "Лидоруб"}
        assert await sync.refresh_shop_tags() == ["op1"]
        await sync.sync_operator("op1", reason="shop")
        assert tg.tag(777) == "Лидоруб"

        assert await sync.refresh_shop_tags() == [], "ничего не поменялось"
        store.shop_tags = {"op1": "Мой тег"}
        await sync.refresh_shop_tags()
        await sync.sync_operator("op1", reason="shop")
        assert tg.tag(777) == "Мой тег"

    run(scenario())


def test_taken_off_tag_is_cleared() -> None:
    async def scenario() -> None:
        store = FakeStore([linked()])
        store.shop_tags = {"op1": "Лидоруб"}
        tg = FakeTelegram()
        tg.join(777)
        sync = shop_sync(store, tg)
        await sync.load()
        await sync.sync_operator("op1", verify=True)
        assert tg.tag(777) == "Лидоруб"

        store.shop_tags = {}
        assert await sync.refresh_shop_tags() == ["op1"]
        await sync.sync_operator("op1", reason="shop")
        assert tg.tag(777) == ""

    run(scenario())


def test_own_tag_of_a_person_is_left_alone() -> None:
    async def scenario() -> None:
        store = FakeStore([linked()])
        tg = FakeTelegram()
        tg.join(777, tag="Мой личный")
        sync = shop_sync(store, tg)
        await sync.load()
        await sync.sync_operator("op1", verify=True)
        await sync.reconcile_all("verify", verify=True)
        assert tg.tag(777) == "Мой личный"
        assert tg.sets() == []

    run(scenario())


def test_old_grade_tag_is_removed_once() -> None:
    async def scenario() -> None:
        store = FakeStore([linked(tag_synced="Грейд II", tag_chat_id=CHAT, chat_status="member")])
        tg = FakeTelegram()
        tg.join(777, tag="Грейд II")
        sync = shop_sync(store, tg)
        await sync.load()
        await sync.reconcile_all("startup", verify=True)
        assert tg.tag(777) == ""
        count = len(tg.sets())
        await sync.reconcile_all("verify", verify=True)
        assert len(tg.sets()) == count, "второй раз уже нечего снимать"

    run(scenario())


def test_leads_do_not_touch_tags() -> None:
    async def scenario() -> None:
        store = FakeStore([linked()])
        store.shop_tags = {"op1": "Лидоруб"}
        tg = FakeTelegram()
        tg.join(777)
        cache = MetricsCache()
        cache.load([lead(i) for i in range(11)])
        sync = shop_sync(store, tg, cache)
        await sync.load()
        await sync.sync_operator("op1", verify=True)
        assert tg.tag(777) == "Лидоруб", "11 лидов за день — но тег купленный, а не грейд"

    run(scenario())


def test_shop_load_failure_keeps_tags() -> None:
    async def scenario() -> None:
        store = FakeStore([linked()])
        store.shop_tags = {"op1": "Лидоруб"}
        tg = FakeTelegram()
        tg.join(777)
        sync = shop_sync(store, tg)
        await sync.load()

        async def broken() -> dict[str, str]:
            raise RuntimeError("база недоступна")

        store.load_shop_tags = broken  # type: ignore[method-assign]
        assert await sync.refresh_shop_tags() == []
        assert sync.desired_tag("op1") == "Лидоруб"

    run(scenario())
