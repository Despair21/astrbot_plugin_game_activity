"""Tests for Web API validation, error markers and command rendering."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from game_activity import webapi
from game_activity.commands import (
    HELP_TEXT,
    render_detail,
    render_list,
    render_status,
    render_subscription_change,
    render_subscriptions,
    resolve_game,
)
from game_activity.webapi import parse_game, parse_limit

PLUGIN = "astrbot_plugin_game_activity"


class FakeQuery:
    def __init__(self, data: dict) -> None:
        self._data = data

    def get(self, key: str, default=None):
        return self._data.get(key, default)


class FakeRequest:
    def __init__(
        self,
        *,
        username: str | None = "tester",
        query: dict | None = None,
        body=None,
    ) -> None:
        self.username = username
        self.query = FakeQuery(query or {})
        self._body = body

    async def json(self, default=None):
        if self._body is None:
            return default
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeResponse:
    def __init__(self, payload: dict, status_code: int) -> None:
        self.body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.status_code = status_code


class FakeLogger:
    def exception(self, *args, **kwargs) -> None:
        return None


class FakeContext:
    def __init__(self) -> None:
        self.routes: list[tuple] = []

    def register_web_api(self, route, handler, methods, desc) -> None:
        self.routes.append((route, handler, methods, desc))


class FakeService:
    def __init__(self) -> None:
        self.sources = [SimpleNamespace(game_id="starrail")]
        self.sync_result: tuple[bool, int] = (True, 0)
        self.admin_error: Exception | None = None
        self.remove_result = True
        self.delete_alias_result = True
        self.update_alias_row: dict | None = {
            "id": 3,
            "game_id": "starrail",
            "alias": "星铁",
            "created_at": 1,
        }
        self.clear_count = 2
        self.calls: list[tuple] = []
        self.saved_sections: list[tuple[str, object]] = []
        self.reminder_test_error: Exception | None = None
        self.reminder_test_result: dict = {
            "umo": "aiocqhttp:GroupMessage:7",
            "sent": 2,
            "games": ["genshin", "starrail"],
            "per_game": True,
        }

    def health_dto(self) -> dict:
        return {"schema_version": 1, "status": "ok"}

    def overview_dto(self) -> dict:
        return {"schema_version": 1, "counts": {}}

    def games_dto(self) -> list:
        return [{"game_id": "starrail"}]

    def sources_dto(self) -> list:
        return [{"source_id": "starrail"}]

    def activities_dto(self, **kwargs) -> tuple[int, list]:
        return 1, [{"key": "starrail#a1"}]

    def reminders_dto(self, limit: int) -> dict:
        return {"schema_version": 1, "jobs": [], "subscriptions": {"count": 0}}

    async def start_manual_sync(self, game):
        return self.sync_result

    # -- admin service API -------------------------------------------------

    def _raise_admin_error(self) -> None:
        if self.admin_error is not None:
            raise self.admin_error

    def admin_bootstrap(self) -> dict:
        self._raise_admin_error()
        return {
            "schema_version": 1,
            "sessions": [
                {
                    "umo": "aiocqhttp:GroupMessage:1",
                    "rules": [
                        {
                            "id": 1,
                            "game_id": "starrail",
                            "game_name": "崩坏：星穹铁道",
                            "created_at": 1700000000,
                        },
                    ],
                },
            ],
            "aliases": [
                {"id": 1, "game_id": "starrail", "alias": "星铁", "created_at": 1}
            ],
            "games": [
                {
                    "game_id": "starrail",
                    "name": "崩坏：星穹铁道",
                    "source_count": 1,
                    "enabled_source_count": 1,
                },
            ],
            "settings": {
                "schema_version": 1,
                "version": 1,
                "sources": [{"game": "starrail"}],
                "reminder": {
                    "enabled": True,
                    "remind_days_before": "3,1",
                    "remind_time": "10:00",
                    "max_grace_hours": 48,
                    "max_sends_per_tick": 5,
                },
                "output": {"per_game_messages": False},
                "games": [],
                "source_warnings": [],
            },
        }

    def add_subscriptions(self, umo: str, game_ids) -> list:
        self._raise_admin_error()
        self.calls.append(("add_subscriptions", umo, list(game_ids)))
        return [
            {"id": index, "umo": umo, "game_id": game}
            for index, game in enumerate(game_ids, 1)
        ]

    def remove_subscription(self, subscription_id: int) -> bool:
        self._raise_admin_error()
        self.calls.append(("remove_subscription", subscription_id))
        return self.remove_result

    def clear_session(self, umo: str) -> int:
        self._raise_admin_error()
        self.calls.append(("clear_session", umo))
        return self.clear_count

    def add_aliases(self, game_id: str, aliases) -> list:
        self._raise_admin_error()
        self.calls.append(("add_aliases", game_id, list(aliases)))
        return [
            {"id": index, "game_id": game_id, "alias": alias}
            for index, alias in enumerate(aliases, 1)
        ]

    def update_alias(self, alias_id: int, alias: str) -> dict | None:
        self._raise_admin_error()
        self.calls.append(("update_alias", alias_id, alias))
        return self.update_alias_row

    def delete_alias(self, alias_id: int) -> bool:
        self._raise_admin_error()
        self.calls.append(("delete_alias", alias_id))
        return self.delete_alias_result

    async def save_settings_section(self, section: str, value) -> dict:
        self._raise_admin_error()
        self.saved_sections.append((section, value))
        payload = self.admin_bootstrap()
        return payload["settings"]

    async def send_test_reminder(self, umo: str) -> dict:
        if self.reminder_test_error is not None:
            raise self.reminder_test_error
        self.calls.append(("send_test_reminder", umo))
        return dict(self.reminder_test_result, umo=umo)


def fake_json_response(data=None, *, status_code: int = 200, headers=None):
    return FakeResponse(data if isinstance(data, dict) else {}, status_code)


def fake_error_response(message, *, status_code=400, data=None, headers=None):
    return FakeResponse(
        {"status": "error", "message": message, "data": data},
        status_code,
    )


WEB = (FakeLogger(), fake_error_response, fake_json_response, FakeRequest())


def make_api(service=None) -> tuple[FakeContext, FakeService]:
    service = service or FakeService()
    context = FakeContext()
    webapi.register_web_apis(context, PLUGIN, service, web=WEB)
    return context, service


def call(context: FakeContext, suffix: str):
    route, handler, _methods, _desc = next(
        entry for entry in context.routes if entry[0] == f"/{PLUGIN}/{suffix}"
    )
    return asyncio.run(handler())


def body_of(response: FakeResponse) -> dict:
    return json.loads(response.body)


def use_request(**kwargs) -> None:
    webapi.request = FakeRequest(**kwargs)


ADMIN_SUFFIXES = (
    "admin/bootstrap",
    "admin/subscriptions",
    "admin/subscriptions/remove",
    "admin/subscriptions/clear",
    "admin/aliases",
    "admin/aliases/update",
    "admin/aliases/delete",
    "admin/settings",
    "admin/reminders/test",
)
PUBLIC_SUFFIXES = (
    "health",
    "overview",
    "games",
    "activities",
    "sources",
    "sync",
    "reminders",
)


def test_registers_prefixed_routes() -> None:
    context, _service = make_api()
    routes = {entry[0] for entry in context.routes}
    assert len(context.routes) == 16
    assert {f"/{PLUGIN}/{suffix}" for suffix in PUBLIC_SUFFIXES} <= routes
    assert {f"/{PLUGIN}/{suffix}" for suffix in ADMIN_SUFFIXES} <= routes
    methods = {entry[0].rsplit("/", 1)[-1]: entry[2] for entry in context.routes}
    assert methods["sync"] == ["POST"]
    assert methods["overview"] == ["GET"]
    admin_methods = {entry[0]: entry[2] for entry in context.routes}
    assert admin_methods[f"/{PLUGIN}/admin/bootstrap"] == ["GET"]
    for suffix in ADMIN_SUFFIXES[1:]:
        assert admin_methods[f"/{PLUGIN}/{suffix}"] == ["POST"]


def test_unauthorized_returns_401() -> None:
    context, _service = make_api()
    use_request(username=None)
    response = call(context, "overview")
    assert response.status_code == 401
    assert body_of(response)["message"].startswith("unauthorized:")


def test_overview_success() -> None:
    context, _service = make_api()
    use_request()
    response = call(context, "overview")
    assert response.status_code == 200
    assert body_of(response)["schema_version"] == 1


def test_activities_invalid_limit_and_status() -> None:
    context, _service = make_api()
    use_request(query={"limit": "abc"})
    response = call(context, "activities")
    assert response.status_code == 400
    assert body_of(response)["message"].startswith("invalid_parameter:")

    use_request(query={"status": "nope"})
    response = call(context, "activities")
    assert response.status_code == 400


def test_activities_unknown_game_returns_404() -> None:
    context, _service = make_api()
    use_request(query={"game": "nope"})
    response = call(context, "activities")
    assert response.status_code == 404
    assert body_of(response)["message"].startswith("unknown_game:")


def test_activities_success_returns_schema_version() -> None:
    context, _service = make_api()
    use_request(query={"game": "starrail", "limit": "10"})
    response = call(context, "activities")
    payload = body_of(response)
    assert response.status_code == 200
    assert payload["schema_version"] == 1
    assert payload["total"] == 1


def test_sync_conflict_rate_limit_and_success() -> None:
    context, service = make_api()
    use_request(body={"game": "starrail"})

    service.sync_result = (False, 0)
    response = call(context, "sync")
    assert response.status_code == 409
    assert body_of(response)["message"].startswith("sync_already_running:")

    service.sync_result = (False, 15)
    response = call(context, "sync")
    payload = body_of(response)
    assert response.status_code == 429
    assert payload["message"].startswith("sync_rate_limited:")
    assert payload["data"]["retry_after_seconds"] == 15

    service.sync_result = (True, 0)
    response = call(context, "sync")
    payload = body_of(response)
    assert response.status_code == 200
    assert payload["started"] is True
    assert payload["requested_at"].endswith("+00:00")


def test_sync_invalid_body() -> None:
    context, _service = make_api()
    use_request(body=["not", "dict"])
    response = call(context, "sync")
    assert response.status_code == 400


def test_reminders_invalid_limit() -> None:
    context, _service = make_api()
    use_request(query={"limit": "x"})
    response = call(context, "reminders")
    assert response.status_code == 400


def test_parse_helpers() -> None:
    assert parse_limit(None, 50, 1, 200) == 50
    assert parse_limit("0", 50, 1, 200) == 1
    assert parse_limit("999", 50, 1, 200) == 200
    assert parse_limit("x", 50, 1, 200) is None
    assert parse_game("") is None
    assert parse_game("starrail") == "starrail"
    with pytest.raises(ValueError):
        parse_game("Bad Game")


def test_resolve_game_by_id_and_name() -> None:
    known = {"starrail", "genshin"}
    assert resolve_game("starrail", known) == "starrail"
    assert resolve_game("崩坏：星穹铁道", known) == "starrail"
    assert resolve_game("", known) is None
    with pytest.raises(ValueError):
        resolve_game("原神", {"starrail"})


def test_render_list_groups_and_truncates() -> None:
    activities = [
        {
            "key": "starrail#a1",
            "game_id": "starrail",
            "name": "活动一",
            "status": "active",
            "end_epoch": 10,
            "end_iso": "2026-11-20T03:59:59+08:00",
        },
        {
            "key": "genshin#a2",
            "game_id": "genshin",
            "name": "活动二",
            "status": "active",
            "end_epoch": 20,
            "end_iso": "2026-11-21T03:59:59+08:00",
        },
        {
            "key": "starrail#a3",
            "game_id": "starrail",
            "name": "活动三",
            "status": "upcoming",
            "end_epoch": 30,
            "end_iso": "2026-11-22T03:59:59+08:00",
        },
        {
            "key": "starrail#a4",
            "game_id": "starrail",
            "name": "已下架",
            "status": "removed",
            "end_epoch": 5,
            "end_iso": "",
        },
    ]
    text = render_list(activities)
    assert "活动一" in text and "活动二" in text and "活动三" in text
    assert "已下架" not in text
    assert text.count("【崩坏：星穹铁道】") == 1
    assert text.count("【原神】") == 1
    assert text.index("【崩坏：星穹铁道】") < text.index("【原神】")
    assert render_list([]).startswith("暂无活动数据")


def test_render_detail_and_status() -> None:
    detail = render_detail(
        {
            "key": "starrail#a1",
            "game_id": "starrail",
            "name": "活动",
            "status": "ending_soon",
            "start_iso": "2026-11-01T10:00:00+08:00",
            "end_iso": "2026-11-20T03:59:59+08:00",
            "source_id": "starrail",
            "description": "说明",
            "merged_sources": ["starrail#a1", "starrail#a2"],
        },
    )
    assert detail is not None
    assert "即将结束" in detail
    assert "合并来源数：2" in detail
    assert render_detail(None) is None

    status_text = render_status(
        {
            "sync_status": "idle",
            "last_sync_at": 0,
            "source_health": {"ok": 1, "stale": 0, "error": 0, "disabled": 0},
        },
        [
            {
                "source_id": "starrail",
                "status": "error",
                "consecutive_failures": 3,
                "last_error": "boom",
            },
        ],
    )
    assert "同步状态：空闲" in status_text
    assert "连续失败 3 次" in status_text


def test_render_subscriptions_and_changes() -> None:
    assert "尚未订阅" in render_subscriptions({}, "umo_a")
    text = render_subscriptions({"starrail": ["umo_a"]}, "umo_a")
    assert "崩坏：星穹铁道" in text
    assert render_subscription_change("starrail", True).startswith("已订阅")
    assert render_subscription_change("starrail", False).startswith("已取消订阅")
    assert "/活动列表 <游戏>" in HELP_TEXT


# -- admin management API --------------------------------------------------


def _admin_body(response: FakeResponse) -> dict:
    return body_of(response)


def test_admin_routes_require_username() -> None:
    context, service = make_api()
    for suffix in ADMIN_SUFFIXES:
        use_request(username=None)
        response = call(context, suffix)
        assert response.status_code == 401, suffix
        payload = _admin_body(response)
        assert payload["message"].startswith("unauthorized:")
        assert payload["data"]["schema_version"] == 1
    assert service.calls == []


def test_admin_bootstrap_shape() -> None:
    context, _service = make_api()
    use_request()
    response = call(context, "admin/bootstrap")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["schema_version"] == 1
    assert payload["sessions"][0]["umo"] == "aiocqhttp:GroupMessage:1"
    assert payload["sessions"][0]["rules"][0]["game_id"] == "starrail"
    assert payload["aliases"][0]["alias"] == "星铁"
    assert payload["games"][0]["game_id"] == "starrail"
    assert payload["settings"]["output"] == {"per_game_messages": False}
    assert payload["settings"]["reminder"]["remind_time"] == "10:00"


def test_admin_add_subscriptions_success() -> None:
    context, service = make_api()
    use_request(
        body={"umo": "aiocqhttp:GroupMessage:7", "game_ids": ["starrail", "genshin"]}
    )
    response = call(context, "admin/subscriptions")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["schema_version"] == 1
    assert [row["game_id"] for row in payload["subscriptions"]] == [
        "starrail",
        "genshin",
    ]
    assert service.calls[-1] == (
        "add_subscriptions",
        "aiocqhttp:GroupMessage:7",
        ["starrail", "genshin"],
    )
    # Adding the same games again is idempotent and stays a success response.
    response = call(context, "admin/subscriptions")
    assert response.status_code == 200


def test_admin_add_subscriptions_validation() -> None:
    context, _service = make_api()
    bodies = [
        {},
        {"umo": "", "game_ids": ["starrail"]},
        {"umo": "bad umo", "game_ids": ["starrail"]},
        {"umo": "only:two", "game_ids": ["starrail"]},
        {"umo": "a:b:c"},
        {"umo": "a:b:c", "game_ids": []},
        {"umo": "a:b:c", "game_ids": "starrail"},
        {"umo": "a:b:c", "game_ids": [1]},
        {"umo": "a:b:c", "game_ids": ["bad game"]},
        ["not", "a", "dict"],
    ]
    for body in bodies:
        use_request(body=body)
        response = call(context, "admin/subscriptions")
        assert response.status_code == 400, body
        assert _admin_body(response)["message"].startswith("invalid_parameter:")
        assert _admin_body(response)["data"]["schema_version"] == 1


def test_admin_add_subscriptions_service_errors() -> None:
    context, service = make_api()
    use_request(body={"umo": "a:b:c", "game_ids": ["starrail"]})
    for marker in ("invalid_umo", "unknown_game:genshin"):
        service.admin_error = ValueError(marker)
        response = call(context, "admin/subscriptions")
        assert response.status_code == 400
        assert _admin_body(response)["message"].startswith(marker.split(":")[0] + ":")
    service.admin_error = RuntimeError("secret db path")
    response = call(context, "admin/subscriptions")
    assert response.status_code == 500
    payload = _admin_body(response)
    assert payload["message"] == "internal_error: RuntimeError"
    assert "secret" not in response.body.decode("utf-8")


def test_admin_remove_subscription() -> None:
    context, service = make_api()
    use_request(body={"id": 5})
    response = call(context, "admin/subscriptions/remove")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["removed"] is True
    assert payload["id"] == 5
    assert payload["schema_version"] == 1
    service.remove_result = False
    response = call(context, "admin/subscriptions/remove")
    assert response.status_code == 404
    assert _admin_body(response)["message"].startswith("not_found:")
    for body in ({}, {"id": 0}, {"id": "5"}, {"id": True}):
        use_request(body=body)
        response = call(context, "admin/subscriptions/remove")
        assert response.status_code == 400, body


def test_admin_clear_session() -> None:
    context, service = make_api()
    use_request(body={"umo": "aiocqhttp:GroupMessage:7"})
    response = call(context, "admin/subscriptions/clear")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["removed"] == 2
    assert payload["umo"] == "aiocqhttp:GroupMessage:7"
    assert service.calls[-1] == ("clear_session", "aiocqhttp:GroupMessage:7")
    use_request(body={})
    assert call(context, "admin/subscriptions/clear").status_code == 400
    service.admin_error = ValueError("invalid_umo")
    use_request(body={"umo": "a:b:c"})
    response = call(context, "admin/subscriptions/clear")
    assert response.status_code == 400
    assert _admin_body(response)["message"].startswith("invalid_umo:")


def test_admin_add_aliases_success_and_batch() -> None:
    context, service = make_api()
    use_request(body={"game_id": "starrail", "aliases": ["星铁", "崩铁"]})
    response = call(context, "admin/aliases")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert [row["alias"] for row in payload["aliases"]] == ["星铁", "崩铁"]
    assert payload["game_id"] == "starrail"
    assert service.calls[-1] == ("add_aliases", "starrail", ["星铁", "崩铁"])


def test_admin_alias_errors_are_mapped() -> None:
    context, service = make_api()
    use_request(body={"game_id": "starrail", "aliases": ["星铁"]})
    conflicts = ("duplicate_alias:星铁", "alias_reserved:原神")
    for marker in conflicts:
        service.admin_error = ValueError(marker)
        response = call(context, "admin/aliases")
        assert response.status_code == 409
        assert _admin_body(response)["message"].startswith(marker.split(":")[0] + ":")
    service.admin_error = ValueError("unknown_game:nope")
    response = call(context, "admin/aliases")
    assert response.status_code == 400
    assert _admin_body(response)["message"].startswith("unknown_game:")
    service.admin_error = ValueError("invalid_alias")
    response = call(context, "admin/aliases")
    assert response.status_code == 400
    assert _admin_body(response)["message"].startswith("invalid_alias:")


def test_admin_alias_body_validation() -> None:
    context, _service = make_api()
    bodies = [
        {},
        {"game_id": "bad game", "aliases": ["x"]},
        {"game_id": "starrail", "aliases": []},
        {"game_id": "starrail", "aliases": "x"},
        {"game_id": "starrail", "aliases": [""]},
        {"game_id": "starrail", "aliases": ["x" * 33]},
        {"game_id": "starrail", "aliases": [1]},
    ]
    for body in bodies:
        use_request(body=body)
        response = call(context, "admin/aliases")
        assert response.status_code == 400, body
        assert _admin_body(response)["message"].startswith("invalid_parameter:")


def test_admin_update_alias() -> None:
    context, service = make_api()
    use_request(body={"id": 3, "alias": "星铁"})
    response = call(context, "admin/aliases/update")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["alias"]["id"] == 3
    assert service.calls[-1] == ("update_alias", 3, "星铁")
    service.update_alias_row = None
    response = call(context, "admin/aliases/update")
    assert response.status_code == 404
    assert _admin_body(response)["message"].startswith("not_found:")
    service.admin_error = ValueError("duplicate_alias:星铁")
    response = call(context, "admin/aliases/update")
    assert response.status_code == 409
    for body in ({"id": 3}, {"id": 0, "alias": "x"}, {"id": 3, "alias": ""}):
        use_request(body=body)
        assert call(context, "admin/aliases/update").status_code == 400, body


def test_admin_delete_alias() -> None:
    context, service = make_api()
    use_request(body={"id": 4})
    response = call(context, "admin/aliases/delete")
    assert response.status_code == 200
    assert _admin_body(response)["removed"] is True
    service.delete_alias_result = False
    response = call(context, "admin/aliases/delete")
    assert response.status_code == 404
    assert _admin_body(response)["message"].startswith("not_found:")
    use_request(body={"id": -1})
    assert call(context, "admin/aliases/delete").status_code == 400


def test_admin_save_settings_sections() -> None:
    context, service = make_api()
    use_request(body={"section": "output", "value": {"per_game_messages": True}})
    response = call(context, "admin/settings")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["section"] == "output"
    assert payload["schema_version"] == 1
    assert payload["settings"]["schema_version"] == 1
    assert service.saved_sections[-1] == ("output", {"per_game_messages": True})

    use_request(
        body={
            "section": "reminder",
            "value": {"enabled": False, "remind_time": "09:30"},
        }
    )
    response = call(context, "admin/settings")
    assert response.status_code == 200
    assert service.saved_sections[-1][0] == "reminder"

    use_request(body={"section": "sources", "value": [{"game": "starrail"}]})
    response = call(context, "admin/settings")
    assert response.status_code == 200
    assert service.saved_sections[-1][0] == "sources"


def test_admin_settings_validation_and_mapping() -> None:
    context, service = make_api()
    bodies = [
        {},
        {"section": 1, "value": {}},
        {"section": "reminder"},
        {"section": "reminder", "value": ["not", "dict"]},
        {"section": "output", "value": "x"},
        {"section": "sources", "value": {}},
    ]
    for body in bodies:
        use_request(body=body)
        response = call(context, "admin/settings")
        assert response.status_code == 400, body
    markers = {
        "settings_section_invalid:nope": 400,
        "settings_invalid:reminder": 400,
        "source_invalid:bad_url": 400,
    }
    for marker, status in markers.items():
        service.admin_error = ValueError(marker)
        use_request(body={"section": "sources", "value": []})
        response = call(context, "admin/settings")
        assert response.status_code == status
        assert _admin_body(response)["message"].startswith(marker.split(":")[0] + ":")


def test_admin_malformed_json_body() -> None:
    context, _service = make_api()
    use_request(body=ValueError("bad json"))
    response = call(context, "admin/subscriptions")
    assert response.status_code == 400
    assert _admin_body(response)["message"].startswith("invalid_parameter:")


def test_admin_success_payloads_always_carry_schema_version() -> None:
    context, _service = make_api()
    cases = [
        ("admin/bootstrap", None),
        ("admin/subscriptions", {"umo": "a:b:c", "game_ids": ["starrail"]}),
        ("admin/subscriptions/remove", {"id": 1}),
        ("admin/subscriptions/clear", {"umo": "a:b:c"}),
        ("admin/aliases", {"game_id": "starrail", "aliases": ["x"]}),
        ("admin/aliases/update", {"id": 1, "alias": "y"}),
        ("admin/aliases/delete", {"id": 1}),
        (
            "admin/settings",
            {"section": "output", "value": {"per_game_messages": False}},
        ),
        ("admin/reminders/test", {"umo": "a:b:c"}),
    ]
    for suffix, body in cases:
        use_request(body=body)
        response = call(context, suffix)
        assert response.status_code == 200, suffix
        assert _admin_body(response)["schema_version"] == 1, suffix


# -- reminder test API -----------------------------------------------------


def test_admin_reminder_test_success() -> None:
    context, service = make_api()
    use_request(body={"umo": "aiocqhttp:GroupMessage:7"})
    response = call(context, "admin/reminders/test")
    assert response.status_code == 200
    payload = _admin_body(response)
    assert payload["schema_version"] == 1
    assert payload["umo"] == "aiocqhttp:GroupMessage:7"
    assert payload["sent"] == 2
    assert payload["games"] == ["genshin", "starrail"]
    assert payload["per_game"] is True
    assert service.calls[-1] == (
        "send_test_reminder",
        "aiocqhttp:GroupMessage:7",
    )


def test_admin_reminder_test_markers_and_status_codes() -> None:
    context, service = make_api()
    use_request(body={"umo": "a:b:c"})
    cases = {
        "reminder_test_disabled": 403,
        "no_subscriptions": 400,
        "no_activities": 400,
        "platform_not_found": 400,
        "test_send_failed:RuntimeError": 400,
    }
    for marker, status in cases.items():
        service.reminder_test_error = ValueError(marker)
        response = call(context, "admin/reminders/test")
        assert response.status_code == status, marker
        payload = _admin_body(response)
        assert payload["message"].startswith(marker.split(":")[0] + ":"), marker
        assert payload["data"]["schema_version"] == 1


def test_admin_reminder_test_rate_limited() -> None:
    context, service = make_api()
    use_request(body={"umo": "a:b:c"})
    service.reminder_test_error = ValueError("test_rate_limited:3")
    response = call(context, "admin/reminders/test")
    payload = _admin_body(response)
    assert response.status_code == 429
    assert payload["message"].startswith("test_rate_limited:")
    assert payload["message"].endswith(": 3")
    assert payload["data"]["retry_after_seconds"] == 3
    assert payload["data"]["schema_version"] == 1


def test_admin_reminder_test_body_validation() -> None:
    context, _service = make_api()
    bodies = [
        {},
        {"umo": ""},
        {"umo": "only:two"},
        {"umo": "bad umo"},
        {"umo": 1},
        ["not", "a", "dict"],
    ]
    for body in bodies:
        use_request(body=body)
        response = call(context, "admin/reminders/test")
        assert response.status_code == 400, body
    use_request(body={"umo": "bad"})
    response = call(context, "admin/reminders/test")
    assert response.status_code == 400
    assert _admin_body(response)["message"].startswith("invalid_umo:")


def test_admin_reminder_test_internal_error_is_masked() -> None:
    context, service = make_api()
    use_request(body={"umo": "a:b:c"})
    service.reminder_test_error = RuntimeError("secret db path")
    response = call(context, "admin/reminders/test")
    assert response.status_code == 500
    payload = _admin_body(response)
    assert payload["message"] == "internal_error: RuntimeError"
    assert "secret" not in response.body.decode("utf-8")
