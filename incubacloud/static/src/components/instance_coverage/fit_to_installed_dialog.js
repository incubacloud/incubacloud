import {Component, onMounted, onWillUnmount, useState} from "@odoo/owl";
import {rpc} from "@web/core/network/rpc";
import {_t} from "@web/core/l10n/translation";
import {IcModal} from "../ic_modal/ic_modal";
import {measureBlockedText} from "../instance_storage/storage_format";
import {measureAndWait, readAfter} from "./storage_reading";

/**
 * Modules shown by name before a repository's list folds behind a
 * summary: a long list is read from the fold, not from the row.
 */
export const FOLD_MODULES = 6;

/**
 * How many modules a list holds, as a sentence.
 *
 * @param {number} count the number of modules
 * @returns {string} "1 module", "3 modules"
 */
export function modulesCount(count) {
  return count === 1 ? _t("1 module") : _t("%(n)s modules", {n: count});
}

/**
 * The "Fit to installed" dialog (R-DBSIZE, layer 2): one row for each of
 * the instance's repositories with what it lists now and what would serve
 * exactly the installed modules, a box to take each change, and a warning
 * about what a closed list means for the next rebuild.
 *
 * It asks the server for the proposal; when the reading of the modules is
 * not fresh, or there is none, it measures first and waits. A repository
 * that serves no installed module is proposed for removal, with its box
 * unticked: an empty list would mean "all its modules". What is ticked
 * goes to ``/cloud/save_instance`` as the repositories alone, where the
 * same protection that refuses a bad save looks at it again.
 */
export class FitToInstalledDialog extends Component {
  static template = "incubacloud.FitToInstalledDialog";
  static components = {IcModal};
  static props = {
    instanceId: {type: Number},
    // The repositories as saved: what is sent back, so a pin is kept.
    repos: {type: Array},
    onApplied: {type: Function},
    onClose: {type: Function},
  };

  setup() {
    this.alive = true;
    this.state = useState({
      phase: "loading",
      error: "",
      proposal: null,
      marks: {},
      applying: false,
      refusal: null,
    });
    onMounted(() => this.load());
    onWillUnmount(() => {
      this.alive = false;
    });
  }

  /**
   * Ask for the proposal, measuring first when the reading of the
   * modules is not fresh, and set the boxes to their defaults. After a
   * measurement the proposal must rest on a reading newer than the one
   * before: a reading that failed ends quietly, and proposing from the old
   * one would be proposing from what the measurement was meant to replace.
   *
   * @param {boolean} [force] measure even when the reading is fresh, as
   *   after a refusal that may rest on it
   */
  async load(force = false) {
    this.state.phase = "loading";
    this.state.error = "";
    this.state.refusal = null;
    let answer = await this._ask();
    if (!answer) {
      return;
    }
    if (force || !answer.fresh || answer.lines === null) {
      const blocked = measureBlockedText(answer.measure_blocked);
      if (blocked && !answer.measuring) {
        this.state.proposal = answer;
        this.state.error = blocked;
        this.state.phase = "blocked";
        return;
      }
      this.state.phase = "reading";
      const before = answer.measured_at;
      const result = await measureAndWait(this.props.instanceId, () => this.alive);
      if (!this.alive) {
        return;
      }
      if (!result.ok) {
        this._fail(result.error);
        return;
      }
      answer = await this._ask();
      if (!answer) {
        return;
      }
      if (!readAfter(answer.measured_at, before)) {
        this._fail(_t("The installed modules of this instance could not be read."));
        return;
      }
    }
    if (answer.lines === null) {
      this._fail(_t("The installed modules of this instance could not be read."));
      return;
    }
    this.state.proposal = answer;
    this.state.marks = Object.fromEntries(
      answer.lines.filter((l) => l.action !== "fitted").map((l) => [l.id, l.action === "fit"])
    );
    this.state.phase = "ready";
  }

  /**
   * Ask the route for the proposal.
   *
   * @returns {Promise<Object|null>} the answer, or null after showing why not
   */
  async _ask() {
    let answer;
    try {
      answer = await rpc("/cloud/get_fit_to_installed", {instance_id: this.props.instanceId});
    } catch {
      answer = {ok: false, error: _t("Could not read the proposal for this instance.")};
    }
    if (!this.alive) {
      return null;
    }
    if (!answer.ok) {
      this._fail(answer.error);
      return null;
    }
    return answer;
  }

