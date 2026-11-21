"""Turning a scored posting into the Telegram message the operator actually reads.

The shape is fixed by how it gets used. Title first, and directly under it the
money: the notification popup shows a line or two and nothing else, so anything
below the brief may as well not exist, and what he pays, how many already
answered and what they asked are the numbers that decide whether to open it at
all. The link gives up first place for that - it is one tap from anywhere, while
a URL as line one spends the whole preview on characters nobody reads. Then the
brief **verbatim** - not summarised, because a summary is one more thing that can
be wrong and the point is to decide without opening the site. The draft reply
goes in a code block so a single tap copies it with no Telegram formatting glued
on.

"Skip" is not decoration. It is the only labelling that will ever exist here, and
after a couple of weeks it says which ``match_type`` is over-reporting - which is
what makes the threshold tunable without rewriting prompts by hand.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

from src.core.logging import get_logger
from src.infrastructure.tasks import monitor_settings

logger = get_logger(__name__)

# Telegram hard-caps a message at 4096 characters. The brief is the one part that
# can run long, so it is the part that gets trimmed - never the draft, which is
# the whole reason the notification is worth sending.
TG_LIMIT = 4096
_BRIEF_BUDGET = 2200

CB_REPLIED = "mon:replied"
CB_TOOK = "mon:took"
CB_SKIP = "mon:skip"
CB_REDRAFT = "mon:redraft"

_MATCH_LABELS = {
    "listing": "витрина",
    "product": "свой продукт",
    "skill": "опыт",
    "adjacent": "смежное",
    "none": "мимо",
}


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _money(value: Any) -> str:
    from src.actions.monitoring.scoring import parse_amount

    amount = parse_amount(value)
    if amount is None:
        return "бюджет не указан"
    return f"{amount:,}".replace(",", " ") + " ₽"


def _summary_line(item: dict, score: dict[str, Any]) -> str:
    """Verdict, not money: the numbers moved up to ``_headline``."""
    parts = [f"score {score.get('score', 0)}"]

    label = _MATCH_LABELS.get(score.get("match_type", ""), score.get("match_type", ""))
    matched = (score.get("matched_offer") or "").strip()
    parts.append(f"{label} «{matched}»" if matched else label)

    parts.append(f"контур {score.get('contour', '?').upper()}")
    return " · ".join(parts)


def _headline(item: dict) -> str:
    """Money and competition, for the line directly under the title.

    This is what the notification popup shows, so it carries only the three
    numbers a glance can act on: what he offers, how many already answered, and
    what those answers asked for. Everything else waits until the chat is open.
    """
    from src.actions.monitoring.scoring import offers_count, parse_amount

    parts = [_budget(item)]

    count = offers_count(item)
    if count is not None:
        parts.append(f"{count} {_plural(count, 'отклик', 'отклика', 'откликов')}")

    stats = (item.get("offers_stats")
             or (item.get("extra") or {}).get("offers_stats") or {})
    # fl.ru fills both bounds with 1 when the answers say "по договорённости",
    # and that placeholder in the popup is worse than no line at all.
    low, high = parse_amount(stats.get("minCost")), parse_amount(stats.get("maxCost"))
    if (low or 0) >= 100 or (high or 0) >= 100:
        span = _money(low) if low == high else f"{_money(low)[:-2]}–{_money(high)}"
        parts.append(f"конкуренты {span}")

    return " · ".join(parts)


def _budget(item: dict) -> str:
    """What the client wants to pay, and how far the board lets him go.

    kwork publishes both numbers and the ceiling is three times the wanted figure
    in 85% of postings. Showing only the first made every kwork project look
    three times cheaper than it was, which is exactly the number the operator was
    deciding on.
    """
    from src.actions.monitoring.scoring import parse_amount, price_ceiling

    wanted = _money(item.get("amount"))
    ceiling = price_ceiling(item)
    named = parse_amount(item.get("amount"))
    if ceiling and (named is None or ceiling > named):
        return f"{wanted} (потолок {ceiling:,} ₽)".replace(",", " ")
    return wanted


# Moscow has had no DST since 2014, so a fixed offset is exact.
_MSK = timezone(timedelta(hours=3), "МСК")


def _published(item: dict) -> str:
    """Exact publication time in Moscow time, or ``""`` when the source gave none.

    Each board speaks its own format: fl.ru RSS sends RFC 822 in GMT
    (``Sat, 21 Nov 2026 11:30:12 GMT``), kwork sends a naive
    ``2026-11-21 14:30:12`` that is already Moscow time (checked against the
    moment the sweep first saw each posting). A value nothing here understands is
    shown as-is rather than dropped: a raw timestamp beats a missing one.
    """
    raw = str(item.get("date") or (item.get("extra") or {}).get("date_create") or "").strip()
    if not raw:
        return ""
    moment: Optional[datetime] = None
    if raw.isdigit():
        moment = datetime.fromtimestamp(int(raw), tz=timezone.utc)
    else:
        try:
            moment = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            try:
                moment = datetime.fromisoformat(raw)
            except ValueError:
                moment = None
    if moment is None:
        return f"опубликован {html.escape(raw)}"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_MSK)
    return "опубликован " + moment.astimezone(_MSK).strftime("%d.%m %H:%M:%S") + " МСК"


def _price_anchor(item: dict) -> str:
    """How many competitors attached work samples, when fl.ru told us.

    The price range itself moved into ``_headline``; what stays here is the one
    number the range does not carry — how many of those answers came with
    examples, which is the thing an empty portfolio is losing against.
    """
    stats = (item.get("offers_stats") or (item.get("extra") or {}).get("offers_stats") or {})
    with_files = stats.get("offersWithAttachCount")
    if not with_files:
        return ""
    return f"С примерами работ откликнулись: {with_files}"


def format_notification(item: dict, score: dict[str, Any], draft: str = "") -> str:
    """Render the message body (HTML parse mode)."""
    extra = item.get("extra") or {}
    brief = (item.get("description") or extra.get("desc") or "").strip()
    if len(brief) > _BRIEF_BUDGET:
        brief = brief[:_BRIEF_BUDGET].rsplit(" ", 1)[0] + " […]"

    # Title and headline are one block on purpose: joined by a single newline
    # they stay together in the popup, where a blank line would cost the only
    # other row it shows.
    # The publication time goes under the headline: the popup keeps title and
    # money, the open chat shows how fresh the posting is before anything else.
    top = f"<b>{html.escape(item.get('title', ''))}</b>\n{_headline(item)}"
    published = _published(item)
    if published:
        top += f"\n{published}"
    blocks = [
        top,
        html.escape(item.get("url", "")),
        html.escape(brief),
        _summary_line(item, score),
    ]

    anchor = _price_anchor(item)
    if anchor:
        blocks.append(anchor)

    reason = (score.get("reason") or "").strip()
    if reason:
        blocks.append(f"<i>{html.escape(reason)}</i>")

    gap = [g for g in (score.get("gap") or []) if g]
    if gap:
        blocks.append("Чего у меня нет: " + html.escape(", ".join(gap)))

    if draft:
        blocks.append(f"<pre>{html.escape(draft)}</pre>")

    text = "\n\n".join(b for b in blocks if b)
    if len(text) > TG_LIMIT:
        text = text[: TG_LIMIT - 20].rsplit("\n", 1)[0] + "\n\n[…]"
    return text


def build_keyboard(item: dict):
    """Откликнулся / Мимо / Взял / Ещё вариант, or ``None`` without aiogram.

    "Откликнулся" and "Взял" are two different events and collapsing them loses
    the only number that matters: how many answers it takes to win one job. A
    posting marked "Взял" but never "Откликнулся" is a mislabelled row, so the
    two live on separate rows and the funnel reads top to bottom.
    """
    try:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    except ImportError:  # the worker image has aiogram, unit tests may not
        return None

    ref = f"{item.get('source', '')}:{item.get('id', '')}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Откликнулся", callback_data=f"{CB_REPLIED}:{ref}"),
                InlineKeyboardButton(text="Мимо", callback_data=f"{CB_SKIP}:{ref}"),
            ],
            [
                InlineKeyboardButton(text="Взял", callback_data=f"{CB_TOOK}:{ref}"),
                InlineKeyboardButton(text="Ещё вариант", callback_data=f"{CB_REDRAFT}:{ref}"),
            ],
        ]
    )


async def send_notification(
    item: dict, score: dict[str, Any], draft: str = "", *, chat_id: Optional[int] = None
) -> bool:
    """Send one notification from whatever process is running the sweep.

    The worker opens its own short-lived ``Bot`` rather than talking to the bot
    process: ``BOT_TOKEN`` is already in its environment (compose hands all three
    services the same ``env_file``), and a queue between them would buy nothing.
    """
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode

    from src.core.config import settings

    target = chat_id or settings.SUPERADMIN_TG_ID
    if not settings.BOT_TOKEN or not target:
        logger.warning("notify: BOT_TOKEN or SUPERADMIN_TG_ID missing - not sending")
        return False

    if monitor_settings.is_muted():
        logger.info("notify: muted, dropping notification for %s", item.get("id"))
        return False

    bot = Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        await bot.send_message(
            chat_id=target,
            text=format_notification(item, score, draft),
            reply_markup=build_keyboard(item),
            disable_web_page_preview=True,
        )
        return True
    except Exception as exc:  # noqa: BLE001 - a failed send must not abort the sweep
        logger.error("notify: send failed for %s: %s", item.get("id"), exc)
        return False
    finally:
        await bot.session.close()
