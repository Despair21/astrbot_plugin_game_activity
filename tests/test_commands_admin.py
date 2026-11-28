"""Behavioral tests for chat commands after admin-managed subscriptions.

Chat no longer exposes subscribe/unsubscribe; the commands only read the
subscriptions an administrator configured in the dashboard. These tests load
``main.py`` with lightweight AstrBot stubs so the real command handlers run.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from game_activity.commands import HELP_TEXT, NO_SUBSCRIPTION_TEXT
from game_activity.service import GameActivityService

LOGGER = logging.getLogger("test_commands_admin")
TZ = timezone(timedelta(hours=8))
NOW = int(datetime(2026, 11, 19, 12, 0, tzinfo=TZ).timestamp())
UMO = "aiocqhttp:PrivateMessage:10001"
TESTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = TESTS_DIR.parent
MAIN_PY = PLUGIN_ROOT / "main.py"


class FakeResult:
    """Minimal stand-in for an AstrBot message-chain result."""

    def __init__(self, kind: str, payload: str) -> None:
        self.kind = kind
        self.text = payload


class FakeEvent:
    """Message event exposing the two result factories the commands use."""

    def __init__(self, umo: str = UMO) -> None:
        self.unified_msg_origin = umo

    def plain_result(self, text: str) -> FakeResult:
        return FakeResult("plain", text)

    def image_result(self, url: str) -> FakeResult:
        return FakeResult("image", url)


def _install_astrbot_stubs() -> None:
    """Install minimal ``astrbot`` modules so ``main.py`` imports offline."""
    if "astrbot.api.event" in sys.modules:
        return
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.AstrBotConfig = dict

    event_module = types.ModuleType("astrbot.api.event")

    class AstrMessageEvent:
        pass

    class _PermissionType:
        ADMIN = "admin"

    class _Filter:
        PermissionType = _PermissionType

        def command(self, name, alias=None):
            def decorator(func):
                return func

            return decorator

        def permission_type(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

    event_module.AstrMessageEvent = AstrMessageEvent
    event_module.filter = _Filter()

    star_module = types.ModuleType("astrbot.api.star")

    class Star:
        def __init__(self, context=None) -> None:
            self.context = context

    class Context:
        pass

    star_module.Star = Star
    star_module.Context = Context

    util_module = types.ModuleType("astrbot.api.util")
    util_module.get_astrbot_data_path = lambda: str(PLUGIN_ROOT / "data")

    api.event = event_module
    api.star = star_module
    api.util = util_module
    astrbot.api = api
    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event_module,
            "astrbot.api.star": star_module,
            "astrbot.api.util": util_module,
        },
    )


def _load_plugin_module():
    """Load ``main.py`` as a submodule of a synthetic plugin package."""
    module_name = "astrbot_plugin_game_activity.main"
    if module_name in sys.modules:
        return sys.modules[module_name]
    _install_astrbot_stubs()
    package_name = "astrbot_plugin_game_activity"
    if package_name not in sys.modules:
        package = types.ModuleType(package_name)
        package.__path__ = [str(PLUGIN_ROOT)]
        package.__package__ = package_name
        sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(module_name, MAIN_PY)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def plugin_module():
    return _load_plugin_module()


def make_service(data_root) -> GameActivityService:
    """Build an offline service with a frozen clock."""
    return GameActivityService(
        config={},
        data_root=data_root / "plugin_data",
        logger=LOGGER,
        clock=lambda: NOW,
    )


def make_plugin(plugin_module, service: GameActivityService):
    """Build a plugin instance without running ``Star.__init__``."""
    plugin = object.__new__(plugin_module.GameActivityPlugin)
    plugin.service = service
    plugin.logger = LOGGER
    plugin.config = {}
    return plugin


def make_activity(
    key: str,
    game_id: str,
    *,
    status: str,
    name: str = "活动",
) -> dict:
    """Build a persisted activity whose derived status matches ``status``."""
    start = NOW - 86400
    if status == "active":
        end = NOW + 5 * 86400
    elif status == "ending_soon":
        end = NOW + 3600
    elif status == "upcoming":
        start = NOW + 2 * 86400
        end = NOW + 5 * 86400
    elif status == "ended":
        start = NOW - 3 * 86400
        end = NOW - 3600
    else:
        raise ValueError(status)
    return {
        "key": key,
        "raw_id": key.split("#", 1)[-1],
        "source_id": game_id,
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
        "status": status,
        "first_seen_at": start,
        "last_seen_at": start,
        "removed_at": None,
    }


def seed_snapshots(service: GameActivityService, activities: list[dict]) -> None:
    """Put activities into ``service.snapshots`` exactly like the sync does."""
    by_game: dict[str, list[dict]] = {}
    for activity in activities:
        by_game.setdefault(str(activity["game_id"]), []).append(activity)
    service.snapshots = {
        game_id: {"activities": items, "last_sync_at": NOW}
        for game_id, items in by_game.items()
    }


def subscribe(
    service: GameActivityService,
    game_ids: list[str],
    umo: str = UMO,
) -> None:
    """Set the DB-backed subscription rules cache directly."""
    service.subscription_rules = [
        {"umo": umo, "game_id": game_id} for game_id in game_ids
    ]


def enable_per_game_messages(service: GameActivityService) -> None:
    service.settings = {
        **service.settings,
        "output": {"per_game_messages": True},
    }


def collect(handler, *args) -> list[FakeResult]:
    """Drain one async-generator command handler."""

    async def run() -> list[FakeResult]:
        return [item async for item in handler(*args)]

    return asyncio.run(run())


def test_resolve_game_uses_service_aliases(plugin_module, data_root) -> None:
    service = make_service(data_root)
    service.aliases = {"崩铁": "starrail"}
    plugin = make_plugin(plugin_module, service)
    assert plugin._resolve_game("") is None
    assert plugin._resolve_game("原神") == "genshin"
    assert plugin._resolve_game("崩铁") == "starrail"
    with pytest.raises(ValueError):
        plugin._resolve_game("不存在的游戏")


def test_help_text_points_to_dashboard(plugin_module) -> None:
    assert "/活动订阅" not in HELP_TEXT
    assert "/活动取消订阅" not in HELP_TEXT
    assert "Dashboard「管理」" in HELP_TEXT
    source = MAIN_PY.read_text(encoding="utf-8")
    assert "activity_subscribe" not in source
    assert "activity_unsubscribe" not in source
    assert "render_subscriptions" not in source


def test_flat_today_counts_only_subscribed_games(
    plugin_module,
    data_root,
) -> None:
    service = make_service(data_root)
    seed_snapshots(
        service,
        [
            make_activity("starrail#a1", "starrail", status="active"),
            make_activity("starrail#a2", "starrail", status="active"),
            make_activity("starrail#a3", "starrail", status="ending_soon"),
            make_activity("starrail#a4", "starrail", status="ended"),
            make_activity("starrail#a5", "starrail", status="upcoming"),
            make_activity("arknights#b1", "arknights", status="active"),
            make_activity("genshin#c1", "genshin", status="active"),
        ],
    )
    subscribe(service, ["starrail", "arknights"])
    plugin = make_plugin(plugin_module, service)
    results = collect(plugin.activity_today, FakeEvent())
    assert len(results) == 1
    assert results[0].kind == "plain"
    assert results[0].text == (
        "今日活动（订阅）：\n明日方舟：1 个进行中\n崩坏：星穹铁道：3 个进行中"
    )


def test_flat_today_filters_by_alias(plugin_module, data_root) -> None:
    service = make_service(data_root)
    seed_snapshots(
        service,
        [
            make_activity("starrail#a1", "starrail", status="active"),
            make_activity("starrail#a2", "starrail", status="ending_soon"),
            make_activity("genshin#c1", "genshin", status="active"),
        ],
    )
    subscribe(service, ["starrail", "genshin"])
    service.aliases = {"崩铁": "starrail"}
    plugin = make_plugin(plugin_module, service)
    results = collect(plugin.activity_today, FakeEvent(), "崩铁")
    assert len(results) == 1
    assert results[0].text == ("今日活动（订阅）：\n崩坏：星穹铁道：2 个进行中")


def test_flat_output_requires_subscription(plugin_module, data_root) -> None:
    service = make_service(data_root)
    seed_snapshots(
        service,
        [
            make_activity("starrail#a1", "starrail", status="active"),
            make_activity("genshin#c1", "genshin", status="active"),
        ],
    )
    plugin = make_plugin(plugin_module, service)
    for handler in (plugin.activity_today, plugin.activity_list):
        results = collect(handler, FakeEvent())
        assert [item.text for item in results] == [NO_SUBSCRIPTION_TEXT]
    subscribe(service, ["starrail"])
    results = collect(plugin.activity_today, FakeEvent(), "原神")
    assert results[0].text == NO_SUBSCRIPTION_TEXT


def test_flat_list_reports_mutually_exclusive_counts(
    plugin_module,
    data_root,
) -> None:
    service = make_service(data_root)
    seed_snapshots(
        service,
        [
            make_activity("starrail#a1", "starrail", status="active"),
            make_activity("starrail#a2", "starrail", status="active"),
            make_activity("starrail#a3", "starrail", status="ending_soon"),
            make_activity("starrail#a4", "starrail", status="ended"),
            make_activity("starrail#a5", "starrail", status="upcoming"),
        ],
    )
    subscribe(service, ["starrail", "arknights"])
    plugin = make_plugin(plugin_module, service)
    results = collect(plugin.activity_list, FakeEvent())
    assert len(results) == 1
    assert results[0].text == (
        "活动列表（订阅）：\n"
        "明日方舟：进行中 0 · 即将结束 0 · 已结束 0\n"
        "崩坏：星穹铁道：进行中 2 · 即将结束 1 · 已结束 1"
    )


def test_split_output_sends_one_detail_message_per_game(
    plugin_module,
    data_root,
) -> None:
    service = make_service(data_root)
    seed_snapshots(
        service,
        [
            make_activity("genshin#c1", "genshin", status="active", name="风花节"),
            make_activity(
                "starrail#a1",
                "starrail",
                status="ending_soon",
                name="模拟宇宙",
            ),
        ],
    )
    subscribe(service, ["starrail", "genshin"])
    enable_per_game_messages(service)
    plugin = make_plugin(plugin_module, service)
    results = collect(plugin.activity_list, FakeEvent())
    assert len(results) == 2
    assert results[0].text.startswith("活动列表：")
    assert "【原神】" in results[0].text
    assert "【崩坏：星穹铁道】" not in results[0].text
    assert results[1].text.startswith("活动列表：")
    assert "【崩坏：星穹铁道】" in results[1].text
    assert "【原神】" not in results[1].text


def test_split_today_and_single_game_filter(plugin_module, data_root) -> None:
    service = make_service(data_root)
    seed_snapshots(
        service,
        [
            make_activity("genshin#c1", "genshin", status="active"),
            make_activity("starrail#a1", "starrail", status="active"),
        ],
    )
    subscribe(service, ["starrail", "genshin"])
    enable_per_game_messages(service)
    plugin = make_plugin(plugin_module, service)
    results = collect(plugin.activity_today, FakeEvent())
    assert len(results) == 2
    assert all(item.text.startswith("今日活动：") for item in results)
    single = collect(plugin.activity_today, FakeEvent(), "原神")
    assert len(single) == 1
    assert "【原神】" in single[0].text
    assert "【崩坏：星穹铁道】" not in single[0].text


def test_split_output_requires_subscription(plugin_module, data_root) -> None:
    service = make_service(data_root)
    enable_per_game_messages(service)
    plugin = make_plugin(plugin_module, service)
    for handler in (plugin.activity_today, plugin.activity_list):
        results = collect(handler, FakeEvent())
        assert [item.text for item in results] == [NO_SUBSCRIPTION_TEXT]


def test_sync_command_uses_resolved_alias(plugin_module, data_root) -> None:
    service = make_service(data_root)
    service.aliases = {"崩铁": "starrail"}
    calls: list[str | None] = []

    async def fake_sync(game=None):
        calls.append(game)
        return (True, 0)

    service.start_manual_sync = fake_sync
    plugin = make_plugin(plugin_module, service)
    results = collect(plugin.activity_sync, FakeEvent(), "崩铁")
    assert calls == ["starrail"]
    assert results[0].kind == "plain"
    assert results[0].text.startswith("已触发同步")


def test_unknown_game_argument_reports_hint(plugin_module, data_root) -> None:
    service = make_service(data_root)
    subscribe(service, ["starrail"])
    plugin = make_plugin(plugin_module, service)
    for handler in (plugin.activity_today, plugin.activity_list):
        results = collect(handler, FakeEvent(), "不存在的游戏")
        assert results[0].text.startswith("未知游戏")
