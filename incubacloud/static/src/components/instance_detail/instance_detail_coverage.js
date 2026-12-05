import {_t} from "@web/core/l10n/translation";

/**
 * The refusal of a save that leaves out installed modules, and the Fit
 * to installed dialog, on the instance's page (R-DBSIZE, layer 2).
 *
 * The routes that save repositories (``/cloud/save_instance`` and
 * ``/cloud/apply_sync``) answer ``{ok: false, error, coverage}`` when
 * the lines would leave out modules installed in the instance. The page
 * keeps that answer and the way to try again, and the dialog offers
 * Read again, Fit to installed and Cancel, and Save anyway when the
 * answer says ``can_save_anyway``.
 *
 * @param {typeof import('@odoo/owl').Component} Base
 */
export const CoverageMixin = (Base) =>
  class extends Base {
    /**
     * Show the refusal of a save.
     *
     * @param {{error: string, coverage: Object, can_save_anyway: boolean|undefined}} answer
     *   the route's answer
     * @param {function({saveAnyway: boolean}=): Promise} retry runs the same
     *   save again; with ``saveAnyway``, past the protection
     */
    showCoverageRefusal(answer, retry) {
      this._coverageRetry = retry;
      this.state.coverageRefusal = {
        error: answer.error,
        coverage: answer.coverage,
        can_save_anyway: !!answer.can_save_anyway,
      };
    }

    /** Close the refusal, and forget how to try again. */
    closeCoverageRefusal() {
      this._coverageRetry = null;
      this.state.coverageRefusal = null;
    }

    /** Try the refused save again, after the modules were read anew. */
    async retryCoverageSave() {
      await this._coverageRetry?.();
    }

    /** Send the refused save again with ``save_anyway``, once confirmed in the dialog. */
    async saveCoverageAnyway() {
      await this._coverageRetry?.({saveAnyway: true});
    }

    /** From the refusal: leave the save and open the proposal of lines. */
    fitFromRefusal() {
      this.closeCoverageRefusal();
      this.state.syncModal = null;
      this.openFit();
    }

    /**
     * Whether Fit to installed is offered on the Repos tab and beside the
     * Storage card's warning.
     *
     * @returns {boolean} on a deployed instance, from Consultant up, while
     *   the panel protects the installed modules (off by default: the
     *   readings go out first)
     */
    get canFit() {
      return (
        !this.isCreate &&
        !!this.state.inst?.deployed &&
        !!this.state.inst?.protect_installed_modules &&
        !!this.env.permissions?.can_edit_instance
      );
    }

    /** @returns {string} the button's hint: why it is off, or what it does */
    get fitTitle() {
      return this.hasUnsavedChanges
        ? _t("Save or discard your changes before fitting the repositories.")
        : _t("Make each repository list exactly the modules installed in this instance");
    }

    /** @returns {Array<Object>} the repositories as last saved */
    get savedRepos() {
      return this._savedForm ? JSON.parse(this._savedForm).repos || [] : [];
    }

    /** Open the Fit to installed dialog. */
    openFit() {
      if (this.canFit) {
        this.state.fitOpen = true;
      }
    }

    /** Close the Fit to installed dialog. */
    closeFit() {
      this.state.fitOpen = false;
    }

    /**
     * The proposal was applied: take its lines into the page as saved,
     * keeping whatever else was edited and not saved.
     *
     * @param {{repos: Array<Object>, config_dirty: boolean|undefined}} result
     *   the repositories that were sent and the pill's new state
     */
    onFitApplied({repos, config_dirty}) {
      const kept = new Map(repos.map((r) => [r.id, r]));
      const take = (list) => {
        const rows = [];
        for (const row of list) {
          if (!row.id) {
            rows.push(row);
          } else if (kept.has(row.id)) {
            rows.push({...row, addons: kept.get(row.id).addons, excludes: kept.get(row.id).excludes});
          }
        }
        return rows;
      };
      this.state.form.repos = take(this.state.form.repos);
      if (this._savedForm) {
        const saved = JSON.parse(this._savedForm);
        saved.repos = take(saved.repos || []);
        this._savedForm = JSON.stringify(saved);
      }
      if (config_dirty !== undefined) {
        this.state.inst.config_dirty = config_dirty;
      }
      this.state.fitOpen = false;
      this.closeCoverageRefusal();
      // The Storage card asks again: its warning may be gone.
      this.state.storageVersion += 1;
      this.env.toast?.success(_t("Changes saved"));
    }
  };
