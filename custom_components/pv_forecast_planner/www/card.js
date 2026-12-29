/** PV Forecast · standalone dashboard card. No network or device actions. */
(() => {
  // Keep the original Lovelace type so existing dashboards work after the rename.
  const tag = "pv-forecast-planner-card";
  const cardName = "PV Forecast";
  const cardDescription = document.documentElement.lang.startsWith("de")
    ? "Solarleistung und Ertrag für alle PV-Anlagen zusammen oder einzeln."
    : "Solar power and energy for all your arrays together or individually.";
  const optional = ["safe_entity"];
  const labels = {
    entity: ["PV-Prognose", "PV forecast"],
    safe_entity: ["Vorsichtige Prognose", "Conservative forecast"],
  };
  const powerType = (state) => state?.attributes?.forecast_format?.[1];
  const sameArray = (a, b) =>
    a.pv_site_id === b.pv_site_id && a.pv_array_id === b.pv_array_id;

  function defaults(hass) {
    const sensors = Object.values(hass.states).filter((s) => s.entity_id.startsWith("sensor."));
    const forecasts = sensors.filter((s) => powerType(s) === "pv_power_w");
    const main = forecasts.find((s) => s.attributes.pv_array_id === "total") || forecasts[0];
    const fallback = hass.states["sensor.pv_forecast_planner_forecast_power"]
      ? "sensor.pv_forecast_planner_forecast_power"
      : "sensor.pv_forecast_power";
    const safe = main && sensors.find(
      (s) => powerType(s) === "safe_pv_power_w" && sameArray(main.attributes, s.attributes),
    );
    return {
      entity: main?.entity_id || fallback,
      ...(safe ? { safe_entity: safe.entity_id } : {}),
    };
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
        arrays.set(item.id, { ...item, safe_entity: undefined });
    }
    for (const sensor of Object.values(states)) {
      const { pv_site_id, pv_array_id: id, pv_array_name: name } = sensor.attributes || {};
      if (pv_site_id !== site || !id || !sensor.entity_id.startsWith("sensor.")) continue;
      const type = powerType(sensor);
      if (type !== "pv_power_w" && type !== "safe_pv_power_w") continue;
      if (!arrays.has(id))
        arrays.set(id, { id, site, label: id === "total" ? t("Gesamt", "Total") : String(name || id) });
      const item = arrays.get(id);
      if (type === "pv_power_w") item.entity = sensor.entity_id;
      else if (config.safe_entity) item.safe_entity = sensor.entity_id;
    }
    const order = (id) => (id === "total" ? 0 : id === "primary" ? 1 : 2);
    return [...arrays.values()]
      .filter((array) => array.entity)
      .sort((a, b) => order(a.id) - order(b.id) || a.label.localeCompare(b.label));
  }

  function describe({ attrs, hass, config, t, when, number, now, stat }) {
    const referenceSensor = hass.states[config.safe_entity];
    const safe = referenceSensor?.attributes;
    const lower = new Map(
      safe && valid(referenceSensor.state) && sameArray(attrs, safe) &&
        safe.generated_at === attrs.generated_at && !(Date.parse(safe.expires_at) <= now)
        ? points(safe.forecast, 1000) : [],
    );
    const step = HOUR / 4;
    const curve = points(attrs.forecast, 1000).filter(([time]) => time + step > now);
    if (curve[0]?.[0] > now || Date.parse(attrs.expires_at) <= now) curve.length = 0;
    const reference = curve.length > 0 && curve.every(([time]) => lower.has(time));
    const rows = curve.map(([time, power]) => [time, power, lower.get(time)]);
    if (rows.length) {
      const [time, power, safePower] = rows.at(-1);
      rows.push([time + step, power, safePower]);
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
      value: number(curve[0]?.[1], 2),
      status,
      warning: attrs.status !== "fresh",
      rows,
      reference,
      ranges: [12, 24],
      initial: 24,
      scale: (visible) => {
        const peak = Math.max(0, ...visible.map((row) => row[1]));
        return peak <= 1 ? 1 : peak <= 2 ? 2 : Math.ceil(peak / 4) * 4;
      },
      legend:
        `<span><i></i>${t("Prognose", "Forecast")}</span>` +
        (reference ? `<span><i class="dashed"></i>${t("Vorsichtig", "Conservative")}</span>` : ""),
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
      tooltip: (r) => (reference ? t("Vorsichtig ", "Lower ") + number(r[2], 2) + " kW" : ""),
      colors: `ha-card {--accent:#eb9216;--ink:#b96900;--reference:#9c6520}
        ha-card.dark {--accent:#ffba50;--ink:#ffc76d;--reference:#ffe4ad}`,
      icon: `<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
        <circle cx="14" cy="14" r="5.6" fill="currentColor" fill-opacity=".12"/>
        <path d="M14 2v3m0 18v3M2 14h3m18 0h3M5.5 5.5l2 2m13 13 2 2m0-17-2 2m-13 13-2 2"/></svg>`,
    };
    function whenever(time) {
      return time < now ? t("Jetzt", "Now") : when(time);
    }
  }
  const HOUR = 3600000;
  const valid = (value) => value !== null && value !== "" && Number.isFinite(Number(value));
  const html = (text) =>
    String(text ?? "").replace(
      /[&<>"']/g,
      (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
    );
  const localeDE = () => (document.documentElement.lang || navigator.language).startsWith("de");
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

  const css = `
    :host {display:block; min-width:0; color:var(--primary-text-color,#202931); container-type:inline-size}
    ha-card {display:flex;flex-direction:column;box-sizing:border-box;min-height:100%;padding:20px;
      color:inherit;--soft:color-mix(in srgb,currentColor 7%,transparent);
      --muted:var(--secondary-text-color,#627182);--surface:var(--ha-card-background,var(--card-background-color,#fff));
      font-variant-numeric:tabular-nums;line-height:1.35;--warn:#a45410;--ok:#208769}
    ha-card.dark {--warn:#ffc078;--ok:#5bd1a3}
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
      margin-inline-end:7px;background:var(--ok)}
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
    .value {align-items:baseline;font-size:clamp(32px,9cqw,42px);font-weight:550;letter-spacing:-1.6px;line-height:1.1}
    .value small {font-size:18px;font-weight:450;margin-inline-start:6px;letter-spacing:0;color:var(--muted)}
    .switcher {background:var(--soft);border-radius:11px;padding:3px;gap:1px}
    .switcher button {min-width:46px;padding:7px 9px;border-radius:8px;font-size:12px;color:var(--muted);font-weight:550}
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
    .key {gap:15px;flex-wrap:wrap;row-gap:5px;margin:9px 0 18px;font-size:11.5px}
    .key span {display:flex;align-items:center;gap:5px}
    i {display:inline-block;width:15px;border-top:solid 3px var(--accent);border-radius:2px}
    .dashed {border-top:2px dashed var(--reference)}
    .foot {align-items:stretch;border-top:1px solid var(--soft);padding-top:15px;gap:5px}
    .stat {min-width:0;text-align:start}
    .stat strong,.label {display:block}
    .stat strong {font-size:clamp(15px,4cqw,19px);font-weight:570;letter-spacing:-.3px;margin-top:3px}
    .stat small {font-size:12px;font-weight:450;color:var(--muted);letter-spacing:0}
    .hint {gap:10px;color:inherit;font-size:12px;margin:14px 0 -4px;padding-top:12px;border-top:1px solid var(--soft)}
    .hint span:last-child {color:var(--muted);flex-shrink:0;max-width:55%}
    .empty {display:grid;place-content:center;min-height:160px;color:var(--muted);padding:0 12px;text-align:center}
    @container (max-width:365px) {
      ha-card {padding:15px}
      .arrays button {padding:7px 4px;font-size:12px}
      .switcher button {min-width:39px;padding:8px 6px}
      .key {gap:9px;font-size:11px}
      .label {font-size:11px}
      .value small {font-size:16px}
    }
    @container (max-width:288px) {
      .reading,.foot {flex-wrap:wrap;gap:12px}
      .stat {min-width:40%}
      .key {margin-bottom:12px}
    }
  `;

  class ForecastCard extends HTMLElement {
    static getStubConfig(hass) {
      return defaults(hass);
    }
    static getConfigForm() {
      return {
        schema: [
          { name: "entity", required: true, selector: { entity: { domain: "sensor" } } },
          ...optional.map((name) => ({ name, selector: { entity: { domain: "sensor" } } })),
          { name: "name", selector: { text: {} } },
        ],
        computeLabel: ({ name }) => labels[name]?.[localeDE() ? 0 : 1],
      };
    }
    getGridOptions() {
      return { columns: 12, min_columns: 6, rows: "auto" };
    }
    getCardSize() {
      return this.arrays?.length > 1 ? 9 : 8;
    }
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this.resize = new ResizeObserver(() => this.draw());
    }
    connectedCallback() {
      this.resize.observe(this);
      this.draw();
    }
    disconnectedCallback() {
      this.resize.disconnect();
    }
    setConfig(config) {
      if (!/^sensor\.[a-z0-9_]+$/.test(config.entity || "")) {
        throw new Error(localeDE() ? "Prognosesensor auswählen" : "Choose the forecast sensor");
      }
      this.config = { ...config };
      this.range = undefined;
      this.arrayId = undefined;
      this.arrays = [];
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
        hass.states[this.config?.safe_entity],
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
      this.watched = this.arrays.flatMap(
        (a) => [hass.states[a.entity], hass.states[a.safe_entity]].filter(Boolean),
      );
      const active = this.arrays.find((a) => a.id === this.arrayId) ||
        this.arrays.find((a) => a.entity === this.config.entity);
      this.arrayId = active?.id;
      const config = active
        ? { ...this.config, entity: active.entity, safe_entity: active.safe_entity }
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
      const model = describe({ attrs, entity, hass, config, t, when, number, now, stat, calendar });
      const { title, rows, status, warning, icon, unit, value, footer, note, legend, colors } = model;
      const heading = active && active.id !== "total"
        ? `${active.label} · ${config.name || title}` : config.name || title;
      const available = rows.length > 1 && valid(entity?.state);
      const duration = available ? (rows.at(-1)[0] - rows[0][0]) / HOUR : 0;
      const ranges = model.ranges.filter((h) => h < duration - 0.25);
      ranges.push(duration);
      const selected = Math.min(this.range || model.initial, duration);
      const hours = ranges.find((h) => h >= selected - 0.01) || duration;
      const message = entity
        ? t(
            "Noch keine gültige Prognose. Prüfe die Datenquellen.",
            "No valid forecast yet. Check the inputs.",
          )
        : t(
            "Bitte den Prognosesensor in der Karte auswählen.",
            "Select a forecast sensor in the card settings.",
          );
      root.innerHTML = `<style>${css}${colors}</style>
        <ha-card class="${hass.themes?.darkMode ? "dark" : ""} ${!available || warning ? "warning" : ""}">
          <button class="head" data-focus="details" aria-label="${html(t("Mehr Infos", "More info") + (active ? " · " + active.label : ""))}">
            <span class="icon">${icon}</span>
            <span class="title"><span class="name">${html(heading)}</span>
              <span class="sub">${html(available ? status : t("Nicht verfügbar", "Unavailable"))}</span>
            </span>
            <svg class="more" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m9 6 6 6-6 6"/></svg>
          </button>
          ${this.arrayPicker(active, t)}
          ${
            available
              ? `<div class="reading"><div class="value">${html(value)}<small>${unit}</small></div>
            ${
              ranges.length < 2
                ? ""
                : `<div class="switcher" role="group" aria-label="${t("Zeitraum", "Time range")}">
              ${ranges.map((h, i) => `<button data-focus="h${i}" aria-pressed="${h === hours}">${h % 1 === 0 && h <= 48 ? h + " h" : t("Alles", "All")}</button>`).join("")}</div>`
            }
          </div><div class="plot" role="slider" data-focus="chart" tabindex="0" aria-label="${html(title)}" aria-valuemin="0"></div>
          <div class="key">${legend}</div><div class="foot">${footer}</div>${note || ""}`
              : `<div class="empty">${message}</div>`
          }
        </ha-card>`;
      this.bindArrays();
      root.querySelector(".head").onclick = () =>
        this.dispatchEvent(
          new CustomEvent("hass-more-info", {
            detail: { entityId: config.entity },
            bubbles: true,
            composed: true,
          }),
        );
      root.querySelectorAll(".switcher button").forEach(
        (el, i) =>
          (el.onclick = () => {
            this.range = i === ranges.length - 1 ? Infinity : ranges[i];
            this.draw();
          }),
      );
      if (available) this.chart(model, hours, number, when, clock, day, t);
      if (focused) root.querySelector(`[data-focus="${focused}"]`)?.focus({ preventScroll: true });
    }

    chart(model, hours, number, when, clock, day, t) {
      const plot = this.shadowRoot.querySelector(".plot");
      const { rows, reference, unit, minimum, tooltip } = model;
      const start = rows[0][0],
        end = start + HOUR * hours;
      const visible = rows.filter((r) => r[0] <= end);
      // A battery estimate can start mid-slot. Interpolate only inside its curve.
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
      const coords = (r, k) => `${x(r[0]).toFixed(1)} ${y(r[k]).toFixed(1)}`;
      const curve = (k) => visible.map((r, i) => (i ? "L" : "M") + coords(r, k)).join("");
      const line = curve(1);
      const ticks = width < 330 || (hours > 24 && width < 380) ? 3 : 4;
      const extras = [];
      if (reference)
        extras.push(
          `<path d="${curve(2)}" fill="none" stroke="var(--reference)" stroke-width="1.7" stroke-dasharray="4 4"/>`,
        );
      if (minimum > 0)
        extras.push(`<line x1="5" x2="${last}" y1="${y(minimum)}" y2="${y(minimum)}"
        stroke="var(--reference)" stroke-width="1.5" stroke-dasharray="4 4"/>`);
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
        ${extras.join("")}
        <path class="line" d="${line}"/>
        <circle cx="5" cy="${y(visible[0][1])}" r="4.5" stroke="var(--surface)" stroke-width="2" fill="var(--accent)"/>
        <g class="guide"><path d="M0 ${top}V${bottom}" stroke="currentColor" opacity=".4" stroke-dasharray="3 3"/>
          <circle r="5" fill="var(--accent)" stroke="var(--surface)" stroke-width="2"/></g>
        </svg><div class="tip"></div>`;
      const tip = plot.querySelector(".tip"),
        guide = plot.querySelector(".guide");
      let index = 0;
      plot.setAttribute("aria-valuemax", visible.length - 1);
      const show = (i, active = true) => {
        index = Math.max(0, Math.min(visible.length - 1, i));
        const row = visible[index];
        const description = `${when(row[0])} · ${number(row[1], 2)} ${unit}`;
        const detail = tooltip(row);
        plot.setAttribute("aria-valuenow", index);
        plot.setAttribute("aria-valuetext", description + (detail ? " · " + detail : ""));
        if (!active) return;
        const left = x(row[0]);
        tip.innerHTML = html(description) + (detail ? "<br>" + html(detail) : "");
        tip.style.display = guide.style.display = "block";
        tip.style.left = Math.max(0, Math.min(left + 9, width - tip.offsetWidth)) + "px";
        if (left > width * 0.55) tip.style.left = Math.max(0, left - tip.offsetWidth - 9) + "px";
        guide.setAttribute("transform", `translate(${left},0)`);
        guide.querySelector("circle").setAttribute("cy", y(row[1]));
      };
      const hide = () => {
        tip.style.display = guide.style.display = "none";
      };
      const seek = (event) => {
        const relative = (event.clientX - plot.getBoundingClientRect().left - 5) / (last - 5);
        const time = start + (end - start) * relative;
        show(
          visible.reduce(
            (best, row, i) => (Math.abs(row[0] - time) < Math.abs(visible[best][0] - time) ? i : best),
            0,
          ),
        );
      };
      plot.onpointermove = plot.onpointerdown = seek;
      plot.onpointerleave = plot.onpointercancel = plot.onblur = hide;
      plot.onfocus = () => show(index);
      plot.onkeydown = (event) => {
        const next = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: visible.length - 1 };
        if (event.key === "Escape") hide();
        if (Object.hasOwn(next, event.key)) {
          event.preventDefault();
          show(next[event.key]);
        }
      };
      show(0, false);
    }
  }
  if (!customElements.get(tag)) {
    customElements.define(tag, ForecastCard);
    window.customCards = window.customCards || [];
    window.customCards.push({ type: tag, name: cardName, description: cardDescription, preview: true });
  }
})();
