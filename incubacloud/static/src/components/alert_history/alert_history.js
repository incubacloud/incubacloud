/** @odoo-module **/

import { Component, useState, useEnv } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { announceJob } from "../../utils/job_queue";
import { parseUTC, userLocale } from "../../utils/dates";
import { confirmVia } from "../../utils/use_confirm";
import { IcConfirmDialog } from "../ic_confirm_dialog/ic_confirm_dialog";
import { IcModal } from "../ic_modal/ic_modal";
import { IcPager } from "../ic_pager/ic_pager";

/**
 * Code of the alert a server left at the provider raises after a failed
 * VPS order. Closing it says the server is gone, so the panel asks first.
 */
export const ORPHAN_VM_ALERT_CODE = "vps_orphan_vm";

/**
 * What dismissing an alert that holds a queue does, by the type of the job
 * that failed: the jobs waiting run on what that failure left.
 *
 * @param {{job_type_code?: string|false, holds_jobs?: Array<{name: string}>}} alert
 *     an entry of ``get_alert_history`` that holds jobs
 * @returns {string} the confirmation's message
 */
export function continuePrompt(alert) {
    const names = (alert.holds_jobs || []).map((job) => job.name).join(", ");
    const restore = _t(
        "The restore failed. If you continue, the jobs waiting run on the instance " +
        "with its database as the restore left it: %s.",
        names,
    );
    return {
        restore_instance: restore,
        backup_restore: restore,
        rebuild_instance: _t(
            "The rebuild failed. If you continue, the jobs waiting run on the instance " +
            "as the rebuild left it: %s.",
            names,
        ),
        deploy_instance: _t(
            "The deploy failed. If you continue, the jobs waiting run on the instance " +
            "as the deploy left it: %s.",
            names,
        ),
        delete_instance: _t(
            "The delete failed. If you continue, the jobs waiting run on what the " +
            "delete left of the instance: %s.",
            names,
        ),
    }[alert.job_type_code] || _t(
        "An earlier job failed. If you continue, the jobs waiting run as it left " +
        "things: %s.",
        names,
    );
}

export class AlertHistory extends Component {
    static template = "incubacloud.AlertHistory";
    static components = { IcConfirmDialog, IcModal, IcPager };
    static props = {
        embedded: { type: Boolean, optional: true },
        // An alert to bring into view and open, once the list is loaded.
        focusAlertId: { type: [Number, Boolean], optional: true },
    };

    setup() {
        this.env = useEnv();
        this.orm = useService("orm");
        this.state = useState({
            alerts: [],
            total: 0,
            offset: 0,
            loading: true,
            stateFilter: "active",
            levelFilter: "all",      // all | warning | critical
            resolveModal: null,      // { alert, choices: { [pkgName]: chosen_spec } }
            addonConflictModal: null, // { alert }
            dismissAllModal: false,  // bulk-dismiss confirmation
            confirmDialog: null,     // the SPA's confirm dialog (confirmVia)
            expanded: {},            // { [alertId]: bool } — controls payload reveal
            focusedId: null,         // the alert asked for (focusAlertId), highlighted
        });
        this.loadAlerts();
    }

    /** Server-side page size for the alert list. */
    get pageSize() {
        return 20;
    }

    /**
     * Toggle the "show details" disclosure for an alert whose payload
     * carries structured detail (e.g. deduped error log groups).
     * @param {number} alertId
     */
    toggleExpanded(alertId) {
        this.state.expanded[alertId] = !this.state.expanded[alertId];
    }

    goBack() {
        const returnUrl = this.env.getAlertReturnUrl?.();
        if (returnUrl) {
            history.pushState(null, "", returnUrl);
            window.dispatchEvent(new PopStateEvent("popstate"));
        } else {
            this.env.navigate("projects");
        }
    }

    async loadAlerts() {
        this.state.loading = true;
        // A newer read is on its way: it ends the loading and the rest.
        if (!(await this._readPage())) return;
        this.state.loading = false;
        this.env.refreshAlertCount();
        this._focusAlert();
    }

