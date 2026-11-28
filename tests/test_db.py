"""Tests for the SQLite alias and subscription storage layer."""

from __future__ import annotations

import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from game_activity.db import SCHEMA_VERSION, ActivityDB

LOGGER = logging.getLogger("test_db")
KNOWN_GAMES = {"genshin", "starrail"}
RESERVED = ["原神", "崩坏：星穹铁道"]
UMO = "qq_official:GroupMessage:10001"


def make_db(tmp_path: Path) -> ActivityDB:
    """Create an initialized database inside a pytest temporary directory."""
    db = ActivityDB(tmp_path / "plugin_data", LOGGER)
    db.initialize()
    return db


def test_initialize_creates_schema_and_is_idempotent(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    assert db.db_path == tmp_path / "plugin_data" / "state" / "activity.db"
    assert db.db_path.exists()
    assert db.get_meta("schema_version") == str(SCHEMA_VERSION)

    conn = sqlite3.connect(db.db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'",
            )
        }
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'",
            )
        }
    finally:
        conn.close()
    assert journal_mode.lower() == "wal"
    assert {"game_aliases", "subscriptions", "meta"} <= tables
    assert "idx_game_aliases_game_id" in indexes
    assert "idx_subscriptions_umo" in indexes
    assert "idx_subscriptions_game_id" in indexes

    db.add_aliases("genshin", ["旅行者"], RESERVED, KNOWN_GAMES)
    db.initialize()
    assert db.get_meta("schema_version") == str(SCHEMA_VERSION)
    assert [row["alias"] for row in db.list_aliases()] == ["旅行者"]


