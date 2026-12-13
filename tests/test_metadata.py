"""Release metadata guards for the 0.2.1 compatibility fix."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from packaging.specifiers import SpecifierSet

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
METADATA = PLUGIN_ROOT / "metadata.yaml"
CONF_SCHEMA = PLUGIN_ROOT / "_conf_schema.json"
PLUGIN_VERSION = "0.2.1"
ASTRBOT_SPEC = ">=4.29.4,<4.31"


def _metadata() -> dict:
    return yaml.safe_load(METADATA.read_text(encoding="utf-8"))


def _http_user_agent_default() -> str:
    schema = json.loads(CONF_SCHEMA.read_text(encoding="utf-8"))
    return schema["advanced"]["items"]["http_user_agent"]["default"]


def test_metadata_declares_plugin_version() -> None:
    assert _metadata()["version"] == PLUGIN_VERSION


def test_metadata_declares_astrbot_compatibility_range() -> None:
    assert _metadata()["astrbot_version"] == ASTRBOT_SPEC


def test_astrbot_range_accepts_verified_and_rejects_next_minor() -> None:
    spec = SpecifierSet(_metadata()["astrbot_version"])
    for version in ("4.29.4", "4.30.0", "4.30.4"):
        assert spec.contains(version), f"{version} must be accepted"
    assert not spec.contains("4.31.0"), "4.31.0 must be rejected"


def test_conf_schema_user_agent_mentions_release_version() -> None:
    assert PLUGIN_VERSION in _http_user_agent_default()


def test_runtime_plugin_version_matches_release() -> None:
    from game_activity import service

    assert service.PLUGIN_VERSION == PLUGIN_VERSION