  /**
   * Show *message* in place of the proposal.
   *
   * @param {string} message what went wrong
   */
  _fail(message) {
    this.state.error = message;
    this.state.phase = "error";
  }

  /** @returns {string} the dialog's name, for screen readers */
  get dialogTitle() {
    return _t("Fit to installed");
  }

  /** @returns {Array<Object>} the proposal's lines */
  get lines() {
    return this.state.proposal?.lines || [];
  }

  /** @returns {boolean} whether every line already serves what is installed */
  get allFitted() {
    return this.lines.every((l) => l.action === "fitted");
  }

  /** @returns {number} how many changes are ticked */
  get ticked() {
    return Object.values(this.state.marks).filter(Boolean).length;
  }

  /** @returns {boolean} whether Apply is offered */
  get canApply() {
    return this.state.phase === "ready" && this.ticked > 0 && !this.state.applying;
  }

  /** @returns {Array<string>} the dependencies not installed, one sentence each */
  get unplacedTexts() {
    return (this.state.proposal?.unplaced_dependencies || []).map((d) =>
      _t("%(name)s, needed by %(by)s", {name: d.name, by: d.required_by.join(", ")})
    );
  }

  /**
   * What a line lists today.
   *
   * @param {Object} line a line of the proposal
   * @returns {string} "All modules" (an empty list, or ``*`` alone) or how
   *   many it names
   */
  nowText(line) {
    const saved = this.props.repos.find((r) => r.id === line.id);
    const names = (saved?.addons || "").split(",").map((n) => n.trim()).filter(Boolean);
    // ``*`` alone lists all, as ``addons.yaml`` reads it.
    const all = !names.length || (names.length === 1 && names[0] === "*");
    return all ? _t("All modules") : modulesCount(names.length);
  }

  /**
   * What a line would list.
   *
   * @param {Object} line a line of the proposal
   * @returns {string} how many modules, or that none is installed
   */
  proposedText(line) {
    return line.action === "remove" ? _t("No module installed") : modulesCount(line.modules.length);
  }

  /**
   * Whether a line's modules fold behind a summary.
   *
   * @param {Object} line a line of the proposal
   * @returns {boolean}
   */
  folded(line) {
    return line.modules.length > FOLD_MODULES;
  }

  /**
   * Tick or untick the change of a line.
   *
   * @param {number} id the line's id
   */
  toggle(id) {
    this.state.marks[id] = !this.state.marks[id];
  }

  /**
   * The repositories to save: those as saved, with the lists of the
   * ticked lines replaced and the ticked removals left out.
   *
   * @returns {Array<Object>}
   */
  _payload() {
    const byId = Object.fromEntries(this.lines.map((l) => [l.id, l]));
    const repos = [];
    for (const saved of this.props.repos) {
      const line = byId[saved.id];
      const row = {
        id: saved.id,
        url: saved.url,
        branch: saved.branch,
        addons: saved.addons || "",
        excludes: saved.excludes || "",
        // Fit to installed changes a line's lists, never its subfolders.
        addons_paths: saved.addons_paths || false,
        commit_sha: saved.commit_sha || "",
      };
      if (line && this.state.marks[line.id]) {
        if (line.action === "remove") {
          continue;
        }
        row.addons = line.addons;
        row.excludes = line.excludes;
      }
      repos.push(row);
    }
    return repos;
  }

  /**
   * Save what is ticked. A refusal of the protection stays in the
   * dialog, with the modules it names.
   */
  async apply() {
    if (!this.canApply) {
      return;
    }
    this.state.applying = true;
    this.state.error = "";
    this.state.refusal = null;
    const repos = this._payload();
    let result;
    try {
      result = await rpc("/cloud/save_instance", {
        instance_id: this.props.instanceId,
        vals: {repos},
      });
    } catch (e) {
      result = {ok: false, error: e.data?.message || _t("Failed to save instance.")};
    }
    if (!this.alive) {
      return;
    }
    this.state.applying = false;
    if (result && result.ok === false) {
      if (result.coverage) {
        this.state.refusal = {error: result.error, coverage: result.coverage};
      } else {
        this.state.error = result.error || _t("Failed to save instance.");
      }
      return;
    }
    this.props.onApplied({repos, config_dirty: result?.config_dirty});
  }
}
