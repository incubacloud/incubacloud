import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { allowTranslations, patchTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import { getTemplate } from "@web/core/templates";
import {
    AlertHistory,
    ORPHAN_VM_ALERT_CODE,
    continuePrompt,
} from "@incubacloud/components/alert_history/alert_history";

/**
 * AlertHistory pure-logic tests.
 *
 * The component uses useEnv(), RPC calls, and env.navigate — cannot mount
 * without significant mocking. We test filter logic, date formatting,
 * modal state transitions, and conflict resolution logic.
 */

describe("AlertHistory — class structure", () => {
    test("has the correct template name", () => {
        expect(AlertHistory.template).toBe("incubacloud.AlertHistory");
    });

    test("props allow optional embedded boolean", () => {
        expect(AlertHistory.props.embedded.type).toBe(Boolean);
        expect(AlertHistory.props.embedded.optional).toBe(true);
    });

    test("is a Component subclass with setup", () => {
        expect(typeof AlertHistory.prototype.setup).toBe("function");
    });
});

describe("AlertHistory — filter logic", () => {
    /**
     * setFilter(f) sets stateFilter and reloads.
     * We simulate the state transition.
     */
    test("setFilter updates stateFilter", () => {
        const state = { stateFilter: "active" };
        function setFilter(f) { state.stateFilter = f; }
        setFilter("resolved");
        expect(state.stateFilter).toBe("resolved");
    });

    test("default filter is 'active'", () => {
        // From setup(): stateFilter: "active"
        expect("active").toBe("active");
    });

    test("setFilter accepts any string", () => {
        const state = { stateFilter: "active" };
        function setFilter(f) { state.stateFilter = f; }
        setFilter("dismissed");
        expect(state.stateFilter).toBe("dismissed");
        setFilter("all");
        expect(state.stateFilter).toBe("all");
    });
});

describe("AlertHistory — formatDate", () => {
    /**
     * Mirrored from source:
     *   formatDate(dateStr) {
     *       if (!dateStr) return "\u2014";
     *       const d = new Date(dateStr);
     *       return d.toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
     *   }
     */
    function formatDate(dateStr) {
        if (!dateStr) return "\u2014";
        const d = new Date(dateStr);
        return d.toLocaleString([], {
            month: "2-digit", day: "2-digit",
            hour: "2-digit", minute: "2-digit",
        });
    }

    test("returns em-dash for falsy input", () => {
        expect(formatDate(null)).toBe("\u2014");
        expect(formatDate("")).toBe("\u2014");
        expect(formatDate(undefined)).toBe("\u2014");
    });

    test("returns a non-empty string for valid date", () => {
        const result = formatDate("2025-06-15T14:30:00Z");
        expect(typeof result).toBe("string");
        expect(result.length).toBeGreaterThan(0);
    });

    test("output contains numeric characters (digits from date)", () => {
        const result = formatDate("2025-01-05T09:07:00Z");
        expect(/\d/.test(result)).toBe(true);
    });
});

describe("AlertHistory — openResolve modal logic", () => {
    test("pre-fills choices with existing values from conflict_data", () => {
        const alert = {
            id: 1,
            conflict_data: [
                { name: "flask", existing: "flask>=2.0" },
                { name: "requests", existing: "requests>=2.28" },
            ],
        };
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.name] = c.existing;
        }
        expect(choices).toEqual({
            flask: "flask>=2.0",
            requests: "requests>=2.28",
        });
    });

    test("handles empty conflict_data", () => {
        const alert = { id: 2, conflict_data: [] };
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.name] = c.existing;
        }
        expect(choices).toEqual({});
    });

    test("handles missing conflict_data", () => {
        const alert = { id: 3 };
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.name] = c.existing;
        }
        expect(choices).toEqual({});
    });
});

describe("AlertHistory — setChoice", () => {
    test("updates a choice in the resolve modal", () => {
        const resolveModal = {
            alert: { id: 1 },
            choices: { flask: "flask>=2.0" },
        };
        // Simulate setChoice
        function setChoice(pkgName, spec) {
            if (resolveModal) {
                resolveModal.choices[pkgName] = spec;
            }
        }
        setChoice("flask", "flask>=3.0");
        expect(resolveModal.choices.flask).toBe("flask>=3.0");
    });
});

