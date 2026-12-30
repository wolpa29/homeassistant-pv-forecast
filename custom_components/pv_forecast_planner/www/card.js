// Copyright © 2026 Paul Wolfmajer
// SPDX-License-Identifier: GPL-3.0-only

/** PV Forecast · dashboard card. History is read on demand from Home Assistant. */
(() => {
  // Keep the original Lovelace type so existing dashboards work after the rename.
  const tag = "pv-forecast-planner-card";
  const cardName = "PV Forecast";
  const cardDescription = document.documentElement.lang.startsWith("de")
    ? "Solarleistung und Ertrag für alle PV-Anlagen zusammen oder einzeln."
    : "Solar power and energy for all your arrays together or individually.";
  const powerType = (state) => state?.attributes?.forecast_format?.[1];
  function defaults(hass) {
    const sensors = Object.values(hass.states).filter((s) => s.entity_id.startsWith("sensor."));
    const forecasts = sensors.filter((s) => powerType(s) === "pv_power_w");
    const main = forecasts.find((s) => s.attributes.pv_array_id === "total") || forecasts[0];
    const fallback = hass.states["sensor.pv_forecast_planner_forecast_power"]
      ? "sensor.pv_forecast_planner_forecast_power"
      : "sensor.pv_forecast_power";
    return { entity: main?.entity_id || fallback };
  }

  // Discover siblings by stable site and array IDs, not user-editable entity names.
  function siteArrays(states, config, previous, t) {
    const base = states[config.entity];
    if (!base) return [];
    const unavailable = (state) => state && !valid(state.state) && !state.attributes?.pv_site_id;
    const site = unavailable(base)
      ? previous?.find((a) => a.entity === config.entity)?.site
      : base.attributes?.pv_site_id;
    if (!site || (!unavailable(base) &&
      (!(base.attributes.pv_array_count > 1) || powerType(base) !== "pv_power_w"))) return [];
    const arrays = new Map();
    // HA can omit attributes while unavailable. Keep only the identity so a
    // selected roof never silently shows a different array's power.
    for (const item of previous || []) {
      if (item.site === site && unavailable(states[item.entity]))
        arrays.set(item.id, item);
    }
    for (const sensor of Object.values(states)) {
      const { pv_site_id, pv_array_id: id, pv_array_name: name } = sensor.attributes || {};
      if (pv_site_id !== site || !id || !sensor.entity_id.startsWith("sensor.")) continue;
      if (powerType(sensor) !== "pv_power_w") continue;
      const label = id === "total" ? t("Gesamt", "Total") : String(name || id);
      arrays.set(id, { id, site, label, entity: sensor.entity_id });
    }
    const order = (id) => (id === "total" ? 0 : id === "primary" ? 1 : 2);
    return [...arrays.values()]
      .sort((a, b) => order(a.id) - order(b.id) || a.label.localeCompare(b.label));
  }

  function describe({ attrs, t, when, number, now, stat }) {
    const rows = points(attrs.forecast, 1000).filter(([time]) => time + STEP > now);
    if (rows[0]?.[0] > now || Date.parse(attrs.expires_at) <= now) rows.length = 0;
    if (rows.length) {
      const [time, power] = rows.at(-1);
      rows.push([time + STEP, power]);
    }
    const statuses = {
      cached: t("Gespeichert", "Cached"),
      partial: t("Lückenhaft", "Partial"),
      fresh: t("Aktuell", "Current"),
    };
    const stamp = Date.parse(attrs.generated_at);
    const status =
      (statuses[attrs.status] || t("Prognose", "Forecast")) +
      (Number.isFinite(stamp) ? " · " + when(stamp) : "");
    const peak = Date.parse(attrs.peak_today_time);
    const note = (a, b) => `<div class="hint"><span>${html(a)}</span><span>${html(b)}</span></div>`;
    return {
      title: t("Solarprognose", "Solar forecast"),
      unit: "kW",
      value: number(rows[0]?.[1], 2),
      status,
      warning: attrs.status !== "fresh",
      rows,
      ranges: [12, 24],
      initial: 24,
      scale: (visible) => {
        const peak = Math.max(0, ...visible.map((row) => row[1]));
        return peak <= 1 ? 1 : peak <= 2 ? 2 : Math.ceil(peak / 4) * 4;
      },
      footer:
        stat(t("Rest heute", "Left today"), number(attrs.today_remaining_kwh), "kWh") +
        stat(t("Morgen", "Tomorrow"), number(attrs.tomorrow_kwh), "kWh") +
        stat(t("Nächste 24 h", "Next 24 h"), number(attrs.next_24h_kwh), "kWh"),
      note:
        Number.isFinite(peak) && valid(attrs.peak_today_w)
          ? note(
              t("Spitze heute", "Today's peak"),
              number(attrs.peak_today_w / 1000, 2) + " kW · " + whenever(peak),
            )
          : note(t("Prognose bis", "Forecast until"), when(Date.parse(attrs.valid_until))),
      icon: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
        <circle cx="14" cy="14" r="5.6" fill="currentColor" fill-opacity=".12"/>
        <path d="M14 2v3m0 18v3M2 14h3m18 0h3M5.5 5.5l2 2m13 13 2 2m0-17-2 2m-13 13-2 2"/></svg>`,
    };
    function whenever(time) {
      return time < now ? t("Jetzt", "Now") : when(time);
    }
  }
  const HOUR = 3600000;
  const STEP = HOUR / 4;
  const valid = (value) => value !== null && value !== "" && Number.isFinite(Number(value));
  const html = (text) =>
    String(text ?? "").replace(
      /[&<>"']/g,
      (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
    );
  const localeDE = () => (document.documentElement.lang || navigator.language).startsWith("de");
  const liveLabel = t => t("Live-Prognose", "Live forecast");
  const liveHint = t => t(
    "Aktuelle Messwerte können die nächsten 90 Minuten der Prognose verändern.",
    "Recent measurements can adjust the next 90 minutes of the forecast.",
  );
  const moreInfo = (card, entityId) => card.dispatchEvent(new CustomEvent("hass-more-info", {
    detail:{entityId}, bubbles:true, composed:true,
  }));
  function points(rows, divisor = 1) {
    if (!Array.isArray(rows)) return [];
    const result = [];
    for (const row of rows) {
      if (!Array.isArray(row) || !valid(row[1])) return [];
      const stamp = Date.parse(row[0]);
      if (!Number.isFinite(stamp) || stamp <= result.at(-1)?.[0]) return [];
      result.push([stamp, Number(row[1]) / divisor]);
    }
    return result;
  }

  function learningSummary(attrs, number, t, historical) {
    const models = {
      physics: t("Physik", "Physics"), ridge: "Ridge", knn: "kNN",
      blend: t("Modellmix", "Model blend"), xgboost: "XGBoost",
    };
    const states = {
      ready: t("Lernmodell aktiv", "Learning active"),
      warming_up: t("Sammelt Messwerte", "Collecting readings"),
      no_data: t("Keine Messwerte", "No readings"),
      unavailable: t("Lernen pausiert", "Learning paused"),
      monitoring: t("Vergleicht Messwerte", "Monitoring accuracy"),
    };
    const status = states[attrs.learning_status] ||
      (attrs.learning_mode === "physical" ? t("Physik", "Physics") : "");
    const details = [];
    if (valid(attrs.learning_days) && attrs.learning_mode !== "physical") {
      const count = Number(attrs.learning_days);
      const monitoring = attrs.learning_mode === "monitor";
      const unit = monitoring
        ? (count === 1 ? t("Messtag", "day recorded") : t("Messtage", "days recorded"))
        : (count === 1 ? t("Lerntag", "training day") : t("Lerntage", "training days"));
      details.push(number(count) + " " + unit);
    }
    if (valid(attrs.learning_influx_hours))
      details.push(attrs.learning_influx_hours > 0
        ? "InfluxDB · " + number(attrs.learning_influx_hours) + " h"
        : t("Zurzeit nur Recorder", "Currently using Recorder only"));
    if (attrs.learning_low_output)
      details.push(t("Prognose nach zwei kalten Tagen mit wenig Erzeugung reduziert", "Forecast reduced after two cold days with low output"));
    if (attrs.learning_weather)
      details.push(attrs.learning_weather === "blend" ? t("Mehrere Wettermodelle", "Weather blend") :
        String(attrs.learning_weather).replaceAll("_", " ").toUpperCase());
    if (valid(attrs.learning_azimuth) && valid(attrs.learning_tilt))
      details.push(t("Ausrichtung ", "Azimuth ") + number(attrs.learning_azimuth) + "° · " +
        t("Neigung ", "Tilt ") + number(attrs.learning_tilt) + "°");
    const model = models[attrs.learning_model] || attrs.learning_model;
    const label = [...new Set([historical && t("Aktuell", "Now"), status, model].filter(Boolean))].join(" · ");
    if (!status && !model && !details.length) return "";
    return `<div class="learning">${html(label)}<span>${html(details.join(" · "))}</span></div>`;
  }

  // Timestamps on this panel are wall-clock hours at the installed site.
  // Preserve missing readings as gaps, including partial days and clock changes.
  function historyRows(result) {
    if (!Array.isArray(result?.days)) throw new Error("Missing history");
    return result.days.filter((d) => {
      if (typeof d?.date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(d.date)) return false;
      const stamp = Date.parse(d.date);
      return Number.isFinite(stamp) && new Date(stamp).toISOString().slice(0, 10) === d.date;
    }).sort((a, b) => a.date.localeCompare(b.date));
  }

  // Use the same colours on the overview, the history and both compact cards.
  // Darker text than the plot strokes keeps the numbers legible on white.
  const palette = `
    ha-card {--sun:#885600;--gold:#b17900;--blue:#1256ad;--line:#1368d1;
      --leaf:#006c53;--import:#ad2850;--warn:#99470d;
      --muted:color-mix(in srgb,var(--secondary-text-color,#5c6978) 74%,var(--primary-text-color,#202931))}
    ha-card.dark {--sun:#ffce48;--gold:var(--sun);--blue:#6db9ff;--line:var(--blue);
      --leaf:#5cdbac;--import:#ff92ad;--warn:#ffc078;
      --muted:color-mix(in srgb,var(--secondary-text-color,#acb7c5) 74%,var(--primary-text-color,#f5f8ff))}
  `;
  const css = `${palette}
    :host {display:block; min-width:0; color:var(--primary-text-color,#202931); container-type:inline-size}
    ha-card {display:flex;flex-direction:column;box-sizing:border-box;min-height:100%;padding:20px;
      color:inherit;--soft:color-mix(in srgb,currentColor 7%,transparent);
      --surface:var(--ha-card-background,var(--card-background-color,#fff));
      font-variant-numeric:tabular-nums;line-height:1.35;--accent:var(--line);--ink:var(--blue)}
    button {border:0;background:none;color:inherit;font:inherit;cursor:pointer;margin:0;padding:0}
    button:focus-visible, select:focus-visible, .plot:focus-visible {outline:2px solid var(--primary-color,#178cd2);outline-offset:3px}
    .head,.reading,.key,.foot,.switcher,.hint,.title,.value {display:flex;align-items:center}
    .head,.reading,.foot,.hint {justify-content:space-between}
    .head {gap:12px;width:100%;text-align:left;border-radius:10px}
    .icon {flex:none;display:grid;place-items:center;width:42px;height:42px;border-radius:14px;
      background:color-mix(in srgb,var(--accent) 15%,transparent);color:var(--ink)}
    .icon svg {width:26px;height:26px}
    .title {flex-direction:column;align-items:start;gap:3px;flex:auto;min-width:0}
    .name,.sub,.hint span,.label,.stat strong {overflow:hidden;white-space:nowrap;text-overflow:ellipsis;max-width:100%}
    .name {font-size:16px;letter-spacing:-.25px;font-weight:600}
    .sub,.key,.label,.hint {font-size:12px;color:var(--muted)}
    .sub::before {content:"";display:inline-block;vertical-align:2px;width:6px;height:6px;border-radius:50%;
      margin-inline-end:7px;background:var(--line)}
    .warning .sub::before {background:var(--warn)}
    .more {flex:none;color:var(--muted);width:20px;height:20px}
    .head:hover .more {color:var(--ink)}
    .arrays {display:flex;align-items:center;gap:6px;margin:16px 0 -2px}
    .arrays button,.arrays select {min-width:0;min-height:34px;border-radius:10px;font:inherit;
      font-size:13px;font-weight:550;padding:6px 10px;color:var(--muted);background:var(--soft)}
    .arrays button {flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .arrays button:hover {color:var(--ink)}
    .arrays [aria-pressed=true] {background:color-mix(in srgb,var(--accent) 16%,transparent);
      box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--accent) 46%,transparent);color:var(--ink)}
    .arrays label {color:var(--muted);font-size:13px;margin-inline-end:5px}
    .arrays select {flex:1;cursor:pointer;border:none;color:inherit;text-overflow:ellipsis}
    .arrays option {background:var(--surface);color:var(--primary-text-color,inherit)}
    .reading {gap:8px;margin:18px 0 12px}
    .value {align-items:baseline;color:var(--ink);font-size:clamp(32px,9cqw,42px);font-weight:550;letter-spacing:-1.6px;line-height:1.1}
    .value small {font-size:18px;font-weight:450;margin-inline-start:6px;letter-spacing:0;color:var(--muted)}
    .switcher {background:var(--soft);border-radius:11px;padding:3px;gap:1px}
    .switcher button {min-width:46px;padding:7px 9px;border-radius:8px;font-size:12px;color:var(--muted);
      white-space:nowrap;font-weight:550}
    .switcher button:hover {color:var(--ink)}
    .switcher [aria-pressed=true] {background:var(--surface);color:inherit;box-shadow:0 1px 3px #0001}
    .plot {position:relative;min-height:136px;flex:auto;outline-offset:0;touch-action:pan-y;
      margin:2px 0 0;cursor:crosshair;outline:none;border-radius:4px;direction:ltr}
    .plot svg {display:block;position:absolute;inset:0;width:100%;height:100%;overflow:visible}
    .plot text {fill:var(--muted);font-family:inherit;font-size:11px}
    .axis {stroke:currentColor;opacity:.10}
    .line {stroke-width:2.6;stroke-linecap:round;stroke-linejoin:round;fill:none;stroke:var(--accent)}
    .tip {max-width:100%;box-sizing:border-box;position:absolute;display:none;pointer-events:none;top:3px;white-space:nowrap;font-size:12px;
      background:var(--primary-text-color,#202931);color:var(--surface);padding:6px 9px;border-radius:8px;line-height:1.6}
    .guide {display:none;pointer-events:none}
    .key {gap:15px;white-space:nowrap;margin:9px 0 18px;font-size:11.5px}
    .key span {display:flex;align-items:center;gap:5px}
    i {display:inline-block;width:15px;border-top:solid 3px var(--accent);border-radius:2px}
    .plot + .foot {margin-top:16px}
    .foot {align-items:stretch;border-top:1px solid var(--soft);padding-top:15px;gap:5px}
    .stat {min-width:0;text-align:start}
    .stat strong,.label {display:block}
    .stat strong {font-size:clamp(15px,4cqw,19px);font-weight:570;letter-spacing:-.3px;margin-top:3px}
    .stat small {font-size:12px;font-weight:450;color:var(--muted);letter-spacing:0}
    .hint {gap:10px;color:inherit;font-size:12px;margin:14px 0 -4px;padding-top:12px;border-top:1px solid var(--soft)}
    .hint span:last-child {color:var(--muted);flex-shrink:0;max-width:55%}
    .empty {display:grid;place-content:center;min-height:160px;color:var(--muted);padding:0 12px;text-align:center}
    .views,.date-nav {display:flex;align-items:center;margin:15px 0 0;gap:4px}
    .views {border-bottom:1px solid var(--soft)}
    .views button {flex:1;min-height:40px;font-size:13px;font-weight:550;color:var(--muted);white-space:nowrap;
      border-bottom:2px solid transparent;margin-bottom:-1px}
    .views [aria-pressed=true] {border-color:var(--accent);color:var(--ink)}
    .learning {font-size:12px;line-height:1.55;border-top:1px solid var(--soft);margin-top:14px;
      padding-top:12px;font-weight:550;overflow-wrap:anywhere}
    .learning span {display:block;font-weight:400;color:var(--muted)}
    .date-nav select {flex:1;min-width:0;background:var(--surface);color:inherit;cursor:pointer;font:inherit;
      border:0;font-size:14px;font-weight:550;text-align:center;text-align-last:center;min-height:40px}
    .date-nav button {width:40px;height:40px;line-height:1;font-size:23px;border-radius:12px;background:var(--soft)}
    button:disabled {opacity:.35;cursor:default}
    .horizon {margin:8px 0 14px}
    .horizon button {flex:1;min-height:34px}
    .observed {border-color:var(--gold)}
    .history .stat:first-child strong {color:var(--sun)}
    .history .stat:nth-child(2) strong {color:var(--ink)}
    .comparison {display:grid;grid-template-columns:1fr auto;align-items:baseline;
      gap:6px 12px;margin-top:12px;padding:10px 12px;background:var(--soft);border-radius:11px;font-size:12px}
    .comparison span {min-width:0}
    .comparison strong {text-align:end;white-space:nowrap;font-weight:600}
    .statistics {font-size:12px;line-height:1.5;color:var(--warn);
      margin:12px 0 0;padding:10px 12px;background:var(--soft);border-radius:11px}
    .history-note {line-height:1.5;font-size:12px;color:var(--muted);margin:12px 0 0}
    .history .tip {white-space:normal;overflow-wrap:anywhere;width:max-content}
    .retry {margin-top:8px;font-size:13px;color:var(--ink);min-height:40px}
    @media (pointer:coarse) {
      .views button,.date-nav button,.date-nav select,.horizon button {min-height:44px}
      .date-nav button {width:44px}
    }
    @container (max-width:365px) {
      ha-card {padding:15px}
      .arrays button {padding:7px 4px;font-size:12px}
      .switcher button {min-width:39px;padding:8px 6px}
      .key {gap:9px;font-size:11px}
      .label {font-size:11px}
      .value small {font-size:16px}
    }
    @container (max-width:288px) {
      ha-card {padding:10px}
      .reading {gap:4px}
      .value {font-size:10cqw;letter-spacing:-.7px}
      .value small {font-size:5cqw;margin-inline-start:3px}
      .switcher button {min-width:14cqw;padding:8px 3px;font-size:11px}
      .key {gap:7px;margin-bottom:12px;font-size:10px}
      .key i {width:10px}
      .stat strong {font-size:clamp(11px,4.9cqw,14px)}
      .stat small,.label {font-size:clamp(9px,3.8cqw,11px)}
      .comparison {padding:8px;gap:6px;font-size:11px}
    }
  `;

  class ForecastCard extends HTMLElement {
    static getStubConfig(hass) {
      return defaults(hass);
    }
    getGridOptions() {
      return { columns: 12, min_columns: 6, rows: "auto" };
    }
    getCardSize() {
      return (this.arrays?.length > 1 ? 9 : 8) + (this.hasHistory ? 2 : 0);
    }
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      // The unstyled custom element is inline and can report zero width before its first draw.
      this.shadowRoot.innerHTML = "<style>:host{display:block;min-width:0}</style>";
      this.resize = new ResizeObserver(() => this.draw());
    }
    connectedCallback() {
      this.resize.observe(this);
      this.draw();
    }
    disconnectedCallback() {
      this.resize.disconnect();
      this.plotObserver?.disconnect();
    }

    // HA's ha-card creates its shadow slot asynchronously. The host can have
    // a width before the actual plot participates in layout. Observe the plot
    // itself so we also catch height-only changes inside a dashboard section.
    watchPlot(paint) {
      const plot = this.shadowRoot.querySelector(".plot");
      let width, height;
      const render = () => {
        if (!plot.isConnected) return;
        const w = plot.clientWidth, h = plot.clientHeight;
        if (!w || !h || (width === w && height === h)) return;
        width = w;
        height = h;
        paint();
      };
      this.plotObserver = new ResizeObserver(render);
      this.plotObserver.observe(plot);
      render();
    }

    setConfig(config) {
      if (!/^sensor\.[a-z0-9_]+$/.test(config.entity || "")) {
        throw new Error(localeDE() ? "Prognosesensor auswählen" : "Choose the forecast sensor");
      }
      this.config = { entity: config.entity, name: config.name };
      this.range = undefined;
      this.arrayId = undefined;
      this.arrays = [];
      this.history = new Map();
      this.inHistory = false;
      this.horizon = "today";
      this.date = undefined;
      this.draw();
    }
    set hass(hass) {
      const next = [
        hass.locale?.language,
        hass.locale?.time_zone,
        hass.config?.time_zone,
        hass.themes?.darkMode,
        Math.floor(Date.now() / 60000),
        hass.states[this.config?.entity],
      ];
      this._hass = hass;
      if (next.some((value, i) => value !== this.inputs?.[i]) ||
          this.watched?.some((state) => state !== hass.states[state.entity_id])) {
        this.inputs = next;
        this.draw();
      }
    }
    arrayPicker(active, t) {
      if (this.arrays.length < 2) return "";
      const label = t("PV-Anlage", "Solar array");
      const available = (this.clientWidth - 44) / this.arrays.length;
      if (this.arrays.length > 4 || this.arrays.some(({ label }) => label.length * 7 + 20 > available)) {
        return `<div class="arrays">
          <label for="array">${label}</label>
          <select id="array" data-focus="array">
            ${this.arrays.map((a, i) => `<option value="${i}" ${a === active ? "selected" : ""}>${html(a.label)}</option>`).join("")}
          </select>
        </div>`;
      }
      return `<div class="arrays" role="group" aria-label="${label}">
        ${this.arrays.map((a, i) => `<button data-focus="array${i}" title="${html(a.label)}"
          aria-pressed="${a === active}">${html(a.label)}</button>`).join("")}
      </div>`;
    }
    bindArrays() {
      const root = this.shadowRoot;
      const choose = (index) => {
        this.arrayId = this.arrays[index].id;
        this.draw();
      };
      const select = root.querySelector(".arrays select");
      if (select) select.onchange = () => choose(select.selectedIndex);
      const buttons = root.querySelectorAll(".arrays button");
      buttons.forEach((button, i) => {
        button.onclick = () => choose(i);
        button.onkeydown = (event) => {
          const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: buttons.length - 1 };
          if (!Object.hasOwn(next, event.key)) return;
          event.preventDefault();
          const index = (next[event.key] + buttons.length) % buttons.length;
          buttons[index].focus({ preventScroll: true });
          choose(index);
        };
      });
    }
    draw() {
      const hass = this._hass;
      if (!hass || !this.config || !this.isConnected || !this.clientWidth) return;
      const root = this.shadowRoot;
      const focused = root.activeElement?.dataset.focus;
      const lang = hass.locale?.language || hass.language || navigator.language;
      const t = (de, en) => (lang.startsWith("de") ? de : en);
      this.arrays = siteArrays(hass.states, this.config, this.arrays, t);
      this.watched = this.arrays.map((a) => hass.states[a.entity]);
      const active = this.arrays.find((a) => a.id === this.arrayId) ||
        this.arrays.find((a) => a.entity === this.config.entity);
      this.arrayId = active?.id;
      const config = active
        ? { ...this.config, entity: active.entity }
        : this.config;
      const zone = hass.locale?.time_zone === "local" ? undefined : hass.config?.time_zone;
      const clock = new Intl.DateTimeFormat(lang, {
        timeZone: zone,
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      });
      const day = new Intl.DateTimeFormat(lang, { timeZone: zone, weekday: "short" });
      const calendar = new Intl.DateTimeFormat("sv-SE", {
        timeZone: zone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      });
      const now = Date.now();
      const when = (time) =>
        !Number.isFinite(time)
          ? "—"
          : (calendar.format(time) === calendar.format(now) ? "" : day.format(time) + " ") +
            clock.format(time);
      const number = (value, digits = 1) =>
        valid(value) ? Number(value).toLocaleString(lang, { maximumFractionDigits: digits }) : "—";
      const stat = (
        title,
        value,
        unit = "",
      ) => `<div class="stat"><span class="label">${html(title)}</span>
        <strong>${html(value)}${value !== "—" && unit ? ` <small>${html(unit)}</small>` : ""}</strong></div>`;
      const entity = hass.states[config.entity],
        attrs = entity?.attributes || {};
      this.hasHistory = Boolean(attrs.learning_mode || valid(attrs.history_days));
      const historical = this.inHistory && this.hasHistory;
      const summary = learningSummary(attrs, number, t, historical);
      const model = describe({ attrs, t, when, number, now, stat });
      const { title, rows, status, warning, icon, unit, value, footer, note } = model;
      const heading = active && active.id !== "total"
        ? `${active.label} · ${config.name || title}` : config.name || title;
      const available = rows.length > 1 && valid(entity?.state);
      const duration = available ? (rows.at(-1)[0] - rows[0][0]) / HOUR : 0;
      const ranges = model.ranges.filter((h) => h < duration - 0.25);
      ranges.push(duration);
      const selected = Math.min(this.range || model.initial, duration);
      const hours = ranges.find((h) => h >= selected - 0.01) || duration;
      const message = entity && (powerType(entity) === "pv_power_w" || !valid(entity.state))
        ? t(
            "Noch keine gültige Prognose. Prüfe die Datenquellen.",
            "No valid forecast yet. Check the inputs.",
          )
        : t(
            "Wähle die PV-Anlage im Karteneditor aus.",
            "Choose your PV array in the card editor.",
          );
      const subtitle = historical ? t("Prognose und Messung", "Forecast vs. actual") :
        available ? status : t("Nicht verfügbar", "Unavailable");
      this.plotObserver?.disconnect();
      const adaptive = attrs.learning_mode === "adaptive" || (attrs.pv_array_id === "total" &&
        this.watched.some(s => s?.attributes?.learning_mode === "adaptive"));
      root.innerHTML = `<style>${css}</style>
        <ha-card class="${hass.themes?.darkMode ? "dark" : ""} ${!available || warning ? "warning" : ""}">
          <button class="head" data-focus="details" aria-label="${html(t("Mehr Infos", "More info") + (active ? " · " + active.label : ""))}">
            <span class="icon">${icon}</span>
            <span class="title"><span class="name">${html(heading)}</span>
              <span class="sub">${html(subtitle)}</span>
            </span>
            <svg class="more" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m9 6 6 6-6 6"/></svg>
          </button>
          ${this.arrayPicker(active, t)}
          ${this.hasHistory ? `<div class="views" role="group" aria-label="${t("Ansicht", "View")}">
            <button data-focus="forecast" aria-pressed="${!historical}">${liveLabel(t)}</button>
            <button data-focus="history" aria-pressed="${historical}">${t("Verlauf", "History")}</button>
          </div>` : ""}
          ${
            historical ? '<section class="history"></section>' : available
              ? `<div class="reading"><div class="value">${html(value)}<small>${unit}</small></div>
            ${
              ranges.length < 2
                ? ""
                : `<div class="switcher" role="group" aria-label="${t("Zeitraum", "Time range")}">
              ${ranges.map((h, i) => `<button data-focus="h${i}" aria-pressed="${h === hours}">${h % 1 === 0 && h <= 48 ? h + " h" : t("Alles", "All")}</button>`).join("")}</div>`
            }
          </div><div class="plot" role="slider" data-focus="chart" tabindex="0" aria-label="${html(title)}" aria-valuemin="0"></div>
          <div class="foot">${footer}</div>${note || ""}`
              : `<div class="empty">${message}</div>`
          }
          ${available && adaptive && !historical ? `<p class="history-note">${liveHint(t)}</p>` : ""}
          ${attrs.production_statistics_missing ? `<p class="statistics" role="status">${t(
            "PV-Statistiken fehlen. Prüfe, ob der Recorder den Leistungssensor erfasst und seine Zustandsklasse „measurement“ ist. Neue Sensoren brauchen etwas Zeit.",
            "PV statistics are missing. Check that Recorder tracks the power sensor and its state class is “measurement”. New sensors need time to collect readings.",
          )}</p>` : ""}
          ${summary}
        </ha-card>`;
      root.querySelectorAll(".views button").forEach((el, i) => {
        el.onclick = () => {
          this.inHistory = i === 1;
          this.draw();
        };
      });
      this.bindArrays();
      root.querySelector(".head").onclick = () => moreInfo(this, config.entity);
      root.querySelectorAll(".reading .switcher button").forEach(
        (el, i) =>
          (el.onclick = () => {
            this.range = i === ranges.length - 1 ? Infinity : ranges[i];
            this.draw();
          }),
      );
      if (historical) this.drawHistory(config.entity, attrs, lang, t, number, stat);
      else {
        this.activeHistory = undefined;
        if (available) this.watchPlot(() => this.chart(model, hours, number, when, clock, day, t));
      }
      if (focused) root.querySelector(`[data-focus="${focused}"]`)?.focus({ preventScroll: true });
    }

    loadHistory(entity, attrs) {
      // Unlike live state, the archive does not change on every HA tick. Each
      // array gets one in-flight request. Never paint a late answer into another.
      const stamp = JSON.stringify([attrs.pv_site_id, attrs.pv_array_id, attrs.history_days, attrs.generated_at]);
      const old = this.history.get(entity);
      if (old?.stamp === stamp && (old.loading || Date.now() - old.time < 5 * 60000)) return old;
      const item = { stamp, loading: true };
      this.history.set(entity, item);
      const update = async () => {
        try {
          item.days = historyRows(await this._hass.callWS({
            type: "pv_forecast_planner/history", entity_id: entity,
          }));
        } catch {
          item.failed = true;
        }
        item.loading = false;
        item.time = Date.now();
        if (this.history.get(entity) === item && this.activeHistory === item)
          this.draw();
      };
      // Some old HA frontends throw synchronously when callWS is unavailable.
      Promise.resolve().then(update);
      return item;
    }

    drawHistory(entity, attrs, lang, t, number, stat) {
      const panel = this.shadowRoot.querySelector(".history");
      const item = this.activeHistory = this.loadHistory(entity, attrs);
      if (!item.days?.length) {
        const message = item.loading ? t("Lade Verlauf …", "Loading history…") :
          item.failed ? t("Verlauf konnte nicht geladen werden.", "Could not load history.") :
          attrs.learning_mode === "physical"
            ? t("Wähle für den Vergleich einen PV-Leistungssensor aus.", "Choose a PV power sensor to compare forecasts.")
            : t("Der erste Vergleich erscheint nach einem vollständigen Tag mit Prognose und Messwerten.", "The first comparison appears after a full day with a forecast and measured output.");
        panel.innerHTML = `<div class="empty" role="status">${message}
          ${item.failed ? `<button data-focus="retry" class="retry">${t("Erneut versuchen", "Try again")}</button>` : ""}
        </div>`;
        if (item.failed) panel.querySelector(".retry").onclick = () => {
          this.history.delete(entity);
          this.draw();
        };
        return;
      }

      const dates = item.days;
      const key = this.horizon + "_kwh";
      const complete = (d) => valid(d.actual_kwh) && valid(d[key]);
      const selected = dates.find((d) => d.date === this.date) ||
        dates.findLast(complete) || dates.at(-1);
      const pos = dates.indexOf(selected);
      const format = new Intl.DateTimeFormat(lang, {
        timeZone: "UTC", day: "numeric", month: "short", year: "numeric",
        weekday: this.clientWidth >= 300 ? "short" : undefined,
      });
      const forecast = t("Prognose", "Forecast");
      const actual = t("Erzeugung", "Actual");
      const delta = complete(selected) ? selected[key] - selected.actual_kwh : null;
      const diff = (delta >= .005 ? "+" : "") + number(delta !== null && Math.abs(delta) < .005 ? 0 : delta, 2);
      // The reference is yesterday's measured yield as a forecast for the
      // selected day. Compare ISO calendar dates, including across DST changes.
      const previous = dates[pos - 1];
      const adjacent = previous && valid(previous.actual_kwh) &&
        Date.parse(selected.date) - Date.parse(previous.date) === 24 * HOUR;
      const relativeError = estimate => {
        const actual = selected.actual_kwh;
        if (!(actual > 0) || !valid(estimate)) return "—";
        const error = (estimate - actual) / actual * 100;
        if (!Number.isFinite(error)) return "—";
        return (error >= .05 ? "+" : "") + number(Math.abs(error) < .05 ? 0 : error) + " %";
      };
      const series = (values) => Array.from({ length: 24 }, (_, i) =>
        valid(values?.[i]) && values[i] >= 0 ? values[i] / 1000 : null);
      const measured = series(selected.actual), predicted = series(selected[this.horizon]);
      const showPlot = [...measured, ...predicted].some(valid);
      const comparable = dates.filter(complete);
      const totalError = comparable.reduce((s, d) => s + Math.abs(d.actual_kwh - d[key]), 0);
      const issued = Date.parse(selected[this.horizon + "_generated_at"]);
      const issuedAt = Number.isFinite(issued) ? new Intl.DateTimeFormat(lang, {
        timeZone: this._hass.config?.time_zone, day: "numeric", month: "short",
        hour: "2-digit", minute: "2-digit",
      }).format(issued) : "";
      const label = t("Mittlerer absoluter Fehler", "Mean absolute error");
      const hint = comparable.length
        ? `${label} · ${number(totalError / comparable.length, 2)} kWh · ${comparable.length} ${comparable.length === 1 ? t("Tag", "day") : t("Tage", "days")}`
        : t("Noch kein vollständiger Vergleich.", "No complete comparison yet.");
      panel.innerHTML = `<div class="date-nav">
        <button data-focus="prev" aria-label="${t("Voriger Tag", "Previous day")}" ${pos === 0 ? "disabled" : ""}>‹</button>
        <select data-focus="date" aria-label="${t("Datum", "Date")}">${dates.map((d, i) =>
          `<option value="${d.date}" ${i === pos ? "selected" : ""}>${html(format.format(Date.parse(d.date)))}</option>`).join("")}</select>
        <button data-focus="next" aria-label="${t("Nächster Tag", "Next day")}" ${pos === dates.length - 1 ? "disabled" : ""}>›</button>
        </div>
        <div class="switcher horizon" role="group" aria-label="${t("Prognosezeitpunkt", "Forecast issued")}">
          <button data-focus="today" aria-pressed="${this.horizon === "today"}">${t("Am selben Tag", "Same day")}</button>
          <button data-focus="tomorrow" aria-pressed="${this.horizon === "tomorrow"}">${t("Am Vortag", "Day before")}</button>
        </div>
        ${showPlot ? `<div class="plot" role="slider" data-focus="chart" tabindex="0"
          aria-label="${t("Stundenleistung", "Hourly power")}" aria-valuemin="0"></div>
          <div class="key"><span><i class="observed"></i>${actual} · kW</span><span><i></i>${forecast} · kW</span></div>`
          : `<div class="empty">${t("Keine Stundenwerte", "No hourly readings")}</div>`}
        <div class="foot" aria-live="polite">
          ${stat(actual, number(selected.actual_kwh, 2), "kWh")}
          ${stat(forecast, number(selected[key], 2), "kWh")}
          ${stat(t("Abweichung", "Difference"), diff, "kWh")}
        </div>
        ${delta === null ? "" : `<div class="comparison">
          <span>${t("Abweichung vom Ist", "Error vs. actual")}</span>
          <strong>${relativeError(selected[key])}</strong>
          ${adjacent ? `<span>${t("Bei Ertrag wie am Vortag", "Using the previous day’s yield")}</span>
            <strong>${relativeError(previous.actual_kwh)}</strong>` : ""}
        </div>`}
        <p class="history-note">${issuedAt ? t("Prognose vom ", "Forecast issued ") + html(issuedAt) + "<br>" : ""}
          ${t("Hier zählt die erste gespeicherte Prognose ohne spätere Korrekturen.",
            "This comparison uses the first forecast saved before later updates.")}<br>${html(hint)}</p>`;
      const select = panel.querySelector("select");
      const choose = (index) => {
        this.date = dates[index].date;
        this.draw();
      };
      select.onchange = () => choose(select.selectedIndex);
      panel.querySelector('[data-focus="prev"]').onclick = () => choose(pos - 1);
      panel.querySelector('[data-focus="next"]').onclick = () => choose(pos + 1);
      panel.querySelectorAll(".horizon button").forEach((el) => {
        el.onclick = () => {
          this.horizon = el.dataset.focus;
          choose(pos);
        };
      });
      if (showPlot) this.watchPlot(() => this.historyChart(measured, predicted, number, actual, forecast));
    }

    historyChart(measured, predicted, number, actual, forecast) {
      const plot = this.shadowRoot.querySelector(".plot");
      const width = plot.clientWidth, height = plot.clientHeight;
      const top = 11, bottom = height - 23;
      const peak = Math.max(...measured, ...predicted);
      const max = peak <= 1 ? 1 : Math.ceil(peak / 2) * 2;
      const span = (width - 44) / 24;
      const x = (i) => 4 + span * (i + .5);
      const y = (v) => bottom - v / max * (bottom - top);
      const hour = (i) => String(i).padStart(2, "0") + ":00";
      const forecastLine = predicted.map((v, i) => valid(v)
        ? `${valid(predicted[i - 1]) ? "L" : "M"}${x(i)} ${y(v)}` : "").join("");
      plot.innerHTML = `<svg aria-hidden="true">
        ${[0, .25, .5, .75, 1].map((f) =>
          `<path class="axis" d="M4 ${y(max*f)}H${width-40}"/>
          <text x="${width}" text-anchor="end" y="${y(max*f) + 4}">${number(max*f, 2)}</text>`).join("")}
        ${(width < 240 ? [0, 8, 16, 24] : [0, 6, 12, 18, 24]).map((i) =>
          `<text x="${x(i-.5)}" y="${height-3}" text-anchor="${i ? "middle" : "start"}">${hour(i)}</text>`).join("")}
        ${measured.map((v, i) => valid(v) && v > 0
          ? `<rect x="${x(i)-.38*span}" y="${y(v)}" width="${.76*span}" height="${bottom-y(v)}"
              rx="2" fill="var(--gold)"/>` : "").join("")}
        <path class="line" d="${forecastLine}"/>
        ${predicted.map((v, i) => valid(v) && !valid(predicted[i-1]) && !valid(predicted[i+1])
          ? `<circle cx="${x(i)}" cy="${y(v)}" r="2" fill="var(--accent)"/>` : "").join("")}
        <g class="guide"><path d="M0 ${top}V${bottom}" stroke="currentColor" opacity=".6" stroke-dasharray="3 3"/></g>
      </svg><div class="tip"></div>`;
      const watts = (v) => valid(v) ? number(v, 2) + " kW" : "—";
      this.bindGuide(plot, 24, (i) => ({
        left: x(i), title: hour(i) + " – " + hour(i+1),
        lines: [actual + " " + watts(measured[i]), forecast + " " + watts(predicted[i])],
      }), (offset) => Math.floor((offset - 4) / span));
    }

    chart(model, hours, number, when, clock, day, t) {
      const plot = this.shadowRoot.querySelector(".plot");
      const { rows, unit } = model;
      const start = rows[0][0],
        end = start + HOUR * hours;
      const visible = rows.filter((r) => r[0] <= end);
      // Interpolate a partial interval only inside the available forecast.
      const tail = visible.at(-1),
        next = rows[visible.length];
      if (tail[0] < end && next) {
        const part = (end - tail[0]) / (next[0] - tail[0]);
        visible.push([end, tail[1] + part * (next[1] - tail[1])]);
      }
      const width = Math.max(100, plot.clientWidth),
        height = plot.clientHeight;
      const last = width - 37,
        top = 11,
        bottom = height - 25;
      const max = model.scale(visible);
      const x = (time) => 5 + ((time - start) / (end - start)) * (last - 5);
      const y = (n) => bottom - (n / max) * (bottom - top);
      const line = visible.map(([time, power], i) =>
        (i ? "L" : "M") + x(time).toFixed(1) + " " + y(power).toFixed(1)).join("");
      const ticks = width < 330 || (hours > 24 && width < 380) ? 3 : 4;
      plot.innerHTML = `<svg aria-hidden="true">
        <defs><linearGradient id="wash" x1="0" x2="0" y1="0" y2="1">
          <stop stop-color="var(--accent)" stop-opacity=".33"/><stop offset="1" stop-color="var(--accent)" stop-opacity=".025"/>
        </linearGradient></defs>
        ${[0, 0.25, 0.5, 0.75, 1]
          .map(
            (f) => `<path class="axis" d="M5 ${y(max * f)}H${last}"/>
          <text x="${width}" text-anchor="end" y="${y(max * f) + 4}">${number(max * f, 2)}</text>`,
          )
          .join("")}
        ${Array.from({ length: ticks + 1 }, (_, i) => {
          const time = start + ((end - start) * i) / ticks;
          return `<text x="${i ? (i === ticks && hours > 24 ? width : x(time)) : 0}" y="${height - 3}" text-anchor="${i ? (i === ticks && hours > 24 ? "end" : "middle") : "start"}">${i === 0 ? t("Jetzt", "Now") : hours > 48 ? day.format(time) : hours > 24 ? when(time) : clock.format(time)}</text>`;
        }).join("")}
        <path d="${line}L${x(visible.at(-1)[0])} ${bottom}L5 ${bottom}Z" fill="url(#wash)"/>
        <path class="line" d="${line}"/>
        <circle cx="5" cy="${y(visible[0][1])}" r="4.5" stroke="var(--surface)" stroke-width="2" fill="var(--accent)"/>
        <g class="guide"><path d="M0 ${top}V${bottom}" stroke="currentColor" opacity=".4" stroke-dasharray="3 3"/>
          <circle r="5" fill="var(--accent)" stroke="var(--surface)" stroke-width="2"/></g>
        </svg><div class="tip"></div>`;
      this.bindGuide(plot, visible.length, (i) => {
        const row = visible[i];
        return {
          left: x(row[0]), cy: y(row[1]),
          title: `${when(row[0])} · ${number(row[1], 2)} ${unit}`,
          lines: [],
        };
      }, (offset) => {
        const time = start + (end - start) * (offset - 5) / (last - 5);
        return visible.reduce(
          (best, row, i) => Math.abs(row[0] - time) < Math.abs(visible[best][0] - time) ? i : best, 0,
        );
      });
    }

    bindGuide(plot, count, point, indexAt, initial = 0) {
      const width = plot.clientWidth,
        tip = plot.querySelector(".tip"),
        guide = plot.querySelector(".guide");
      let index = 0;
      plot.setAttribute("aria-valuemax", count - 1);
      const show = (i, active = true) => {
        index = Math.max(0, Math.min(count - 1, i));
        const { left, cy, title, lines } = point(index);
        const details = [title, ...lines];
        plot.setAttribute("aria-valuenow", index);
        plot.setAttribute("aria-valuetext", details.join(" · "));
        if (!active) return;
        tip.innerHTML = details.map(html).join("<br>");
        tip.style.display = guide.style.display = "block";
        tip.style.left = Math.max(0, Math.min(left + 9, width - tip.offsetWidth)) + "px";
        if (left > width * 0.55) tip.style.left = Math.max(0, left - tip.offsetWidth - 9) + "px";
        guide.setAttribute("transform", `translate(${left},0)`);
        guide.querySelector("circle")?.setAttribute("cy", cy);
      };
      const hide = () => {
        tip.style.display = guide.style.display = "none";
      };
      const seek = (event) => show(indexAt(event.clientX - plot.getBoundingClientRect().left));
      plot.onpointermove = plot.onpointerdown = seek;
      plot.onpointerleave = plot.onpointercancel = plot.onblur = hide;
      plot.onfocus = () => show(index);
      plot.onkeydown = (event) => {
        const next = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: count - 1 };
        if (event.key === "Escape") hide();
        if (Object.hasOwn(next, event.key)) {
          event.preventDefault();
          show(next[event.key]);
        }
      };
      show(initial, false);
      return () => show(index, tip.style.display === "block");
    }
  }

  class DetailCard extends ForecastCard {
    static getConfigElement() {
      const editor = document.createElement(editorTag);
      editor.detail = true;
      return editor;
    }
  }

  // Compact cards share one set of readings. Only the chart asks for past slots.
  const watts = (value) => Number.isFinite(value) && value >= 0 ? value : null;
  function production(hass, sources) {
    if (!Array.isArray(sources) || !sources.length || hass.connected === false) return null;
    let total = 0;
    for (const id of new Set(sources)) {
      const meter = hass.states[id];
      const unit = meter?.attributes?.unit_of_measurement;
      if (!String(meter?.state ?? "").trim() || (unit !== "W" && unit !== "kW")) return null;
      const value = watts(Number(meter.state));
      if (value === null) return null;
      total += value * (unit === "kW" ? 1000 : 1);
    }
    return watts(total);
  }

  const editorTag = "pv-forecast-chart-editor";
  const layouts = ["large", "compact", "values"];
  const sensorId = /^sensor\.[a-z0-9_]+$/;
  const maxHours = 168;
  const defaultLayout = type => type?.endsWith("pv-forecast-values") ? "values" : "large";

  // Keep the entity as the sole source of truth. Switching from the site to
  // an array changes the forecast, meter list and history in one operation.
  class ChartEditor extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({mode: "open"});
    }
    setConfig(config) {
      if (this.config && Object.keys({...config,...this.config}).every(k => config[k] === this.config[k])) return;
      this.config = {...config};
      this.render();
    }
    set hass(hass) {
      const language = hass.locale?.language || hass.language || navigator.language;
      const update = !this._hass || language !== this.lang ||
        this._hass.states[this.config?.entity]?.attributes?.valid_until !==
        hass.states[this.config?.entity]?.attributes?.valid_until;
      this._hass = hass;
      this.lang = language;
      if (update) this.render();
    }
    change(key, value) {
      const next = {...this.config};
      if (value === "") delete next[key];
      else next[key] = value;
      if (key === "battery_entity") delete next.battery_forecast_entity;
      if (next.past_hours === 0 && next.future_hours === 0) {
        next[key === "past_hours" ? "future_hours" : "past_hours"] = 24;
      }
      // Keep native inputs in place while editing so tabbing or clicking
      // the next field cannot discard the pending click.
      if (key === "name" || key === "past_hours" || key === "future_hours") {
        this.config = next;
        for (const field of this.shadowRoot.querySelectorAll('input[type="number"]')) {
          if (field.dataset.key !== key) field.value = next[field.dataset.key] ?? 24;
        }
        const secondary = this.shadowRoot.querySelector('[data-key="battery_forecast_entity"]');
        if (secondary) secondary.parentElement.hidden = next.future_hours === 0;
      } else this.setConfig(next);
      this.dispatchEvent(new CustomEvent("config-changed", {
        detail:{config:next}, bubbles:true, composed:true,
      }));
    }
    render() {
      if (!this.config || !this._hass) return;
      const cfg = this.config, hass = this._hass;
      const t = (de,en) => this.lang.startsWith("de") ? de : en;
      const layout = cfg.layout ?? defaultLayout(cfg.type);
      const sensors = Object.values(hass.states).filter(s => sensorId.test(s.entity_id));
      const power = sensors.filter(s => powerType(s) === "pv_power_w");
      const label = s => s.attributes.friendly_name || s.entity_id;
      const arrays = power.map(s => {
        const a = s.attributes;
        const total = a.pv_array_id === "total";
        return {id:s.entity_id, name:total ? t("Gesamt", "Total") :
          a.pv_array_name || label(s), order:total ? 0 : 1};
      });
      const batteries = sensors.filter(s => s.attributes?.unit_of_measurement === "%").map(s => ({
        id:s.entity_id, name:label(s), order:Array.isArray(s.attributes.forecast) ? 0 :
          s.attributes.device_class === "battery" || /batter|akku|soc|ladung/i.test(label(s)) ? 1 : 2,
      }));
      // Prioritise likely import meters without relying on a particular inverter
      // integration. A cumulative energy counter cannot be plotted as power.
      const meters = sensors.filter(s => ["W", "kW"].includes(s.attributes?.unit_of_measurement) &&
        powerType(s) !== "pv_power_w" && !Array.isArray(s.attributes.forecast) &&
        hass.entities?.[s.entity_id]?.platform !== "pv_forecast_planner"
      ).map(s => ({
        id:s.entity_id, name:label(s),
        order:/netzbezug|grid[ _-]?import|power[ _-]?absorbed|strombezug/i
          .test(label(s) + " " + s.entity_id) ? 0 : 1,
      }));
      const select = (key, title, list, empty) => {
        list.sort((a,b) => a.order - b.order || a.name.localeCompare(b.name));
        const missing = !list.some(o => o.id === cfg[key]);
        const choose = missing && key === "entity";
        if (missing && cfg[key] && !choose) list.unshift({id:cfg[key], name:cfg[key]});
        const options = list.map(o => '<option value="' + html(o.id) + '" title="' + html(o.id) + '"' +
          (o.id === cfg[key] ? ' selected' : '') + '>' + html(o.name) + '</option>').join("");
        return `<label>${title}<select data-key="${key}">
          ${choose ? `<option value="" selected disabled>${t("PV-Anlage wählen","Choose a PV array")}</option>` : ""}
          ${empty ? `<option value="">${empty}</option>` : ""}${options}</select></label>`;
      };
      const hours = (key, title) => `<label>${title}<span class="time"><input type="number"
        min="0" max="${maxHours}" step="1" required data-key="${key}"
        value="${html(cfg[key] ?? 24)}"><span>h</span></span></label>`;
      const end = Date.parse(hass.states[cfg.entity]?.attributes?.valid_until);
      const through = Number.isFinite(end) ? new Intl.DateTimeFormat(this.lang, {
        weekday:"short",day:"numeric",month:"short",hour:"2-digit",minute:"2-digit",
        timeZone:hass.locale?.time_zone === "local" ? undefined : hass.config?.time_zone,
      }).format(end) : "";
      const root = this.shadowRoot;
      const focused = root.activeElement?.dataset.key;
      const base = `<style>
        :host{display:grid;gap:16px;color:var(--primary-text-color);font-size:14px}
        [hidden]{display:none}
        label,section{display:grid;gap:7px;min-width:0;font-weight:500}
        select,input,.time,button{box-sizing:border-box;font:inherit;color:inherit;min-width:0;width:100%;
          padding:11px 12px;border:1px solid var(--divider-color,#8886);border-radius:11px;
          background:var(--card-background-color,#fff)}
        .line,.modes{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
        .modes{grid-template-columns:repeat(3,minmax(0,1fr));gap:5px}
        button{cursor:pointer;padding:9px 2px}
        button[aria-pressed=true]{border-color:var(--primary-color,#1680cb);
          background:color-mix(in srgb,var(--primary-color,#1680cb) 14%,transparent)}
        button svg{display:block;width:40px;height:24px;margin:0 auto 6px}
        .time{display:flex;align-items:center;padding:0 12px 0 0}
        .time input{border:none;background:none}
        small{font-weight:400;font-size:13px;color:var(--secondary-text-color);line-height:1.45}
      </style>
      ${select("entity",t("PV-Anlage","PV array"),arrays)}
      <label>${t("Titel","Title")}<input type="text" data-key="name" value="${html(cfg.name)}"
        placeholder="${t("Optional","Optional")}"></label>`;
      root.innerHTML = this.detail ? base : base + `
      <section><span>${t("Darstellung","Layout")}</span><div class="modes">
        ${layouts.map((mode,i) => `<button type="button" data-layout="${mode}" aria-pressed="${layout === mode}">
          <svg aria-hidden="true" viewBox="0 0 40 24" fill="none" stroke="currentColor" stroke-width="1.6"
            stroke-linejoin="round" stroke-linecap="round">
            <rect x="1" y="${1+i*2}" width="38" height="${22-4*i}" rx="4" opacity=".55"/>
            ${i===2 ? '<path d="M7 12h9m8 0h9" stroke-width="3"/>' :
              `<path d="M6 17l6 -${i?5:9} 6 ${i?4:8} 7 -${i?3:6} 8 ${i?3:6}"/>`}
          </svg>${[t("Groß","Large"),t("Kompakt","Compact"),t("Nur Werte","Values only")][i]}
        </button>`).join("")}</div></section>
      ${layout !== "values" ? `<section><div class="line">
        ${hours("past_hours",t("Vergangenheit","History"))}
        ${hours("future_hours",t("Zukunft","Forecast"))}</div>
        <small>${t("0 bis 168 Stunden je Richtung. Mit 0 blendest du eine Seite aus.",
          "0 to 168 hours in each direction. Set one side to 0 to hide it.")}
          ${through ? html(t("PV-Prognose bis ","PV forecast until ")+through)+"." : ""}</small>
      </section>` : ""}
      <section>${select("battery_entity",t("Batterie","Battery"),batteries,t("Ohne Batterie","No battery"))}
        <small>${t("Wähle den Ladestand in %. Battery SoC Forecast liefert auch die Vorschau.",
          "Select a charge level in %. Battery SoC Forecast also includes the outlook.")}</small></section>
      ${cfg.battery_entity && layout !== "values" ?
        select("battery_forecast_entity", t("Batterieprognose","Battery forecast"),
          batteries.filter(b => b.order===0 && b.id !== cfg.battery_entity),
          t("Vom gewählten Sensor, falls vorhanden","From selected sensor, if available")) : ""}
      <section>${select("grid_entity",t("Netzbezug","Grid import"),meters,
        t("Ohne Netzbezug","No grid import"))}
        <small>${t("Wähle die Bezugsleistung in W oder kW. Der Sensor sollte bei Einspeisung 0 anzeigen.",
          "Choose import power in W or kW. The sensor should read 0 when exporting.")}</small></section>`;
      const secondary = root.querySelector('[data-key="battery_forecast_entity"]');
      if (secondary) secondary.parentElement.hidden = cfg.future_hours === 0;
      for (const field of root.querySelectorAll("[data-key]")) {
        field.onchange = () => {
          if (!field.reportValidity()) {
            field.value = this.config[field.dataset.key] ?? 24;
            return;
          }
          this.change(field.dataset.key, field.type === "number" ? field.valueAsNumber : field.value);
        };
        if (focused === field.dataset.key) field.focus({preventScroll:true});
      }
      for (const button of root.querySelectorAll("[data-layout]")) {
        button.onclick = () => {
          this.change("layout", button.dataset.layout);
          root.querySelector("button[aria-pressed=true]")?.focus({preventScroll:true});
        };
      }
    }
  }
  if (!customElements.get(editorTag)) customElements.define(editorTag, ChartEditor);

  const percent = value => watts(value) !== null && value <= 100 ? value : null;
  const percentage = state => state?.attributes?.unit_of_measurement === "%";
  function batteryNow(hass, id) {
    const sensor = hass.states[id];
    if (hass.connected === false || !percentage(sensor) || !String(sensor.state ?? "").trim()) return null;
    return percent(Number(sensor.state));
  }

  // Battery predictions are instants, not interval means. The first and last
  // can fall between quarter hours, e.g. when a charge limit is reached.
  function batteryCurve(sensor, now, end) {
    if (!percentage(sensor) || !valid(sensor.state) || end <= now) return [];
    const result = [];
    let last;
    for (const [time, value] of points(sensor.attributes.forecast)) {
      if (percent(value) === null || (last && time - last[0] > STEP)) break;
      if (time > now && last) {
        const [t, v] = last;
        const at = x => [x, v + (value-v) * (x-t)/(time-t)];
        if (t <= now) result.push(at(now));
        result.push(at(Math.min(time,end)));
        if (time >= end) break;
      } else if (time > now) result.push([time, value]);
      last = [time, value];
    }
    return result;
  }

  function compactRows(main, now, past, config, battery) {
    const slot = Math.floor(now / STEP) * STEP;
    const start = now - (past ? config.past_hours : 0) * HOUR;
    const requested = now + (past ? config.future_hours : 0) * HOUR;
    const forecast = new Map(), attrs = main?.attributes;
    let pvEnd = now;
    if (powerType(main) === "pv_power_w" && valid(main.state) && !(Date.parse(attrs.expires_at) <= now)) {
      for (const row of Array.isArray(attrs.forecast) ? attrs.forecast : []) {
        if (!Array.isArray(row)) continue;
        const time = Date.parse(row[0]);
        if (time % STEP || !Number.isFinite(time) || time < slot || (time >= requested && time !== slot)) continue;
        if (watts(row[1]) !== null) {
          forecast.set(time, row[1]);
          pvEnd = Math.max(pvEnd, time + STEP);
        }
      }
    }
    const soc = batteryCurve(battery, now, requested);
    const available = Math.max(pvEnd, soc.at(-1)?.[0] ?? now);
    const stop = available > now ? Math.min(requested, available) : requested;
    const rows = [];
    // Absolute timestamps keep repeated local hours distinct at the end of DST.
    for (let time = Math.floor(start / STEP) * STEP; time < stop || time <= slot; time += STEP) {
      rows.push(time < slot ? past.get(time) || [time, null, null, null, null] :
        [time, null, forecast.get(time) ?? null, null, null]);
    }
    return {start, stop, rows, soc, limited:pvEnd < requested, pvEnd};
  }

  const compactCSS = `${palette}
    :host {display:block;min-width:0;container-type:inline-size;color:var(--primary-text-color,#202931)}
    ha-card {box-sizing:border-box;display:block;padding:clamp(12px,4cqw,20px);min-height:100%;
      color:inherit;font-variant-numeric:tabular-nums;
      --surface:var(--ha-card-background,var(--card-background-color,#fff))}
    h3 {margin:0;font-size:15px;font-weight:550;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .metrics {display:grid;grid-auto-flow:column;grid-auto-columns:minmax(0,1fr);align-items:center}
    .metric {display:grid;justify-items:center;gap:4px;line-height:1.15;white-space:nowrap;min-width:0;
      --value:var(--sun);--color:var(--gold)}
    .metric:nth-child(2) {--value:var(--blue);--color:var(--line)}
    button.metric {cursor:pointer;appearance:none;border:0;padding:0;background:none;color:inherit;
      font:inherit;line-height:1.15}
    .metric + .metric {border-inline-start:1px solid color-mix(in srgb,currentColor 10%,transparent)}
    .meters {position:relative}
    .meters select {position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}
    button.metric:hover .label,.meters:hover .label {text-decoration:underline;text-underline-offset:3px}
    button.metric:focus-visible,.meters:focus-within {outline:2px solid var(--blue);outline-offset:2px}
    strong {color:var(--value);font-size:clamp(17px,7cqw,30px);font-weight:550;letter-spacing:-.035em}
    small {color:var(--muted);font-size:clamp(10px,3.8cqw,14px);letter-spacing:0;font-weight:450;margin-inline-start:.26em}
    .label {display:flex;align-items:center;gap:5px;font-size:clamp(11px,3.4cqw,13px)}
    .label::before {content:"";width:8px;height:8px;border-radius:50%;background:var(--color)}
    .plot {position:relative;height:clamp(165px,43cqw,216px);margin-top:16px;cursor:crosshair;touch-action:pan-y;
      outline:none;direction:ltr}
    .plot:focus-visible {outline:2px solid var(--primary-color,#178cd2);outline-offset:3px}
    svg {display:block;position:absolute;inset:0;width:100%;height:100%}
    text {font-family:inherit;font-size:11px;fill:var(--muted)}
    .axis {stroke:currentColor;opacity:.1;stroke-dasharray:3 4}
    .trace {fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
    .guide {display:none;pointer-events:none}
    .tip {max-width:100%;box-sizing:border-box;position:absolute;display:none;pointer-events:none;top:3px;
      background:var(--primary-text-color,#202931);color:var(--surface);padding:7px 10px;
      border-radius:9px;font-size:12px;line-height:1.6;box-shadow:0 4px 14px #0002}
    @container (max-width:255px) {
      ha-card {padding:8px}
      .label {font-size:10px;gap:3px}
      .label::before {width:6px;height:6px}
      strong {font-size:7cqw}
    }
    .metric.soc-value {--value:var(--leaf);--color:var(--leaf)}
    .metric.grid {--value:var(--import);--color:var(--import)}
    .grid-trace {fill:none;stroke:var(--import);stroke-width:1.7;stroke-linejoin:round;stroke-linecap:round}
    .extra strong {font-size:clamp(15px,6.1cqw,29px)}
    .extra small {font-size:clamp(10px,3cqw,14px)}
    header {display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:12px}
    header h3 {min-width:0}
    .limit {color:var(--muted);font-size:11px;text-align:end;margin-inline-start:auto;white-space:nowrap}
    .large .plot {height:clamp(190px,52cqw,266px)}
    .compact {padding:clamp(10px,3cqw,15px)}
    .compact .plot {height:clamp(120px,30cqw,150px);margin-top:7px}
    .compact header {margin-bottom:6px}
    .compact h3 {font-size:14px}
    .compact .metric {display:flex;align-items:baseline;justify-content:center;gap:7px}
    .compact strong {font-size:clamp(15px,4.6cqw,20px)}
    .compact small,.compact .label {font-size:clamp(10px,3cqw,12px)}
    .compact .label::before {width:6px;height:6px}
    .compact .label {gap:3px}
    .compact .tip {font-size:11px;padding:4px 7px;line-height:1.45}
    .compact text {font-size:10px}
    .soc {stroke:var(--leaf);fill:none;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
    .soc.estimate {stroke-dasharray:4 4}
    .charge {fill:var(--leaf)}
    @container (max-width:590px) {
      .compact.extra .metric {display:grid;gap:2px}
    }
    @container (max-width:385px) {
      .compact .metric {display:grid;gap:2px}
      .extra .label {font-size:clamp(9px,3.55cqw,11px);gap:3px}
      .extra .label::before {width:5px;height:5px}
    }
    @container (max-width:255px) {
      .extra strong {font-size:6.1cqw}
      .extra .label::before {display:none}
      .extra small {margin-inline-start:.1em;font-size:4cqw}
    }
    .four strong {font-size:min(5.3cqw,27px)}
    .four small {font-size:min(3cqw,13px);margin-inline-start:.15em}
    .four .label {font-size:min(3.2cqw,13px);gap:3px}
    .compact.four .metric {display:grid;gap:2px}
    .compact.four strong {font-size:min(5.3cqw,20px)}
    @container (max-width:340px) {
      .four .label::before {display:none}
      .four .label {font-size:min(3.65cqw,11px)}
    }
  `;

  class ValuesCard extends ForecastCard {
    // Only offer sensors the signed-in user can read.
    static getConfigElement() { return document.createElement(editorTag); }
    get withPlot() { return this.config?.layout !== "values"; }
    getCardSize() {
      const mode = this.config?.layout || defaultLayout(this.localName);
      return ({large:6, compact:4, values:2})[mode] + (this.config?.name ? 1 : 0);
    }
    connectedCallback() {
      super.connectedCallback();
      const tick = () => {
        this.timer = setTimeout(() => {
          this.draw();
          tick();
        }, 60100 - Date.now() % 60000);
      };
      tick();
    }
    disconnectedCallback() {
      super.disconnectedCallback();
      clearTimeout(this.timer);
      this.archive = this.inputs = undefined;
    }
    setConfig(config) {
      const {entity, name, layout = defaultLayout(this.localName), past_hours = 24, future_hours = 24,
        battery_entity, battery_forecast_entity, grid_entity} = config;
      if (!sensorId.test(entity || "") || [battery_entity, battery_forecast_entity, grid_entity]
        .some(id => id && !sensorId.test(id))) {
        throw new Error(localeDE() ? "Sensor auswählen" : "Choose a sensor");
      }
      if (!layouts.includes(layout) ||
          [past_hours, future_hours].some(n => !Number.isInteger(n) || n < 0 || n > maxHours) ||
          (layout !== "values" && !past_hours && !future_hours)) {
        throw new Error(localeDE() ? "Darstellung und Zeitraum prüfen (0–168 h)." :
          "Check the layout and time range (0–168 h).");
      }
      this.config = {entity, name, layout, past_hours, future_hours,
        battery_entity, battery_forecast_entity, grid_entity};
      this.inputs = this.moveDot = undefined;
      if (!this.withPlot || !past_hours) this.archive = undefined;
      this.draw();
    }
    set hass(hass) {
      this._hass = hass;
      this.draw();
    }
    draw() {
      const hass = this._hass;
      if (!hass || !this.config || !this.isConnected || !this.clientWidth) return;
      const root = this.shadowRoot;
      const {entity, name, layout, battery_entity: batteryId,
        battery_forecast_entity: forecastId, grid_entity: gridId} = this.config;
      const main = hass.states[entity];
      const sources = main?.attributes?.production_entities;
      const lang = hass.locale?.language || hass.language || navigator.language;
      const zone = hass.locale?.time_zone === "local" ? undefined : hass.config?.time_zone;
      const now = Date.now(), dark = hass.themes?.darkMode;
      const past = this.withPlot ? this.overlay(main, now) : undefined;
      const battery = batteryId && this.withPlot ? hass.states[forecastId || batteryId] : undefined;
      const charge = batteryId ? batteryNow(hass, batteryId) : null;
      const inputs = [main, past, lang, zone, dark, Math.floor(now / 60000), this.clientWidth,
        battery?.attributes?.forecast, battery?.attributes?.unit_of_measurement, valid(battery?.state)];
      const measured = production(hass, sources);
      const grid = gridId ? production(hass, [gridId]) : null;
      if (inputs.every((v, i) => v === this.inputs?.[i])) {
        if (this.measured !== measured || this.charge !== charge || this.grid !== grid)
          this.updateReading(measured, charge, grid);
        return;
      }
      this.inputs = inputs;
      const t = (de, en) => lang.startsWith("de") ? de : en;
      // These indices match the overlay columns even without a battery.
      const columns = [1, 2];
      if (batteryId) columns.push(3);
      if (gridId) columns.push(4);
      const names = ["", t("Ist", "Actual"), liveLabel(t),
        t("Batterie", "Battery"), t("Netzbezug", "Grid import")];
      const liveName = this.clientWidth / columns.length < 90 ? t("Prognose", "Forecast") : names[2];
      const meters = Array.isArray(sources) ?
        [...new Set(sources.filter(id => sensorId.test(id) && hass.states[id]))] : [];
      const targets = {1:meters[0], 3:batteryId, 4:gridId};
      const data = compactRows(main, now, past, this.config, battery);
      const {rows, limited, pvEnd} = data;
      const current = rows.findIndex(([time]) => time + STEP > now);
      this.measured = measured;
      this.charge = charge;
      this.grid = grid;
      const units = ["W", "kW", "MW"];
      const format = (w, markup = false, soc = false) => {
        if (w == null) return "—";
        const index = w >= 999995 ? 2 : w >= 999.5 ? 1 : 0;
        const scaled = w / 1000 ** index;
        const digits = soc ? 1 : !index || scaled >= 99.95 ? 0 : scaled >= 9.995 ? 1 : 2;
        const value = scaled.toLocaleString(lang, {maximumFractionDigits:digits});
        const unit = soc ? "%" : units[index];
        return value + (markup ? "<small>" + unit + "</small>" : " " + unit);
      };
      const label = limited ? (pvEnd > now ? t("PV bis ", "PV until ") +
        new Intl.DateTimeFormat(lang, {timeZone:zone, weekday:"short", hour:"2-digit",
          minute:"2-digit", hourCycle:"h23"}).format(pvEnd) :
        t("Keine PV-Prognose", "No PV forecast")) : "";
      const live = [now, measured, rows[current][2], charge, grid];
      const focused = root.activeElement;
      const classes = [layout, dark && "dark", batteryId && "battery",
        columns.length > 2 && "extra", columns.length === 4 && "four"].filter(Boolean).join(" ");
      this.plotObserver?.disconnect();
      root.innerHTML = `<style>${compactCSS}</style>
        <ha-card class="${classes}">
        ${name || label ? `<header>${name ? `<h3>${html(name)}</h3>` : ""}
          ${label ? `<span class="limit">${html(label)}</span>` : ""}</header>` : ""}
        <div class="metrics">${columns.map(i => {
          const value = `<strong>${format(live[i],true,i===3)}</strong>
            <span class="label">${i===2 ? liveName : names[i]}</span>`;
          if (i===2) {
            const hint = main?.attributes?.learning_mode === "adaptive" ? liveHint(t) :
              t("Aktuelle Prognose inklusive möglicher Kurzzeitkorrekturen.",
                "Current forecast including any short-term corrections.");
            return `<div class="metric" title="${names[i]} · ${hint}">${value}</div>`;
          }
          if (i===1 && meters.length > 1) {
            const label = t("PV-Messsensor öffnen", "Choose a PV meter");
            return `<div class="metric actual meters" title="${label}">${value}
              <select aria-label="${label}" data-column="1">
                <option value="" disabled selected>${label}</option>
                ${meters.map(id => `<option value="${id}">${html(hass.states[id].attributes?.friendly_name || id)}</option>`).join("")}
              </select></div>`;
          }
          if (!targets[i]) return `<div class="metric">${value}</div>`;
          const kind = {1:"actual",3:"soc-value",4:"grid"}[i];
          return `<button class="metric ${kind}" type="button" data-column="${i}"
            title="${t(names[i] + " öffnen","Open " + names[i] + " history")}">${value}</button>`;
        }).join("")}</div>
        ${this.withPlot ? `<div class="plot" tabindex="0" role="slider" aria-valuemin="0"
          aria-label="${t("PV-Leistung", "PV power")} · ${columns.map(i=>names[i]).join(", ")}"></div>` : ""}
      </ha-card>`;
      const pvReading = root.querySelector("strong");
      const socReading = root.querySelector(".soc-value strong");
      const gridReading = root.querySelector(".metric.grid strong");
      for (const control of root.querySelectorAll("[data-column]")) {
        const index = control.dataset.column;
        if (control.localName === "select") {
          control.onchange = () => {
            const id = control.value;
            control.value = "";
            if (meters.includes(id)) moreInfo(this, id);
          };
        } else control.onclick = () => moreInfo(this, targets[index]);
        if (focused?.dataset.column === index) control.focus({preventScroll:true});
      }
      this.updateReading = (w, pct, imported) => {
        if (this.measured !== w) pvReading.innerHTML = format(w, true);
        if (socReading && this.charge !== pct) socReading.innerHTML = format(pct, true, true);
        if (gridReading && this.grid !== imported) gridReading.innerHTML = format(imported, true);
        this.measured = w;
        this.charge = pct;
        this.grid = imported;
        this.moveDot?.(w, pct, imported);
      };
      if (this.withPlot) {
        this.moveDot = undefined;
        this.watchPlot(() => {
          this.drawOverlay({...data, current, now, format, columns, names, lang, zone, t});
          this.moveDot(this.measured, this.charge, this.grid);
        });
        if (focused?.classList.contains("plot")) root.querySelector(".plot").focus({preventScroll:true});
      }
    }

    overlay(main, now) {
      const hass = this._hass;
      const slot = Math.floor(now / STEP) * STEP;
      const attrs = main?.attributes;
      const {entity, past_hours, battery_entity, grid_entity} = this.config;
      const key = JSON.stringify([entity, attrs?.pv_site_id, attrs?.pv_array_id,
        attrs?.production_entities, slot, hass.connected, !!hass.callWS, powerType(main),
        past_hours, battery_entity, grid_entity, hass.user?.id]);
      const same = this.archive?.key === key && this.archive.connection === hass.connection;
      if (same && !(this.archive.retry <= now)) return this.archive.points;
      const item = this.archive = { key, connection: hass.connection,
        points: same ? this.archive.points : new Map() };
      if (!past_hours || hass.connected === false || powerType(main) !== "pv_power_w" || !hass.callWS)
        return item.points;
      (async () => {
        try {
          const request = {type:"pv_forecast_planner/overlay", entity_id:entity};
          if (past_hours !== 24) request.past_hours = past_hours;
          if (battery_entity) request.battery_entity = battery_entity;
          if (grid_entity) request.grid_entity = grid_entity;
          const result = await hass.callWS(request);
          if (this.archive !== item || !Array.isArray(result?.points)) return;
          const rows = new Map();
          for (const row of result.points) {
            if (!Array.isArray(row)) continue;
            const stamp = Date.parse(row[0]);
            if (stamp % STEP === 0 && stamp >= slot - past_hours * HOUR && stamp < slot)
              rows.set(stamp, [stamp, watts(row[1]), watts(row[2]),
                battery_entity ? percent(row[3]) : null, grid_entity ? watts(row[4]) : null]);
          }
          item.points = rows;
          // Recorder may still be writing the final five-minute sample at a
          // quarter-hour boundary. Retry once on the next minute tick.
          const last = rows.get(slot - STEP);
          if (now < slot + 60000 && ((attrs?.production_entities?.length && last?.[1] == null) ||
              (battery_entity && last?.[3] == null) || (grid_entity && last?.[4] == null))) {
            item.retry = slot + 60000;
          }
          this.draw();
        } catch {
          item.retry = Date.now() + 5 * 60000;
        }
      })();
      return item.points;
    }

    drawOverlay({rows, start, stop, soc, current, now, format, columns, names, lang, zone, t}) {
      const plot = this.shadowRoot.querySelector(".plot");
      const width = plot.clientWidth, height = plot.clientHeight;
      const small = this.config.layout === "compact";
      const battery = !!this.config.battery_entity;
      const grid = !!this.config.grid_entity;
      const top = small ? 21 : 27, bottom = height - (small ? 30 : 38);
      const left = small ? 27 : 32, right = Math.max(left+1, width - (battery ? 29 : 2));
      const x = time => left + (time-start)/(stop-start)*(right-left);
      const peak = Math.max(this.measured, this.grid, ...rows.flatMap(r => [r[1], r[2], r[4]]));
      const step = [250, 500, 1000, 2000, 2500, 5000, 10000, 20000, 25000, 50000]
        .find(s => 4 * s >= peak) || Math.ceil(peak / 4000) * 1000;
      const y = v => bottom - v / (4 * step) * (bottom - top);
      const pct = v => bottom - v/100 * (bottom-top);
      const clock = new Intl.DateTimeFormat(lang, {
        timeZone:zone, hour:"2-digit", minute:"2-digit", hourCycle:"h23",
      });
      const day = new Intl.DateTimeFormat(lang, {timeZone:zone, day:"numeric", month:"short"});
      const calendar = new Intl.DateTimeFormat("sv-SE", {timeZone:zone});
      const localDay = time => Date.parse(calendar.format(time)) / (24 * HOUR);
      const today = localDay(now);
      const dayName = time => [t("Gestern","Yesterday"), t("Heute","Today"), t("Morgen","Tomorrow")]
        [localDay(time) - today + 1] || day.format(time);
      const zonedClock = new Intl.DateTimeFormat(lang, {
        timeZone:zone, hour:"2-digit", minute:"2-digit", hourCycle:"h23", timeZoneName:"shortOffset",
      });
      const slotLabel = time => {
        const label = clock.format(time);
        return [time-HOUR,time+HOUR].some(t => clock.format(t) === label) ? zonedClock.format(time) : label;
      };
      const marker = t("Jetzt", "Now");
      const count = right-left >= 354 ? 4 : right-left >= 168 ? 2 : 1;
      const axis = (small ? [0,2,4] : [0,1,2,3,4]).map(i => {
        const value = step*i;
        return `<path class="axis" d="M${left} ${y(value)}H${right}"/>
          <text x="${left-6}" y="${y(value)+4}" text-anchor="end">${(value/1000).toLocaleString(lang)}</text>
          ${battery ? `<text class="charge" x="${right+6}" y="${y(value)+4}">${25*i}</text>` : ""}`;
      }).join("");
      let previousDay;
      const times = Array.from({length:count+1}, (_,i) => {
        const time = start+(stop-start)*i/count;
        const date = dayName(time);
        const showDay = date !== previousDay;
        previousDay = date;
        const align = i===0 ? "start" : i===count ? "end" : "middle";
        return `<text x="${x(time)}" y="${height-(small ? 15 : 18)}" text-anchor="${align}">${clock.format(time)}</text>
          <text x="${x(time)}" y="${height-3}" text-anchor="${align}">${showDay ? date : ""}</text>`;
      }).join("");
      // Quarter-hour power and past SoC samples are interval means. End each
      // run at the edge of its own last measured slot, even across a gap.
      const trace = (column, color) => {
        let line = "", area = "";
        const scale = column===3 ? pct : y;
        for (let i=0; i<rows.length; i++) {
          const time = rows[i][0], v = rows[i][column];
          if (v === null) continue;
          const a = x(Math.max(start,time)), b = x(Math.min(stop,time+STEP));
          const cy = scale(v).toFixed(2);
          if (rows[i-1]?.[column] == null) {
            line += `M${a} ${cy}`;
            area += `M${a} ${bottom}V${cy}`;
          }
          const point = `L${((a+b)/2).toFixed(2)} ${cy}`;
          line += point;
          area += point;
          if (rows[i+1]?.[column] == null) {
            line += `H${b}`;
            area += `H${b}V${bottom}Z`;
          }
        }
        if (!line) return "";
        if (column===3) return `<path class="soc history" d="${line}"/>`;
        if (column===4) return `<path class="grid-trace" d="${line}"/>`;
        return `<path d="${area}" fill="url(#${color})"/><path class="trace" d="${line}" stroke="var(--${color})"/>`;
      };
      const batteryPath = soc.map(([time,v],i) =>
        `${i===0 ? "M" : "L"}${x(time).toFixed(2)} ${pct(v).toFixed(2)}`).join("");
      // Keep the marker clear of the units on one-sided or asymmetric charts.
      const badge = Math.min(right-21, Math.max(left+21,x(now)));
      plot.innerHTML = `<svg aria-hidden="true">
        <defs>${["gold", "line"].map(color => `
          <linearGradient id="${color}" x1="0" x2="0" y1="0" y2="1">
            <stop stop-color="var(--${color})" stop-opacity=".24"/>
            <stop offset="1" stop-color="var(--${color})" stop-opacity=".015"/>
          </linearGradient>`).join("")}</defs>
        <text x="${left-6}" y="13" text-anchor="end">kW</text>
        ${battery ? `<text class="charge" x="${right+6}" y="13">%</text>` : ""}
        ${axis}${times}${trace(2,"line")}${trace(1,"gold")}
        ${grid ? trace(4) : ""}${battery ? trace(3) : ""}
        ${soc.length>1 ? `<path class="soc estimate" d="${batteryPath}"/>` : ""}
        <g transform="translate(${badge},0)">
          <rect x="-21" width="42" height="17" rx="8.5" fill="currentColor" opacity=".09"/>
          <text text-anchor="middle" y="12" style="fill:currentColor;font-weight:550">${marker}</text>
        </g>
        <g class="now" transform="translate(${x(now)},0)">
          <path d="M0 18V${bottom}" stroke="currentColor" opacity=".58" stroke-dasharray="3 3"/>
          ${grid ? '<circle class="grid-live" r="3.5" fill="var(--import)" stroke="var(--surface)" stroke-width="1.5"/>' : ""}
          <circle class="live" r="3.5" fill="var(--gold)" stroke="var(--surface)" stroke-width="1.5"/>
          ${battery ? '<circle class="charge" r="3.5" stroke="var(--surface)" stroke-width="1.5"/>' : ""}
        </g>
        <g class="guide"><path d="M0 ${top}V${bottom}" stroke="currentColor" opacity=".6"/></g>
      </svg><div class="tip"></div>`;
      const dot = plot.querySelector(".live"), charge = plot.querySelector("circle.charge");
      const gridDot = plot.querySelector(".grid-live");
      this.moveDot = (w, value, imported) => {
        if (Math.max(w, imported) > step * 4) {
          this.inputs = undefined;
          this.draw();
          return;
        }
        dot.style.display = w === null ? "none" : "block";
        if (w !== null) dot.setAttribute("cy", y(w));
        if (charge) {
          charge.style.display = value === null ? "none" : "block";
          if (value !== null) charge.setAttribute("cy", pct(value));
        }
        if (gridDot) {
          gridDot.style.display = imported === null ? "none" : "block";
          if (imported !== null) gridDot.setAttribute("cy", y(imported));
        }
        refresh();
      };
      const predicted = new Map(soc);
      const refresh = this.bindGuide(plot, rows.length, i => {
        const [time, actual, power, level, imported] = rows[i];
        const live = i === current;
        const values = [time, live ? this.measured : actual, power,
          live ? this.charge : i < current ? level : predicted.get(time),
          live ? this.grid : imported];
        const middle = (Math.max(time,start) + Math.min(time+STEP,stop))/2;
        return {
          left:x(live ? now : middle),
          title: live ? marker + " · " + slotLabel(now) :
            dayName(time) + " · " + slotLabel(time) + "–" + slotLabel(time+STEP),
          lines: columns.map(j => names[j] + " " + format(values[j],false,j===3)),
        };
      }, offset => {
        const time = start + (offset-left) / (right-left) * (stop-start);
        return Math.floor((time-rows[0][0])/STEP);
      }, current);
    }
  }

  class OverlayCard extends ValuesCard {}

  window.customCards = window.customCards || [];
  for (const [type, element, name, description] of [
    [tag, DetailCard, cardName, cardDescription],
    ["pv-forecast-chart", OverlayCard, localeDE() ? "PV Forecast · Diagramm" : "PV Forecast · Chart",
      localeDE() ? "Gesamt oder einzelne Anlage mit wählbarem Zeitraum und optionalem Akkustand." :
        "Site total or single array with a custom time range and optional battery."],
    ["pv-forecast-values", ValuesCard, localeDE() ? "PV Forecast · Werte" : "PV Forecast · Values",
      localeDE() ? "Ist und Prognose in einer Zeile." :
        "Actual and forecast power in one row."],
  ]) {
    if (customElements.get(type)) continue;
    customElements.define(type, element);
    window.customCards.push({type, name, description, preview:true});
  }
})();
