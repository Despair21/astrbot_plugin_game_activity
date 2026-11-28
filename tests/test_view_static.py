"""Static guards for the activity dashboard view assets."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

VIEW_DIR = Path(__file__).resolve().parent.parent / "views" / "activity"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
INDEX = VIEW_DIR / "index.html"
APP = VIEW_DIR / "app.js"
ADMIN = VIEW_DIR / "admin.js"
STYLE = VIEW_DIR / "style.css"
I18N_DIR = VIEW_DIR.parent.parent / ".astrbot-plugin" / "i18n"
I18N_ZH = I18N_DIR / "zh-CN.json"
I18N_EN = I18N_DIR / "en-US.json"
CONF_SCHEMA = PLUGIN_ROOT / "_conf_schema.json"


def test_icons_are_inline_not_an_external_sprite() -> None:
    index = INDEX.read_text(encoding="utf-8")
    app = APP.read_text(encoding="utf-8")
    for symbol in ("i-refresh", "i-close", "i-alert", "i-copy"):
        assert f'<symbol id="{symbol}"' in index
    assert 'href="#i-refresh"' in index
    assert 'href="#i-close"' in index
    assert 'href="#i-alert"' in index
    assert "assets/icons.svg" not in index
    assert "assets/icons.svg" not in app
    assert 'setAttribute("href", "#" + name)' in app


def test_source_diagnostics_are_anchored_to_the_source_row() -> None:
    app = APP.read_text(encoding="utf-8")
    style = STYLE.read_text(encoding="utf-8")
    assert "data-diag-toggle" in app
    assert 'id: "diag-" + item.sourceId' in app
    assert '"aria-expanded"' in app
    assert "sourceDetails(" not in app
    assert ".c-row--diag[hidden]" in style
    assert ".c-sourcecell .c-table__mono" in style


def test_retry_is_only_offered_for_stale_or_error_sources() -> None:
    app = APP.read_text(encoding="utf-8")
    assert 'item.status !== "stale" && item.status !== "error"' in app
    assert 'item.status === "disabled"' in app


def test_ambiguous_time_labels_are_renamed() -> None:
    app = APP.read_text(encoding="utf-8")
    zh = I18N_ZH.read_text(encoding="utf-8")
    for old in ("最近发现", "最近成功", "诊断详情"):
        assert old not in app
        assert old not in zh
    for label in ("同步时间", "详情"):
        assert label in app
        assert label in zh


def test_reminder_status_note_catch_up_and_toggle() -> None:
    app = APP.read_text(encoding="utf-8")
    zh = I18N_ZH.read_text(encoding="utf-8")
    assert "已提交" in app and "已提交" in zh
    assert "补发" in app and "补发" in zh
    assert "reminders.sentNote" in app
    assert "isCatchUp" in app
    assert ">= 60000" in app
    assert "data-reminder-toggle" in app
    assert "data-reminder-key" in app
    assert "reminder-details-" in app
    assert "onDetailsToggle" not in app
    assert 'addEventListener("toggle", onDetailsToggle' not in app
    assert ".c-row--details[hidden]" in STYLE.read_text(encoding="utf-8")


def test_reminder_details_collapse_by_default() -> None:
    app = APP.read_text(encoding="utf-8")
    assert "if (!state.reminders.expanded.has(job.key)) row.hidden = true;" in app
    assert "if (!state.reminders.expanded.has(job.key)) panel.hidden = true;" in app
    assert "onRemindersPanelClick" in app
    assert '"aria-controls": "reminder-details-" + index' in app


def test_time_zone_name_is_conditional() -> None:
    app = APP.read_text(encoding="utf-8")
    assert 'const key = state.locale + "|" + state.showTimezone;' in app
    assert "payload.show_timezone === true" in app
    assert 'minute: "2-digit", timeZoneName' not in app
    lines = [line.strip() for line in app.splitlines() if "timeZoneName" in line]
    assert lines == ['if (state.showTimezone) options.timeZoneName = "short";']


# -- manage tab static guards ---------------------------------------------


def test_manage_tab_is_wired_into_html_and_app() -> None:
    index = INDEX.read_text(encoding="utf-8")
    app = APP.read_text(encoding="utf-8")
    for marker in (
        'id="tab-manage"',
        'data-tab="manage"',
        'id="panel-manage"',
        'aria-controls="panel-manage"',
        'id="admin-dialog"',
        'id="admin-dialog-body"',
        'id="admin-dialog-title"',
        'id="admin-dialog-close"',
    ):
        assert marker in index, marker
    assert 'import { createAdminPanel } from "./admin.js";' in app
    assert (
        'const TABS = ["overview", "activities", "sources", "reminders", "manage"];'
        in app
    )
    assert 'if (tab === "manage") return adminPanel.load();' in app
    assert 'if (tab === "manage") return adminPanel.hasData();' in app
    assert "adminPanel.render();" in app
    assert "adminPanel.bind();" in app
    assert 'panel: () => panelEl("manage")' in app
    assert (
        'renderSkeletonPanel(target, target === "sources" ? 5 : target === "manage" ? 6 : 4)'
        in app
    )
    # Existing tabs stay intact.
    for tab in ("overview", "activities", "sources", "reminders"):
        assert f'data-tab="{tab}"' in index
        assert f'id="tab-{tab}"' in index


def test_admin_module_exports_panel_and_uses_shared_helpers() -> None:
    admin = ADMIN.read_text(encoding="utf-8")
    assert "export function createAdminPanel(ctx)" in admin
    for helper in ("el", "t", "fmt", "apiGet", "apiPost", "openConfirm"):
        assert f"const {helper} = ctx" in admin, helper
    assert "ctx.renderSkeletonPanel" in admin
    assert "ctx.panel()" in admin
    for endpoint in (
        "admin/bootstrap",
        "admin/subscriptions",
        "admin/subscriptions/remove",
        "admin/subscriptions/clear",
        "admin/aliases",
        "admin/aliases/update",
        "admin/aliases/delete",
        "admin/settings",
    ):
        assert f'"{endpoint}"' in admin, endpoint
    assert "return { bind, load, render, hasData };" in admin


def test_admin_module_has_no_html_injection_or_external_deps() -> None:
    admin = ADMIN.read_text(encoding="utf-8")
    for forbidden in (
        "innerHTML",
        "insertAdjacentHTML",
        "outerHTML",
        "document.write",
        "eval(",
    ):
        assert forbidden not in admin, forbidden
    assert "\nimport " not in admin
    assert "require(" not in admin
    assert "textContent" in admin


def test_admin_ui_markers_for_each_section() -> None:
    admin = ADMIN.read_text(encoding="utf-8")
    for marker in (
        "data-admin-session-search",
        "data-admin-add-sub",
        "data-admin-clear-session",
        "data-admin-remove-rule",
        "data-admin-alias-add",
        "data-admin-alias-edit",
        "data-admin-alias-delete",
        "data-admin-source-add",
        "data-admin-source-edit",
        "data-admin-source-delete",
        "data-admin-reminder-save",
        "data-admin-output-save",
        "data-admin-retry",
        'role: "alert"',
    ):
        assert marker in admin, marker
    assert "manage.sessions.drawerTitle" in admin
    assert "manage.sources.drawerAddTitle" in admin
    assert "manage.reminder.save" in admin
    assert "manage.output.save" in admin


def test_admin_alias_batch_separators() -> None:
    admin = ADMIN.read_text(encoding="utf-8")
    assert ".split(/[,，、\\n\\r]+/)" in admin
    assert "manage.aliases.batchHint" in admin


def test_manage_i18n_keys_exist_in_both_locales() -> None:
    required = (
        ("views", "activity", "tabs", "manage"),
        ("views", "activity", "manage", "sessions", "title"),
        ("views", "activity", "manage", "sessions", "add"),
        ("views", "activity", "manage", "aliases", "title"),
        ("views", "activity", "manage", "aliases", "batchHint"),
        ("views", "activity", "manage", "sources", "title"),
        ("views", "activity", "manage", "sources", "jsonError"),
        ("views", "activity", "manage", "reminder", "title"),
        ("views", "activity", "manage", "reminder", "days"),
        ("views", "activity", "manage", "output", "title"),
        ("views", "activity", "manage", "output", "perGame"),
        ("views", "activity", "manage", "errors", "duplicate_alias"),
        ("views", "activity", "manage", "errors", "source_invalid"),
        ("views", "activity", "manage", "auth", "title"),
    )
    payloads = {}
    for locale, path in (("zh-CN", I18N_ZH), ("en-US", I18N_EN)):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payloads[locale] = payload
        for keys in required:
            node = payload
            for key in keys:
                assert isinstance(node, dict) and key in node, (locale, keys)
                node = node[key]
            assert isinstance(node, str) and node.strip(), (locale, keys)
    zh_manage = payloads["zh-CN"]["views"]["activity"]["manage"]
    en_manage = payloads["en-US"]["views"]["activity"]["manage"]
    assert zh_manage["sessions"]["title"] != en_manage["sessions"]["title"]


def test_conf_schema_hides_legacy_sections_but_keeps_them_for_migration() -> None:
    schema = json.loads(CONF_SCHEMA.read_text(encoding="utf-8"))
    assert set(schema) == {"general", "sources", "reminder", "view", "advanced"}
    for section in ("sources", "reminder"):
        assert schema[section]["invisible"] is True
    for locale, path in (("zh-CN", I18N_ZH), ("en-US", I18N_EN)):
        i18n = json.loads(path.read_text(encoding="utf-8"))
        assert {"general", "view", "advanced"} <= set(i18n["config"]), locale
    assert set(schema["view"]["items"]) >= {
        "show_timezone",
        "show_covers",
        "poll_seconds",
    }
    assert "show_timezone" in schema["view"]["items"]


def test_manage_styles_are_present_and_responsive() -> None:
    style = STYLE.read_text(encoding="utf-8")
    for selector in (
        ".c-admin__section",
        ".c-admin__head",
        ".c-admin-stat",
        ".c-session",
        ".c-session.is-active",
        ".c-aliaschip",
        ".c-admin-source",
        ".c-admin-tag",
        ".c-admin__inline-error",
        ".c-admin-sessions__grid",
    ):
        assert selector in style, selector
    assert "@media (min-width: 900px)" in style
    assert (
        ".c-admin-sessions__grid {\n    grid-template-columns: minmax(220px, 300px) minmax(0, 1fr);"
        in style
    )


def test_app_module_growth_stays_moderate() -> None:
    app_lines = APP.read_text(encoding="utf-8").splitlines()
    assert len(app_lines) < 2250
    # The admin UI itself lives in admin.js rather than in app.js.
    assert len(ADMIN.read_text(encoding="utf-8").splitlines()) > 400


# -- reminder test section static guards ----------------------------------


def test_reminder_test_section_is_feature_gated() -> None:
    admin = ADMIN.read_text(encoding="utf-8")
    # bootstrap.features.reminder_test is normalized to a strict boolean and
    # the section refuses to render unless the backend advertises it.
    assert "featuresRaw.reminder_test === true" in admin
    assert "features: { reminderTest:" in admin
    assert "if (state.data.features.reminderTest !== true) return null;" in admin
    # A filtered section list means "feature off" leaves no empty placeholder.
    assert "renderReminderTest()," in admin
    assert "].filter(Boolean);" in admin


def test_reminder_test_controls_and_api_path() -> None:
    admin = ADMIN.read_text(encoding="utf-8")
    assert 'id: "admin-reminder-test-umo"' in admin
    assert 'dataset: { adminReminderTestSelect: "1" }' in admin
    assert 'dataset: { adminReminderTestSend: "1" }' in admin
    assert 'target.closest("[data-admin-reminder-test-send]")' in admin
    assert 'matches("[data-admin-reminder-test-select]")' in admin
    assert '"admin/reminders/test"' in admin
    assert "{ umo }" in admin
    # Session options show the UMO plus its rule count, and an empty list
    # disables the select instead of offering an invalid choice.
    assert 'fmt("manage.reminderTest.option"' in admin
    assert "select.disabled = true;" in admin
    assert "send.disabled = !sessions.length;" in admin
    for marker in (
        "manage.reminderTest.title",
        "manage.reminderTest.hint",
        "manage.reminderTest.send",
        "manage.reminderTest.sent",
        "manage.reminderTest.sentPerGame",
    ):
        assert marker in admin, marker
    # The success toast names the UMO and count and mentions per-game splitting.
    assert "已向 {umo} 发送 {count} 条测试提醒" in admin
    assert "按游戏分条" in admin
    # Errors keep the previous choice because the panel is not re-rendered.
    assert "state.reminderTestUmo = target.value;" in admin
    for marker in (
        "reminder_test_disabled",
        "no_subscriptions",
        "no_activities",
        "test_rate_limited",
        "platform_not_found",
        "test_send_failed",
    ):
        assert marker in admin, marker


def test_reminder_test_i18n_keys_exist_in_both_locales() -> None:
    required = (
        ("config", "view", "enable_reminder_test", "description"),
        ("views", "activity", "manage", "reminderTest", "title"),
        ("views", "activity", "manage", "reminderTest", "hint"),
        ("views", "activity", "manage", "reminderTest", "selectLabel"),
        ("views", "activity", "manage", "reminderTest", "option"),
        ("views", "activity", "manage", "reminderTest", "empty"),
        ("views", "activity", "manage", "reminderTest", "send"),
        ("views", "activity", "manage", "reminderTest", "sent"),
        ("views", "activity", "manage", "reminderTest", "sentPerGame"),
        ("views", "activity", "manage", "reminderTest", "errors", "disabled"),
        ("views", "activity", "manage", "reminderTest", "errors", "noSubscriptions"),
        ("views", "activity", "manage", "reminderTest", "errors", "noActivities"),
        ("views", "activity", "manage", "reminderTest", "errors", "rateLimited"),
        ("views", "activity", "manage", "reminderTest", "errors", "platformNotFound"),
        ("views", "activity", "manage", "reminderTest", "errors", "sendFailed"),
    )
    payloads = {}
    for locale, path in (("zh-CN", I18N_ZH), ("en-US", I18N_EN)):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payloads[locale] = payload
        for keys in required:
            node = payload
            for key in keys:
                assert isinstance(node, dict) and key in node, (locale, keys)
                node = node[key]
            assert isinstance(node, str) and node.strip(), (locale, keys)
    zh = payloads["zh-CN"]
    en = payloads["en-US"]
    assert (
        zh["config"]["view"]["enable_reminder_test"]["description"]
        != en["config"]["view"]["enable_reminder_test"]["description"]
    )
    assert (
        zh["views"]["activity"]["manage"]["reminderTest"]["send"]
        != en["views"]["activity"]["manage"]["reminderTest"]["send"]
    )


def test_admin_module_passes_node_syntax_check() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    completed = subprocess.run(
        [node, "--check", str(ADMIN)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
