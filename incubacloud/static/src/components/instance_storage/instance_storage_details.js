import {Component, onMounted, onWillStart, useState} from "@odoo/owl";
import {rpc} from "@web/core/network/rpc";
import {loadBundle} from "@web/core/assets";
import {_t} from "@web/core/l10n/translation";
import {formatBytes, formatNumber} from "../metrics/formatters";
import {TimeSeriesChart} from "../metrics/time_series_chart";
import {
  DAY_S,
  chartSeries,
  chartWindow,
  formatDelta,
  missingModulesText,
  uncoveredModulesText,
} from "./storage_format";

/** Value of the repository filter that lets every module through. */
export const ALL_ORIGINS = "";

/**
 * The details of an instance's storage, for the side panel: the
 * evolution of its database and filestore over 90 days or 2 years, its
 * ten largest tables, and the modules it has installed with the
 * repository each comes from. The names of tables and modules come from
 * the instance's database and are written escaped (``t-esc``).
 */
export class InstanceStorageDetails extends Component {
  static template = "incubacloud.InstanceStorageDetails";
  static components = {TimeSeriesChart};
  static props = {instanceId: {type: Number}};

  setup() {
    this.state = useState({
      loaded: false,
      error: "",
      data: null,
      window: "90d",
      origin: ALL_ORIGINS,
      search: "",
    });
    onWillStart(() => loadBundle("web.chartjs_lib"));
    onMounted(() => this.load());
  }

  /** Ask for the readings of the chosen window, with tables and modules. */
  async load() {
    let answer;
    // Only the newest request counts: an older window arriving late
    // would draw under the one chosen.
    const seq = (this._loadSeq = (this._loadSeq || 0) + 1);
    try {
      answer = await rpc("/cloud/get_instance_storage", {
        instance_id: this.props.instanceId,
        window: this.state.window,
        details: true,
      });
    } catch {
      answer = {ok: false, error: _t("Could not read the storage of this instance")};
    }
    if (seq !== this._loadSeq) return;
    this.state.loaded = true;
    if (!answer.ok) {
      this.state.error = answer.error;
      return;
    }
    this.state.error = "";
    this.state.data = answer;
  }

  /**
   * Change the window of the chart.
   *
   * @param {string} key ``90d`` or ``2y``
   */
  setWindow(key) {
    if (this.state.window !== key) {
      this.state.window = key;
      this.load();
    }
  }

  /** @returns {Array<{key: string, label: string}>} the windows offered */
  get windows() {
    return [
      {key: "90d", label: _t("90 days")},
      {key: "2y", label: _t("2 years")},
    ];
  }

  /** @returns {Object|null} the newest reading */
  get latest() {
    return this.state.data?.latest || null;
  }

  /** @returns {Array<Object>} the lines of the evolution chart */
  get chartLines() {
    return chartSeries(this.state.data?.series, false);
  }

  /** @returns {{start: number, end: number}} the window of the chart */
  get chartWindow() {
    return chartWindow(this.state.window, this.state.data.read_at);
  }

  /** @returns {number} seconds between the points the window draws */
  get chartStep() {
    return this.state.window === "2y" ? 7 * DAY_S : DAY_S;
  }

  /** @returns {Object} how the chart writes its days: with the month */
  get chartFormats() {
    return {day: this.state.window === "2y" ? "d LLL yy" : "d LLL", tooltip: "d LLL yyyy"};
  }

  /** @returns {string} the chart's text for screen readers */
  get chartLabel() {
    return _t("Database and filestore over time");
  }

  /** @returns {Array<Object>} the largest tables, as rows of text */
  get tables() {
    return (this.latest?.tables || []).map((t) => ({
      name: t.name,
      size: formatBytes(t.bytes),
      indexes: _t("%s indexes", formatBytes(t.index_bytes)),
      rows: t.rows === null || t.rows === undefined
        ? _t("rows unknown")
        : _t("%s rows", formatNumber(t.rows)),
      delta: formatDelta(t.delta_30d),
    }));
  }

  /** @returns {Array<string>} the repositories the modules come from */
  get origins() {
    const seen = new Set((this.latest?.modules || []).map((m) => m.origin));
    return [...seen].sort();
  }

  /**
   * The name a module's origin is shown by.
   *
   * @param {string} origin ``odoo``, ``private``, ``imported``,
   *   ``missing`` or the alias of a repository
   * @returns {string}
   */
  originLabel(origin) {
    const known = {
      odoo: _t("Odoo"),
      private: _t("Private"),
      imported: _t("Imported"),
      missing: _t("Missing"),
    };
    return known[origin] || origin;
  }

  /** @returns {Array<Object>} the modules that pass the filter and the search */
  get modules() {
    const needle = this.state.search.trim().toLowerCase();
    return (this.latest?.modules || []).filter(
      (m) =>
        (this.state.origin === ALL_ORIGINS || m.origin === this.state.origin) &&
        (!needle || m.name.toLowerCase().includes(needle)),
    );
  }

  /** @returns {string} the warning about modules no repository line serves */
  get uncoveredText() {
    return uncoveredModulesText(this.latest?.uncovered_modules);
  }

  /** @returns {string} the warning about modules with no code in the instance */
  get missingText() {
    return missingModulesText(this.latest?.missing_modules, this.latest?.missing_hints);
  }
}
