/* Manage tab for the game activity view: subscriptions, aliases, sources,
 * reminder settings and message output. ES module, no dependencies.
 * Every dynamic string is written with textContent (via the `el` helper). */

const UMO_MAX = 255;
const ALIAS_MAX = 32;
const ALIAS_BATCH_MAX = 40;
const SEARCH_MAX = 64;
const SOURCE_ITEMS_MAX = 64;
const REMIND_DAYS_RE = /^\d{1,3}(?:\s*[,，]\s*\d{1,3})*$/;
const TIME_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const GAME_FALLBACK = ["genshin", "starrail", "zenless", "arknights", "endfield", "wuthering_waves"];
const ERROR_MARKERS = [
  "invalid_parameter", "invalid_umo", "unknown_game", "invalid_alias", "alias_reserved", "duplicate_alias",
  "settings_section_invalid", "settings_invalid", "source_invalid", "not_found",
  "internal_error", "unauthorized",
];
const CUSTOM_SOURCE_TEMPLATE = {
  source_id: "custom_source",
  game_name: "",
  url: "https://example.com/activities.json",
  adapter: "generic_json",
  priority: 100,
  timezone: "Asia/Shanghai",
  map_activities: "activities",
  map_name: "name",
  map_description: "description",
  map_start: "startTime",
  map_end: "endTime",
  map_cover: "cover",
};

/**
 * Build the manage-tab panel controller.
 *
 * @param {object} ctx Shared helpers supplied by app.js: el, t, fmt, clear,
 *   svgIcon, apiGet, apiPost, toast, showToast, renderSkeletonPanel, panel,
 *   openConfirm.
 * @returns {{bind: Function, load: Function, render: Function, hasData: Function}}
 *   The panel controller used by app.js.
 */