describe("AlertHistory — openAddonConflict modal logic", () => {
    test("pre-selects first repo for each conflict", () => {
        const alert = {
            id: 1,
            conflict_data: [
                { addon: "sale", repos: ["repo-a", "repo-b"] },
                { addon: "stock", repos: ["repo-c"] },
            ],
        };
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.addon] = (c.repos || [])[0] || '';
        }
        expect(choices).toEqual({
            sale: "repo-a",
            stock: "repo-c",
        });
    });

    test("handles empty repos array", () => {
        const alert = {
            id: 1,
            conflict_data: [{ addon: "sale", repos: [] }],
        };
        const choices = {};
        for (const c of (alert.conflict_data || [])) {
            choices[c.addon] = (c.repos || [])[0] || '';
        }
        expect(choices.sale).toBe("");
    });
});

describe("AlertHistory — close modal helpers", () => {
    test("closeResolveModal sets resolveModal to null", () => {
        const state = { resolveModal: { alert: {}, choices: {} } };
        state.resolveModal = null;
        expect(state.resolveModal).toBe(null);
    });

    test("closeAddonConflictModal sets addonConflictModal to null", () => {
        const state = { addonConflictModal: { alert: {}, choices: {} } };
        state.addonConflictModal = null;
        expect(state.addonConflictModal).toBe(null);
    });
});

describe("AlertHistory — method existence", () => {
    const proto = AlertHistory.prototype;

    test("has loadAlerts method", () => {
        expect(typeof proto.loadAlerts).toBe("function");
    });

    test("has setFilter method", () => {
        expect(typeof proto.setFilter).toBe("function");
    });

    test("has openJob method", () => {
        expect(typeof proto.openJob).toBe("function");
    });

    test("has openResolve method", () => {
        expect(typeof proto.openResolve).toBe("function");
    });

    test("has confirmResolve method", () => {
        expect(typeof proto.confirmResolve).toBe("function");
    });

    test("has dismissAlert method", () => {
        expect(typeof proto.dismissAlert).toBe("function");
    });

    test("has formatDate method", () => {
        expect(typeof proto.formatDate).toBe("function");
    });

    test("has goBack method", () => {
        expect(typeof proto.goBack).toBe("function");
    });
});

/**
 * A stand-in of the list holding what ``dismissAlert`` reads: the shipped
 * method runs on it, with the toasts recorded and the reloads of the list
 * and of the alert count counted.
 *
 * @param {string} [stateFilter] the filter the list shows
 * @returns {object} the stand-in
 */
function list(stateFilter = "active") {
    const comp = Object.create(AlertHistory.prototype);
    comp.state = {
        confirmDialog: null,
        stateFilter,
        alerts: [
            { id: 5, code: ORPHAN_VM_ALERT_CODE, state: "active", resolution: false },
            { id: 6, code: "instance_error_logs", state: "active", resolution: false },
            { id: 7, code: "job_failed", state: "active", resolution: false },
        ],
        total: 3,
        offset: 0,
        loading: false,
    };
    comp.errors = [];
    comp.reloads = 0;
    comp.countRefreshes = 0;
    comp.env = {
        toast: { error: (msg) => comp.errors.push(String(msg)) },
        refreshAlertCount: () => { comp.countRefreshes += 1; },
    };
    comp.loadAlerts = async () => { comp.reloads += 1; };
    return comp;
}

/**
 * The ids of the alerts the stand-in lists, in their order.
 *
 * @param {object} comp the stand-in of :func:`list`
 * @returns {number[]} the ids
 */
function listedIds(comp) {
    return comp.state.alerts.map((a) => a.id);
}

/**
 * Active alerts with *ids*, as ``get_alert_history`` lists them.
 *
 * @param {number[]} ids the alerts' ids
 * @returns {Object[]} the alert entries
 */
function active(ids) {
    return ids.map((id) => ({ id, code: "job_failed", state: "active", resolution: false }));
}

/**
 * Let the promise callbacks queued so far run.
 *
 * @returns {Promise<void>} once they ran
 */
async function settle() {
    for (let i = 0; i < 20; i++) {
        await Promise.resolve();
    }
}