    /**
     * Read the page shown into the list, without the loading skeleton.
     *
     * A dismissal that succeeded while the page was being read is shown
     * again on it: the server may have read the page before that
     * dismissal was committed, and listed the alert as active.
     *
     * An answer for a filter or page no longer the one chosen, arriving
     * after the newer read was asked for, is dropped.
     *
     * @returns {Promise<boolean>} when the list holds the page read; false
     *   if the filter or page changed meanwhile and this one was dropped
     */
    async _readPage() {
        const dismissed = this._dismissedIds();
        const since = dismissed.length;
        const asked = [this.state.stateFilter, this.state.levelFilter, this.state.offset];
        const data = await rpc("/cloud/get_alert_history", {
            state_filter: this.state.stateFilter,
            level_filter: this.state.levelFilter,
            offset: this.state.offset,
            limit: this.pageSize,
        });
        const now = [this.state.stateFilter, this.state.levelFilter, this.state.offset];
        if (now.some((value, i) => value !== asked[i])) return false;
        this.state.alerts = data.alerts;
        this.state.total = data.total;
        for (const id of dismissed.slice(since)) {
            this._showDismissed(id);
        }
        return true;
    }

    /**
     * The ids of the alerts this list has dismissed, in the order the
     * server confirmed them.
     *
     * @returns {number[]} the ids, kept for the life of the list
     */
    _dismissedIds() {
        this._dismissed ??= [];
        return this._dismissed;
    }

    /**
     * Bring the alert asked for (``focusAlertId``) into view, open, once.
     *
     * Marked ``focused`` for its highlight and expanded; scrolled to
     * after the list renders. One the page does not list is left alone.
     */
    _focusAlert() {
        const id = this.props.focusAlertId;
        if (!id || this._focused === id) return;
        if (!this.state.alerts.some((a) => a.id === id)) return;
        this._focused = id;
        this.state.focusedId = id;
        this.state.expanded[id] = true;
        requestAnimationFrame(() => {
            document.querySelector(`.ah-card[data-alert-id="${id}"]`)
                ?.scrollIntoView({ block: "nearest" });
        });
    }

    setFilter(f) {
        this.state.stateFilter = f;
        this.state.offset = 0;
        this.loadAlerts();
    }

    setLevelFilter(f) {
        this.state.levelFilter = f;
        this.state.offset = 0;
        this.loadAlerts();
    }

    /**
     * IcPager callback — jump to the page starting at *offset*.
     * @param {number} offset new zero-based row offset
     */
    goPage(offset) {
        this.state.offset = offset;
        this.loadAlerts();
    }

    /**
     * Whether the bulk "Dismiss all" affordance makes sense for the
     * current view: something is listed and we are not looking at
     * already-dismissed history.
     */
    get canDismissAll() {
        return this.state.stateFilter !== "dismissed" && this.state.total > 0;
    }

    openDismissAll() {
        this.state.dismissAllModal = true;
    }

    closeDismissAll() {
        this.state.dismissAllModal = false;
    }

    /**
     * Bulk-dismiss the active non-conflict alerts (server enforces the
     * conflict exclusion and record-rule scoping), then reload.
     */
    async confirmDismissAll() {
        this.state.dismissAllModal = false;
        try {
            const res = await rpc("/cloud/dismiss_all_alerts", {
                level_filter: this.state.levelFilter,
            });
            this.env.toast?.success(
                _t("%s alert(s) dismissed", res.count),
            );
        } catch (_e) {
            this.env.toast?.error(_t("Failed to dismiss alerts"));
        }
        this.state.offset = 0;
        await this.loadAlerts();
    }

    openJob(jobId) {
        window.open(`/cloud/log/${jobId}`, "_blank");
    }

    goToInstance(alert) {
        if (alert.instance_id && alert.project_id) {
            this.env.navigate("instance_detail", {
                project_id: alert.project_id,
                instance_id: alert.instance_id,
            });
        }
    }