export function createAdminPanel(ctx) {
  const el = ctx.el;
  const t = ctx.t;
  const fmt = ctx.fmt;
  const clear = ctx.clear;
  const apiGet = ctx.apiGet;
  const apiPost = ctx.apiPost;
  const notify = ctx.toast || ctx.showToast;
  const openConfirm = ctx.openConfirm;
  const root = () => ctx.panel();

  const state = {
    data: null,
    loading: false,
    error: null,
    busy: false,
    sessionQuery: "",
    selectedUmo: "",
    reminderTestUmo: "",
    aliasEditing: null,
    aliasDrafts: {},
    aliasErrors: {},
    sourceError: "",
    reminderError: "",
    outputError: "",
    focusSearch: false,
    drawer: null,
  };

  /* -- small helpers ---------------------------------------------------- */

  function str(value) {
    if (typeof value === "string") return value;
    if (value === null || value === undefined) return "";
    return String(value);
  }

  function int(value) {
    const parsed = typeof value === "number" ? value : Number(value);
    return Number.isFinite(parsed) ? Math.trunc(parsed) : 0;
  }

  function $(id) { return document.getElementById(id); }

  function gameMeta(gameId) {
    if (!state.data) return null;
    return state.data.games.find((game) => game.gameId === gameId) || null;
  }

  function gameName(gameId) {
    const meta = gameMeta(gameId);
    if (meta && meta.name) return meta.name;
    return t("games." + gameId, gameId);
  }

  function dateText(seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) return t("common.na", "—");
    try {
      return new Intl.DateTimeFormat(undefined, {
        year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hour12: false,
      }).format(new Date(seconds * 1000));
    } catch (error) {
      return new Date(seconds * 1000).toISOString();
    }
  }

  function isCustomSource(entry) {
    if (!entry || typeof entry !== "object") return false;
    if (str(entry.source_id).trim()) return true;
    if (str(entry.adapter) === "generic_json") return true;
    return Object.keys(entry).some((key) => key.startsWith("map_"));
  }

  function sourceName(entry) {
    if (!entry || typeof entry !== "object") return t("common.na", "—");
    if (isCustomSource(entry)) {
      return str(entry.source_id) || str(entry.game_name) || t("manage.sources.custom", "自定义 JSON");
    }
    const game = str(entry.game);
    return game ? gameName(game) + " · " + game : t("manage.sources.preset", "内置源");
  }

  function parseAliases(text) {
    const seen = new Set();
    return String(text || "")
      .split(/[,，、\n\r]+/)
      .map((item) => item.trim())
      .filter((item) => {
        if (!item) return false;
        const key = item.toLowerCase();
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      })
      .slice(0, ALIAS_BATCH_MAX);
  }

  function validUmo(text) {
    const value = String(text || "").trim();
    if (!value || value.length > UMO_MAX || /\s/.test(value)) return false;
    const parts = value.split(":");
    return parts.length === 3 && parts.every((part) => Boolean(part));
  }

  function errorInfo(error) {
    const message = error && error.message ? String(error.message) : String(error || "");
    const base = message.split(":", 1)[0].trim();
    const value = message.slice(base.length + 1).trim();
    if (base === "unauthorized") return { kind: "auth", marker: base, message, value };
    if (ERROR_MARKERS.includes(base)) return { kind: "known", marker: base, message, value };
    return { kind: "unknown", marker: "", message, value };
  }

  function errorText(info) {
    if (!info) return "";
    if (info.kind === "auth") return t("manage.auth.body", "请以管理员身份登录 AstrBot WebUI 后重试。");
    if (info.marker === "unauthorized") return t("manage.errors.unauthorized", "需要管理员权限。");
    if (info.marker === "internal_error") return t("manage.errors.internal_error", "服务暂时不可用，请稍后重试。");
    if (info.marker === "not_found") return t("manage.errors.not_found", "记录不存在，列表已刷新。");
    if (info.marker && ERROR_MARKERS.includes(info.marker) && info.marker !== "internal_error") {
      return fmt("manage.errors." + info.marker, { value: info.value }, info.message);
    }
    return fmt("manage.errors.unknown", { message: info.message }, "操作失败：{message}");
  }

  function setBusy(button, busy) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.busyLabel) button.dataset.busyLabel = button.textContent || "";
      button.textContent = t("manage.working", "处理中…");
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      return;
    }
    if (!button.isConnected) return;
    if (button.dataset.busyLabel !== undefined) {
      button.textContent = button.dataset.busyLabel;
      delete button.dataset.busyLabel;
    }
    button.disabled = false;
    button.removeAttribute("aria-busy");
  }

  function section(titleKey, titleFallback, hintKey, hintFallback, actions, body) {
    const head = el("div", { className: "c-admin__head" },
      el("div", { className: "c-admin__headtext" },
        el("h2", { className: "c-admin__title", text: t(titleKey, titleFallback) }),
        el("p", { className: "c-admin__hint", text: t(hintKey, hintFallback) })),
      actions ? el("div", { className: "c-admin__actions" }, actions) : null);
    return el("section", { className: "c-admin__section" }, head, body);
  }

  function errorLine(message, hidden) {
    const node = el("p", { className: "c-admin__inline-error", role: "alert" });
    node.textContent = message || "";
    node.hidden = !message || Boolean(hidden);
    return node;
  }

  function actionButton(label, attrs, primary) {
    return el("button", Object.assign({
      type: "button",
      className: "c-btn c-btn--small" + (primary ? " c-btn--primary" : ""),
      text: label,
    }, attrs || {}));
  }

  function stat(label, value) {
    return el("div", { className: "c-admin-stat" },
      el("span", { className: "c-admin-stat__value", text: String(value) }),
      el("span", { className: "c-admin-stat__label", text: label }));
  }

  /* -- payload normalization -------------------------------------------- */

  function normalizeBootstrap(raw) {
    const payload = raw && typeof raw === "object" ? raw : {};
    const sessions = (Array.isArray(payload.sessions) ? payload.sessions : [])
      .map((entry) => {
        const row = entry && typeof entry === "object" ? entry : {};
        const rules = (Array.isArray(row.rules) ? row.rules : [])
          .map((rule) => {
            const item = rule && typeof rule === "object" ? rule : {};
            return {
              id: int(item.id),
              gameId: str(item.game_id),
              gameName: str(item.game_name),
              createdAt: int(item.created_at),
            };
          })
          .filter((rule) => rule.id > 0 && rule.gameId);
        return { umo: str(row.umo), rules };
      })
      .filter((session) => session.umo);
    const aliases = (Array.isArray(payload.aliases) ? payload.aliases : [])
      .map((entry) => {
        const row = entry && typeof entry === "object" ? entry : {};
        return { id: int(row.id), gameId: str(row.game_id), alias: str(row.alias), createdAt: int(row.created_at) };
      })
      .filter((row) => row.id > 0 && row.alias);
    const games = (Array.isArray(payload.games) ? payload.games : [])
      .map((entry) => {
        const row = entry && typeof entry === "object" ? entry : {};
        return {
          gameId: str(row.game_id),
          name: str(row.name),
          sourceCount: int(row.source_count),
          enabledSourceCount: int(row.enabled_source_count),
        };
      })
      .filter((game) => game.gameId);
    const featuresRaw = payload.features && typeof payload.features === "object" ? payload.features : {};
    const settingsRaw = payload.settings && typeof payload.settings === "object" ? payload.settings : {};
    const reminderRaw = settingsRaw.reminder && typeof settingsRaw.reminder === "object" ? settingsRaw.reminder : {};
    const outputRaw = settingsRaw.output && typeof settingsRaw.output === "object" ? settingsRaw.output : {};
    const sources = (Array.isArray(settingsRaw.sources) ? settingsRaw.sources : [])
      .filter((entry) => entry && typeof entry === "object" && !Array.isArray(entry))
      .slice(0, SOURCE_ITEMS_MAX)
      .map((entry) => Object.assign({}, entry));
    return {
      sessions,
      aliases,
      games,
      features: { reminderTest: featuresRaw.reminder_test === true },
      settings: {
        sources,
        warnings: (Array.isArray(settingsRaw.source_warnings) ? settingsRaw.source_warnings : []).map(str).filter(Boolean),
        reminder: {
          enabled: reminderRaw.enabled !== false,
          days: str(reminderRaw.remind_days_before) || "3,1",
          time: str(reminderRaw.remind_time) || "10:00",
          grace: int(reminderRaw.max_grace_hours),
          maxSends: int(reminderRaw.max_sends_per_tick) || 5,
        },
        output: { perGameMessages: outputRaw.per_game_messages === true },
      },
    };
  }

  /* -- load and render --------------------------------------------------- */

  function hasData() { return Boolean(state.data); }

  async function load(force) {
    if (state.loading) return true;
    if (state.data && !force) return true;
    state.loading = true;
    const panel = root();
    if (panel) panel.setAttribute("aria-busy", "true");
    try {
      const data = normalizeBootstrap(await apiGet("admin/bootstrap"));
      state.data = data;
      if (data.sessions.length && !data.sessions.some((session) => session.umo === state.selectedUmo)) {
        state.selectedUmo = data.sessions[0].umo;
      }
      if (data.sessions.length && !data.sessions.some((session) => session.umo === state.reminderTestUmo)) {
        state.reminderTestUmo = data.sessions[0].umo;
      }
      state.error = null;
    } catch (error) {
      state.error = errorInfo(error);
      // A lost dashboard session must replace the panel with the auth notice;
      // other refresh failures keep the last good data visible.
      if (state.error.kind === "auth") {
        state.data = null;
        state.selectedUmo = "";
      }
    } finally {
      state.loading = false;
    }
    render();
    return true;
  }

  function renderState(panel) {
    panel.setAttribute("aria-busy", "false");
    if (state.error) {
      clear(panel);
      const auth = state.error.kind === "auth";
      const retry = actionButton(t("manage.retry", "重试"), { dataset: { adminRetry: "1" } }, true);
      panel.append(el("div", { className: "c-admin-state", role: "status" },
        el("h2", { className: "c-admin-state__title", text: auth
          ? t("manage.auth.title", "需要管理员权限")
          : t("manage.loadFailedTitle", "管理数据加载失败") }),
        el("p", { className: "c-admin-state__body", text: errorText(state.error) }),
        retry));
      return;
    }
    ctx.renderSkeletonPanel("manage", 6);
  }

  function render() {
    const panel = root();
    if (!panel) return;
    if (!state.data) { renderState(panel); return; }
    clear(panel);
    panel.setAttribute("aria-busy", "false");
    const sections = [
      renderSessions(),
      renderAliases(),
      renderSources(),
      renderReminderSettings(),
      renderOutputSettings(),
      renderReminderTest(),
    ].filter(Boolean);
    panel.append(...sections);
    if (state.focusSearch) {
      state.focusSearch = false;
      focusInput(panel.querySelector("[data-admin-session-search]"));
    }
    if (state.aliasEditing) {
      focusInput(panel.querySelector('[data-admin-alias-edit-input][data-id="' + state.aliasEditing.id + '"]'), true);
    }
  }

  function focusInput(input, select) {
    if (!input) return;
    try {
      input.focus({ preventScroll: true });
      if (select) input.select();
      else {
        const length = input.value.length;
        input.setSelectionRange(length, length);
      }
    } catch (error) { /* focus is best effort */ }
  }

  /* -- sessions ---------------------------------------------------------- */

  function filteredSessions() {
    const query = state.sessionQuery.trim().toLowerCase();
    if (!query) return state.data.sessions;
    return state.data.sessions.filter((session) => {
      if (session.umo.toLowerCase().includes(query)) return true;
      return session.rules.some((rule) =>
        rule.gameId.toLowerCase().includes(query) || gameName(rule.gameId).toLowerCase().includes(query));
    });
  }

  function selectedSession() {
    if (!state.data) return null;
    return state.data.sessions.find((session) => session.umo === state.selectedUmo) || null;
  }

  function renderSessions() {
    const sessions = state.data.sessions;
    const rules = sessions.reduce((total, session) => total + session.rules.length, 0);
    const games = new Set();
    for (const session of sessions) for (const rule of session.rules) games.add(rule.gameId);
    const body = el("div", { className: "c-admin-sessions" });
    const list = el("div", { className: "c-admin-sessions__list" });
    const search = el("input", {
      className: "c-input c-admin-search",
      type: "search",
      id: "admin-session-search",
      maxlength: String(SEARCH_MAX),
      autocomplete: "off",
      placeholder: t("manage.sessions.searchPlaceholder", "筛选 UMO 或游戏"),
      "aria-label": t("manage.sessions.searchLabel", "搜索会话"),
      dataset: { adminSessionSearch: "1" },
      value: state.sessionQuery,
    });
    list.append(el("div", { className: "c-field c-field--search" }, search));
    const visible = filteredSessions();
    if (!sessions.length) {
      list.append(el("p", { className: "c-admin__muted", text: t("manage.sessions.empty", "暂无订阅会话") }));
    } else if (!visible.length) {
      list.append(el("p", { className: "c-admin__muted", text: t("manage.sessions.noMatch", "没有匹配的会话") }));
    }
    for (const session of visible) {
      const active = session.umo === state.selectedUmo;
      const item = el("button", {
        type: "button",
        className: "c-session" + (active ? " is-active" : ""),
        "aria-pressed": active ? "true" : "false",
        dataset: { adminSelectSession: session.umo, focusKey: "session-" + session.umo },
      },
        el("span", { className: "c-session__umo c-mono", text: session.umo }),
        el("span", { className: "c-session__meta", text: fmt("manage.sessions.ruleCount", { count: session.rules.length }, "{count} 条规则") }));
      list.append(item);
    }

    const detail = el("div", { className: "c-admin-sessions__detail" });
    const addButton = actionButton(t("manage.sessions.add", "添加订阅"), { dataset: { adminAddSub: "1" } }, true);
    const session = selectedSession();
    if (!session) {
      detail.append(el("p", { className: "c-admin__muted", text: sessions.length
        ? t("manage.sessions.selectHint", "选择左侧会话查看订阅规则。")
        : t("manage.sessions.emptyBody", "添加订阅后，提醒会发送到对应会话。") }));
      if (!sessions.length) detail.append(addButton);
    } else {
      const clearButton = actionButton(t("manage.sessions.clear", "清空会话"), { dataset: { adminClearSession: "1" } });
      clearButton.disabled = session.rules.length === 0;
      detail.append(
        el("div", { className: "c-admin-sessions__head" },
          el("div", { className: "c-admin-sessions__title" },
            el("h3", { className: "c-admin-sessions__umo c-mono", text: session.umo }),
            el("p", { className: "c-admin__muted", text: fmt("manage.sessions.ruleCount", { count: session.rules.length }, "{count} 条规则") })),
          el("div", { className: "c-admin__actions" }, addButton, clearButton)),
      );
      if (!session.rules.length) {
        detail.append(el("p", { className: "c-admin__muted", text: t("manage.sessions.noRules", "该会话没有订阅规则。") }));
      } else {
        const table = el("table", { className: "c-table c-table--admin-rules" });
        table.append(el("thead", {}, el("tr", {},
          el("th", { scope: "col", text: t("manage.sessions.table.game", "游戏") }),
          el("th", { scope: "col", text: t("manage.sessions.table.created", "订阅时间") }),
          el("th", { scope: "col", text: t("manage.sessions.table.actions", "操作") }))));
        const tbody = el("tbody", {});
        for (const rule of session.rules) {
          tbody.append(el("tr", {},
            el("td", {}, el("span", { className: "c-admin-rule__game", text: gameName(rule.gameId) }),
              el("span", { className: "c-admin-rule__id c-mono", text: rule.gameId })),
            el("td", { className: "c-table__muted", text: dateText(rule.createdAt) }),
            el("td", {}, actionButton(t("manage.sessions.remove", "移除"), {
              dataset: { adminRemoveRule: String(rule.id), game: rule.gameId },
              "aria-label": fmt("manage.sessions.removeAria", { game: gameName(rule.gameId) }, "移除 {game} 订阅"),
            }))));
        }
        table.append(tbody);
        detail.append(el("div", { className: "c-tablewrap" }, table));
      }
    }

    body.append(el("div", { className: "c-admin-stats" },
      stat(t("manage.stats.sessions", "订阅会话"), sessions.length),
      stat(t("manage.stats.rules", "订阅规则"), rules),
      stat(t("manage.stats.games", "已订阅游戏"), games.size)),
    el("div", { className: "c-admin-sessions__grid" }, list, detail));
    return section(
      "manage.sessions.title", "会话订阅",
      "manage.sessions.hint", "管理每个会话订阅的游戏；提醒仅发送给已订阅会话。",
      null, body,
    );
  }

  /* -- aliases ----------------------------------------------------------- */

  function aliasesFor(gameId) {
    return state.data.aliases
      .filter((row) => row.gameId === gameId)
      .sort((left, right) => left.id - right.id);
  }

  function aliasChip(row, gameId) {
    if (state.aliasEditing && state.aliasEditing.id === row.id) {
      const input = el("input", {
        className: "c-input c-admin-alias__input",
        type: "text",
        maxlength: String(ALIAS_MAX),
        id: "admin-alias-edit-" + row.id,
        "aria-label": t("manage.aliases.edit", "编辑"),
        dataset: { adminAliasEditInput: "1", id: String(row.id), game: gameId },
        value: state.aliasEditing.text,
      });
      return el("span", { className: "c-aliaschip c-aliaschip--editing" },
        input,
        actionButton(t("manage.aliases.save", "保存"), { dataset: { adminAliasSave: String(row.id), game: gameId } }, true),
        actionButton(t("manage.aliases.cancel", "取消"), { dataset: { adminAliasCancel: "1" } }));
    }
    return el("span", { className: "c-aliaschip" },
      el("span", { className: "c-aliaschip__text", text: row.alias }),
      el("button", {
        type: "button",
        className: "c-aliaschip__btn",
        "aria-label": fmt("manage.aliases.editAria", { alias: row.alias }, "编辑缩写 {alias}"),
        text: t("manage.aliases.edit", "编辑"),
        dataset: { adminAliasEdit: String(row.id), game: gameId, alias: row.alias },
      }),
      el("button", {
        type: "button",
        className: "c-aliaschip__btn c-aliaschip__btn--danger",
        "aria-label": fmt("manage.aliases.deleteAria", { alias: row.alias }, "删除缩写 {alias}"),
        text: "×",
        dataset: { adminAliasDelete: String(row.id), game: gameId, alias: row.alias },
      }));
  }

  function aliasGameRow(game) {
    const rows = aliasesFor(game.gameId);
    const chips = el("div", { className: "c-aliaschips" });
    if (!rows.length) chips.append(el("span", { className: "c-admin__muted", text: t("manage.aliases.noAliases", "暂无缩写") }));
    for (const row of rows) chips.append(aliasChip(row, game.gameId));
    const draft = state.aliasDrafts[game.gameId] || "";
    const input = el("input", {
      className: "c-input c-admin-alias__new",
      type: "text",
      maxlength: String(ALIAS_MAX * ALIAS_BATCH_MAX),
      id: "admin-alias-input-" + game.gameId,
      autocomplete: "off",
      placeholder: t("manage.aliases.addPlaceholder", "输入缩写，如：星铁，崩铁"),
      "aria-label": fmt("manage.aliases.addAria", { game: game.name || game.gameId }, "为 {game} 添加缩写"),
      dataset: { adminAliasInput: "1", game: game.gameId },
      value: draft,
    });
    const add = actionButton(t("manage.aliases.add", "添加"), {
      dataset: { adminAliasAdd: "1", game: game.gameId },
    }, true);
    const row = el("div", { className: "c-admin-alias", dataset: { adminAliasGame: game.gameId } },
      el("div", { className: "c-admin-alias__head" },
        el("div", { className: "c-admin-alias__title" },
          el("span", { className: "c-admin-alias__name", text: game.name || gameName(game.gameId) }),
          el("span", { className: "c-admin-alias__id c-mono", text: game.gameId }),
          el("span", { className: "c-admin__muted", text: fmt("manage.aliases.sourceCount", { count: game.sourceCount }, "{count} 个活动源") })),
        el("span", { className: "c-admin-alias__count", text: fmt("manage.aliases.count", { count: rows.length }, "{count} 个缩写") })),
      chips,
      el("div", { className: "c-admin-alias__form" }, input, add,
        el("span", { className: "c-admin__muted c-admin-alias__batch", text: t("manage.aliases.batchHint", "支持 , ， 、 与换行批量添加") })),
      errorLine(state.aliasErrors[game.gameId]));
    return row;
  }

  function renderAliases() {
    const games = state.data.games;
    const body = el("div", { className: "c-admin-aliases" });
    if (!games.length) {
      body.append(el("p", { className: "c-admin__muted", text: t("manage.aliases.emptyBody", "配置活动源后即可添加游戏缩写。") }));
    } else {
      for (const game of games) body.append(aliasGameRow(game));
    }
    return section(
      "manage.aliases.title", "游戏缩写",
      "manage.aliases.hint", "为游戏添加可识别的缩写；多个缩写用逗号、顿号或换行分隔。",
      null, body,
    );
  }

  /* -- sources ----------------------------------------------------------- */

  function renderSources() {
    const settings = state.data.settings;
    const body = el("div", { className: "c-admin-sources" });
    if (settings.warnings.length) {
      body.append(el("p", { className: "c-admin__warning", role: "status", text: fmt("manage.sources.warnings", { message: settings.warnings.join("; ") }, "活动源提示：{message}") }));
    }
    const addButton = actionButton(t("manage.sources.add", "添加活动源"), { dataset: { adminSourceAdd: "1" } }, true);
    if (!settings.sources.length) {
      body.append(el("p", { className: "c-admin__muted", text: t("manage.sources.emptyBody", "添加内置或自定义 JSON 活动源。") }));
    }
    settings.sources.forEach((entry, index) => {
      const custom = isCustomSource(entry);
      const enabled = entry.enabled !== false;
      const facts = el("dl", { className: "c-facts c-admin-source__facts" });
      if (custom) {
        facts.append(el("dt", { text: t("manage.sources.sourceId", "源标识") }), el("dd", { className: "c-mono", text: str(entry.source_id) || t("common.na", "—") }));
        facts.append(el("dt", { text: t("manage.sources.gameName", "游戏名") }), el("dd", { text: str(entry.game_name) || t("common.na", "—") }));
      } else {
        facts.append(el("dt", { text: t("manage.sources.game", "游戏") }), el("dd", { text: gameName(str(entry.game)) }));
      }
      facts.append(el("dt", { text: t("manage.sources.priority", "优先级") }), el("dd", { text: str(entry.priority) || "100" }));
      facts.append(el("dt", { text: t("manage.sources.url", "URL") }), el("dd", { className: "c-mono c-admin-source__url", text: str(entry.url) || t("manage.sources.builtinUrl", "内置地址") }));
      facts.append(el("dt", { text: t("manage.sources.timezone", "时区") }), el("dd", { text: str(entry.timezone) || "Asia/Shanghai" }));
      facts.append(el("dt", { text: t("manage.sources.adapter", "适配器") }), el("dd", { className: "c-mono", text: str(entry.adapter) || "generic_json" }));
      body.append(el("article", { className: "c-admin-source" },
        el("div", { className: "c-admin-source__head" },
          el("div", { className: "c-admin-source__title" },
            el("span", { className: "c-status c-status--" + (enabled ? "ok" : "neutral") },
              el("span", { className: "c-status__dot", "aria-hidden": "true" }),
              el("span", { text: enabled ? t("manage.sources.enabled", "启用中") : t("manage.sources.disabled", "已禁用") })),
            el("span", { className: "c-admin-source__name", text: sourceName(entry) }),
            el("span", { className: "c-admin-source__kind", text: custom
              ? t("manage.sources.custom", "自定义 JSON")
              : t("manage.sources.preset", "内置源") })),
          el("div", { className: "c-admin__actions" },
            actionButton(t("manage.sources.edit", "编辑"), { dataset: { adminSourceEdit: String(index) } }),
            actionButton(t("manage.sources.delete", "删除"), { dataset: { adminSourceDelete: String(index) } }))),
        facts));
    });
    if (state.sourceError) body.append(errorLine(state.sourceError));
    return section(
      "manage.sources.title", "活动源",
      "manage.sources.hint", "活动源决定同步哪些游戏；保存后可能自动触发一次同步。",
      addButton, body,
    );
  }

  /* -- reminder settings ------------------------------------------------- */

  function renderReminderSettings() {
    const reminder = state.data.settings.reminder;
    const form = el("div", { className: "c-admin-form" });
    const enabled = el("input", { type: "checkbox", id: "admin-reminder-enabled", className: "c-checkbox" });
    enabled.checked = reminder.enabled;
    form.append(el("label", { className: "c-admin-check", htmlFor: "admin-reminder-enabled" }, enabled,
      el("span", { text: t("manage.reminder.enabled", "启用提醒") })));

    const days = el("input", {
      className: "c-input", type: "text", id: "admin-reminder-days", maxlength: "32",
      value: reminder.days, inputMode: "numeric",
      placeholder: t("manage.reminder.daysPlaceholder", "3,1"),
    });
    form.append(el("div", { className: "c-field" },
      el("label", { className: "c-field__label", htmlFor: "admin-reminder-days", text: t("manage.reminder.days", "提前天数") }), days,
      el("p", { className: "c-admin__muted", text: t("manage.reminder.daysHint", "逗号分隔，如 3,1 表示结束前 3 天与 1 天各提醒一次。") })));

    const time = el("input", {
      className: "c-input", type: "text", id: "admin-reminder-time", maxlength: "5",
      value: reminder.time, inputMode: "numeric", placeholder: "10:00",
    });
    form.append(el("div", { className: "c-field" },
      el("label", { className: "c-field__label", htmlFor: "admin-reminder-time", text: t("manage.reminder.time", "提醒时刻") }), time,
      el("p", { className: "c-admin__muted", text: t("manage.reminder.timeHint", "HH:MM，按活动源时区。") })));

    const grace = el("input", {
      className: "c-input", type: "number", id: "admin-reminder-grace", min: "0", max: "168", step: "1",
      value: String(reminder.grace),
    });
    form.append(el("div", { className: "c-field" },
      el("label", { className: "c-field__label", htmlFor: "admin-reminder-grace", text: t("manage.reminder.grace", "补发窗口（小时）") }), grace));

    const maxSends = el("input", {
      className: "c-input", type: "number", id: "admin-reminder-maxsends", min: "1", max: "20", step: "1",
      value: String(reminder.maxSends),
    });
    form.append(el("div", { className: "c-field" },
      el("label", { className: "c-field__label", htmlFor: "admin-reminder-maxsends", text: t("manage.reminder.maxSends", "每轮最多发送会话数") }), maxSends));

    const error = errorLine(state.reminderError);
    const save = actionButton(t("manage.reminder.save", "保存提醒设置"), { dataset: { adminReminderSave: "1" } }, true);
    form.append(error, el("div", { className: "c-admin-form__actions" }, save));
    return section(
      "manage.reminder.title", "提醒设置",
      "manage.reminder.hint", "活动结束前按设定天数与时刻提醒订阅会话。",
      null, form,
    );
  }

  /* -- message output ---------------------------------------------------- */

  function renderOutputSettings() {
    const output = state.data.settings.output;
    const form = el("div", { className: "c-admin-form" });
    const toggle = el("input", { type: "checkbox", id: "admin-output-pergame", className: "c-checkbox" });
    toggle.checked = output.perGameMessages;
    form.append(el("label", { className: "c-admin-check", htmlFor: "admin-output-pergame" }, toggle,
      el("span", { text: t("manage.output.perGame", "按游戏分条发送") }),
      el("span", { className: "c-admin__muted", text: t("manage.output.perGameHint", "开启后 /活动 指令与结束提醒均按游戏分条发送；关闭时合并为一个气泡。") })));
    const error = errorLine(state.outputError);
    const save = actionButton(t("manage.output.save", "保存消息输出设置"), { dataset: { adminOutputSave: "1" } }, true);
    form.append(error, el("div", { className: "c-admin-form__actions" }, save));
    return section(
      "manage.output.title", "消息输出",
      "manage.output.hint", "控制 /活动 指令与结束提醒的合并方式。",
      null, form,
    );
  }

  /* -- reminder test ----------------------------------------------------- */

  function renderReminderTest() {
    // The backend advertises this capability through admin/bootstrap; when it
    // is absent or false the whole section stays out of the DOM.
    if (state.data.features.reminderTest !== true) return null;
    const sessions = state.data.sessions;
    const form = el("div", { className: "c-admin-form" });
    const select = el("select", {
      className: "c-select",
      id: "admin-reminder-test-umo",
      "aria-label": t("manage.reminderTest.selectLabel", "测试会话"),
      dataset: { adminReminderTestSelect: "1" },
    });
    if (!sessions.length) {
      select.append(el("option", { value: "", text: t("manage.reminderTest.empty", "暂无订阅会话"), disabled: true }));
      select.disabled = true;
    } else {
      for (const session of sessions) {
        select.append(el("option", {
          value: session.umo,
          text: fmt("manage.reminderTest.option", { umo: session.umo, count: session.rules.length }, "{umo}（{count} 条规则）"),
        }));
      }
      select.value = sessions.some((session) => session.umo === state.reminderTestUmo)
        ? state.reminderTestUmo
        : sessions[0].umo;
    }
    const send = actionButton(t("manage.reminderTest.send", "强制推送结束提醒"), { dataset: { adminReminderTestSend: "1" } }, true);
    send.disabled = !sessions.length;
    form.append(
      el("div", { className: "c-field" },
        el("label", { className: "c-field__label", htmlFor: "admin-reminder-test-umo", text: t("manage.reminderTest.selectLabel", "测试会话") }),
        select),
      el("div", { className: "c-admin-form__actions" }, send),
    );
    return section(
      "manage.reminderTest.title", "提醒测试",
      "manage.reminderTest.hint", "测试消息会直接发送到所选会话，请确认。",
      null, form,
    );
  }

  /* -- mutations --------------------------------------------------------- */

  async function addSubscriptions(umo, gameIds, button, error) {
    setBusy(button, true);
    try {
      await apiPost("admin/subscriptions", { umo, game_ids: gameIds });
      state.selectedUmo = umo;
      notify(fmt("manage.sessions.added", { count: gameIds.length }, "已添加 {count} 条订阅"));
      closeDrawer();
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      if (error) { error.textContent = message; error.hidden = false; }
      notify(message);
    } finally {
      setBusy(button, false);
    }
  }

  async function removeRule(id) {
    try {
      await apiPost("admin/subscriptions/remove", { id });
      notify(t("manage.sessions.removed", "已移除订阅"));
      await load(true);
    } catch (failure) {
      notify(errorText(errorInfo(failure)));
    }
  }

  async function clearSession(umo) {
    try {
      await apiPost("admin/subscriptions/clear", { umo });
      notify(t("manage.sessions.cleared", "已清空该会话的订阅"));
      await load(true);
    } catch (failure) {
      notify(errorText(errorInfo(failure)));
    }
  }

  async function addAliases(gameId, aliases, button, error) {
    if (!aliases.length) {
      if (error) { error.textContent = t("manage.aliases.invalidAlias", "缩写不能为空、不能含空格，且最多 32 个字符。"); error.hidden = false; }
      return;
    }
    setBusy(button, true);
    try {
      await apiPost("admin/aliases", { game_id: gameId, aliases });
      state.aliasDrafts[gameId] = "";
      delete state.aliasErrors[gameId];
      notify(fmt("manage.aliases.added", { count: aliases.length }, "已添加 {count} 个缩写"));
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      state.aliasErrors[gameId] = message;
      render();
      notify(message);
    } finally {
      setBusy(button, false);
    }
  }

  async function updateAlias(id, gameId, alias) {
    const text = String(alias || "").trim();
    if (!text) {
      state.aliasErrors[gameId] = t("manage.aliases.invalidAlias", "缩写不能为空、不能含空格，且最多 32 个字符。");
      render();
      return;
    }
    try {
      await apiPost("admin/aliases/update", { id, alias: text });
      state.aliasEditing = null;
      delete state.aliasErrors[gameId];
      notify(t("manage.aliases.updated", "已更新缩写"));
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      state.aliasErrors[gameId] = message;
      state.aliasEditing = null;
      render();
      notify(message);
    }
  }

  async function deleteAlias(id, gameId) {
    try {
      await apiPost("admin/aliases/delete", { id });
      if (state.aliasEditing && state.aliasEditing.id === id) state.aliasEditing = null;
      delete state.aliasErrors[gameId];
      notify(t("manage.aliases.deleted", "已删除缩写"));
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      state.aliasErrors[gameId] = message;
      render();
      notify(message);
    }
  }

  async function saveSources(entries, button, error) {
    setBusy(button, true);
    try {
      await apiPost("admin/settings", { section: "sources", value: entries });
      state.sourceError = "";
      notify(t("manage.sources.saved", "活动源已保存，可能正在同步"));
      closeDrawer();
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      state.sourceError = message;
      if (error) { error.textContent = message; error.hidden = false; }
      else render();
      notify(message);
    } finally {
      setBusy(button, false);
    }
  }

  async function saveReminder(button, error) {
    const days = $("admin-reminder-days");
    const time = $("admin-reminder-time");
    const grace = $("admin-reminder-grace");
    const maxSends = $("admin-reminder-maxsends");
    const enabled = $("admin-reminder-enabled");
    if (!days || !time || !grace || !maxSends || !enabled) return;
    const daysText = days.value.trim();
    if (!REMIND_DAYS_RE.test(daysText)) {
      state.reminderError = t("manage.reminder.invalidDays", "提前天数需为逗号分隔的正整数。");
      if (error) { error.textContent = state.reminderError; error.hidden = false; }
      return;
    }
    const timeText = time.value.trim();
    if (!TIME_RE.test(timeText)) {
      state.reminderError = t("manage.reminder.invalidTime", "提醒时刻格式应为 HH:MM。");
      if (error) { error.textContent = state.reminderError; error.hidden = false; }
      return;
    }
    const graceValue = Number(grace.value);
    const maxSendsValue = Number(maxSends.value);
    if (!Number.isFinite(graceValue) || graceValue < 0 || graceValue > 168) {
      state.reminderError = t("manage.reminder.invalidGrace", "补发窗口需为 0-168 的整数。");
      if (error) { error.textContent = state.reminderError; error.hidden = false; }
      return;
    }
    if (!Number.isFinite(maxSendsValue) || maxSendsValue < 1 || maxSendsValue > 20) {
      state.reminderError = t("manage.reminder.invalidMaxSends", "每轮发送会话数需为 1-20 的整数。");
      if (error) { error.textContent = state.reminderError; error.hidden = false; }
      return;
    }
    setBusy(button, true);
    try {
      await apiPost("admin/settings", {
        section: "reminder",
        value: {
          enabled: enabled.checked,
          remind_days_before: daysText,
          remind_time: timeText,
          max_grace_hours: Math.trunc(graceValue),
          max_sends_per_tick: Math.trunc(maxSendsValue),
        },
      });
      state.reminderError = "";
      notify(t("manage.reminder.saved", "提醒设置已保存"));
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      state.reminderError = message;
      if (error) { error.textContent = message; error.hidden = false; }
      notify(message);
    } finally {
      setBusy(button, false);
    }
  }

  async function saveOutput(button, error) {
    const toggle = $("admin-output-pergame");
    if (!toggle) return;
    setBusy(button, true);
    try {
      await apiPost("admin/settings", {
        section: "output",
        value: { per_game_messages: toggle.checked },
      });
      state.outputError = "";
      notify(t("manage.output.saved", "消息输出设置已保存"));
      await load(true);
    } catch (failure) {
      const message = errorText(errorInfo(failure));
      state.outputError = message;
      if (error) { error.textContent = message; error.hidden = false; }
      notify(message);
    } finally {
      setBusy(button, false);
    }
  }

  const REMINDER_TEST_ERROR_KEYS = {
    reminder_test_disabled: ["manage.reminderTest.errors.disabled", "提醒测试按钮已在插件配置中关闭。"],
    no_subscriptions: ["manage.reminderTest.errors.noSubscriptions", "该会话没有订阅规则，无法发送测试提醒。"],
    no_activities: ["manage.reminderTest.errors.noActivities", "该会话订阅的游戏当前没有可提醒的活动。"],
    platform_not_found: ["manage.reminderTest.errors.platformNotFound", "未找到对应的平台适配器，测试提醒未发送。"],
  };

  function reminderTestErrorText(error) {
    const message = error && error.message ? String(error.message) : String(error || "");
    const index = message.indexOf(":");
    const marker = (index >= 0 ? message.slice(0, index) : message).trim();
    const value = index >= 0 ? message.slice(index + 1).trim() : "";
    if (marker === "test_rate_limited") {
      return fmt("manage.reminderTest.errors.rateLimited", { seconds: value || "5" }, "发送过于频繁，请 {seconds} 秒后重试。");
    }
    if (marker === "test_send_failed") {
      return fmt("manage.reminderTest.errors.sendFailed", { value: value || message }, "测试提醒发送失败：{value}");
    }
    const known = REMINDER_TEST_ERROR_KEYS[marker];
    if (known) return t(known[0], known[1]);
    return errorText(errorInfo(error));
  }

  async function sendTestReminder(button, select) {
    const umo = select ? select.value : "";
    if (!umo) return;
    state.reminderTestUmo = umo;
    setBusy(button, true);
    if (select) select.disabled = true;
    try {
      const result = await apiPost("admin/reminders/test", { umo });
      const sent = int(result && result.sent);
      const key = result && result.per_game === true ? "manage.reminderTest.sentPerGame" : "manage.reminderTest.sent";
      const fallback = key === "manage.reminderTest.sentPerGame"
        ? "已向 {umo} 发送 {count} 条测试提醒（按游戏分条）"
        : "已向 {umo} 发送 {count} 条测试提醒";
      notify(fmt(key, { umo: str(result && result.umo) || umo, count: sent }, fallback));
    } catch (failure) {
      notify(reminderTestErrorText(failure));
    } finally {
      setBusy(button, false);
      if (select && select.isConnected) select.disabled = !state.data.sessions.length;
    }
  }

  /* -- drawer ------------------------------------------------------------ */

  function openDrawer(titleText, body, onOpen) {
    const dialog = $("admin-dialog");
    const host = $("admin-dialog-body");
    const title = $("admin-dialog-title");
    if (!dialog || !host || !title) return;
    state.drawer = { title: titleText };
    title.textContent = titleText;
    clear(host);
    host.append(body);
    if (typeof dialog.showModal === "function") { if (!dialog.open) dialog.showModal(); }
    else dialog.setAttribute("open", "");
    if (onOpen) onOpen();
  }

  function closeDrawer() {
    const dialog = $("admin-dialog");
    state.drawer = null;
    if (!dialog) return;
    if (dialog.open && typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }

  function drawerActions(saveButton) {
    return el("div", { className: "c-admin-form__actions" },
      actionButton(t("common.cancel", "取消"), { dataset: { adminDrawerCancel: "1" } }), saveButton);
  }

  function openSubscriptionDrawer() {
    const selected = new Set();
    const error = errorLine("");
    const umo = el("input", {
      className: "c-input", type: "text", id: "admin-umo", maxlength: String(UMO_MAX),
      autocomplete: "off", placeholder: t("manage.sessions.umoPlaceholder", "platform:type:session"),
    });
    const tags = el("div", { className: "c-admin-tags" });
    const games = state.data && state.data.games ? state.data.games : [];
    if (!games.length) {
      tags.append(el("p", { className: "c-admin__muted", text: t("manage.sessions.noGames", "没有可用游戏") }));
    }
    for (const game of games) {
      const tag = el("button", {
        type: "button", className: "c-admin-tag", "aria-pressed": "false",
        dataset: { adminDrawerGame: game.gameId }, text: game.name || gameName(game.gameId),
      });
      tag.addEventListener("click", () => {
        if (selected.has(game.gameId)) selected.delete(game.gameId);
        else selected.add(game.gameId);
        const pressed = selected.has(game.gameId);
        tag.setAttribute("aria-pressed", pressed ? "true" : "false");
        tag.classList.toggle("is-selected", pressed);
      });
      tags.append(tag);
    }
    const save = actionButton(t("manage.sessions.submit", "添加订阅"), { dataset: { adminDrawerSubmit: "1" } }, true);
    save.addEventListener("click", () => {
      void (async () => {
        if (!validUmo(umo.value)) {
          error.textContent = t("manage.sessions.invalidUmo", "UMO 格式不正确，应为三段冒号分隔。");
          error.hidden = false;
          umo.focus();
          return;
        }
        if (!selected.size) {
          error.textContent = t("manage.sessions.selectGames", "请选择至少一个游戏");
          error.hidden = false;
          return;
        }
        await addSubscriptions(umo.value.trim(), Array.from(selected), save, error);
      })();
    });
    const body = el("div", { className: "c-admin-drawerform" },
      el("div", { className: "c-field" },
        el("label", { className: "c-field__label", htmlFor: "admin-umo", text: t("manage.sessions.umo", "会话 UMO") }),
        umo,
        el("p", { className: "c-admin__muted", text: t("manage.sessions.umoHint", "格式：平台:消息类型:会话 ID") })),
      el("div", { className: "c-field" },
        el("span", { className: "c-field__label", text: t("manage.sessions.games", "订阅游戏") }),
        tags,
        el("p", { className: "c-admin__muted", text: t("manage.sessions.gamesHint", "可多选；已订阅的游戏不会重复添加。") })),
      error,
      drawerActions(save));
    openDrawer(t("manage.sessions.drawerTitle", "添加会话订阅"), body, () => umo.focus());
  }

  function openSourceDrawer(index) {
    const settings = state.data.settings;
    const editing = Number.isInteger(index) && index >= 0 && index < settings.sources.length;
    const current = editing ? settings.sources[index] : null;
    const initialCustom = current ? isCustomSource(current) : false;
    const error = errorLine("");
    const typeSelect = el("select", { className: "c-select", id: "admin-source-type" },
      el("option", { value: "preset", text: t("manage.sources.preset", "内置源") }),
      el("option", { value: "custom", text: t("manage.sources.custom", "自定义 JSON") }));
    typeSelect.value = initialCustom ? "custom" : "preset";
    const fields = el("div", { className: "c-admin-sourceform__fields" });

    function presetFields() {
      const preset = current && !initialCustom ? current : {};
      const games = state.data.games.map((game) => ({ gameId: game.gameId, name: game.name || gameName(game.gameId) }));
      if (!games.length) {
        for (const gameId of GAME_FALLBACK) games.push({ gameId, name: gameName(gameId) });
      }
      if (preset.game && !games.some((game) => game.gameId === preset.game)) {
        for (const gameId of GAME_FALLBACK) {
          if (!games.some((game) => game.gameId === gameId)) games.push({ gameId, name: gameName(gameId) });
        }
      }
      const gameSelect = el("select", { className: "c-select", id: "admin-source-game" });
      for (const game of games) gameSelect.append(el("option", { value: game.gameId, text: game.name }));
      if (preset.game) gameSelect.value = preset.game;
      const enabled = el("input", { type: "checkbox", id: "admin-source-enabled", className: "c-checkbox" });
      enabled.checked = preset.enabled !== false;
      const priority = el("input", { className: "c-input", type: "number", id: "admin-source-priority", min: "0", max: "999", step: "1", value: String(preset.priority === undefined ? 100 : preset.priority) });
      const url = el("input", { className: "c-input", type: "url", id: "admin-source-url", maxlength: "512", autocomplete: "off", value: str(preset.url) });
      const adapter = el("input", { className: "c-input", type: "text", id: "admin-source-adapter", maxlength: "64", value: str(preset.adapter) || "starrail_assistant_v1" });
      const timezone = el("input", { className: "c-input", type: "text", id: "admin-source-timezone", maxlength: "64", value: str(preset.timezone) || "Asia/Shanghai" });
      const save = actionButton(t("manage.sources.save", "保存活动源"), { dataset: { adminSourceSave: "1" } }, true);
      save.addEventListener("click", () => {
        void saveSourceFromPreset({ gameSelect, enabled, priority, url, adapter, timezone }, save, error);
      });
      return [
        el("div", { className: "c-field" }, el("label", { className: "c-field__label", htmlFor: "admin-source-game", text: t("manage.sources.game", "游戏") }), gameSelect),
        el("label", { className: "c-admin-check", htmlFor: "admin-source-enabled" }, enabled, el("span", { text: t("manage.sources.enabledField", "启用该源") })),
        el("div", { className: "c-field" }, el("label", { className: "c-field__label", htmlFor: "admin-source-priority", text: t("manage.sources.priority", "优先级") }), priority),
        el("div", { className: "c-field" }, el("label", { className: "c-field__label", htmlFor: "admin-source-url", text: t("manage.sources.url", "URL") }), url,
          el("p", { className: "c-admin__muted", text: t("manage.sources.urlHint", "留空使用内置地址。") })),
        el("div", { className: "c-field" }, el("label", { className: "c-field__label", htmlFor: "admin-source-adapter", text: t("manage.sources.adapter", "适配器") }), adapter),
        el("div", { className: "c-field" }, el("label", { className: "c-field__label", htmlFor: "admin-source-timezone", text: t("manage.sources.timezone", "时区") }), timezone),
        drawerActions(save),
      ];
    }

    function customFields() {
      const starter = current && initialCustom ? current : CUSTOM_SOURCE_TEMPLATE;
      const textarea = el("textarea", { className: "c-input c-admin-json", id: "admin-source-json", rows: "14", spellcheck: "false" });
      textarea.value = JSON.stringify(starter, null, 2);
      const save = actionButton(t("manage.sources.save", "保存活动源"), { dataset: { adminSourceSave: "1" } }, true);
      save.addEventListener("click", () => { void saveSourceFromJson(textarea, save, error); });
      return [
        el("div", { className: "c-field" },
          el("label", { className: "c-field__label", htmlFor: "admin-source-json", text: t("manage.sources.json", "JSON 配置") }),
          textarea,
          el("p", { className: "c-admin__muted", text: t("manage.sources.jsonHint", "粘贴一个 JSON 对象；字段含义见 README。") })),
        drawerActions(save),
      ];
    }

    function rebuildFields() {
      clear(fields);
      fields.append(...(typeSelect.value === "custom" ? customFields() : presetFields()));
    }
    typeSelect.addEventListener("change", rebuildFields);
    rebuildFields();

    const body = el("div", { className: "c-admin-drawerform" },
      el("div", { className: "c-field" },
        el("label", { className: "c-field__label", htmlFor: "admin-source-type", text: t("manage.sources.type", "源类型") }),
        typeSelect),
      fields,
      error);
    openDrawer(editing ? t("manage.sources.drawerEditTitle", "编辑活动源") : t("manage.sources.drawerAddTitle", "添加活动源"), body);
    if (state.drawer) state.drawer.sourceIndex = editing ? index : null;
  }

  async function saveSourceFromPreset(form, button, error) {
    const priorityText = form.priority.value.trim();
    const priority = priorityText === "" ? 100 : Number(priorityText);
    if (!Number.isFinite(priority) || priority < 0 || priority > 999) {
      error.textContent = t("manage.sources.invalidPriority", "优先级需为 0-999 的整数。");
      error.hidden = false;
      return;
    }
    if (!form.gameSelect.value) {
      error.textContent = t("manage.sources.invalidGame", "请选择游戏。");
      error.hidden = false;
      return;
    }
    const entry = {
      game: form.gameSelect.value,
      enabled: form.enabled.checked,
      priority: Math.trunc(priority),
      url: form.url.value.trim(),
      adapter: form.adapter.value.trim() || "starrail_assistant_v1",
      timezone: form.timezone.value.trim() || "Asia/Shanghai",
    };
    await commitSource(entry, button, error);
  }

  async function saveSourceFromJson(textarea, button, error) {
    let entry;
    try {
      entry = JSON.parse(textarea.value);
    } catch (parseError) {
      error.textContent = fmt("manage.sources.jsonError", { message: String(parseError && parseError.message ? parseError.message : parseError) }, "JSON 解析失败：{message}");
      error.hidden = false;
      return;
    }
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      error.textContent = t("manage.sources.jsonObject", "JSON 必须是一个对象。");
      error.hidden = false;
      return;
    }
    await commitSource(entry, button, error);
  }

  async function commitSource(entry, button, error) {
    const entries = state.data.settings.sources.map((item) => Object.assign({}, item));
    const target = state.drawer ? state.drawer.sourceIndex : null;
    if (Number.isInteger(target) && target >= 0 && target < entries.length) entries[target] = entry;
    else entries.push(entry);
    await saveSources(entries, button, error);
  }

  /* -- events ------------------------------------------------------------ */

  function confirm(options, onConfirm) {
    openConfirm({
      title: options.title,
      body: options.body,
      okLabel: options.okLabel,
      onConfirm,
    });
  }

  function onRootClick(event) {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const session = target.closest("[data-admin-select-session]");
    if (session) {
      state.selectedUmo = session.dataset.adminSelectSession || "";
      render();
      return;
    }
    const retry = target.closest("[data-admin-retry]");
    if (retry) { void load(true); return; }
    const addSub = target.closest("[data-admin-add-sub]");
    if (addSub) { openSubscriptionDrawer(); return; }
    const clearButton = target.closest("[data-admin-clear-session]");
    if (clearButton) {
      const current = selectedSession();
      if (!current || !current.rules.length) return;
      confirm({
        title: t("manage.sessions.clearConfirmTitle", "清空该会话的订阅？"),
        body: fmt("manage.sessions.clearConfirmBody", { umo: current.umo, count: current.rules.length }, "将移除 {umo} 的全部 {count} 条订阅规则。"),
        okLabel: t("manage.sessions.clear", "清空会话"),
      }, () => { void clearSession(current.umo); });
      return;
    }
    const removeRuleButton = target.closest("[data-admin-remove-rule]");
    if (removeRuleButton) {
      const id = Number(removeRuleButton.dataset.adminRemoveRule);
      if (!Number.isInteger(id) || id <= 0) return;
      confirm({
        title: t("manage.sessions.removeConfirmTitle", "移除该订阅？"),
        body: fmt("manage.sessions.removeConfirmBody", { game: gameName(removeRuleButton.dataset.game || "") }, "将取消 {game} 在该会话的提醒订阅。"),
        okLabel: t("manage.sessions.remove", "移除"),
      }, () => { void removeRule(id); });
      return;
    }
    const aliasAdd = target.closest("[data-admin-alias-add]");
    if (aliasAdd) {
      const gameId = aliasAdd.dataset.game || "";
      const row = aliasAdd.closest("[data-admin-alias-game]");
      const input = row ? row.querySelector("[data-admin-alias-input]") : null;
      const aliases = parseAliases(input ? input.value : state.aliasDrafts[gameId] || "");
      const errorNode = row ? row.querySelector(".c-admin__inline-error") : null;
      void addAliases(gameId, aliases, aliasAdd, errorNode);
      return;
    }
    const aliasEdit = target.closest("[data-admin-alias-edit]");
    if (aliasEdit) {
      state.aliasEditing = {
        id: Number(aliasEdit.dataset.adminAliasEdit),
        gameId: aliasEdit.dataset.game || "",
        text: aliasEdit.dataset.alias || "",
      };
      render();
      return;
    }
    const aliasSave = target.closest("[data-admin-alias-save]");
    if (aliasSave) {
      const id = Number(aliasSave.dataset.adminAliasSave);
      const editing = state.aliasEditing;
      if (!editing || editing.id !== id) return;
      const input = root() ? root().querySelector('[data-admin-alias-edit-input][data-id="' + id + '"]') : null;
      void updateAlias(id, aliasSave.dataset.game || editing.gameId, input ? input.value : editing.text);
      return;
    }
    const aliasCancel = target.closest("[data-admin-alias-cancel]");
    if (aliasCancel) { state.aliasEditing = null; render(); return; }
    const aliasDelete = target.closest("[data-admin-alias-delete]");
    if (aliasDelete) {
      const id = Number(aliasDelete.dataset.adminAliasDelete);
      const alias = aliasDelete.dataset.alias || "";
      if (!Number.isInteger(id) || id <= 0) return;
      confirm({
        title: t("manage.aliases.deleteConfirmTitle", "删除缩写？"),
        body: fmt("manage.aliases.deleteConfirmBody", { alias, game: gameName(aliasDelete.dataset.game || "") }, "将从 {game} 删除缩写“{alias}”。"),
        okLabel: t("manage.aliases.delete", "删除"),
      }, () => { void deleteAlias(id, aliasDelete.dataset.game || ""); });
      return;
    }
    const sourceAdd = target.closest("[data-admin-source-add]");
    if (sourceAdd) { openSourceDrawer(null); return; }
    const sourceEdit = target.closest("[data-admin-source-edit]");
    if (sourceEdit) { openSourceDrawer(Number(sourceEdit.dataset.adminSourceEdit)); return; }
    const sourceDelete = target.closest("[data-admin-source-delete]");
    if (sourceDelete) {
      const index = Number(sourceDelete.dataset.adminSourceDelete);
      const entry = state.data.settings.sources[index];
      if (!entry) return;
      confirm({
        title: t("manage.sources.deleteConfirmTitle", "删除活动源？"),
        body: fmt("manage.sources.deleteConfirmBody", { name: sourceName(entry) }, "将删除 {name}；保存后可能触发同步。"),
        okLabel: t("manage.sources.delete", "删除"),
      }, () => {
        const entries = state.data.settings.sources.filter((item, position) => position !== index);
        void saveSources(entries, null, null);
      });
      return;
    }
    const reminderTestSend = target.closest("[data-admin-reminder-test-send]");
    if (reminderTestSend) {
      const sectionNode = reminderTestSend.closest(".c-admin__section");
      const selectNode = sectionNode ? sectionNode.querySelector("[data-admin-reminder-test-select]") : null;
      void sendTestReminder(reminderTestSend, selectNode);
      return;
    }
    const reminderSave = target.closest("[data-admin-reminder-save]");
    if (reminderSave) {
      const sectionNode = reminderSave.closest(".c-admin__section");
      const errorNode = sectionNode ? sectionNode.querySelector(".c-admin__inline-error") : null;
      void saveReminder(reminderSave, errorNode);
      return;
    }
    const outputSave = target.closest("[data-admin-output-save]");
    if (outputSave) {
      const sectionNode = outputSave.closest(".c-admin__section");
      const errorNode = sectionNode ? sectionNode.querySelector(".c-admin__inline-error") : null;
      void saveOutput(outputSave, errorNode);
    }
  }

  function onRootInput(event) {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.matches("[data-admin-session-search]")) {
      state.sessionQuery = target.value.slice(0, SEARCH_MAX);
      state.focusSearch = true;
      render();
      return;
    }
    if (target.matches("[data-admin-reminder-test-select]")) {
      state.reminderTestUmo = target.value;
      return;
    }
    if (target.matches("[data-admin-alias-input]")) {
      state.aliasDrafts[target.dataset.game || ""] = target.value;
      return;
    }
    if (target.matches("[data-admin-alias-edit-input]")) {
      if (state.aliasEditing) state.aliasEditing.text = target.value;
    }
  }

  function onRootKeyDown(event) {
    if (event.key !== "Enter") return;
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.matches("[data-admin-alias-input], [data-admin-alias-edit-input]")) {
      event.preventDefault();
      const form = target.closest("[data-admin-alias-game]");
      const button = form ? form.querySelector(target.matches("[data-admin-alias-edit-input]") ? "[data-admin-alias-save]" : "[data-admin-alias-add]") : null;
      if (button) button.click();
    }
  }

  function onDrawerClick(event) {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (target.closest("[data-admin-drawer-cancel]")) closeDrawer();
  }

  function bind() {
    const panel = root();
    if (panel) {
      panel.addEventListener("click", onRootClick);
      panel.addEventListener("input", onRootInput);
      panel.addEventListener("keydown", onRootKeyDown);
    }
    const dialog = $("admin-dialog");
    if (dialog) {
      const close = $("admin-dialog-close");
      if (close) close.addEventListener("click", closeDrawer);
      dialog.addEventListener("click", onDrawerClick);
      dialog.addEventListener("click", (event) => { if (event.target === dialog) closeDrawer(); });
      dialog.addEventListener("close", () => { state.drawer = null; });
    }
  }

  return { bind, load, render, hasData };
}
