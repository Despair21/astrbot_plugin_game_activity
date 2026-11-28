"""SQLite persistence for game aliases, subscriptions and metadata.

The module is free of AstrBot imports so the storage layer can be unit tested
without a running plugin instance. Every operation opens its own short-lived
connection under a process-wide :class:`threading.Lock`, because sqlite3
connections are not safe to share between threads.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1
DB_FILENAME = "activity.db"
ALIAS_MAX_LENGTH = 32
UMO_MAX_LENGTH = 255

_ALIAS_SELECT = "SELECT id, game_id, alias, alias_key, created_at FROM game_aliases"
_SUBSCRIPTION_SELECT = "SELECT id, umo, game_id, created_at FROM subscriptions"

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS game_aliases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_id TEXT NOT NULL,
        alias TEXT NOT NULL,
        alias_key TEXT NOT NULL UNIQUE,
        created_at INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_game_aliases_game_id ON game_aliases (game_id)",
    """
    CREATE TABLE IF NOT EXISTS subscriptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        game_id TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        UNIQUE (umo, game_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_umo ON subscriptions (umo)",
    "CREATE INDEX IF NOT EXISTS idx_subscriptions_game_id ON subscriptions (game_id)",
    """
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)


def _normalize_alias(alias: object) -> str:
    """Normalize one user supplied alias or raise ``ValueError``.

    Args:
        alias: Raw alias text as typed in the dashboard or configuration.

    Returns:
        The NFKC-normalized, stripped alias.

    Raises:
        ValueError: With ``invalid_alias`` when the alias is blank, contains
            whitespace or control characters, is longer than 32 characters or
            starts with a slash (which would shadow a command).
    """
    if not isinstance(alias, str):
        raise ValueError("invalid_alias")
    text = unicodedata.normalize("NFKC", alias).strip()
    if not text or len(text) > ALIAS_MAX_LENGTH:
        raise ValueError("invalid_alias")
    if text.startswith("/"):
        raise ValueError("invalid_alias")
    for char in text:
        if char.isspace() or unicodedata.category(char).startswith("C"):
            raise ValueError("invalid_alias")
    return text


def _normalize_umo(umo: object) -> str:
    """Validate a ``platform:type:session`` UMO without importing AstrBot.

    Args:
        umo: Unified message origin string.

    Returns:
        The stripped UMO.

    Raises:
        ValueError: With ``invalid_umo`` when the value is not a non-empty
            string with exactly three colon separated segments and no
            whitespace.
    """
    if not isinstance(umo, str):
        raise ValueError("invalid_umo")
    text = umo.strip()
    if not text or len(text) > UMO_MAX_LENGTH:
        raise ValueError("invalid_umo")
    if any(char.isspace() for char in text):
        raise ValueError("invalid_umo")
    parts = text.split(":")
    if len(parts) != 3 or not all(parts):
        raise ValueError("invalid_umo")
    return text


def _text_keys(values: Iterable[str] | str | None) -> set[str]:
    """Normalize a collection of names into casefolded comparison keys."""
    if values is None:
        return set()
    if isinstance(values, str):
        values = [values]
    keys: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        text = unicodedata.normalize("NFKC", value).strip()
        if text:
            keys.add(text.casefold())
    return keys


def _known_games(known_games: Iterable[str] | str | None) -> set[str]:
    """Normalize the set of valid game ids for exact membership tests."""
    if known_games is None:
        return set()
    if isinstance(known_games, str):
        known_games = [known_games]
    games: set[str] = set()
    for value in known_games:
        if isinstance(value, str) and value.strip():
            games.add(value.strip())
    return games


def _unique_game_ids(game_ids: Iterable[str] | str | None) -> list[str]:
    """Return game ids in request order with duplicates and blanks removed."""
    if game_ids is None:
        return []
    if isinstance(game_ids, str):
        game_ids = [game_ids]
    result: list[str] = []
    seen: set[str] = set()
    for value in game_ids:
        if not isinstance(value, str):
            continue
        game = value.strip()
        if game and game not in seen:
            seen.add(game)
            result.append(game)
    return result


class ActivityDB:
    """SQLite storage for aliases, subscriptions and small metadata values."""

    def __init__(self, data_root: Path, logger) -> None:
        self.data_root = Path(data_root)
        self.logger = logger
        self.state_dir = self.data_root / "state"
        self.db_path = self.state_dir / DB_FILENAME
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    def initialize(self) -> None:
        """Create the state directory, tables and indexes; safe to repeat."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self._session() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            with conn:
                for statement in _SCHEMA_STATEMENTS:
                    conn.execute(statement)
                conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                    ("schema_version", str(SCHEMA_VERSION)),
                )

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """Open one connection per operation while holding the write lock."""
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout=5000")
                yield conn
            finally:
                conn.close()

    # -- aliases -----------------------------------------------------------

    def list_aliases(self) -> list[dict]:
        """Return every alias row ordered by insertion id.

        Returns:
            Rows with the database columns ``id``, ``game_id``, ``alias``,
            ``alias_key`` and ``created_at``.
        """
        with self._session() as conn:
            rows = conn.execute(f"{_ALIAS_SELECT} ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def add_aliases(
        self,
        game_id: str,
        aliases: Iterable[str] | str,
        reserved: Iterable[str] | str | None = None,
        known_games: Iterable[str] | str | None = None,
    ) -> list[dict]:
        """Insert aliases for one game atomically.

        All aliases are validated before the first row is written, so a single
        invalid alias leaves the table unchanged.

        Args:
            game_id: Target game id.
            aliases: One alias or an iterable of aliases.
            reserved: Names that must not be used as aliases (official game
                names); game ids from ``known_games`` are added automatically.
            known_games: Valid game ids. When given, ``game_id`` must be part
                of this collection.

        Returns:
            The inserted rows in request order.

        Raises:
            ValueError: With ``unknown_game:<game>``, ``invalid_alias``,
                ``alias_reserved:<alias>`` or ``duplicate_alias:<alias>``.
        """
        game = str(game_id or "").strip()
        if known_games is not None and game not in _known_games(known_games):
            raise ValueError(f"unknown_game:{game}")
        reserved_keys = _text_keys(reserved) | _text_keys(known_games)
        items = [aliases] if isinstance(aliases, str) else list(aliases or ())
        prepared: list[tuple[str, str]] = []
        seen: set[str] = set()
        for raw_alias in items:
            alias = _normalize_alias(raw_alias)
            key = alias.casefold()
            if key in reserved_keys:
                raise ValueError(f"alias_reserved:{alias}")
            if key in seen:
                raise ValueError(f"duplicate_alias:{alias}")
            seen.add(key)
            prepared.append((alias, key))
        created: list[dict] = []
        now = int(time.time())
        current = ""
        with self._session() as conn:
            try:
                with conn:
                    for alias, key in prepared:
                        current = alias
                        cursor = conn.execute(
                            "INSERT INTO game_aliases "
                            "(game_id, alias, alias_key, created_at) "
                            "VALUES (?, ?, ?, ?)",
                            (game, alias, key, now),
                        )
                        row = conn.execute(
                            f"{_ALIAS_SELECT} WHERE id = ?",
                            (int(cursor.lastrowid),),
                        ).fetchone()
                        if row is not None:
                            created.append(dict(row))
            except sqlite3.IntegrityError:
                raise ValueError(f"duplicate_alias:{current}") from None
        return created

    def update_alias(
        self,
        alias_id: int,
        alias: str,
        reserved: Iterable[str] | str | None = None,
        known_games: Iterable[str] | str | None = None,
    ) -> dict | None:
        """Replace the alias text of one row.

        Args:
            alias_id: Primary key of the alias row.
            alias: New alias text.
            reserved: Names that must not be used as aliases.
            known_games: Valid game ids, also treated as reserved names.

        Returns:
            The updated row, or ``None`` when the row does not exist.

        Raises:
            ValueError: With ``invalid_alias``, ``alias_reserved:<alias>`` or
                ``duplicate_alias:<alias>``.
        """
        text = _normalize_alias(alias)
        key = text.casefold()
        if key in (_text_keys(reserved) | _text_keys(known_games)):
            raise ValueError(f"alias_reserved:{text}")
        with self._session() as conn:
            existing = conn.execute(
                f"{_ALIAS_SELECT} WHERE id = ?",
                (alias_id,),
            ).fetchone()
            if existing is None:
                return None
            try:
                with conn:
                    conn.execute(
                        "UPDATE game_aliases SET alias = ?, alias_key = ? WHERE id = ?",
                        (text, key, alias_id),
                    )
            except sqlite3.IntegrityError:
                raise ValueError(f"duplicate_alias:{text}") from None
            row = conn.execute(
                f"{_ALIAS_SELECT} WHERE id = ?",
                (alias_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def delete_alias(self, alias_id: int) -> bool:
        """Delete one alias row.

        Args:
            alias_id: Primary key of the alias row.

        Returns:
            ``True`` when a row was deleted, ``False`` when it was absent.
        """
        with self._session() as conn, conn:
            cursor = conn.execute(
                "DELETE FROM game_aliases WHERE id = ?",
                (alias_id,),
            )
        return cursor.rowcount > 0

    # -- subscriptions -----------------------------------------------------

    def list_subscriptions(self) -> list[dict]:
        """Return every subscription row ordered by session and game.

        Returns:
            Rows with the database columns ``id``, ``umo``, ``game_id`` and
            ``created_at``.
        """
        with self._session() as conn:
            rows = conn.execute(
                f"{_SUBSCRIPTION_SELECT} ORDER BY umo, game_id",
            ).fetchall()
        return [dict(row) for row in rows]

    def add_subscriptions(
        self,
        umo: str,
        game_ids: Iterable[str] | str,
        known_games: Iterable[str] | str | None = None,
    ) -> list[dict]:
        """Subscribe one session to games, idempotently.

        Existing subscriptions are returned unchanged instead of raising, and
        all requested games are written atomically.

        Args:
            umo: Session UMO in ``platform:type:session`` form.
            game_ids: One game id or an iterable of game ids.
            known_games: Valid game ids. When given, every requested game must
                be part of this collection.

        Returns:
            Rows for all requested subscriptions in request order.

        Raises:
            ValueError: With ``invalid_umo`` or ``unknown_game:<game>``.
        """
        target = _normalize_umo(umo)
        games = _unique_game_ids(game_ids)
        if known_games is not None:
            known = _known_games(known_games)
            for game in games:
                if game not in known:
                    raise ValueError(f"unknown_game:{game}")
        now = int(time.time())
        rows: list[dict] = []
        with self._session() as conn:
            with conn:
                for game in games:
                    row = conn.execute(
                        f"{_SUBSCRIPTION_SELECT} WHERE umo = ? AND game_id = ?",
                        (target, game),
                    ).fetchone()
                    if row is None:
                        cursor = conn.execute(
                            "INSERT INTO subscriptions "
                            "(umo, game_id, created_at) VALUES (?, ?, ?)",
                            (target, game, now),
                        )
                        row = conn.execute(
                            f"{_SUBSCRIPTION_SELECT} WHERE id = ?",
                            (int(cursor.lastrowid),),
                        ).fetchone()
                    if row is not None:
                        rows.append(dict(row))
        return rows

    def remove_subscription(self, subscription_id: int) -> bool:
        """Delete one subscription row.

        Args:
            subscription_id: Primary key of the subscription row.

        Returns:
            ``True`` when a row was deleted, ``False`` when it was absent.
        """
        with self._session() as conn, conn:
            cursor = conn.execute(
                "DELETE FROM subscriptions WHERE id = ?",
                (subscription_id,),
            )
        return cursor.rowcount > 0

    def clear_session(self, umo: str) -> int:
        """Delete every subscription belonging to one session.

        Args:
            umo: Session UMO in ``platform:type:session`` form.

        Returns:
            Number of deleted subscription rows.
        """
        target = _normalize_umo(umo)
        with self._session() as conn, conn:
            cursor = conn.execute(
                "DELETE FROM subscriptions WHERE umo = ?",
                (target,),
            )
        return max(0, cursor.rowcount)

    def migrate_legacy_subscriptions(self, by_game: dict | None) -> int:
        """Import the legacy ``subscriptions.json`` ``by_game`` mapping.

        Existing rows and duplicates are ignored, invalid UMOs are skipped with
        a warning, and the migration can safely run on every startup.

        Args:
            by_game: Legacy mapping of ``game_id`` to a list of UMO strings.

        Returns:
            Number of newly inserted subscription rows.
        """
        if not isinstance(by_game, dict):
            return 0
        now = int(time.time())
        inserted = 0
        with self._session() as conn, conn:
            for raw_game, umos in by_game.items():
                game = str(raw_game or "").strip()
                if not game or not isinstance(umos, (list, tuple, set)):
                    continue
                for raw_umo in umos:
                    try:
                        umo = _normalize_umo(raw_umo)
                    except ValueError:
                        self.logger.warning(
                            "Skipping invalid legacy subscription %r",
                            raw_umo,
                        )
                        continue
                    cursor = conn.execute(
                        "INSERT OR IGNORE INTO subscriptions "
                        "(umo, game_id, created_at) VALUES (?, ?, ?)",
                        (umo, game, now),
                    )
                    if cursor.rowcount > 0:
                        inserted += 1
        return inserted

    # -- metadata ----------------------------------------------------------

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """Read one metadata value.

        Args:
            key: Metadata key.
            default: Value returned when the key is absent.

        Returns:
            The stored string or ``default``.
        """
        with self._session() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?",
                (str(key),),
            ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        """Insert or replace one metadata value.

        Args:
            key: Metadata key.
            value: Metadata value stored as text.
        """
        with self._session() as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (str(key), str(value)),
            )