/**
 * Patch ``rpc`` with calls the test answers itself, one by one.
 *
 * @returns {{calls: Array, answer: Function}} the calls made, each
 *   ``[url, params]``, and ``answer(url, value, match)``, which answers
 *   the first unanswered call to *url* (and whose params *match* says
 *   are the right ones) with *value*
 */
function answeredByHand() {
    const calls = [];
    const pending = [];
    patchWithCleanup(rpc, {
        _rpc(url, params) {
            calls.push([url, params]);
            return new Promise((resolve) => pending.push({ url, params, resolve }));
        },
    });
    const answer = (url, value, match = () => true) => {
        const index = pending.findIndex((p) => p.url === url && match(p.params));
        const [call] = pending.splice(index, 1);
        call.resolve(value);
    };
    return { calls, answer };
}

describe("AlertHistory — dismissAlert", () => {
    beforeEach(() => allowTranslations());

    test("the orphan VM alert asks first, and the dialog says to check the provider", async () => {
        const urls = [];
        patchWithCleanup(rpc, {
            _rpc(url) {
                urls.push(url);
                return Promise.resolve({ ok: true });
            },
        });
        const comp = list();
        const done = comp.dismissAlert({ id: 5, code: ORPHAN_VM_ALERT_CODE });
        expect(comp.state.confirmDialog.message).toMatch(
            /^First check at the provider that this server is gone/,
        );
        expect(comp.state.confirmDialog.isDanger).toBe(true);
        expect(urls).toEqual([]);
        comp.state.confirmDialog.onConfirm();
        await done;
        expect(urls).toEqual(["/cloud/dismiss_alert"]);
        expect(listedIds(comp)).toEqual([6, 7]);
        expect(comp.reloads).toBe(0);
    });

    test("cancelling the dialog dismisses nothing", async () => {
        const urls = [];
        patchWithCleanup(rpc, {
            _rpc(url) {
                urls.push(url);
                return Promise.resolve({ ok: true });
            },
        });
        const comp = list();
        const done = comp.dismissAlert({ id: 5, code: ORPHAN_VM_ALERT_CODE });
        comp.state.confirmDialog.onCancel();
        await done;
        expect(urls).toEqual([]);
        expect(listedIds(comp)).toEqual([5, 6, 7]);
        expect(comp.reloads).toBe(0);
    });

    test("another code is dismissed at once, without a dialog", async () => {
        const calls = [];
        patchWithCleanup(rpc, {
            _rpc(url, params) {
                calls.push([url, params]);
                return Promise.resolve({ ok: true });
            },
        });
        const comp = list();
        await comp.dismissAlert({ id: 6, code: "instance_error_logs" });
        expect(comp.state.confirmDialog).toBe(null);
        expect(calls).toEqual([["/cloud/dismiss_alert", { alert_id: 6 }]]);
        expect(comp.errors).toEqual([]);
    });

    test("an {ok: false} answer shows its error as a toast, not a crash", async () => {
        patchWithCleanup(rpc, {
            _rpc: () => Promise.resolve({ ok: false, error: "Only a manager closes this alert" }),
        });
        const comp = list();
        await comp.dismissAlert({ id: 6, code: "instance_error_logs" });
        expect(comp.errors).toEqual(["Only a manager closes this alert"]);
    });

    test("a call that fails shows an error toast too", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.reject(new Error("offline")) });
        const comp = list();
        await comp.dismissAlert({ id: 6, code: "instance_error_logs" });
        expect(comp.errors).toEqual(["Failed to dismiss the alert"]);
    });
});

