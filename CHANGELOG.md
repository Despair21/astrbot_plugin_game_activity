# Changelog

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.1] - 2026-12-13

### Fixed

- Widened the AstrBot upper bound from `<4.30` to `<4.31`; AstrBot 4.30.4 no
  longer rejects the plugin as incompatible, and AstrBot 4.29.4 remains
  supported.

## [0.2.0] - 2026-11-29

### Added

- SQLite storage in `state/activity.db` for game aliases and per-session
  subscriptions (WAL, parameterized SQL, one short-lived connection per
  operation). Aliases are NFKC-normalized, case-insensitively unique and must
  not shadow a game id or an official game name.
- Persistent plugin settings in `state/settings.json` (version 1) covering the
  activity sources, reminder schedule and `output.per_game_messages`. On the
  first start the settings are seeded from the legacy plugin configuration and
  written to disk; later starts read only the settings state.
- Service-level settings API (`settings_dto`, `save_settings_section`) for
  validating and persisting the `sources`, `reminder` and `output` sections,
  including source revalidation, snapshot retention for removed sources and a
  background sync after source changes.
- Admin bootstrap DTO (`admin_bootstrap`, alias `admin_dto`) exposing sessions
  with their subscription rules, aliases, game/source metadata and settings for
  the dashboard management view.
- `output.per_game_messages` toggle surfaced through the effective config and
  the dashboard overview payload.
- Dashboard **管理** tab (admin-only): per-session subscription rules, game
  aliases with tag editing, built-in/custom activity source editing, reminder
  settings and the per-game message output switch.
- Eight admin Web APIs under `/admin/*` (bootstrap, subscription add/remove/
  clear, alias add/update/delete, settings save), all guarded by the dashboard
  session.
- `/活动列表` and `/活动今日` now support two output modes: combined
  subscribed-game counts (default) or one detailed message per game.

### Changed

- Reminder messages are grouped by game (`【游戏】` header once); multiple
  thresholds for one activity are merged into a single
  `（提前 3 天、1 天提醒）` annotation.
- Activity source, reminder and output settings moved out of the plugin config
  page into the dashboard management tab; `_conf_schema.json` keeps the legacy
  `sources`/`reminder` sections marked `invisible` so AstrBot does not delete
  their values during an in-place upgrade, then migrates them into
  `state/settings.json`/SQLite. Visible sections are `general`, `view` and
  `advanced`.
- Game argument resolution accepts admin-configured aliases in addition to the
  canonical id and official name.
- Reminder delivery targets now come from the SQLite subscription store instead
  of the plugin configuration, so the reminder engine receives a
  `game_id -> [umo]` mapping rebuilt after every subscription change.
- Game arguments can be resolved through the alias store
  (`GameActivityService.resolve_game`): canonical id first, then the official
  game name, then a stored alias, all case-insensitive.
- Subscription counts in the dashboard reminder payload are derived from the
  distinct session UMOs stored in SQLite.
- `metadata.yaml` version bumped to 0.2.0; first-run migration writes settings
  and imports legacy subscription state without operator action.

### Removed

- `reminder.target_umos` is no longer part of the effective plugin
  configuration. On first start every valid fixed target is migrated into one
  subscription per current game and recorded under the
  `legacy_targets_migrated` metadata key.
- The legacy JSON subscription state (`state/subscriptions.json`) is migrated
  into `state/activity.db` once and renamed to `subscriptions.json.migrated`;
  the `legacy_subscriptions_migrated` metadata key records the migration.
- Removed the `/活动订阅` and `/活动取消订阅` chat commands; subscriptions are
  managed only by administrators in the dashboard management tab.

### Fixed

- `output.per_game_messages` now also applies to end-of-activity reminders:
  when enabled each subscribed game is delivered as its own message per
  session, ordered by the earliest activity end in the group, with failures
  isolated to the failing game; `max_sends_per_tick` still counts sessions
  (one session with several per-game messages consumes one send). Previously
  the switch only affected `/活动列表` and `/活动今日`, and reminders were
  always merged into one message per session.

## [0.1.0] - 2026-11-17

### Added

- Six built-in game activity sources with conditional HTTP caching, retry
  classification and SSRF-safe DNS pinning.
- Persistent per-game snapshots with stable activity ids, content hashes,
  rename detection, tombstones and cross-source merging.
- `/活动` command group with list, today, detail, status, admin sync,
  subscribe and unsubscribe subcommands.
- Seven dashboard Web APIs (`health`, `overview`, `games`, `activities`,
  `sources`, `sync`, `reminders`) guarded by the dashboard session.
- Single `views/activity` dashboard view (overview, activities, sources,
  reminders) with zh-CN and en-US locales.
- End-before reminder scheduler with per-target retry state, backfill window,
  rate limiting and per-target skip handling.

### Changed

- Reminder delivery no longer skips `qq_official` / `qq_official_webhook` targets
  by UMO prefix; every target is handed to `Context.send_message`. AstrBot 4.29.4
  declares `support_proactive_message=True` and implements proactive
  `send_by_session` for both adapters, which supersedes the outdated [CORE-103]
  "MUST NOT" rule (and the stale `context.send_message` docstring it came from);
  the runtime source wins.
- `metadata.yaml` now declares `qq_official` and `qq_official_webhook` in
  `support_platforms` (18 -> 20).
- Reminder state schema bumped from v1 to v2. On first load, targets previously
  persisted as `skipped/platform_unsupported` (by the removed prefix rule) are
  migrated back to `pending` so they are retried; other skipped targets
  (`grace_expired`, `activity_ended`, ...) are untouched. The migration is
  idempotent because the schema version is persisted.
- Flattened the command set to single-token names (`/活动列表`, `/活动今日`,
  `/活动详情`, `/活动同步`, `/活动状态`, `/活动订阅`, `/活动取消订阅`); the old
  spaced syntax (for example `/活动 列表`) is deprecated and now falls back to
  help. English aliases are now `activity_*`.
- Replaced the bundled `helloworld` template with the game activity plugin
  (`version: 0.1.0`, verified against AstrBot 4.29.4 stable).
- Dashboard times now omit the time zone by default; the new `view.show_timezone`
  option (default off) appends it to every formatted time.
- Reminder status `sent` is labeled 已提交 / Submitted with a muted note that it
  means "handed to the platform adapter", not delivered; sends at least 1 minute
  after the scheduled time carry a 补发 / Catch-up badge. Reminder job facts are
  expanded on demand from a 详情 / Details toggle in the activity cell instead of a
  nested `<details>` or an always-visible row; mobile cards use the same toggle.
- Renamed ambiguous dashboard labels: activities/sources 最近发现/最近成功 →
  同步时间, sources 诊断详情 → 详情 (en-US: Last seen/Last success → Synced at,
  Diagnostics → Details).

### Fixed

- Reminder detail rows are collapsed by default, so each job no longer renders an
  always-visible extra table row. Details DOM ids are index-based
  (`reminder-details-<n>`) and the job key stays in `data-reminder-key`, so keys
  containing `#` or `:` never become CSS selectors.
- New targets added to a fixed reminder session (`target_umos`) or to a game
  subscription are now appended to existing jobs even when the job is already
  `sent`; the job is reopened as `pending` and only the new target is attempted.
  Already-sent targets are never resent.
- Documented the QQ official group cold-start limitation: AstrBot's proactive
  group send depends on an in-process group scene cache, so a cold group may be
  silently skipped by the core while `Context.send_message` still returns `True`;
  a `sent` reminder target is not a platform delivery receipt. The plugin now logs
  one warning per QQ official group send attempt.
