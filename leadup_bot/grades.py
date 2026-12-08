from __future__ import annotations

from datetime import datetime, tzinfo

# Дневной грейд по числу ДОВЕДЁННЫХ (status = done) лидов за текущий календарный день.
# Шесть грейдов, как тарифная сетка и CRM (lib/grades.ts): I 0–3, II 4–5, III 6–7, IV 8–10, V 11–13, VI 14+.
# Пороги те же, что у поздравлений (messages.GRADE_AT).
GRADE_THRESHOLDS: tuple[tuple[int, int], ...] = ((14, 6), (11, 5), (8, 4), (6, 3), (4, 2))

# Прежние теги грейдов. Бот их больше не ставит (теги теперь покупают в Лавке CRM), но снимает там, где они остались.
GRADE_TAGS: dict[int, str] = {1: "Грейд I", 2: "Грейд II", 3: "Грейд III", 4: "Грейд IV", 5: "Грейд V", 6: "Грейд VI"}
TAG_SLUGS: dict[str, str] = {tag: f"grade{n}" for n, tag in GRADE_TAGS.items()}


def grade_for(done_today: int) -> int:
    for threshold, grade in GRADE_THRESHOLDS:
        if done_today >= threshold:
            return grade
    return 1


def grade_tag(done_today: int) -> str:
    return GRADE_TAGS[grade_for(done_today)]


def tag_slug(tag: str | None) -> str:
    """Короткое имя тега для логов: grade1…grade6, none (снят), unknown."""
    if tag is None:
        return "unknown"
    if tag == "":
        return "none"
    return TAG_SLUGS.get(tag, "custom")


def local_today(tz: tzinfo, now: datetime | None = None) -> str:
    """«Сегодня» в часовом поясе проекта (APP_TIMEZONE), а не по UTC."""
    return (now or datetime.now(tz)).astimezone(tz).date().isoformat()