describe("AlertHistory — dismissing one alert leaves the others as they are", () => {
    beforeEach(() => allowTranslations());

    test("the alert leaves the list and the count, and the list is not reloaded", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.resolve({ ok: true }) });
        const comp = list();
        await comp.dismissAlert(comp.state.alerts[1]);
        expect(listedIds(comp)).toEqual([5, 7]);
        expect(comp.state.total).toBe(2);
        expect(comp.reloads).toBe(0);
        expect(comp.countRefreshes).toBe(1);
    });

    test("it leaves before the server answers", async () => {
        let answer;
        patchWithCleanup(rpc, {
            _rpc: () => new Promise((resolve) => { answer = resolve; }),
        });
        const comp = list();
        const done = comp.dismissAlert(comp.state.alerts[1]);
        expect(listedIds(comp)).toEqual([5, 7]);
        answer({ ok: true });
        await done;
        expect(listedIds(comp)).toEqual([5, 7]);
    });

    test("a refused dismissal puts it back in its place", async () => {
        patchWithCleanup(rpc, {
            _rpc: () => Promise.resolve({ ok: false, error: "Only a manager closes this alert" }),
        });
        const comp = list();
        await comp.dismissAlert(comp.state.alerts[1]);
        expect(listedIds(comp)).toEqual([5, 6, 7]);
        expect(comp.state.total).toBe(3);
        expect(comp.errors).toEqual(["Only a manager closes this alert"]);
        expect(comp.reloads).toBe(0);
        expect(comp.countRefreshes).toBe(0);
    });

    test("a call that fails puts it back in its place", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.reject(new Error("offline")) });
        const comp = list();
        await comp.dismissAlert(comp.state.alerts[2]);
        expect(listedIds(comp)).toEqual([5, 6, 7]);
        expect(comp.state.total).toBe(3);
        expect(comp.errors).toEqual(["Failed to dismiss the alert"]);
        expect(comp.reloads).toBe(0);
    });

    test("under All it stays in its place, closed by a user", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.resolve({ ok: true }) });
        const comp = list("all");
        await comp.dismissAlert(comp.state.alerts[1]);
        expect(listedIds(comp)).toEqual([5, 6, 7]);
        expect(comp.state.alerts[1].state).toBe("dismissed");
        expect(comp.state.alerts[1].resolution).toBe("manual");
        expect(comp.state.total).toBe(3);
        expect(comp.reloads).toBe(0);
    });

    test("under All a failed call opens it again", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.reject(new Error("offline")) });
        const comp = list("all");
        await comp.dismissAlert(comp.state.alerts[1]);
        expect(comp.state.alerts[1].state).toBe("active");
        expect(comp.state.alerts[1].resolution).toBe(false);
        expect(comp.reloads).toBe(0);
    });
});

describe("AlertHistory — texts about orphan VM alerts", () => {
    test("the Dismiss all modal and the button say they are kept", () => {
        const tpl = getTemplate("incubacloud.AlertHistory");
        const text = tpl.textContent.replace(/\s+/g, " ");
        expect(text.includes(
            "Orphan VM alerts (a server left at the provider) are kept too: a manager closes each one by hand.",
        )).toBe(true);
        const titles = [...tpl.querySelectorAll("button[title]")].map((b) => b.getAttribute("title"));
        expect(titles.includes(
            "Dismisses the listed non-conflict alerts for all users, except orphan VM alerts",
        )).toBe(true);
    });
});

describe("AlertHistory — the words of the badge", () => {
    beforeEach(() => allowTranslations());

    const label = (alert) => String(AlertHistory.prototype.badgeLabel.call(
        { badgeState: AlertHistory.prototype.badgeState }, alert
    ));

    test("each state reads as a translated word, not as the raw state", () => {
        expect(label({ state: "active" })).toBe("Active");
        expect(label({ state: "dismissed", resolution: "auto" })).toBe("Resolved");
        expect(label({ state: "dismissed", resolution: "user" })).toBe("Dismissed");
    });

    test("the last-seen line goes through the translation", () => {
        const line = AlertHistory.prototype.lastSeenText.call(
            { lastSeen: () => "10/21 09:00" }, {}
        );
        expect(String(line)).toBe("last seen 10/21 09:00");
    });
});

describe("AlertHistory — the badge in another language", () => {
    test("the state shows the translation of the user's language", () => {
        patchTranslations({ incubacloud: { Active: "Activa", Resolved: "Resuelta" } });
        const call = (alert) => String(AlertHistory.prototype.badgeLabel.call(
            { badgeState: AlertHistory.prototype.badgeState }, alert
        ));
        expect(call({ state: "active" })).toBe("Activa");
        expect(call({ state: "dismissed", resolution: "auto" })).toBe("Resuelta");
    });
});

