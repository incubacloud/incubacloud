import {Component, onWillUnmount, useState} from "@odoo/owl";
import {_t} from "@web/core/l10n/translation";
import {IcModal} from "../ic_modal/ic_modal";
import {measureBlockedText} from "../instance_storage/storage_format";
import {measureAndWait, readAfter} from "./storage_reading";

/**
 * The refusal of a save of repositories that would leave out modules
 * installed in the instance (R-DBSIZE, layer 2).
 *
 * It says what the server says, lists the modules with their repository
 * and offers three ways out: Read again (which reads the installed
 * modules anew and tries the save once more), Fit to installed (the
 * proposal of lines that serve what is installed) and Cancel. A fourth,
 * Save anyway, when the server offers it (``can_save_anyway``: from
 * Project Manager up, never to an agent): it asks a second time in the
 * dialog itself, then sends the same save with ``save_anyway``, which the
 * server checks again and writes in the audit log (5-dec-2026).
 */
export class CoverageRefusalDialog extends Component {
  static template = "incubacloud.CoverageRefusalDialog";
  static components = {IcModal};
  static props = {
    instanceId: {type: Number},
    refusal: {type: Object},
    onRetry: {type: Function},
    onFit: {type: Function, optional: true},
    onSaveAnyway: {type: Function, optional: true},
    onClose: {type: Function},
  };

  setup() {
    this.alive = true;
    this.state = useState({reading: false, error: "", confirmAnyway: false, savingAnyway: false});
    onWillUnmount(() => {
      this.alive = false;
    });
  }

  /** @returns {Array<{name: string, origin: string}>} the modules left out */
  get modules() {
    return this.props.refusal.coverage?.modules || [];
  }

  /** @returns {string} the dialog's name, for screen readers */
  get dialogTitle() {
    return _t("Installed modules left out");
  }

  /** @returns {string} the repositories the panel could not read, as a sentence */
  get unreadText() {
    return _t("Repositories the panel could not read: %(names)s", {
      names: this.unread.join(", "),
    });
  }

  /** @returns {Array<string>} the repositories the panel could not read */
  get unread() {
    return this.props.refusal.coverage?.unread || [];
  }

  /** @returns {string} why a new reading cannot be asked for, "" when it can */
  get blockedText() {
    return measureBlockedText(this.props.refusal.coverage?.measure_blocked);
  }

  /** @returns {boolean} whether Fit to installed is offered */
  get canFit() {
    return !!this.props.onFit;
  }

  /** @returns {boolean} whether Save anyway is offered: the server says so, and the page can */
  get canSaveAnyway() {
    return !!this.props.refusal.can_save_anyway && !!this.props.onSaveAnyway;
  }

  /** @returns {boolean} whether a reading or a save is under way */
  get busy() {
    return this.state.reading || this.state.savingAnyway;
  }

  /** Ask the second time, in the dialog, before saving anyway. */
  askSaveAnyway() {
    if (!this.canSaveAnyway || this.busy) {
      return;
    }
    this.state.error = "";
    this.state.confirmAnyway = true;
  }

  /** Leave the second question: back to the refusal's ways out. */
  backFromSaveAnyway() {
    if (!this.state.savingAnyway) {
      this.state.confirmAnyway = false;
    }
  }

  /**
   * Save anyway, once confirmed: the caller's ``onSaveAnyway`` sends the
   * same save with ``save_anyway`` and closes this dialog when it is
   * saved. A save that throws says so and stays here.
   */
  async saveAnyway() {
    if (!this.canSaveAnyway || this.busy) {
      return;
    }
    this.state.savingAnyway = true;
    this.state.error = "";
    try {
      await this.props.onSaveAnyway();
    } catch {
      if (this.alive) {
        this.state.error = _t("Failed to save instance.");
      }
    }
    if (this.alive) {
      this.state.savingAnyway = false;
    }
  }

  /**
   * Read the installed modules again, wait for it, and try the save
   * again: the caller's ``onRetry`` either closes this dialog (saved) or
   * replaces the refusal. A reading that ended without a new one (it
   * failed quietly) says so instead: the save would meet the same refusal.
   */
  async readAgain() {
    if (this.busy || this.blockedText) {
      return;
    }
    this.state.reading = true;
    this.state.error = "";
    const result = await measureAndWait(this.props.instanceId, () => this.alive);
    if (!this.alive) {
      return;
    }
    if (!result.ok || !readAfter(result.measuredAt, this.props.refusal.coverage?.measured_at)) {
      this.state.reading = false;
      this.state.error = result.ok
        ? _t("The installed modules of this instance could not be read.")
        : result.error;
      return;
    }
    try {
      await this.props.onRetry();
    } catch {
      this.state.error = _t("Failed to save instance.");
    }
    if (this.alive) {
      this.state.reading = false;
    }
  }
}
