"""Tests for reminder fire-time computation and delivery state machine."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from game_activity.reminders import (
    ReminderEngine,
    compute_fire_at,
    parse_remind_days,
    parse_remind_time,
)
from game_activity.service import GameActivityService
from game_activity.store import Store

LOGGER = logging.getLogger("test_reminders")
TZ = timezone(timedelta(hours=8))
PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def now_dt() -> datetime:
    return datetime(2026, 11, 19, 12, 0, tzinfo=TZ)


NOW = int(now_dt().timestamp())


def make_activity(
    *,
    key: str = "starrail#a1",
    game_id: str = "starrail",
    source_id: str = "starrail",
    raw_id: str = "a1",
    name: str = "活动",
    kind: str | None = None,
    end_iso: str = "2026-11-20T03:59:59+08:00",
    removed_at: int | None = None,
) -> dict:
    end_epoch = int(datetime.fromisoformat(end_iso).timestamp())
    return {
        "key": key,
        "raw_id": raw_id,
        "source_id": source_id,
        "game_id": game_id,
        "name": name,
        "description": "",
        "kind": kind,
        "start_iso": "2026-11-01T10:00:00+08:00",
        "end_iso": end_iso,
        "start_epoch": int(datetime(2026, 11, 1, 10, 0, tzinfo=TZ).timestamp()),
        "end_epoch": end_epoch,
        "cover_url": "",
        "content_hash": "h",
        "status": "active",
        "first_seen_at": NOW - 86400,
        "last_seen_at": NOW,
        "removed_at": removed_at,
    }


def make_config(**overrides) -> dict:
    config = {
        "enabled": True,
        "remind_days": [1],
        "remind_time": "00:00",
        "max_grace_hours": 48,
        "max_sends_per_tick": 5,
    }
    config.update(overrides)
    return config


class Sender:
    def __init__(self, behavior=None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.behavior = behavior or (lambda umo: True)

    async def __call__(self, umo: str, text: str) -> bool:
        self.calls.append((umo, text))
        result = self.behavior(umo)
        if isinstance(result, Exception):
            raise result
        return result


def make_engine(data_root) -> tuple[ReminderEngine, Store]:
    store = Store(data_root / "plugin_data", LOGGER)
    return ReminderEngine(store, LOGGER), store


def tick(
    engine: ReminderEngine,
    activities: list[dict],
    subscriptions: dict,
    *,
    config: dict | None = None,
    sender: Sender | None = None,
    now: int = NOW,
    timezones: dict[str, str] | None = None,
) -> dict:
    sender = sender or Sender()
    return asyncio.run(
        engine.tick(
            now=now,
            activities=activities,
            subscriptions=subscriptions,
            config=config or make_config(),
            send_message=sender,
            timezones=timezones or {},
        ),
    )


def jobs_of(store: Store) -> dict:
    return store.load_state("reminders", {"items": {}})["items"]


def test_compute_fire_at_uses_source_offset() -> None:
    end_iso = "2026-11-20T03:59:59+08:00"
    end_epoch = int(datetime.fromisoformat(end_iso).timestamp())
    fire_at = compute_fire_at(end_iso, 1, "10:00", end_epoch)
    expected = int(datetime(2026, 11, 19, 10, 0, tzinfo=TZ).timestamp())
    assert fire_at == expected


def test_compute_fire_at_never_fires_after_end() -> None:
    end_iso = "2026-11-20T09:00:00+08:00"
    end_epoch = int(datetime.fromisoformat(end_iso).timestamp())
    fire_at = compute_fire_at(end_iso, 0, "10:00", end_epoch)
    assert fire_at == end_epoch - 60


def test_compute_fire_at_handles_dst_gap() -> None:
    try:
        berlin = ZoneInfo("Europe/Berlin")
    except (ZoneInfoNotFoundError, ValueError):
        pytest.skip("tzdata is unavailable")
    end_iso = "2026-04-01T12:00:00+02:00"
    end_epoch = int(datetime.fromisoformat(end_iso).timestamp())
    fire_at = compute_fire_at(end_iso, 3, "02:30", end_epoch, tz=berlin)
    expected = int(datetime(2026, 3, 29, 3, 30, tzinfo=berlin).timestamp())
    assert fire_at == expected


def test_parse_remind_time_and_days() -> None:
    assert parse_remind_time("07:05") == (7, 5)
    assert parse_remind_time("25:99") == (10, 0)
    assert parse_remind_time(None) == (10, 0)
    assert parse_remind_days("3,1,1,x,-2,0") == [0, 1, 3]
    assert parse_remind_days(["2", "bad"]) == [2]
    assert parse_remind_days(None) == []


def test_delivers_once_to_all_subscribers(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    stats = tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a", "umo_b"]},
        sender=sender,
    )
    assert stats["sent"] == 2
    assert len(sender.calls) == 2
    jobs = jobs_of(store)
    job = next(iter(jobs.values()))
    assert job["status"] == "sent"
    assert all(t["status"] == "sent" for t in job["targets"].values())
    assert sender.calls[0][1].startswith("活动即将结束提醒")
    assert "活动" in sender.calls[0][1]

    sender2 = Sender()
    stats2 = tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a", "umo_b"]},
        sender=sender2,
        now=NOW + 60,
    )
    assert stats2["sent"] == 0
    assert sender2.calls == []


def test_partial_failure_retries_only_failed_target(data_root) -> None:
    engine, _store = make_engine(data_root)

    def behavior(umo: str):
        return RuntimeError("boom") if umo == "umo_b" else True

    sender = Sender(behavior)
    stats = tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a", "umo_b"]},
        sender=sender,
    )
    assert stats["sent"] == 1
    assert [umo for umo, _ in sender.calls] == ["umo_a", "umo_b"]

    sender2 = Sender()
    stats2 = tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a", "umo_b"]},
        sender=sender2,
        now=NOW + 200,
    )
    assert [umo for umo, _ in sender2.calls] == ["umo_b"]
    assert stats2["sent"] == 1


def test_platform_false_marks_target_failed(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender(lambda umo: False)
    tick(engine, [make_activity()], {"starrail": ["umo_a"]}, sender=sender)
    job = next(iter(jobs_of(store).values()))
    assert job["status"] == "failed"
    assert job["targets"]["umo_a"]["status"] == "failed"
    assert job["targets"]["umo_a"]["last_error"] == "platform_not_found"


def test_invalid_session_marks_target_failed(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender(lambda umo: ValueError("bad session"))
    tick(engine, [make_activity()], {"starrail": ["umo_a"]}, sender=sender)
    target = next(iter(jobs_of(store).values()))["targets"]["umo_a"]
    assert target["status"] == "failed"
    assert target["last_error"] == "invalid_session"


def test_transient_failure_exhausts_after_three_attempts(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender(lambda umo: RuntimeError("network"))
    tick(engine, [make_activity()], {"starrail": ["umo_a"]}, sender=sender)
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a"]},
        sender=sender,
        now=NOW + 121,
    )
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a"]},
        sender=sender,
        now=NOW + 500,
    )
    target = next(iter(jobs_of(store).values()))["targets"]["umo_a"]
    assert target["status"] == "failed"
    assert target["attempts"] == 3
    assert target["last_error"].startswith("transient_exhausted")


def test_qq_official_group_target_is_attempted(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["qq_official:GroupMessage:g1"]},
        sender=sender,
    )
    assert [umo for umo, _ in sender.calls] == ["qq_official:GroupMessage:g1"]
    target = next(iter(jobs_of(store).values()))["targets"][
        "qq_official:GroupMessage:g1"
    ]
    assert target["status"] == "sent"
    assert target["last_error"] == ""


def test_qq_official_webhook_group_target_is_attempted(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["qq_official_webhook:GroupMessage:g1"]},
        sender=sender,
    )
    assert [umo for umo, _ in sender.calls] == [
        "qq_official_webhook:GroupMessage:g1",
    ]
    target = next(iter(jobs_of(store).values()))["targets"][
        "qq_official_webhook:GroupMessage:g1"
    ]
    assert target["status"] == "sent"
    assert target["last_error"] == ""


def test_new_target_added_after_sent_does_not_resend_old(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    tick(engine, [make_activity()], {"starrail": ["umo_private"]}, sender=sender)
    job = next(iter(jobs_of(store).values()))
    private_sent_at = job["targets"]["umo_private"]["sent_at"]
    assert private_sent_at == NOW

    sender2 = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_private", "qq_official:GroupMessage:g1"]},
        sender=sender2,
        now=NOW + 60,
    )
    assert [umo for umo, _ in sender2.calls] == ["qq_official:GroupMessage:g1"]
    job = next(iter(jobs_of(store).values()))
    assert job["status"] == "sent"
    assert job["targets"]["umo_private"]["status"] == "sent"
    assert job["targets"]["umo_private"]["sent_at"] == private_sent_at
    assert job["targets"]["qq_official:GroupMessage:g1"]["status"] == "sent"


def test_new_target_reopens_skipped_job(data_root) -> None:
    engine, store = make_engine(data_root)
    tick(engine, [make_activity()], {})
    job = next(iter(jobs_of(store).values()))
    assert job["status"] == "skipped"
    assert job["last_error"] == "no_targets"

    sender = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_late"]},
        sender=sender,
        now=NOW + 60,
    )
    assert [umo for umo, _ in sender.calls] == ["umo_late"]
    job = next(iter(jobs_of(store).values()))
    assert job["status"] == "sent"
    assert job["targets"]["umo_late"]["status"] == "sent"


def test_platform_unsupported_targets_migrate_to_pending(data_root) -> None:
    engine, store = make_engine(data_root)
    legacy_target = {
        "status": "skipped",
        "attempts": 0,
        "last_error": "platform_unsupported",
        "next_attempt_at": 0,
        "sent_at": None,
    }
    grace_target = {
        "status": "skipped",
        "attempts": 0,
        "last_error": "grace_expired",
        "next_attempt_at": 0,
        "sent_at": None,
    }
    store.save_state(
        "reminders",
        {
            "schema_version": 1,
            "items": {
                "starrail#a1#1": {
                    "key": "starrail#a1#1",
                    "game_id": "starrail",
                    "source_id": "starrail",
                    "raw_id": "a1",
                    "activity_key": "starrail#a1",
                    "threshold_days": 1,
                    "fire_at_epoch": NOW - 3600,
                    "status": "skipped",
                    "attempts": 0,
                    "last_error": "platform_unsupported",
                    "sent_at": None,
                    "targets": {
                        "qq_official:GroupMessage:g1": legacy_target,
                        "umo_grace": grace_target,
                    },
                },
            },
        },
    )
    subscriptions = {"starrail": ["qq_official:GroupMessage:g1", "umo_grace"]}
    sender = Sender()
    tick(engine, [make_activity()], subscriptions, sender=sender)
    assert [umo for umo, _ in sender.calls] == ["qq_official:GroupMessage:g1"]

    state = store.load_state("reminders", {})
    assert state["schema_version"] == 2
    job = state["items"]["starrail#a1#1"]
    assert job["targets"]["qq_official:GroupMessage:g1"]["status"] == "sent"
    assert job["targets"]["umo_grace"]["status"] == "skipped"
    assert job["targets"]["umo_grace"]["last_error"] == "grace_expired"

    # A v2 state must not be migrated (and therefore reset) again.
    sender2 = Sender()
    tick(
        engine,
        [make_activity()],
        subscriptions,
        sender=sender2,
        now=NOW + 60,
    )
    assert sender2.calls == []
    state = store.load_state("reminders", {})
    grace = state["items"]["starrail#a1#1"]["targets"]["umo_grace"]
    assert grace["status"] == "skipped"
    assert grace["last_error"] == "grace_expired"


def test_grace_expired_target_is_skipped(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a"]},
        config=make_config(max_grace_hours=0),
        sender=sender,
        now=NOW + 60,
    )
    assert sender.calls == []
    target = next(iter(jobs_of(store).values()))["targets"]["umo_a"]
    assert target["status"] == "skipped"
    assert target["last_error"] == "grace_expired"


def test_no_subscriptions_skips_job_without_sending(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    stats = tick(engine, [make_activity()], {}, sender=sender)
    assert sender.calls == []
    assert stats["sent"] == 0
    job = next(iter(jobs_of(store).values()))
    assert job["status"] == "skipped"
    assert job["last_error"] == "no_targets"


def test_max_sends_per_tick_defers_remaining_targets(data_root) -> None:
    engine, _store = make_engine(data_root)
    sender = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a", "umo_b"]},
        config=make_config(max_sends_per_tick=1),
        sender=sender,
    )
    assert [umo for umo, _ in sender.calls] == ["umo_a"]
    sender2 = Sender()
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a", "umo_b"]},
        config=make_config(max_sends_per_tick=1),
        sender=sender2,
        now=NOW + 60,
    )
    assert [umo for umo, _ in sender2.calls] == ["umo_b"]


def test_format_batch_groups_games_and_merges_thresholds() -> None:
    game_a = make_activity(
        key="starrail#b1",
        game_id="starrail",
        source_id="starrail",
        raw_id="b1",
        name="模拟宇宙",
        end_iso="2026-11-25T04:00:00+08:00",
    )
    endfield_early = make_activity(
        key="endfield#a1",
        game_id="endfield",
        source_id="endfield",
        raw_id="a1",
        name="理智补给",
        kind="限时活动",
        end_iso="2026-11-26T04:00:00+08:00",
    )
    endfield_late = make_activity(
        key="endfield#a2",
        game_id="endfield",
        source_id="endfield",
        raw_id="a2",
        name="星河共我",
        kind="签到活动",
        end_iso="2026-11-26T05:59:00+08:00",
    )
    by_key = {
        activity["key"]: activity
        for activity in (game_a, endfield_early, endfield_late)
    }
    jobs = [
        {"activity_key": "endfield#a2", "threshold_days": 3},
        {"activity_key": "endfield#a2", "threshold_days": 1},
        {"activity_key": "endfield#a1", "threshold_days": 1},
        {"activity_key": "starrail#b1", "threshold_days": 1},
    ]
    text = ReminderEngine._format_batch(jobs, by_key)
    expected = (
        "活动即将结束提醒：\n"
        "【崩坏：星穹铁道】\n"
        "「模拟宇宙」 将于 2026-11-25 04:00 结束（提前 1 天提醒）\n"
        "【明日方舟：终末地】\n"
        "「理智补给」限时活动 将于 2026-11-26 04:00 结束（提前 1 天提醒）\n"
        "「星河共我」签到活动 将于 2026-11-26 05:59 结束（提前 3 天、1 天提醒）"
    )
    assert text == expected
    assert text.count("【明日方舟：终末地】") == 1


def test_format_batch_caps_activities_and_appends_hidden_note() -> None:
    activities = [
        make_activity(
            key=f"starrail#a{index}",
            raw_id=f"a{index}",
            name=f"活动{index}",
            end_iso=(
                datetime(2026, 11, 20, tzinfo=TZ) + timedelta(days=index)
            ).isoformat(),
        )
        for index in range(12)
    ]
    by_key = {activity["key"]: activity for activity in activities}
    jobs = [
        {"activity_key": activity["key"], "threshold_days": 1}
        for activity in activities
    ]
    text = ReminderEngine._format_batch(jobs, by_key)
    assert text.count("结束（提前 1 天提醒）") == 10
    assert "另有 2 条活动提醒未显示，请使用 /活动列表 查看。" in text
    assert "「活动11」" not in text


def test_migrated_job_targets_keep_delivering(data_root) -> None:
    engine, store = make_engine(data_root)
    store.save_state(
        "reminders",
        {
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
                    "targets": {
                        "umo_legacy": {
                            "status": "pending",
                            "attempts": 0,
                            "last_error": "",
                            "next_attempt_at": 0,
                            "sent_at": None,
                        },
                    },
                },
            },
        },
    )
    sender = Sender()
    stats = tick(engine, [make_activity()], {}, sender=sender)
    assert [umo for umo, _ in sender.calls] == ["umo_legacy"]
    assert stats["sent"] == 1
    assert sender.calls[0][1].startswith("活动即将结束提醒")


def test_activity_ended_before_due_is_skipped(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    config = make_config(remind_time="23:59")
    tick(
        engine, [make_activity()], {"starrail": ["umo_a"]}, config=config, sender=sender
    )
    assert sender.calls == []
    tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a"]},
        config=config,
        sender=sender,
        now=int(datetime(2026, 11, 20, 5, 0, tzinfo=TZ).timestamp()),
    )
    job = next(iter(jobs_of(store).values()))
    assert sender.calls == []
    assert job["status"] == "skipped"
    assert job["targets"]["umo_a"]["last_error"] == "activity_ended"


def test_terminal_jobs_are_pruned_after_retention(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    tick(engine, [make_activity()], {"starrail": ["umo_a"]}, sender=sender)
    assert jobs_of(store)
    tick(
        engine,
        [make_activity(end_iso="2026-12-30T03:59:59+08:00")],
        {"starrail": ["umo_a"]},
        sender=sender,
        now=NOW + 31 * 86400,
    )
    assert jobs_of(store) == {}


def test_disabled_reminders_do_nothing(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    stats = tick(
        engine,
        [make_activity()],
        {"starrail": ["umo_a"]},
        config=make_config(enabled=False),
        sender=sender,
    )
    assert stats == {"created": 0, "sent": 0, "skipped": 0, "failed": 0, "pending": 0}
    assert sender.calls == []
    assert jobs_of(store) == {}


# -- per-game split delivery ----------------------------------------------


def make_split_activities() -> list[dict]:
    """Return two due activities from different games (starrail ends first)."""
    return [
        make_activity(
            key="starrail#a1",
            game_id="starrail",
            source_id="starrail",
            raw_id="a1",
            name="星穹活动",
            end_iso="2026-11-20T03:59:59+08:00",
        ),
        make_activity(
            key="genshin#b1",
            game_id="genshin",
            source_id="genshin",
            raw_id="b1",
            name="原神活动",
            end_iso="2026-11-20T23:59:59+08:00",
        ),
    ]


def test_split_messages_send_one_message_per_game(data_root) -> None:
    engine, store = make_engine(data_root)
    sender = Sender()
    stats = tick(
        engine,
        make_split_activities(),
        {"starrail": ["umo_a"], "genshin": ["umo_a"]},
        config=make_config(per_game_messages=True),
        sender=sender,
    )
    assert stats["sent"] == 2
    assert [umo for umo, _ in sender.calls] == ["umo_a", "umo_a"]
    first, second = sender.calls[0][1], sender.calls[1][1]
    assert "【崩坏：星穹铁道】" in first
    assert "【原神】" not in first
    assert "【原神】" in second
    assert "【崩坏：星穹铁道】" not in second
    jobs = jobs_of(store)
    assert set(jobs) == {"starrail#a1#1", "genshin#b1#1"}
    for job in jobs.values():
        assert job["status"] == "sent"
        assert job["targets"]["umo_a"]["status"] == "sent"


def test_split_message_failure_is_isolated_per_game(data_root) -> None:
    engine, store = make_engine(data_root)
    calls: list[tuple[str, str]] = []

    async def sender(umo: str, text: str) -> bool:
        calls.append((umo, text))
        return "【原神】" not in text

    stats = tick(
        engine,
        make_split_activities(),
        {"starrail": ["umo_a"], "genshin": ["umo_a"]},
        config=make_config(per_game_messages=True),
        sender=sender,
    )
    assert [umo for umo, _ in calls] == ["umo_a", "umo_a"]
    assert stats["sent"] == 1
    assert stats["failed"] == 1
    jobs = jobs_of(store)
    assert jobs["starrail#a1#1"]["targets"]["umo_a"]["status"] == "sent"
    genshin_job = jobs["genshin#b1#1"]
    assert genshin_job["targets"]["umo_a"]["status"] == "failed"
    assert genshin_job["targets"]["umo_a"]["last_error"] == "platform_not_found"
    assert genshin_job["status"] == "failed"


def test_merged_message_when_split_disabled(data_root) -> None:
    engine, _store = make_engine(data_root)
    sender = Sender()
    stats = tick(
        engine,
        make_split_activities(),
        {"starrail": ["umo_a"], "genshin": ["umo_a"]},
        config=make_config(per_game_messages=False),
        sender=sender,
    )
    assert len(sender.calls) == 1
    text = sender.calls[0][1]
    assert "【崩坏：星穹铁道】" in text
    assert "【原神】" in text
    assert stats["sent"] == 2


def test_split_messages_consume_one_session_send_quota(data_root) -> None:
    engine, store = make_engine(data_root)
    subscriptions = {"starrail": ["umo_a", "umo_b"], "genshin": ["umo_a", "umo_b"]}
    config = make_config(per_game_messages=True, max_sends_per_tick=1)
    sender = Sender()
    stats = tick(
        engine,
        make_split_activities(),
        subscriptions,
        config=config,
        sender=sender,
    )
    # One session with two per-game messages still consumes one send.
    assert [umo for umo, _ in sender.calls] == ["umo_a", "umo_a"]
    assert stats["sent"] == 2
    for job in jobs_of(store).values():
        assert job["targets"]["umo_b"]["status"] == "pending"

    sender2 = Sender()
    stats2 = tick(
        engine,
        make_split_activities(),
        subscriptions,
        config=config,
        sender=sender2,
        now=NOW + 60,
    )
    assert [umo for umo, _ in sender2.calls] == ["umo_b", "umo_b"]
    assert stats2["sent"] == 2


class RecordingEngine:
    """Capture the tick config without touching the reminder state."""

    def __init__(self) -> None:
        self.config: dict = {}

    async def tick(
        self,
        *,
        now,
        activities,
        subscriptions,
        config,
        send_message,
        timezones=None,
    ) -> dict:
        self.config = config
        return {"created": 0, "sent": 0, "skipped": 0, "failed": 0, "pending": 0}


@pytest.mark.parametrize("enabled", [False, True])
def test_run_reminder_tick_forwards_per_game_messages(data_root, enabled: bool) -> None:
    service = GameActivityService(
        config={},
        data_root=data_root / "plugin_data",
        logger=LOGGER,
        clock=lambda: NOW,
    )
    service.settings = {**service.settings, "output": {"per_game_messages": enabled}}
    engine = RecordingEngine()
    service.reminder_engine = engine
    stats = asyncio.run(service.run_reminder_tick())
    assert stats["sent"] == 0
    assert engine.config["per_game_messages"] is enabled


def test_message_output_labels_cover_commands_and_reminders() -> None:
    admin = (PLUGIN_ROOT / "views" / "activity" / "admin.js").read_text(encoding="utf-8")
    zh = json.loads(
        (PLUGIN_ROOT / ".astrbot-plugin" / "i18n" / "zh-CN.json").read_text(
            encoding="utf-8",
        ),
    )["views"]["activity"]["manage"]["output"]
    en = json.loads(
        (PLUGIN_ROOT / ".astrbot-plugin" / "i18n" / "en-US.json").read_text(
            encoding="utf-8",
        ),
    )["views"]["activity"]["manage"]["output"]

    assert "指令输出" not in admin
    assert "消息输出" in admin
    assert "结束提醒" in admin
    assert "manage.output.perGame" in admin
    assert "value: { per_game_messages: toggle.checked }" in admin
    assert zh["title"] == "消息输出"
    assert en["title"] == "Message output"
    assert "提醒" in zh["hint"]
    assert "reminder" in en["hint"].lower()
    assert "提醒" in zh["perGameHint"]
    assert "reminder" in en["perGameHint"].lower()