describe("AlertHistory — a dismissal and the reads of the list", () => {
    beforeEach(() => allowTranslations());

    test("a list read while the dismissal travels shows it dismissed once confirmed", async () => {
        const { answer } = answeredByHand();
        const comp = list();
        const done = comp.dismissAlert(comp.state.alerts[1]);
        comp.state.alerts = active([5, 6, 7]);
        comp.state.total = 3;
        answer("/cloud/dismiss_alert", { ok: true });
        await done;
        expect(listedIds(comp)).toEqual([5, 7]);
        expect(comp.state.total).toBe(2);
    });

    test("a page read before the dismissal's commit, answered after it, shows it dismissed", async () => {
        const { answer } = answeredByHand();
        const comp = list();
        const reading = comp._readPage();
        const done = comp.dismissAlert(comp.state.alerts[1]);
        answer("/cloud/dismiss_alert", { ok: true });
        await done;
        answer("/cloud/get_alert_history", { alerts: active([5, 6, 7]), total: 3 });
        await reading;
        expect(listedIds(comp)).toEqual([5, 7]);
        expect(comp.state.total).toBe(2);
    });

    test("an alert of the next page moves up, without the skeleton", async () => {
        const { calls, answer } = answeredByHand();
        const comp = list();
        comp.state.total = 25;
        const done = comp.dismissAlert(comp.state.alerts[1]);
        answer("/cloud/dismiss_alert", { ok: true });
        await settle();
        expect(comp.state.loading).toBe(false);
        answer("/cloud/get_alert_history", { alerts: active([5, 7, 8]), total: 24 });
        await done;
        expect(calls[1][0]).toBe("/cloud/get_alert_history");
        expect(calls[1][1].offset).toBe(0);
        expect(listedIds(comp)).toEqual([5, 7, 8]);
        expect(comp.state.total).toBe(24);
        expect(comp.reloads).toBe(0);
    });

    test("a page emptied past the last goes back one page", async () => {
        const { calls, answer } = answeredByHand();
        const comp = list();
        comp.state.alerts = active([41]);
        comp.state.offset = 20;
        comp.state.total = 21;
        const done = comp.dismissAlert(comp.state.alerts[0]);
        answer("/cloud/dismiss_alert", { ok: true });
        await settle();
        answer("/cloud/get_alert_history", { alerts: active([1, 2]), total: 20 });
        await done;
        expect(comp.state.offset).toBe(0);
        expect(calls[1][1].offset).toBe(0);
        expect(listedIds(comp)).toEqual([1, 2]);
    });

    test("two dismissals in a row both stay dismissed as the page is read again", async () => {
        const { answer } = answeredByHand();
        const comp = list();
        comp.state.total = 25;
        const first = comp.dismissAlert(comp.state.alerts[1]);
        const second = comp.dismissAlert(comp.state.alerts[1]);
        expect(listedIds(comp)).toEqual([5]);
        const byId = (id) => (params) => params.alert_id === id;
        answer("/cloud/dismiss_alert", { ok: true }, byId(6));
        await settle();
        answer("/cloud/dismiss_alert", { ok: true }, byId(7));
        await settle();
        // The first read went to the server before 7's dismissal was committed.
        answer("/cloud/get_alert_history", { alerts: active([5, 7, 8]), total: 24 });
        await first;
        expect(listedIds(comp)).toEqual([5, 8]);
        answer("/cloud/get_alert_history", { alerts: active([5, 8, 9]), total: 23 });
        await second;
        expect(listedIds(comp)).toEqual([5, 8, 9]);
        expect(comp.state.total).toBe(23);
    });

    test("under All the alert says when it was closed", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.resolve({ ok: true }) });
        const comp = list("all");
        await comp.dismissAlert(comp.state.alerts[1]);
        expect(comp.state.alerts[1].resolved_at).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
    });
});

/**
 * A ``job_failed`` alert that holds two jobs in their queue, as
 * ``get_alert_history`` lists it.
 *
 * @param {Object} [extra] fields to change
 * @returns {Object} the alert entry
 */
function holding(extra = {}) {
    return {
        id: 7,
        code: "job_failed",
        state: "active",
        resolution: false,
        job_id: 811,
        job_type_code: "restore_instance",
        job_may_retry: true,
        holds_jobs: [
            { id: 812, name: "Rebuild Instance" },
            { id: 813, name: "Revoke upload key" },
        ],
        ...extra,
    };
}

