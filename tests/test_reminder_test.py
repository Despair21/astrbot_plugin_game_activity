"""Tests for the admin reminder-test gate, formatting and delivery path."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pytest
from game_activity.reminders import ReminderEngine
from game_activity.service import (
    TEST_REMINDER_COOLDOWN_SECONDS,
    GameActivityService,
    normalize_config,
)

LOGGER = logging.getLogger("test_reminder_test")
TZ = timezone(timedelta(hours=8))
NOW = int(datetime(2026, 11, 19, 12, 0, tzinfo=TZ).timestamp())
UMO = "aiocqhttp:GroupMessage:g1"
OTHER_UMO = "aiocqhttp:GroupMessage:g2"


def make_service(data_root, config=None, **kwargs) -> GameActivityService:
    service = GameActivityService(
        config=config or {},
        data_root=data_root / "plugin_data",
        logger=LOGGER,
        clock=lambda: NOW,
    )
    for key, value in kwargs.items():
        setattr(service, key, value)
    return service


def enabled_config() -> dict:
    return {"view": {"enable_reminder_test": True}}


def make_activity(
    key: str,
    *,
    game_id: str = "starrail",
    source_id: str | None = None,
    name: str = "活动",
    start: int = NOW - 86400,
    end: int = NOW + 5 * 86400,
    removed_at: int | None = None,
) -> dict:
    return {
        "key": key,
        "raw_id": key.split("#", 1)[-1],
        "source_id": source_id or game_id,
        "game_id": game_id,
        "name": name,
        "description": "描述",
        "kind": None,
        "start_iso": datetime.fromtimestamp(start, TZ).isoformat(),
        "end_iso": datetime.fromtimestamp(end, TZ).isoformat(),
        "start_epoch": start,
        "end_epoch": end,
        "cover_url": "",
        "content_hash": "h",
        "status": "active",
        "first_seen_at": start,
        "last_seen_at": start,
        "removed_at": removed_at,
    }


def snapshot(activities: list[dict], game_id: str = "starrail") -> dict:
    return {
        "schema_version": 1,
        "game_id": game_id,
        "game_name": game_id,
        "last_sync_at": NOW,
        "activities": activities,
    }


class Sender:
    """Async sender fake recording ``(umo, text)`` calls."""

    def __init__(self, behavior=True) -> None:
        self.calls: list[tuple[str, str]] = []
        self.behavior = behavior

    async def __call__(self, umo: str, text: str) -> bool:
        self.calls.append((umo, text))
        if isinstance(self.behavior, Exception):
            raise self.behavior
        return bool(self.behavior)


def subscribe(service: GameActivityService, umo: str, *game_ids: str) -> None:
    service.subscription_rules = [
        {"umo": umo, "game_id": game_id} for game_id in game_ids
    ]


def make_remindable_service(data_root, *, per_game: bool = False):
    """Return an enabled service with two subscribed games and mixed statuses."""
    service = make_service(
        data_root,
        config=enabled_config(),
        snapshots={
            "starrail": snapshot(
                [
                    make_activity("starrail#a1", name="星穹活动"),
                    make_activity("starrail#a2", name="已结束活动", end=NOW - 3600),
                    make_activity(
                        "starrail#a3",
                        name="已下架活动",
                        removed_at=NOW - 60,
                    ),
                    make_activity(
                        "starrail#a4",
                        name="未来活动",
                        start=NOW + 2 * 86400,
                    ),
                ],
            ),
            "genshin": snapshot(
                [
                    make_activity(
                        "genshin#b1",
                        game_id="genshin",
                        name="原神活动",
                        end=NOW + 3600,
                    ),
                ],
                game_id="genshin",
            ),
            "wuthering_waves": snapshot(
                [
                    make_activity(
                        "wuthering_waves#c1",
                        game_id="wuthering_waves",
                        name="鸣潮活动",
                    ),
                ],
                game_id="wuthering_waves",
            ),
        },
    )
    subscribe(service, UMO, "starrail", "genshin")
    if per_game:
        service.settings = {
            **service.settings,
            "output": {"per_game_messages": True},
        }
    return service


# -- configuration gate ----------------------------------------------------


def test_enable_reminder_test_defaults_off() -> None:
    assert normalize_config({})["enable_reminder_test"] is False
    assert normalize_config({"view": {}})["enable_reminder_test"] is False
    config = normalize_config({"view": {"enable_reminder_test": "yes"}})
    assert config["enable_reminder_test"] is False
    config = normalize_config({"view": {"enable_reminder_test": True}})
    assert config["enable_reminder_test"] is True
    config = normalize_config({"view": {"enable_reminder_test": False}})
    assert config["enable_reminder_test"] is False


def test_admin_bootstrap_exposes_reminder_test_feature(data_root) -> None:
    disabled = make_service(data_root)
    payload = disabled.admin_bootstrap()
    assert set(payload) == {
        "schema_version",
        "sessions",
        "aliases",
        "games",
        "features",
        "settings",
    }
    assert payload["features"] == {"reminder_test": False}

    enabled = make_service(
        data_root / "enabled",
        config={"view": {"enable_reminder_test": True}},
    )
    assert enabled.admin_bootstrap()["features"] == {"reminder_test": True}


# -- service delivery ------------------------------------------------------


def test_send_test_reminder_disabled_gate(data_root) -> None:
    service = make_remindable_service(data_root)
    service.config["enable_reminder_test"] = False
    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    with pytest.raises(ValueError, match=r"^reminder_test_disabled$"):
        asyncio.run(service.send_test_reminder(UMO))
    assert sender.calls == []


def test_send_test_reminder_requires_subscriptions(data_root) -> None:
    service = make_remindable_service(data_root)
    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    with pytest.raises(ValueError, match=r"^no_subscriptions$"):
        asyncio.run(service.send_test_reminder(OTHER_UMO))
    with pytest.raises(ValueError, match=r"^no_subscriptions$"):
        asyncio.run(service.send_test_reminder(""))
    assert sender.calls == []


def test_send_test_reminder_requires_activities(data_root) -> None:
    service = make_service(
        data_root,
        config=enabled_config(),
        snapshots={
            "starrail": snapshot(
                [
                    make_activity("starrail#a1", end=NOW - 3600),
                    make_activity("starrail#a2", removed_at=NOW - 60),
                ],
            ),
        },
    )
    subscribe(service, UMO, "starrail")
    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    with pytest.raises(ValueError, match=r"^no_activities$"):
        asyncio.run(service.send_test_reminder(UMO))
    assert sender.calls == []


def test_send_test_reminder_merges_one_message(data_root) -> None:
    service = make_remindable_service(data_root)
    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    result = asyncio.run(service.send_test_reminder(UMO))

    assert result == {
        "umo": UMO,
        "sent": 1,
        "games": ["genshin", "starrail"],
        "per_game": False,
    }
    assert [umo for umo, _text in sender.calls] == [UMO]
    text = sender.calls[0][1]
    assert text.startswith("活动即将结束提醒（测试）：\n")
    assert "【崩坏：星穹铁道】" in text
    assert "【原神】" in text
    assert "【鸣潮】" not in text
    assert "星穹活动" in text
    assert "未来活动" in text
    assert "原神活动" in text
    assert "已结束活动" not in text
    assert "已下架活动" not in text
    assert "鸣潮活动" not in text
    # One annotation per rendered activity line; test mode omits the 0-day lead.
    assert text.count("（测试提醒）") == 3
    assert "（提前 0 天提醒）" not in text


def test_send_test_reminder_splits_per_game(data_root) -> None:
    service = make_remindable_service(data_root, per_game=True)
    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    result = asyncio.run(service.send_test_reminder(UMO))

    assert result["sent"] == 2
    assert result["per_game"] is True
    assert result["games"] == ["genshin", "starrail"]
    assert [umo for umo, _text in sender.calls] == [UMO, UMO]
    first, second = sender.calls[0][1], sender.calls[1][1]
    # Split messages follow the merged (earliest end first) ordering.
    assert "【原神】" in first and "【崩坏：星穹铁道】" not in first
    assert "【崩坏：星穹铁道】" in second and "【原神】" not in second
    assert "原神活动" in first
    assert "星穹活动" in second and "未来活动" in second
    for text in (first, second):
        assert text.startswith("活动即将结束提醒（测试）：\n")
        assert "（测试提醒）" in text


def test_send_test_reminder_is_rate_limited_per_session(data_root) -> None:
    service = make_remindable_service(data_root)
    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    assert asyncio.run(service.send_test_reminder(UMO))["sent"] == 1

    with pytest.raises(ValueError, match=r"^test_rate_limited:\d+$"):
        asyncio.run(service.send_test_reminder(UMO))
    assert len(sender.calls) == 1

    service._test_reminder_sent_at[UMO] -= TEST_REMINDER_COOLDOWN_SECONDS + 1
    assert asyncio.run(service.send_test_reminder(UMO))["sent"] == 1
    assert len(sender.calls) == 2


def test_send_test_reminder_does_not_touch_reminder_state(data_root) -> None:
    service = make_remindable_service(data_root)
    state = {
        "schema_version": 2,
        "items": {
            "starrail#a1#1": {
                "key": "starrail#a1#1",
                "game_id": "starrail",
                "source_id": "starrail",
                "raw_id": "a1",
                "activity_key": "starrail#a1",
                "threshold_days": 1,
                "fire_at_epoch": NOW - 60,
                "status": "pending",
                "attempts": 0,
                "last_error": "",
                "sent_at": None,
                "targets": {UMO: {"status": "pending", "attempts": 0}},
            },
        },
    }
    service.store.save_state("reminders", state)
    before_file = (service.store.state_dir / "reminders.json").read_text(
        encoding="utf-8",
    )
    before_dto = service.reminders_dto()
    before_overview = service.overview_dto()

    sender = Sender()
    service._send_message = sender  # type: ignore[assignment]
    assert asyncio.run(service.send_test_reminder(UMO))["sent"] == 1

    after_file = (service.store.state_dir / "reminders.json").read_text(
        encoding="utf-8",
    )
    assert after_file == before_file
    assert service.reminders_dto() == before_dto
    assert service.overview_dto() == before_overview


def test_send_test_reminder_reports_platform_false(data_root) -> None:
    service = make_remindable_service(data_root)
    sender = Sender(behavior=False)
    service._send_message = sender  # type: ignore[assignment]
    with pytest.raises(ValueError, match=r"^platform_not_found$"):
        asyncio.run(service.send_test_reminder(UMO))
    # A failed send does not arm the cooldown, so a retry is possible.
    assert UMO not in service._test_reminder_sent_at


def test_send_test_reminder_reports_sender_exception(data_root) -> None:
    service = make_remindable_service(data_root)
    service._send_message = Sender(behavior=RuntimeError("boom"))  # type: ignore[assignment]
    with pytest.raises(ValueError, match=r"^test_send_failed:RuntimeError$"):
        asyncio.run(service.send_test_reminder(UMO))


def test_send_test_reminder_without_context_is_platform_not_found(data_root) -> None:
    service = make_remindable_service(data_root)
    # No context and no patched sender: the real sender reports False.
    with pytest.raises(ValueError, match=r"^platform_not_found$"):
        asyncio.run(service.send_test_reminder(UMO))


def test_send_test_reminder_covers_current_activities_only(data_root) -> None:
    service = make_remindable_service(data_root)
    subscribed = set(service.subscribed_games(UMO))
    remindable = {
        activity["name"]
        for activity in service.merged_activities()
        if activity.get("game_id") in subscribed
        and activity.get("status") in {"active", "ending_soon", "upcoming"}
    }
    assert remindable == {"星穹活动", "未来活动", "原神活动"}


# -- formatting ------------------------------------------------------------


def make_format_batch():
    activities = [
        make_activity("starrail#a1", name="模拟宇宙", end=NOW + 5 * 86400),
        make_activity(
            "genshin#b1",
            game_id="genshin",
            name="原神活动",
            end=NOW + 6 * 86400,
        ),
    ]
    by_key = {activity["key"]: activity for activity in activities}
    jobs = [
        {"activity_key": activity["key"], "game_id": activity["game_id"]}
        for activity in activities
    ]
    return jobs, by_key


def test_format_batch_test_variant_marks_header_and_lines() -> None:
    jobs, by_key = make_format_batch()
    text = ReminderEngine._format_batch(jobs, by_key, test=True)
    expected = (
        "活动即将结束提醒（测试）：\n"
        "【崩坏：星穹铁道】\n"
        "「模拟宇宙」 将于 2026-11-24 12:00 结束"
        "（测试提醒）\n"
        "【原神】\n"
        "「原神活动」 将于 2026-11-25 12:00 结束"
        "（测试提醒）"
    )
    assert text == expected
    assert ReminderEngine._format_batch([], {}, test=True) == ""


def test_format_batch_real_variant_is_unchanged() -> None:
    jobs, by_key = make_format_batch()
    text = ReminderEngine._format_batch(jobs, by_key)
    expected = (
        "活动即将结束提醒：\n"
        "【崩坏：星穹铁道】\n"
        "「模拟宇宙」 将于 2026-11-24 12:00 结束（提前 0 天提醒）\n"
        "【原神】\n"
        "「原神活动」 将于 2026-11-25 12:00 结束（提前 0 天提醒）"
    )
    assert text == expected
    assert "测试" not in text


def test_format_batch_test_variant_keeps_line_cap() -> None:
    base = int(datetime(2026, 11, 20, tzinfo=TZ).timestamp())
    activities = [
        make_activity(
            f"starrail#a{index}", name=f"活动{index}", end=base + index * 86400
        )
        for index in range(12)
    ]
    by_key = {activity["key"]: activity for activity in activities}
    jobs = [{"activity_key": activity["key"]} for activity in activities]
    text = ReminderEngine._format_batch(jobs, by_key, test=True)
    assert text.count("（测试提醒）") == 10
    assert "另有 2 条活动提醒未显示" in text
    assert "「活动11」" not in text


def test_cooldown_constant() -> None:
    assert TEST_REMINDER_COOLDOWN_SECONDS == 5
