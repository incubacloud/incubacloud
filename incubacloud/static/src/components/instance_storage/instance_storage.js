import {Component, onMounted, onWillStart, useState} from "@odoo/owl";
import {rpc} from "@web/core/network/rpc";
import {loadBundle} from "@web/core/assets";
import {_t} from "@web/core/l10n/translation";
import {agoText} from "../../utils/dates";
import {useSafePoll} from "../../utils/use_safe_poll";
import {formatBytes} from "../metrics/formatters";
import {TimeSeriesChart} from "../metrics/time_series_chart";
import {
  chartSeries,
  chartWindow,
  formatDay,
  formatDelta,
  measuredText,
  measureBlockedText,
  missingModulesText,
  uncoveredModulesText,
} from "./storage_format";

/** Milliseconds between two asks while a reading runs. */
export const MEASURE_POLL_MS = 3000;

/**
 * Milliseconds after which the card stops asking about a reading that
 * has not ended. The job is hidden and the bus does not announce it, so
 * the card asks; a reading waits for the instance's other jobs, so the
 * cap is generous. Past it the card keeps its last answer and a reload
 * asks again.
 */
export const MEASURE_POLL_CAP_MS = 10 * 60 * 1000;

/**
 * The Storage card of an instance's Overview: what its database and
 * filestore take, how that moved in 30 days, a small chart of the last
 * 90 days, and Measure now (from Consultant up, as the route says).
 */
export class InstanceStorageCard extends Component {
  static template = "incubacloud.InstanceStorageCard";
  static components = {TimeSeriesChart};
  static props = {
    instanceId: {type: Number},
    onDetails: {type: Function, optional: true},
    // Offered beside the warning of modules no repository serves.
    onFit: {type: Function, optional: true},
  };

  setup() {
    this.safePoll = useSafePoll();
    this.state = useState({
      loaded: false,
      error: "",
      data: null,
      starting: false,
      pollStopped: false,
    });
    onWillStart(() => loadBundle("web.chartjs_lib"));
    onMounted(() => this.load());
  }

  /**
   * Ask for the readings; keep asking while one is running, up to the
   * cap.
   *
   * @param {number} [waited] milliseconds spent asking about one reading
   */
  async load(waited = 0) {
    let answer;
    try {
      answer = await rpc("/cloud/get_instance_storage", {
        instance_id: this.props.instanceId,
        window: "90d",
      });
    } catch {
      answer = {ok: false, error: _t("Could not read the storage of this instance")};
    }
    if (!this.safePoll.alive) {
      return;
    }
    this.state.loaded = true;
    if (!answer.ok) {
      this.state.error = answer.error;
      return;
    }
    this.state.error = "";
    this.state.data = answer;
    if (!answer.measuring) {
      this.state.pollStopped = false;
      return;
    }
    if (waited >= MEASURE_POLL_CAP_MS) {
      this.state.pollStopped = true;
      return;
    }
    this.safePoll.schedule(() => this.load(waited + MEASURE_POLL_MS), MEASURE_POLL_MS);
  }

  /** Queue a reading, and follow it until it ends. */
  async measure() {
    if (this.state.starting) {
      return;
    }
    this.state.starting = true;
    this.state.error = "";
    try {
      const answer = await rpc("/cloud/measure_instance_storage", {
        instance_id: this.props.instanceId,
      });
      if (!this.safePoll.alive) {
        return;
      }
      if (!answer.ok) {
        this.state.error = answer.error;
        return;
      }
      await this.load();
    } catch {
      this.state.error = _t("Could not measure the storage of this instance");
    } finally {
      this.state.starting = false;
    }
  }

  /** Open the details panel. */
  openDetails() {
    this.props.onDetails?.();
  }

  /** @returns {Object|null} the newest reading */
  get latest() {
    return this.state.data?.latest || null;
  }

  /** @returns {boolean} whether a reading is running or being queued */
  get isMeasuring() {
    return this.state.starting || !!this.state.data?.measuring;
  }

  /** @returns {string} what the card says while a reading runs */
  get measuringText() {
    return this.state.data?.measuring?.waiting
      ? _t("Waiting for the running job to finish")
      : _t("Measuring…");
  }

  /** @returns {string} why it cannot be measured now, "" when it can */
  get blockedText() {
    return measureBlockedText(this.state.data?.measure_blocked);
  }

  /** Open Fit to installed, offered beside the warning of modules no line serves. */
  openFit() {
    this.props.onFit?.();
  }

  /** @returns {boolean} whether Measure now is offered */
  get canMeasure() {
    return !!this.state.data?.can_measure && !this.state.data?.measure_blocked;
  }

  /** @returns {string} the size of the database */
  get dbText() {
    return formatBytes(this.latest.db_bytes);
  }

  /** @returns {string} the size of the filestore, a dash when unread */
  get filestoreText() {
    return formatBytes(this.latest.filestore_bytes);
  }

  /** @returns {string} the change of the database in 30 days */
  get dbDelta() {
    return formatDelta(this.latest.db_delta_30d);
  }

  /** @returns {string} the change of the filestore in 30 days */
  get filestoreDelta() {
    return formatDelta(this.latest.filestore_delta_30d);
  }

  /** @returns {string} how long ago the last reading was taken */
  get measuredText() {
    return measuredText(this.latest.measured_at, this.state.data.read_at, agoText);
  }

  /** @returns {string} the warning of a reading that is too old, or "" */
  get staleText() {
    return this.state.data?.stale && this.latest
      ? _t("No measurement since %s.", formatDay(this.latest.measured_at))
      : "";
  }

  /** @returns {string} the warning about modules no repository line serves */
  get uncoveredText() {
    return uncoveredModulesText(this.latest?.uncovered_modules);
  }

  /** @returns {string} the warning about modules with no code in the instance */
  get missingText() {
    return missingModulesText(this.latest?.missing_modules);
  }

  /** @returns {Array<Object>} the line of the chart: BD plus filestore */
  get chartLines() {
    return chartSeries(this.state.data?.series, true);
  }

  /** @returns {string} the chart's text for screen readers */
  get chartLabel() {
    return _t("Storage over the last 90 days");
  }

  /** @returns {{start: number, end: number}} the window of the chart */
  get chartWindow() {
    return chartWindow("90d", this.state.data.read_at);
  }
}