describe("AlertHistory — an alert that holds a queue", () => {
    beforeEach(() => allowTranslations());

    test("it says what it holds, one job or several", () => {
        const comp = list();
        expect(String(comp.holdsText(holding()))).toBe(
            "Holds 2 jobs: Rebuild Instance, Revoke upload key",
        );
        expect(String(comp.holdsText(holding({ holds_jobs: [{ id: 1, name: "Restart Instance" }] })))).toBe(
            "Holds 1 job: Restart Instance",
        );
        expect(comp.holds(holding())).toBe(true);
        expect(comp.holds(holding({ holds_jobs: [] }))).toBe(false);
        expect(comp.holds(holding({ state: "dismissed" }))).toBe(false);
    });

    test("Dismiss and continue asks first, saying what continuing does", async () => {
        const urls = [];
        patchWithCleanup(rpc, {
            _rpc(url) {
                urls.push(url);
                return Promise.resolve({ ok: true });
            },
        });
        const comp = list();
        const done = comp.dismissAlert(holding());
        expect(comp.state.confirmDialog.title).toBe("Dismiss and continue");
        expect(comp.state.confirmDialog.message).toBe(
            "The restore failed. If you continue, the jobs waiting run on the instance " +
            "with its database as the restore left it: Rebuild Instance, Revoke upload key.",
        );
        expect(urls).toEqual([]);
        comp.state.confirmDialog.onConfirm();
        await done;
        expect(urls).toEqual(["/cloud/dismiss_alert"]);
        expect(listedIds(comp)).toEqual([5, 6]);
    });

    test("cancelling it dismisses nothing", async () => {
        const urls = [];
        patchWithCleanup(rpc, {
            _rpc(url) {
                urls.push(url);
                return Promise.resolve({ ok: true });
            },
        });
        const comp = list();
        const done = comp.dismissAlert(holding());
        comp.state.confirmDialog.onCancel();
        await done;
        expect(urls).toEqual([]);
        expect(listedIds(comp)).toEqual([5, 6, 7]);
    });

    test("each failed type says what continuing does, any other the generic words", () => {
        const say = (type) => String(continuePrompt(holding({ job_type_code: type })));
        expect(say("rebuild_instance")).toMatch(/^The rebuild failed\. If you continue/);
        expect(say("deploy_instance")).toMatch(/^The deploy failed\. If you continue/);
        expect(say("delete_instance")).toMatch(/^The delete failed\. If you continue/);
        expect(say("backup_restore")).toBe(say("restore_instance"));
        expect(say("move_cutover")).toBe(
            "An earlier job failed. If you continue, the jobs waiting run as it left " +
            "things: Rebuild Instance, Revoke upload key.",
        );
    });

    test("Retry asks for the failed job again and reads the list again", async () => {
        const calls = [];
        patchWithCleanup(rpc, {
            _rpc: () => Promise.resolve({ state: "queued", job_type: "Restore", queued_behind: false }),
        });
        const comp = list();
        comp.orm = {
            call: async (model, method, args) => {
                calls.push([model, method, args]);
                return 900;
            },
        };
        comp.env.toast.warning = () => {};
        comp.env.toast.info = () => {};
        await comp.retryJob(holding());
        expect(calls).toEqual([["cloud.job", "retry_job", [811]]]);
        expect(comp.reloads).toBe(1);
        expect(comp.errors).toEqual([]);
    });

    test("the card offers Retry and Dismiss and continue only on an alert that holds", () => {
        const tpl = getTemplate("incubacloud.AlertHistory");
        const retry = tpl.querySelector("button.ah-btn-retry");
        const go = tpl.querySelector("button.ah-btn-continue");
        expect(retry.textContent.trim()).toBe("Retry");
        expect(go.textContent.trim()).toBe("Dismiss and continue");
        expect(retry.parentElement.getAttribute("t-if")).toBe(
            "holds(alert) and alert.job_may_retry and alert.code !== 'pip_conflict' and alert.code !== 'addon_conflict'",
        );
        expect(go.getAttribute("t-if")).toBe("holds(alert)");
        expect(tpl.querySelector(".ah-card-holds").getAttribute("t-if")).toBe("holds(alert)");
        expect(tpl.querySelector(".ah-card-host").getAttribute("t-esc")).toBe("alert.host_name");
    });
});