def test_new_database_is_empty(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    assert db.list_aliases() == []
    assert db.list_subscriptions() == []


def test_add_multiple_aliases_for_one_game(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    rows = db.add_aliases("genshin", ["原", "提瓦特"], RESERVED, KNOWN_GAMES)
    assert [row["alias"] for row in rows] == ["原", "提瓦特"]
    assert all(row["game_id"] == "genshin" for row in rows)
    assert all(
        set(row) == {"id", "game_id", "alias", "alias_key", "created_at"}
        for row in rows
    )
    assert all(isinstance(row["created_at"], int) for row in rows)
    assert [row["alias"] for row in db.list_aliases()] == ["原", "提瓦特"]


def test_alias_keys_are_casefolded_and_globally_unique(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    first = db.add_aliases("genshin", ["Traveler"], RESERVED, KNOWN_GAMES)
    assert first[0]["alias_key"] == "traveler"

    with pytest.raises(ValueError, match=r"^duplicate_alias:traveler$"):
        db.add_aliases("starrail", ["traveler"], RESERVED, KNOWN_GAMES)
    db.add_aliases("genshin", ["旅行者"], RESERVED, KNOWN_GAMES)
    with pytest.raises(ValueError, match=r"^duplicate_alias:旅行者$"):
        db.add_aliases("starrail", ["旅行者"], RESERVED, KNOWN_GAMES)

    assert len(db.list_aliases()) == 2


def test_alias_is_nfkc_normalized(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    rows = db.add_aliases("genshin", ["  ⓐⓛⓘⓐⓢ  "], RESERVED, KNOWN_GAMES)
    assert rows[0]["alias"] == "alias"
    assert rows[0]["alias_key"] == "alias"
    with pytest.raises(ValueError, match=r"^duplicate_alias:ALIAS$"):
        db.add_aliases("genshin", ["ALIAS"], RESERVED, KNOWN_GAMES)


@pytest.mark.parametrize("alias", ["ＧＥＮＳＨＩＮ", "Ｇｅｎｓｈｉｎ"])
def test_known_game_ids_are_reserved(tmp_path: Path, alias: str) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^alias_reserved:"):
        db.add_aliases("genshin", [alias], RESERVED, KNOWN_GAMES)
    assert db.list_aliases() == []


@pytest.mark.parametrize("alias", RESERVED)
def test_reserved_names_are_rejected(tmp_path: Path, alias: str) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^alias_reserved:"):
        db.add_aliases("genshin", [alias], RESERVED, KNOWN_GAMES)


@pytest.mark.parametrize(
    "alias",
    [
        "",
        "   ",
        "有 空格",
        "有\t制表",
        "a\nb",
        "/活动",
        "x" * 33,
    ],
)
def test_invalid_aliases_are_rejected(tmp_path: Path, alias: str) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError) as excinfo:
        db.add_aliases("genshin", [alias], RESERVED, KNOWN_GAMES)
    assert str(excinfo.value) == "invalid_alias"
    assert db.list_aliases() == []


def test_alias_length_bounds_are_inclusive(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    shortest = db.add_aliases("genshin", ["原"], RESERVED, KNOWN_GAMES)
    longest = db.add_aliases("genshin", ["b" * 32], RESERVED, KNOWN_GAMES)
    assert shortest[0]["alias"] == "原"
    assert len(longest[0]["alias"]) == 32


def test_unknown_game_is_rejected_for_aliases(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^unknown_game:nope$"):
        db.add_aliases("nope", ["别名"], RESERVED, KNOWN_GAMES)
    assert db.list_aliases() == []


def test_batch_alias_add_is_atomic_on_invalid_alias(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^invalid_alias$"):
        db.add_aliases("genshin", ["有效别名", ""], RESERVED, KNOWN_GAMES)
    assert db.list_aliases() == []


def test_batch_alias_add_is_atomic_on_reserved(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^alias_reserved:原神$"):
        db.add_aliases("genshin", ["有效别名", "原神"], RESERVED, KNOWN_GAMES)
    assert db.list_aliases() == []


def test_batch_alias_add_is_atomic_on_duplicate(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^duplicate_alias:重复$"):
        db.add_aliases("genshin", ["新别名", "重复", "重复"], RESERVED, KNOWN_GAMES)
    assert db.list_aliases() == []


def test_batch_alias_add_is_atomic_on_existing_duplicate(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    db.add_aliases("genshin", ["旅行者"], RESERVED, KNOWN_GAMES)
    with pytest.raises(ValueError, match=r"^duplicate_alias:旅行者$"):
        db.add_aliases("starrail", ["新别名", "旅行者"], RESERVED, KNOWN_GAMES)
    assert [row["game_id"] for row in db.list_aliases()] == ["genshin"]


def test_update_alias_roundtrip(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    original = db.add_aliases("genshin", ["旧名"], RESERVED, KNOWN_GAMES)[0]
    updated = db.update_alias(
        original["id"],
        "  ⓝⓔⓦ  ",
        RESERVED,
        KNOWN_GAMES,
    )
    assert updated is not None
    assert updated["id"] == original["id"]
    assert updated["alias"] == "new"
    assert updated["alias_key"] == "new"
    assert updated["game_id"] == "genshin"
    assert updated["created_at"] == original["created_at"]
    assert db.list_aliases()[0]["alias"] == "new"


def test_update_alias_rejects_reserved_and_duplicates(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    first = db.add_aliases("genshin", ["甲"], RESERVED, KNOWN_GAMES)[0]
    second = db.add_aliases("genshin", ["乙"], RESERVED, KNOWN_GAMES)[0]

    with pytest.raises(ValueError, match=r"^alias_reserved:原神$"):
        db.update_alias(first["id"], "原神", RESERVED, KNOWN_GAMES)
    with pytest.raises(ValueError, match=r"^duplicate_alias:乙$"):
        db.update_alias(first["id"], "乙", RESERVED, KNOWN_GAMES)
    with pytest.raises(ValueError) as excinfo:
        db.update_alias(second["id"], "", RESERVED, KNOWN_GAMES)
    assert str(excinfo.value) == "invalid_alias"

    assert [row["alias"] for row in db.list_aliases()] == ["甲", "乙"]


def test_update_missing_alias_returns_none(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    assert db.update_alias(9999, "任意", RESERVED, KNOWN_GAMES) is None


def test_delete_alias_returns_boolean(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    row = db.add_aliases("genshin", ["可删"], RESERVED, KNOWN_GAMES)[0]
    assert db.delete_alias(row["id"]) is True
    assert db.delete_alias(row["id"]) is False
    assert db.list_aliases() == []


@pytest.mark.parametrize(
    "umo",
    [
        "",
        "   ",
        "qq_official:GroupMessage",
        "qq_official:GroupMessage:1:extra",
        "qq_official::1",
        ":GroupMessage:1",
        "qq official:GroupMessage:1",
        "qq_official:Group Message:1",
        "x" * 300 + ":GroupMessage:1",
    ],
)
def test_add_subscriptions_validates_umo(tmp_path: Path, umo: str) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError) as excinfo:
        db.add_subscriptions(umo, ["genshin"])
    assert str(excinfo.value) == "invalid_umo"
    assert db.list_subscriptions() == []


def test_add_subscriptions_returns_rows(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    rows = db.add_subscriptions(UMO, ["genshin", "starrail"])
    assert [row["game_id"] for row in rows] == ["genshin", "starrail"]
    assert all(set(row) == {"id", "umo", "game_id", "created_at"} for row in rows)
    assert all(isinstance(row["created_at"], int) for row in rows)


def test_add_subscriptions_is_idempotent(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    first = db.add_subscriptions(UMO, ["genshin", "starrail"])
    second = db.add_subscriptions(UMO, ["genshin", "starrail"])
    assert [row["id"] for row in second] == [row["id"] for row in first]
    assert len(db.list_subscriptions()) == 2

    duplicate_input = db.add_subscriptions(UMO, ["genshin", "genshin"])
    assert len(duplicate_input) == 1
    assert len(db.list_subscriptions()) == 2


def test_add_subscriptions_rejects_unknown_game(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^unknown_game:nope$"):
        db.add_subscriptions(UMO, ["nope"], KNOWN_GAMES)
    assert db.list_subscriptions() == []


def test_add_subscriptions_is_atomic(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ValueError, match=r"^unknown_game:nope$"):
        db.add_subscriptions(UMO, ["genshin", "nope"], KNOWN_GAMES)
    assert db.list_subscriptions() == []


def test_remove_subscription_returns_boolean(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    row = db.add_subscriptions(UMO, ["genshin"])[0]
    assert db.remove_subscription(row["id"]) is True
    assert db.remove_subscription(row["id"]) is False
    assert db.list_subscriptions() == []


def test_clear_session_only_removes_that_session(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    other = "qq_official:GroupMessage:20002"
    db.add_subscriptions(UMO, ["genshin", "starrail"])
    db.add_subscriptions(other, ["genshin"])

    assert db.clear_session(UMO) == 2
    remaining = db.list_subscriptions()
    assert len(remaining) == 1
    assert remaining[0]["umo"] == other
    assert db.clear_session(UMO) == 0


def test_migrate_legacy_subscriptions_and_idempotent(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    db.add_subscriptions("qq_official:GroupMessage:10001", ["genshin"])
    legacy = {
        "genshin": ["qq_official:GroupMessage:10001"],
        "starrail": [
            "qq_official:GroupMessage:10001",
            "qq_official:GroupMessage:20002",
        ],
    }
    assert db.migrate_legacy_subscriptions(legacy) == 2
    assert len(db.list_subscriptions()) == 3
    assert db.migrate_legacy_subscriptions(legacy) == 0
    assert len(db.list_subscriptions()) == 3


def test_migrate_legacy_subscriptions_skips_invalid_entries(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    legacy = {
        "genshin": ["bad", "no:colons", "", "qq_official:GroupMessage:10001"],
        "starrail": "qq_official:GroupMessage:20002",
        "": ["qq_official:GroupMessage:30003"],
    }
    assert db.migrate_legacy_subscriptions(legacy) == 1
    rows = db.list_subscriptions()
    assert len(rows) == 1
    assert rows[0]["umo"] == "qq_official:GroupMessage:10001"
    assert rows[0]["game_id"] == "genshin"


def test_migrate_legacy_subscriptions_tolerates_bad_input(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    assert db.migrate_legacy_subscriptions(None) == 0
    assert db.migrate_legacy_subscriptions([]) == 0
    assert db.migrate_legacy_subscriptions({}) == 0


def test_meta_get_and_set(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    assert db.get_meta("missing") is None
    assert db.get_meta("missing", "fallback") == "fallback"

    db.set_meta("last_vacuum_at", "123")
    assert db.get_meta("last_vacuum_at") == "123"
    db.set_meta("last_vacuum_at", "456")
    assert db.get_meta("last_vacuum_at") == "456"
    db.set_meta("last_vacuum_at", 789)
    assert db.get_meta("last_vacuum_at") == "789"


def test_initialize_preserves_existing_meta_version(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    db.set_meta("schema_version", "1")
    db.initialize()
    assert db.get_meta("schema_version") == "1"


def test_concurrent_alias_inserts_are_serialized(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    aliases = [f"别名{index}" for index in range(8)]

    def add(alias: str) -> None:
        db.add_aliases("genshin", [alias], RESERVED, KNOWN_GAMES)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add, aliases))

    stored = sorted(row["alias"] for row in db.list_aliases())
    assert stored == sorted(aliases)


def test_concurrent_duplicate_alias_inserts_raise_once(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    barrier = threading.Barrier(8)
    errors: list[str] = []

    def add() -> None:
        barrier.wait()
        try:
            db.add_aliases("genshin", ["同名"], RESERVED, KNOWN_GAMES)
        except ValueError as exc:
            errors.append(str(exc))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: add(), range(8)))

    assert errors == ["duplicate_alias:同名"] * 7
    assert len(db.list_aliases()) == 1


def test_concurrent_subscriptions_are_idempotent(tmp_path: Path) -> None:
    db = make_db(tmp_path)

    def add(_: int) -> list[int]:
        return [row["id"] for row in db.add_subscriptions(UMO, ["genshin"])]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(add, range(8)))

    assert len({ids[0] for ids in results}) == 1
    assert len(db.list_subscriptions()) == 1
