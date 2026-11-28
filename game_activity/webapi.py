"""Dashboard Web API registration and input validation."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from .models import GAME_ID_PATTERN, SCHEMA_VERSION, STATUSES

_GAME_ID_RE = re.compile(GAME_ID_PATTERN)

# Injected by ``register_web_apis`` so this module stays importable (and unit
# testable) without booting the whole AstrBot core.
logger: Any = None
request: Any = None
json_response: Any = None
error_response: Any = None


def _error(marker: str, message: str, status_code: int, **extra: Any):
    data = {"schema_version": SCHEMA_VERSION}
    data.update(extra)
    return error_response(f"{marker}: {message}", status_code=status_code, data=data)


def _unauthorized():
    return _error("unauthorized", "未登录或会话已失效", 401)


def _internal_error(exc: Exception):
    if logger is not None:
        logger.exception("Game activity Web API failed")
    return _error("internal_error", type(exc).__name__, 500)


def _ok(payload: Any = None):
    """Build one successful JSON response with a normalized ``schema_version``.

    Args:
        payload: Mapping merged into the response body. A ``schema_version``
            supplied by the caller is replaced with the current one.

    Returns:
        A framework JSON response carrying ``schema_version``.
    """
    data: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key != "schema_version":
                data[key] = value
    return json_response(data)


def _not_found(detail: str):
    """Build one 404 response for a missing admin record."""
    return _error("not_found", detail, 404)


_ADMIN_BODY_MAX_KEYS = 16
_ALIAS_ITEMS_MAX = 40
_ALIAS_TEXT_MAX = 32
_GAME_ITEMS_MAX = 20
_SOURCE_ITEMS_MAX = 64
_TEXT_MAX = 256
_UMO_MAX = 255
_SECTION_MAX = 32
_VALUE_KEYS_MAX = 24

# Markers raised by the service layer that the client maps to localized text.
_ADMIN_VALUE_MARKERS = frozenset(
    {
        "alias_reserved",
        "duplicate_alias",
        "invalid_alias",
        "invalid_parameter",
        "invalid_umo",
        "settings_invalid",
        "settings_section_invalid",
        "source_invalid",
        "unknown_game",
    },
)
_ADMIN_CONFLICT_MARKERS = frozenset({"alias_reserved", "duplicate_alias"})
# Reminder-test markers that map to a plain 400 response.
_REMINDER_TEST_VALUE_MARKERS = frozenset(
    {
        "no_activities",
        "no_subscriptions",
        "platform_not_found",
        "test_send_failed",
    },
)


def _admin_value_error(exc: ValueError):
    """Map a service ``ValueError`` marker to a 400/409 response.

    Args:
        exc: Exception raised by the service layer. Its message is one of the
            documented markers such as ``duplicate_alias:<alias>``.

    Returns:
        A framework error response that maps conflicts to 409 and all other
        validation markers to 400 without exposing stack traces.
    """
    raw = str(exc).strip()
    base, _, detail = raw.partition(":")
    base = base.strip()
    detail = detail.strip()
    if base not in _ADMIN_VALUE_MARKERS:
        return _error("invalid_parameter", "invalid", 400)
    status = 409 if base in _ADMIN_CONFLICT_MARKERS else 400
    return _error(base, detail or "invalid", status)


def _invalid_parameter(field: str) -> ValueError:
    """Raise a marker for one malformed request field."""
    return ValueError(f"invalid_parameter:{field}")


def _reminder_test_error(exc: ValueError):
    """Map a reminder-test service marker to its HTTP error response.

    Args:
        exc: Exception raised by ``GameActivityService.send_test_reminder``.

    Returns:
        A framework error response: ``reminder_test_disabled`` becomes 403,
        ``test_rate_limited`` becomes 429 with the remaining seconds,
        ``no_subscriptions``/``no_activities``/``invalid_umo``/
        ``platform_not_found``/``test_send_failed`` become 400, and any other
        marker falls back to the generic admin mapping.
    """
    raw = str(exc).strip()
    base, _, detail = raw.partition(":")
    base = base.strip()
    detail = detail.strip()
    if base == "reminder_test_disabled":
        return _error(base, detail or "disabled", 403)
    if base == "test_rate_limited":
        try:
            retry_after = max(1, int(detail))
        except ValueError:
            retry_after = 1
        return _error(base, str(retry_after), 429, retry_after_seconds=retry_after)
    if base == "invalid_parameter" and detail == "umo":
        return _error("invalid_umo", "umo", 400)
    if base in _REMINDER_TEST_VALUE_MARKERS:
        return _error(base, detail or "invalid", 400)
    return _admin_value_error(exc)


def _body_object(body: Any) -> dict[str, Any]:
    """Validate that a request body is a small JSON object.

    Args:
        body: Parsed request body.

    Returns:
        The same object when it is a mapping with a bounded key count.

    Raises:
        ValueError: With ``invalid_parameter:body``.
    """
    if not isinstance(body, dict) or len(body) > _ADMIN_BODY_MAX_KEYS:
        raise _invalid_parameter("body")
    return body


def _require_text(
    body: dict[str, Any],
    field: str,
    *,
    max_length: int = _TEXT_MAX,
) -> str:
    """Validate one non-empty string field.

    Args:
        body: Request body mapping.
        field: Field name used in the error marker.
        max_length: Maximum accepted character count.

    Returns:
        The stripped string value.

    Raises:
        ValueError: With ``invalid_parameter:<field>``.
    """
    value = body.get(field)
    if not isinstance(value, str):
        raise _invalid_parameter(field)
    text = value.strip()
    if not text or len(text) > max_length:
        raise _invalid_parameter(field)
    return text


def _require_id(body: dict[str, Any], field: str = "id") -> int:
    """Validate one positive integer identifier.

    Args:
        body: Request body mapping.
        field: Field name used in the error marker.

    Returns:
        The identifier as an integer.

    Raises:
        ValueError: With ``invalid_parameter:<field>``.
    """
    value = body.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _invalid_parameter(field)
    return value


def _require_game_id(body: dict[str, Any], field: str = "game_id") -> str:
    """Validate one game id field against the canonical pattern."""
    text = _require_text(body, field, max_length=64)
    if not _GAME_ID_RE.match(text):
        raise _invalid_parameter(field)
    return text


def _require_umo(body: dict[str, Any]) -> str:
    """Validate one ``platform:type:session`` UMO field.

    Returns:
        The stripped UMO.

    Raises:
        ValueError: With ``invalid_parameter:umo`` when it is not three
            non-empty colon separated segments without whitespace.
    """
    text = _require_text(body, "umo", max_length=_UMO_MAX)
    parts = text.split(":")
    if len(parts) != 3 or not all(parts) or any(char.isspace() for char in text):
        raise _invalid_parameter("umo")
    return text


def _require_game_ids(body: dict[str, Any]) -> list[str]:
    """Validate the subscription ``game_ids`` list.

    Returns:
        Deduplicated game ids in request order.

    Raises:
        ValueError: With ``invalid_parameter:game_ids``.
    """
    value = body.get("game_ids")
    if not isinstance(value, list) or not value or len(value) > _GAME_ITEMS_MAX:
        raise _invalid_parameter("game_ids")
    games: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise _invalid_parameter("game_ids")
        game = item.strip()
        if not _GAME_ID_RE.match(game):
            raise _invalid_parameter("game_ids")
        if game not in games:
            games.append(game)
    return games


def _require_aliases(body: dict[str, Any]) -> list[str]:
    """Validate the alias batch list.

    Returns:
        Alias strings in request order.

    Raises:
        ValueError: With ``invalid_parameter:aliases``.
    """
    value = body.get("aliases")
    if not isinstance(value, list) or not value or len(value) > _ALIAS_ITEMS_MAX:
        raise _invalid_parameter("aliases")
    aliases: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise _invalid_parameter("aliases")
        text = item.strip()
        if not text or len(text) > _ALIAS_TEXT_MAX:
            raise _invalid_parameter("aliases")
        aliases.append(text)
    return aliases


def _require_section(body: dict[str, Any]) -> str:
    """Validate the settings section name field."""
    return _require_text(body, "section", max_length=_SECTION_MAX)


def _require_settings_value(body: dict[str, Any], section: str) -> Any:
    """Validate the shape of one settings section replacement value.

    Args:
        body: Request body mapping carrying a ``value`` member.
        section: Section name already validated by :func:`_require_section`.

    Returns:
        The raw section value for the service layer to normalize.

    Raises:
        ValueError: With ``invalid_parameter:value`` when the shape does not
            match the section or the value is absent.
    """
    if "value" not in body:
        raise _invalid_parameter("value")
    value = body["value"]
    if section in {"reminder", "output"}:
        if not isinstance(value, dict) or len(value) > _VALUE_KEYS_MAX:
            raise _invalid_parameter("value")
        return value
    if section == "sources":
        if not isinstance(value, list) or len(value) > _SOURCE_ITEMS_MAX:
            raise _invalid_parameter("value")
        return value
    # Unknown sections are rejected by the service with a documented marker.
    return value


async def _read_body() -> dict[str, Any]:
    """Read and validate one JSON object request body.

    Returns:
        The validated body mapping.

    Raises:
        ValueError: With ``invalid_parameter:body`` for malformed JSON or a
            non-object payload.
    """
    try:
        body = await request.json(default={})
    except Exception:  # noqa: BLE001 - malformed client payload
        raise _invalid_parameter("body") from None
    return _body_object(body)


def parse_limit(value: Any, default: int, low: int, high: int) -> int | None:
    """Parse a numeric query parameter; return None when it is not an integer."""
    if value is None or value == "":
        return default
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None
    return max(low, min(high, number))


def parse_game(value: Any) -> str | None:
    """Validate an optional game id; return None when absent, raise ValueError."""
    if value is None or value == "":
        return None
    game = str(value).strip()
    if not _GAME_ID_RE.match(game):
        raise ValueError("game")
    return game


def register_web_apis(
    context,
    plugin_name: str,
    service,
    *,
    web: tuple[Any, Any, Any, Any] | None = None,
) -> None:
    """Register the seven plugin dashboard endpoints on the AstrBot context.

    Args:
        context: AstrBot plugin context exposing ``register_web_api``.
        plugin_name: Plugin package name used as the route prefix.
        service: ``GameActivityService`` instance.
        web: Optional ``(logger, error_response, json_response, request)``
            injection used by tests; production resolves the AstrBot facades.
    """
    global logger, request, json_response, error_response
    if web is not None:
        logger, error_response, json_response, request = web
    else:
        from astrbot.api import logger as astrbot_logger
        from astrbot.api.web import error_response as astrbot_error_response
        from astrbot.api.web import json_response as astrbot_json_response
        from astrbot.api.web import request as astrbot_request

        logger = astrbot_logger
        error_response = astrbot_error_response
        json_response = astrbot_json_response
        request = astrbot_request
    base = f"/{plugin_name}"

    async def health_handler():
        if not request.username:
            return _unauthorized()
        try:
            return json_response(service.health_dto())
        except Exception as exc:  # noqa: BLE001 - never leak internals
            return _internal_error(exc)

    async def overview_handler():
        if not request.username:
            return _unauthorized()
        try:
            return json_response(service.overview_dto())
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def games_handler():
        if not request.username:
            return _unauthorized()
        try:
            return json_response(
                {
                    "schema_version": SCHEMA_VERSION,
                    "games": service.games_dto(),
                },
            )
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def sources_handler():
        if not request.username:
            return _unauthorized()
        try:
            return json_response(
                {
                    "schema_version": SCHEMA_VERSION,
                    "sources": service.sources_dto(),
                },
            )
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def activities_handler():
        if not request.username:
            return _unauthorized()
        try:
            game = parse_game(request.query.get("game"))
            known = {source.game_id for source in service.sources}
            if game and known and game not in known:
                return _error("unknown_game", game, 404)
            status = request.query.get("status")
            if status is not None and status not in STATUSES:
                return _error("invalid_parameter", "status", 400)
            limit = parse_limit(request.query.get("limit"), 50, 1, 200)
            if limit is None:
                return _error("invalid_parameter", "limit", 400)
            query = str(request.query.get("q") or "").strip()[:64]
            total, activities = service.activities_dto(
                game=game,
                status=status,
                query=query,
                limit=limit,
            )
            return json_response(
                {
                    "schema_version": SCHEMA_VERSION,
                    "total": total,
                    "activities": activities,
                },
            )
        except ValueError as exc:
            return _error("invalid_parameter", str(exc), 400)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def reminders_handler():
        if not request.username:
            return _unauthorized()
        try:
            limit = parse_limit(request.query.get("limit"), 50, 1, 100)
            if limit is None:
                return _error("invalid_parameter", "limit", 400)
            return json_response(service.reminders_dto(limit))
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def sync_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await request.json(default={})
            if not isinstance(body, dict):
                return _error("invalid_parameter", "body", 400)
            game = parse_game(body.get("game"))
            known = {source.game_id for source in service.sources}
            if game and known and game not in known:
                return _error("unknown_game", game, 404)
            started, retry_after = await service.start_manual_sync(game)
            if started:
                return json_response(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "started": True,
                        "game": game,
                        "requested_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
            if retry_after:
                return _error(
                    "sync_rate_limited",
                    f"retry_after_seconds={retry_after}",
                    429,
                    retry_after_seconds=retry_after,
                )
            return _error("sync_already_running", f"game={game or 'all'}", 409)
        except ValueError as exc:
            return _error("invalid_parameter", str(exc), 400)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    # -- admin management -------------------------------------------------

    async def admin_bootstrap_handler():
        if not request.username:
            return _unauthorized()
        try:
            return _ok(service.admin_bootstrap())
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_subscriptions_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            umo = _require_umo(body)
            game_ids = _require_game_ids(body)
            rows = service.add_subscriptions(umo, game_ids)
            return _ok({"subscriptions": rows})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_subscription_remove_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            subscription_id = _require_id(body)
            if not service.remove_subscription(subscription_id):
                return _not_found(f"subscription={subscription_id}")
            return _ok({"removed": True, "id": subscription_id})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_subscription_clear_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            umo = _require_umo(body)
            removed = service.clear_session(umo)
            return _ok({"removed": removed, "umo": umo})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_aliases_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            game_id = _require_game_id(body)
            aliases = _require_aliases(body)
            rows = service.add_aliases(game_id, aliases)
            return _ok({"aliases": rows, "game_id": game_id})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_alias_update_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            alias_id = _require_id(body)
            alias = _require_text(body, "alias", max_length=_ALIAS_TEXT_MAX)
            row = service.update_alias(alias_id, alias)
            if row is None:
                return _not_found(f"alias={alias_id}")
            return _ok({"alias": row})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_alias_delete_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            alias_id = _require_id(body)
            if not service.delete_alias(alias_id):
                return _not_found(f"alias={alias_id}")
            return _ok({"removed": True, "id": alias_id})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_settings_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            section = _require_section(body)
            value = _require_settings_value(body, section)
            settings = await service.save_settings_section(section, value)
            return _ok({"section": section, "settings": settings})
        except ValueError as exc:
            return _admin_value_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    async def admin_reminder_test_handler():
        if not request.username:
            return _unauthorized()
        try:
            body = await _read_body()
            umo = _require_umo(body)
            payload = await service.send_test_reminder(umo)
            return _ok(payload)
        except ValueError as exc:
            return _reminder_test_error(exc)
        except Exception as exc:  # noqa: BLE001
            return _internal_error(exc)

    context.register_web_api(
        f"{base}/health",
        health_handler,
        ["GET"],
        "游戏活动插件健康检查",
    )
    context.register_web_api(
        f"{base}/overview",
        overview_handler,
        ["GET"],
        "游戏活动插件总览",
    )
    context.register_web_api(
        f"{base}/games",
        games_handler,
        ["GET"],
        "游戏活动插件游戏列表",
    )
    context.register_web_api(
        f"{base}/activities",
        activities_handler,
        ["GET"],
        "游戏活动列表",
    )
    context.register_web_api(
        f"{base}/sources",
        sources_handler,
        ["GET"],
        "活动数据源状态",
    )
    context.register_web_api(
        f"{base}/sync",
        sync_handler,
        ["POST"],
        "手动触发活动同步",
    )
    context.register_web_api(
        f"{base}/reminders",
        reminders_handler,
        ["GET"],
        "提醒任务状态",
    )
    context.register_web_api(
        f"{base}/admin/bootstrap",
        admin_bootstrap_handler,
        ["GET"],
        "管理面板数据",
    )
    context.register_web_api(
        f"{base}/admin/subscriptions",
        admin_subscriptions_handler,
        ["POST"],
        "添加会话订阅",
    )
    context.register_web_api(
        f"{base}/admin/subscriptions/remove",
        admin_subscription_remove_handler,
        ["POST"],
        "移除会话订阅",
    )
    context.register_web_api(
        f"{base}/admin/subscriptions/clear",
        admin_subscription_clear_handler,
        ["POST"],
        "清空会话订阅",
    )
    context.register_web_api(
        f"{base}/admin/aliases",
        admin_aliases_handler,
        ["POST"],
        "添加游戏缩写",
    )
    context.register_web_api(
        f"{base}/admin/aliases/update",
        admin_alias_update_handler,
        ["POST"],
        "更新游戏缩写",
    )
    context.register_web_api(
        f"{base}/admin/aliases/delete",
        admin_alias_delete_handler,
        ["POST"],
        "删除游戏缩写",
    )
    context.register_web_api(
        f"{base}/admin/settings",
        admin_settings_handler,
        ["POST"],
        "保存管理设置",
    )
    context.register_web_api(
        f"{base}/admin/reminders/test",
        admin_reminder_test_handler,
        ["POST"],
        "强制推送结束提醒测试",
    )