    openResolve(alert) {
        // Pre-fill choices: default to "existing" for all conflicts
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.name] = c.existing;
        }
        this.state.resolveModal = { alert, choices };
    }

    setChoice(pkgName, spec) {
        if (this.state.resolveModal) {
            this.state.resolveModal.choices[pkgName] = spec;
        }
    }

    /**
     * Take the person to the pip list the conflict is in, to fix it by hand.
     *
     * The instance's or, for a project's alert, the project's
     * Dependencies tab, with the first conflicting package selected
     * (``pip_focus``). The dialog and the alerts panel close: the
     * panel covered the page it navigated to, so the button looked
     * dead (9-nov-2026). The panel closes once ``navigate`` is done,
     * not before: the question of a page with unsaved changes is
     * answered with the panel still open behind it. The alert stays
     * active: the next deploy closes it when the list has no conflict
     * left.
     */
    async resolveManually() {
        const { alert } = this.state.resolveModal;
        this.state.resolveModal = null;
        const target = alert.instance_id
            ? ["instance_detail", {
                instance_id: alert.instance_id,
                project_id: alert.project_id,
            }]
            : ["project_detail", { project_id: alert.project_id }];
        if (!target[1].project_id) return;
        await this.env.navigate(target[0], {
            ...target[1],
            pip_focus: { name: alert.conflict_data?.[0]?.name || "" },
        });
        this.env.closeSlideOver?.();
    }

    async confirmResolve() {
        const { alert, choices } = this.state.resolveModal;
        this.state.resolveModal = null;
        const res = await rpc("/cloud/resolve_pip_conflict", {
            alert_id: alert.id,
            resolutions: choices,
        });
        // The job that waited on the alert goes back to its queue.
        await announceJob(this.env.toast, res?.job_id);
        await this.loadAlerts();
    }

    closeResolveModal() {
        this.state.resolveModal = null;
    }

    openAddonConflict(alert) {
        // Pre-select the first repo for each conflict
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.addon] = (c.repos || [])[0] || '';
        }
        this.state.addonConflictModal = { alert, choices };
    }

    closeAddonConflictModal() {
        this.state.addonConflictModal = null;
    }

    setAddonChoice(addon, repo) {
        if (this.state.addonConflictModal) {
            this.state.addonConflictModal.choices[addon] = repo;
        }
    }

    async confirmResolveAddon() {
        const { alert, choices } = this.state.addonConflictModal;
        this.state.addonConflictModal = null;
        const res = await rpc("/cloud/resolve_addon_conflict", {
            alert_id: alert.id,
            resolutions: choices,
        });
        await announceJob(this.env.toast, res?.job_id);
        await this.loadAlerts();
    }

    /**
     * Dismiss one alert for all users, without reloading the list.
     *
     * An orphan VM alert asks first: closing it releases the order's
     * project, and nothing releases the server left at the provider.
     * The alert leaves the list at once and the others stay as they
     * are: the reload of the whole list blinked through its skeleton
     * (9-dec-2026). An answer ``{ok: false, error}`` (the alert is not
     * found, or the user may not close it) or a failed call puts the
     * alert back and shows an error toast. Once the server confirms, a
     * list read meanwhile shows it dismissed too, and the page is read
     * again, without the skeleton, when alerts of the next pages should
     * move up into it.
     *
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {Promise<void>} when the alert is dismissed or the
     *   dismissal is refused or cancelled
     */
    async dismissAlert(alert) {
        const question = this._dismissQuestion(alert);
        if (question && !(await confirmVia(this.state, question))) {
            return;
        }
        const shown = this.state.alerts;
        const putBack = this._showDismissed(alert.id);
        let failure = null;
        try {
            const res = await rpc("/cloud/dismiss_alert", { alert_id: alert.id });
            if (res && res.ok === false) {
                failure = res.error || _t("Failed to dismiss the alert");
            }
        } catch (_e) {
            failure = _t("Failed to dismiss the alert");
        }
        if (failure) {
            putBack();
            this.env.toast?.error(failure);
            return;
        }
        this._dismissedIds().push(alert.id);
        if (this.state.alerts !== shown) {
            this._showDismissed(alert.id);
        }
        this.env.refreshAlertCount?.();
        await this._fillPage();
    }

    /**
     * The question asked before dismissing *alert*, or null to dismiss it at once.
     *
     * An orphan VM alert asks to check the provider first. An alert that
     * holds jobs in their queue (``holds_jobs``) says what continuing
     * does (:func:`continuePrompt`): they run on what the failure left.
     *
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {Object|null} the options of ``confirmVia``
     */
    _dismissQuestion(alert) {
        if (alert.code === ORPHAN_VM_ALERT_CODE) {
            return {
                title: _t("Dismiss orphan VM alert"),
                message: _t(
                    "First check at the provider that this server is gone: " +
                    "once closed, the request no longer holds its project, " +
                    "and nothing here will release that server.",
                ),
                confirmLabel: _t("Dismiss"),
                isDanger: true,
            };
        }
        if (this.holds(alert)) {
            return {
                title: _t("Dismiss and continue"),
                message: continuePrompt(alert),
                confirmLabel: _t("Dismiss and continue"),
                isDanger: true,
            };
        }
        return null;
    }

    /**
     * Whether *alert* holds jobs in their queue: active, with ``holds_jobs``.
     *
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {boolean}
     */
    holds(alert) {
        return alert.state === "active" && Boolean(alert.holds_jobs?.length);
    }

    /**
     * The line that says what *alert* holds: "Holds 2 jobs: A, B".
     *
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {string} the translated line
     */
    holdsText(alert) {
        const jobs = alert.holds_jobs || [];
        const names = jobs.map((job) => job.name).join(", ");
        return jobs.length === 1
            ? _t("Holds 1 job: %s", names)
            : _t("Holds %(count)s jobs: %(names)s", { count: jobs.length, names });
    }

    /**
     * Retry the failed job of *alert*, as the job lists' Retry does.
     *
     * The retry passes the hold; when it succeeds the alert closes and
     * the jobs waiting go on. The notice says whether it started or
     * waits, and the list is read again.
     *
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {Promise<void>} once the list is read again
     */
    async retryJob(alert) {
        try {
            const newJobId = await this.orm.call("cloud.job", "retry_job", [alert.job_id]);
            if (newJobId) await announceJob(this.env.toast, newJobId);
        } catch (e) {
            this.env.toast?.error(_t("Retry failed: ") + (e.data?.message || e.message));
        }
        await this.loadAlerts();
    }

    /**
     * Read the page again when a dismissal left it short of alerts the
     * server still has after it, or left it empty past the last page.
     *
     * Under "All" a dismissed alert keeps its place, and nothing moves.
     * A page emptied past the end goes back one page.
     *
     * @returns {Promise<void>} when the page is read, or at once when
     *   nothing has to move
     */
    async _fillPage() {
        const { stateFilter, offset, total } = this.state;
        if (stateFilter === "all") {
            return;
        }
        if (offset > 0 && offset >= total) {
            this.state.offset = Math.max(0, offset - this.pageSize);
        } else if (offset + this.state.alerts.length >= total) {
            return;
        }
        await this._readPage();
    }

    /**
     * Show the alert *id* as dismissed in the list shown, without asking
     * the server for the list again.
     *
     * Under "All" it stays in its place, closed by a user now; under any
     * other filter it leaves the list and the count. A list without it
     * active is left as it is, and so is a list reloaded before the
     * alert is put back (another filter, another page).
     *
     * @param {number} id the alert's id
     * @returns {Function} puts the alert back as it was
     */
    _showDismissed(id) {
        const alerts = this.state.alerts;
        const index = alerts.findIndex((a) => a.id === id && a.state === "active");
        if (index < 0) {
            return () => {};
        }
        const entry = alerts[index];
        if (this.state.stateFilter === "all") {
            const { state, resolution, resolved_at } = entry;
            Object.assign(entry, {
                state: "dismissed",
                resolution: "manual",
                // The server's format, UTC: "YYYY-MM-DD HH:MM:SS".
                resolved_at: new Date().toISOString().slice(0, 19).replace("T", " "),
            });
            return () => Object.assign(entry, { state, resolution, resolved_at });
        }
        alerts.splice(index, 1);
        this.state.total -= 1;
        return () => {
            if (this.state.alerts !== alerts) return;
            alerts.splice(Math.min(index, alerts.length), 0, entry);
            this.state.total += 1;
        };
    }

    /**
     * Formatted "last seen" stamp for an alert, or "" when it would
     * only repeat what the creation date already says.
     *
     * An alert that keeps being re-raised (a cron failing every six
     * hours) shows the same creation date for days, which reads as
     * stale. The stamp is what says the problem is still happening.
     *
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {string} formatted stamp, or "" when there is nothing
     *   worth showing
     */
    lastSeen(alert) {
        if (!alert.last_raised_at) return "";
        const seen = this.formatDate(alert.last_raised_at);
        return seen === this.formatDate(alert.create_date) ? "" : seen;
    }

    /**
     * The state an alert's badge shows: a dismissed alert the platform
     * closed itself (a later run of its job succeeded, its condition
     * cleared) reads "resolved", apart from one a user dismissed.
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {string} "active" | "resolved" | "dismissed"
     */
    badgeState(alert) {
        if (alert.state === "dismissed" && alert.resolution === "auto") {
            return "resolved";
        }
        return alert.state;
    }

    /**
     * The "last seen" line of an alert, with its date.
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {string} the translated line
     */
    lastSeenText(alert) {
        return _t("last seen %s", this.lastSeen(alert));
    }

    /**
     * The words of an alert's badge, in the language of the user.
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {string} the translated state shown in the badge
     */
    badgeLabel(alert) {
        const state = this.badgeState(alert);
        if (state === "active") return _t("Active");
        if (state === "resolved") return _t("Resolved");
        if (state === "dismissed") return _t("Dismissed");
        return state;
    }

    /**
     * The links of an alert that says a newer version of the panel is
     * published: what changes and how to update, from its payload.
     * Only https addresses, so a payload cannot make a link run code.
     * @param {Object} alert alert entry from ``get_alert_history``
     * @returns {{changelog: string, update: string}|null} the two links,
     *   or null for any other alert
     */
    updateLinks(alert) {
        if (alert.code !== "panel_update_available" || !alert.payload) return null;
        const https = (url) => typeof url === "string" && url.startsWith("https://");
        const { changelog_url: changelog, update_url: update } = alert.payload;
        return https(changelog) && https(update) ? { changelog, update } : null;
    }

    formatDate(dateStr) {
        if (!dateStr) return "—";
        const d = parseUTC(dateStr);
        return d.toLocaleString(userLocale(), {
            month: "2-digit", day: "2-digit",
            hour: "2-digit", minute: "2-digit",
        });
    }

    /**
     * View-only mapping of an alert ``level`` to the Relay severity-banner
     * modifier class (``rl-sevban`` variant): ``info`` / ``warning`` /
     * ``critical``. Anything not warning/critical falls back to ``info``.
     * No business logic — only selects the banner colour.
     * @param {string} level raw alert level
     * @returns {string} one of "info" | "warning" | "critical"
     */
    levelClass(level) {
        if (level === "critical") return "critical";
        if (level === "warning") return "warning";
        return "info";
    }

    /**
     * View-only choice of the leading severity icon for an alert banner:
     * the ``alert`` glyph for warning/critical, the ``clock`` glyph for info.
     * @param {string} level raw alert level
     * @returns {string} env.icon name ("alert" | "clock")
     */
    levelIcon(level) {
        return (level === "warning" || level === "critical") ? "alert" : "clock";
    }
}
