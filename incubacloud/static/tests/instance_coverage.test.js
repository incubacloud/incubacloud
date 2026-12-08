import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { click, queryAll, queryAllTexts } from "@odoo/hoot-dom";
import { advanceTime, animationFrame } from "@odoo/hoot-mock";
import {
    allowTranslations,
    mountWithCleanup,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import { MEASURE_POLL_MS } from "@incubacloud/components/instance_storage/instance_storage";
import { CoverageRefusalDialog } from "@incubacloud/components/instance_coverage/coverage_refusal_dialog";
import { FitToInstalledDialog } from "@incubacloud/components/instance_coverage/fit_to_installed_dialog";
import { InstanceDetail } from "@incubacloud/components/instance_detail/instance_detail";

/**
 * Layer 2 of R-DBSIZE, the interface: the refusal of a save that leaves
 * out installed modules, with Read again, and the Fit to installed
 * dialog, with what it proposes, what it sends and who may open it.
 */

const REFUSAL = {
    error: "These changes leave out modules installed in this instance: web_responsive (web). Its next rebuild would fail. Installed modules read 3 hours ago.",
    coverage: {
        reason: "left_out",
        modules: [
            { name: "web_responsive", origin: "web" },
            { name: "sale_order_type", origin: "sale-workflow" },
        ],
        unread: [],
        measured_at: "2026-12-04T09:00:00Z",
        measure_blocked: null,
    },
};

/**
 * Answer the routes of the dialogs from *routes* and keep every call.
 *
 * @param {object} routes url to an answer, or to a function of the
 *   params, or to an array of answers given one by one (the last repeats)
 * @returns {{calls: Array<[string, object]>}}
 */
function serve(routes) {
    const calls = [];
    const turns = {};
    patchWithCleanup(rpc, {
        _rpc(url, params) {
            if (!url.startsWith("/cloud/")) {
                return Promise.resolve({});
            }
            calls.push([url, params]);
            let answer = routes[url];
            if (Array.isArray(answer)) {
                turns[url] = turns[url] || 0;
                answer = answer[Math.min(turns[url]++, answer.length - 1)];
            }
            return Promise.resolve(typeof answer === "function" ? answer(params) : answer);
        },
    });
    return { calls };
}

/** @returns {number} how many times *url* was called */
function count(calls, url) {
    return calls.filter(([u]) => u === url).length;
}

/**
 * The modules listed under *selector*, each as "name origin".
 *
 * @param {string} selector
 * @returns {Array<string>}
 */
function chips(selector) {
    return queryAll(`${selector} .ic-cov-module`).map(
        (li) => `${li.querySelector("code").textContent} ${li.querySelector(".ic-cov-origin").textContent}`
    );
}

/**
 * Mount the refusal dialog.
 *
 * @param {object} [props]
 * @param {object} [routes] what the routes answer, as ``serve`` takes it
 * @returns {Promise<{retried: number, fitted: number, closed: number, calls: Array}>}
 */
async function mountRefusal(props = {}, routes = {}) {
    const seen = { retried: 0, fitted: 0, closed: 0, ...serve(routes) };
    await mountWithCleanup(CoverageRefusalDialog, {
        props: {
            instanceId: 7,
            refusal: REFUSAL,
            onRetry: async () => { seen.retried += 1; },
            onFit: () => { seen.fitted += 1; },
            onClose: () => { seen.closed += 1; },
            ...props,
        },
        noMainContainer: true,
    });
    await animationFrame();
    return seen;
}

describe("The refusal of a save", () => {
    beforeEach(() => allowTranslations());

    test("left_out says what the server says and names each module with its repository", async () => {
        await mountRefusal();
        expect("[data-coverage-refusal] .ic-cov-message").toHaveText(REFUSAL.error);
        expect(chips("[data-coverage-refusal]")).toEqual(["web_responsive web", "sale_order_type sale-workflow"]);
        expect(".ic-cov-unread").toHaveCount(0);
    });

    test("below Project Manager its ways out are Read again, Fit to installed and Cancel", async () => {
        // The server offers Save anyway with ``can_save_anyway``; without it
        // the dialog does not, even with a handler.
        await mountRefusal({ onSaveAnyway: async () => {} });
        expect(queryAllTexts(".ic-confirm-actions button")).toEqual(["Cancel", "Fit to installed", "Read again"]);
        expect(".ic-cov-anyway").toHaveCount(0);
    });

    test("from Project Manager up it also offers Save anyway", async () => {
        await mountRefusal({
            refusal: { ...REFUSAL, can_save_anyway: true },
            onSaveAnyway: async () => {},
        });
        expect(queryAllTexts(".ic-confirm-actions button")).toEqual([
            "Cancel", "Save anyway", "Fit to installed", "Read again",
        ]);
    });

    test("Save anyway asks again inside the dialog and saves only when confirmed", async () => {
        let saved = 0;
        await mountRefusal({
            refusal: { ...REFUSAL, can_save_anyway: true },
            onSaveAnyway: async () => { saved += 1; },
        });
        await click(".ic-cov-anyway");
        await animationFrame();
        expect(saved).toBe(0);
        expect(".ic-cov-anyway-confirm").toHaveText(/next rebuild of this instance will fail/);
        expect(".ic-cov-anyway-confirm").toHaveText(/audit log/);
        expect(queryAllTexts(".ic-confirm-actions button")).toEqual(["Back", "Save anyway"]);
        await click(".ic-cov-anyway-back");
        await animationFrame();
        expect(".ic-cov-anyway-confirm").toHaveCount(0);
        expect(saved).toBe(0);
        await click(".ic-cov-anyway");
        await animationFrame();
        await click(".ic-cov-anyway-ok");
        await animationFrame();
        expect(saved).toBe(1);
    });

    test("a Save anyway that fails says so and stays in the dialog", async () => {
        await mountRefusal({
            refusal: { ...REFUSAL, can_save_anyway: true },
            onSaveAnyway: async () => { throw new Error("refused"); },
        });
        await click(".ic-cov-anyway");
        await animationFrame();
        await click(".ic-cov-anyway-ok");
        await animationFrame();
        expect(".ic-cov-error").toHaveText("Failed to save instance.");
        expect(".ic-cov-anyway-ok").not.toHaveAttribute("disabled");
    });

    test("unverified names the repositories the panel could not read", async () => {
        const unverified = {
            error: "The panel could not read web to check.",
            coverage: { ...REFUSAL.coverage, reason: "unverified", unread: ["web", "server-ux"] },
        };
        await mountRefusal({ refusal: unverified });
        expect(".ic-cov-unread").toHaveText("Repositories the panel could not read: web, server-ux");
        expect(".ic-cov-message").toHaveText("The panel could not read web to check.");
    });

    test("Cancel and Fit to installed call their handlers", async () => {
        const seen = await mountRefusal();
        await click(".ic-cov-fit");
        await click(".ic-cov-cancel");
        expect(seen.fitted).toBe(1);
        expect(seen.closed).toBe(1);
    });

    test("without permission to fit, the dialog does not offer it", async () => {
        await mountRefusal({ onFit: undefined });
        expect(".ic-cov-fit").toHaveCount(0);
        expect(".ic-cov-reread").toHaveCount(1);
    });

    test("Read again queues a reading, waits until it ends and tries the save again", async () => {
        const seen = await mountRefusal({}, {
            "/cloud/measure_instance_storage": { ok: true, job_id: 5 },
            "/cloud/get_instance_storage": [
                { ok: true, measuring: { job_id: 5, waiting: false } },
                { ok: true, measuring: { job_id: 5, waiting: false } },
                { ok: true, measuring: null, latest: { measured_at: "2026-12-04T12:01:00Z" } },
            ],
        });
        const { calls } = seen;
        await click(".ic-cov-reread");
        await animationFrame();
        expect(".ic-cov-reread").toHaveText("Reading…");
        expect(".ic-cov-reread").toHaveAttribute("disabled");
        expect(seen.retried).toBe(0);
        await advanceTime(MEASURE_POLL_MS);
        await advanceTime(MEASURE_POLL_MS);
        await animationFrame();
        expect(count(calls, "/cloud/measure_instance_storage")).toBe(1);
        expect(count(calls, "/cloud/get_instance_storage")).toBe(3);
        expect(seen.retried).toBe(1);
        expect(".ic-cov-reread").toHaveText("Read again");
    });

    test("a reading that ends without a new one says so and does not retry the save", async () => {
        const seen = await mountRefusal({}, {
            "/cloud/measure_instance_storage": { ok: true, job_id: 5 },
            "/cloud/get_instance_storage": {
                ok: true, measuring: null, latest: { measured_at: REFUSAL.coverage.measured_at },
            },
        });
        await click(".ic-cov-reread");
        await animationFrame();
        expect(".ic-cov-error").toHaveText("The installed modules of this instance could not be read.");
        expect(seen.retried).toBe(0);
        expect(".ic-cov-reread").toHaveText("Read again");
    });

    test("a reading that cannot start says why and does not retry the save", async () => {
        const seen = await mountRefusal({}, {
            "/cloud/measure_instance_storage": { ok: false, error: "Start the instance first." },
        });
        await click(".ic-cov-reread");
        await animationFrame();
        expect(".ic-cov-error").toHaveText("Start the instance first.");
        expect(seen.retried).toBe(0);
    });

    test("a stopped instance cannot be read again: the button is off and says why", async () => {
        const stopped = { ...REFUSAL, coverage: { ...REFUSAL.coverage, measure_blocked: "stopped" } };
        await mountRefusal({ refusal: stopped });
        expect(".ic-cov-reread").toHaveAttribute("disabled");
        expect(".ic-cov-note").toHaveText("Start the instance to measure it.");
    });
});

const LINES = [
    {
        id: 11, alias: "web", url: "https://github.com/OCA/web", branch: "19.0", action: "fit",
        modules: ["web_notify", "web_responsive"], addons: "web_notify,web_responsive", excludes: "",
        added: ["web_responsive"], removed: ["web_other"],
    },
    {
        id: 12, alias: "server-ux", url: "https://github.com/OCA/server-ux", branch: "19.0", action: "remove",
        modules: [], addons: "", excludes: "", added: null, removed: null,
    },
    {
        id: 13, alias: "sale-workflow", url: "https://github.com/OCA/sale-workflow", branch: "19.0", action: "fitted",
        modules: ["sale_order_type"], addons: "sale_order_type", excludes: "", added: [], removed: [],
    },
];

const SAVED = [
    {
        id: 11, url: "https://github.com/OCA/web", branch: "19.0", addons: "", excludes: "", commit_sha: "abc",
        addons_paths: [{ path: "addons_external", addons: "", excludes: "" }],
    },
    { id: 12, url: "https://github.com/OCA/server-ux", branch: "19.0", addons: "", excludes: "x", commit_sha: "" },
    { id: 13, url: "https://github.com/OCA/sale-workflow", branch: "19.0", addons: "sale_order_type", excludes: "", commit_sha: "" },
];

/**
 * The proposal route's answer.
 *
 * @param {object} [over] fields to replace
 * @returns {object}
 */
function proposal(over = {}) {
    return {
        ok: true,
        read_at: "2026-12-04T12:00:00Z",
        measured_at: "2026-12-04T11:55:00Z",
        fresh: true,
        measuring: null,
        measure_blocked: null,
        lines: LINES,
        unplaced_dependencies: [],
        uncovered: [],
        ...over,
    };
}

/** A reading taken after the one ``proposal`` rests on. */
const NEWER = "2026-12-04T12:01:00Z";

/**
 * Mount the Fit to installed dialog.
 *
 * @param {Array<object>} [repos] the repositories as saved
 * @returns {Promise<{applied: Array<object>, closed: number}>}
 */
async function mountFit(repos = SAVED) {
    const seen = { applied: [], closed: 0 };
    await mountWithCleanup(FitToInstalledDialog, {
        props: {
            instanceId: 7,
            repos,
            onApplied: (result) => { seen.applied.push(result); },
            onClose: () => { seen.closed += 1; },
        },
        noMainContainer: true,
    });
    await animationFrame();
    return seen;
}

describe("The Fit to installed dialog", () => {
    beforeEach(() => allowTranslations());

    test("a fit is ticked, a removal is not, and an already fitted line has no box", async () => {
        serve({ "/cloud/get_fit_to_installed": proposal() });
        await mountFit();
        expect("[data-line='11'] input").toBeChecked();
        expect("[data-line='12'] input").not.toBeChecked();
        expect("[data-line='13'] input").toHaveCount(0);
        expect("[data-line='13'] .ic-fit-done").toHaveText("Already fitted");
        expect("[data-line='11'] .ic-fit-now").toHaveText("All modules");
        expect("[data-line='11'] .ic-fit-then").toHaveText("2 modules");
        expect("[data-line='12'] .ic-fit-then").toHaveText("No module installed");
        expect("[data-line='12'] .ic-fit-removal").toHaveText("Remove this repository");
        expect("[data-line='11'] .ic-fit-added").toHaveText("Added: web_responsive");
        expect("[data-line='11'] .ic-fit-removed").toHaveText("Left out: web_other");
    });

    test("it warns that a closed list needs its repository first, and about new dependencies", async () => {
        serve({ "/cloud/get_fit_to_installed": proposal() });
        await mountFit();
        expect(".ic-fit-closed").toHaveText(/^Odoo will only see the modules listed\./);
        expect(".ic-fit-closed").toHaveText(/A new dependency in a repository can also break the next rebuild\.$/);
    });

    test("a dependency no repository places is warned", async () => {
        serve({
            "/cloud/get_fit_to_installed": proposal({
                unplaced_dependencies: [{ name: "base_setup_extra", required_by: ["web_notify", "web_responsive"] }],
            }),
        });
        await mountFit();
        expect(".ic-fit-unplaced").toHaveText(/not installed/);
        expect(".ic-fit-unplaced li").toHaveText("base_setup_extra, needed by web_notify, web_responsive");
    });

    test("only the ticked lines change, with their pin kept; the removal waits for its box", async () => {
        const { calls } = serve({
            "/cloud/get_fit_to_installed": proposal(),
            "/cloud/save_instance": { ok: true, config_dirty: true },
        });
        const seen = await mountFit();
        await click(".ic-fit-apply");
        await animationFrame();
        const [url, params] = calls.find(([u]) => u === "/cloud/save_instance");
        expect(url).toBe("/cloud/save_instance");
        expect(Object.keys(params.vals)).toEqual(["repos"]);
        expect(params.vals.repos).toEqual([
            {
                id: 11, url: SAVED[0].url, branch: "19.0", addons: "web_notify,web_responsive", excludes: "",
                addons_paths: SAVED[0].addons_paths, commit_sha: "abc",
            },
            { id: 12, url: SAVED[1].url, branch: "19.0", addons: "", excludes: "x", addons_paths: false, commit_sha: "" },
            { id: 13, url: SAVED[2].url, branch: "19.0", addons: "sale_order_type", excludes: "", addons_paths: false, commit_sha: "" },
        ]);
        expect(seen.applied).toHaveLength(1);
        expect(seen.applied[0].config_dirty).toBe(true);
    });

    test("a ticked removal leaves the repository out of what is saved", async () => {
        const { calls } = serve({
            "/cloud/get_fit_to_installed": proposal(),
            "/cloud/save_instance": { ok: true, config_dirty: true },
        });
        await mountFit();
        await click("[data-line='12'] input");
        await click(".ic-fit-apply");
        await animationFrame();
        const [, params] = calls.find(([u]) => u === "/cloud/save_instance");
        expect(params.vals.repos.map((r) => r.id)).toEqual([11, 13]);
    });

    test("with nothing ticked Apply is off", async () => {
        serve({ "/cloud/get_fit_to_installed": proposal() });
        await mountFit();
        await click("[data-line='11'] input");
        await animationFrame();
        expect(".ic-fit-apply").toHaveAttribute("disabled");
    });

    test("when every line is fitted it says so and offers no Apply", async () => {
        serve({
            "/cloud/get_fit_to_installed": proposal({
                lines: [{ ...LINES[2] }],
            }),
        });
        await mountFit();
        expect(".ic-fit-nothing").toHaveCount(1);
        expect(".ic-fit-apply").toHaveCount(0);
        expect(".ic-fit-closed").toHaveCount(0);
    });

    test("a list of a star alone is all modules now", async () => {
        serve({ "/cloud/get_fit_to_installed": proposal() });
        await mountFit([{ ...SAVED[0], addons: "*" }, SAVED[1], SAVED[2]]);
        expect("[data-line='11'] .ic-fit-now").toHaveText("All modules");
    });

    test("a reading that is not fresh is made first, then the proposal is asked again", async () => {
        const { calls } = serve({
            "/cloud/get_fit_to_installed": [
                proposal({ fresh: false, measured_at: "2026-12-03T02:00:00Z" }),
                proposal(),
            ],
            "/cloud/measure_instance_storage": { ok: true, job_id: 5 },
            "/cloud/get_instance_storage": { ok: true, measuring: null },
        });
        await mountFit();
        expect(calls.map(([u]) => u)).toEqual([
            "/cloud/get_fit_to_installed",
            "/cloud/measure_instance_storage",
            "/cloud/get_instance_storage",
            "/cloud/get_fit_to_installed",
        ]);
        expect("[data-line='11']").toHaveCount(1);
    });

    test("a reading that ends without a new one says the modules could not be read and proposes nothing", async () => {
        serve({
            "/cloud/get_fit_to_installed": proposal({ fresh: false, measured_at: "2026-12-03T02:00:00Z" }),
            "/cloud/measure_instance_storage": { ok: true, job_id: 5 },
            "/cloud/get_instance_storage": { ok: true, measuring: null },
        });
        await mountFit();
        expect(".ic-fit-error").toHaveText("The installed modules of this instance could not be read.");
        expect("[data-line='11']").toHaveCount(0);
        expect(".ic-fit-apply").toHaveCount(0);
    });

    test("with no reading of the modules it measures, and waits while it runs", async () => {
        const { calls } = serve({
            "/cloud/get_fit_to_installed": [proposal({ lines: null, measured_at: null }), proposal()],
            "/cloud/measure_instance_storage": { ok: true, job_id: 5 },
            "/cloud/get_instance_storage": [
                { ok: true, measuring: { job_id: 5, waiting: false } },
                { ok: true, measuring: null },
            ],
        });
        await mountFit();
        expect(".ic-fit-reading").toHaveText("Reading the installed modules…");
        await advanceTime(MEASURE_POLL_MS);
        await animationFrame();
        expect(count(calls, "/cloud/get_fit_to_installed")).toBe(2);
        expect("[data-line='11']").toHaveCount(1);
    });

    test("a stopped instance with no fresh reading says to start it and proposes nothing", async () => {
        const { calls } = serve({
            "/cloud/get_fit_to_installed": proposal({ fresh: false, measure_blocked: "stopped" }),
        });
        await mountFit();
        expect(".ic-fit-error").toHaveText("Start the instance to measure it.");
        expect(".ic-fit-apply").toHaveCount(0);
        expect(count(calls, "/cloud/measure_instance_storage")).toBe(0);
    });

    test("a new refusal stays in the dialog with its modules, and Read again measures anew", async () => {
        const { calls } = serve({
            "/cloud/get_fit_to_installed": [proposal(), proposal(), proposal({ measured_at: NEWER })],
            "/cloud/save_instance": REFUSAL_ANSWER(),
            "/cloud/measure_instance_storage": { ok: true, job_id: 6 },
            "/cloud/get_instance_storage": { ok: true, measuring: null },
        });
        const seen = await mountFit();
        await click(".ic-fit-apply");
        await animationFrame();
        expect(".ic-fit-refusal").toHaveText(/leave out modules installed/);
        expect(chips(".ic-fit-refusal")).toEqual(["web_responsive web", "sale_order_type sale-workflow"]);
        expect(seen.applied).toHaveLength(0);
        await click(".ic-fit-reread");
        await animationFrame();
        expect(count(calls, "/cloud/measure_instance_storage")).toBe(1);
        expect(".ic-fit-refusal").toHaveCount(0);
        expect("[data-line='11']").toHaveCount(1);
    });

    test("Read again after a refusal does not propose again from the same reading", async () => {
        serve({
            "/cloud/get_fit_to_installed": proposal(),
            "/cloud/save_instance": REFUSAL_ANSWER(),
            "/cloud/measure_instance_storage": { ok: true, job_id: 6 },
            "/cloud/get_instance_storage": { ok: true, measuring: null },
        });
        await mountFit();
        await click(".ic-fit-apply");
        await animationFrame();
        await click(".ic-fit-reread");
        await animationFrame();
        expect(".ic-fit-error").toHaveText("The installed modules of this instance could not be read.");
        expect(".ic-fit-apply").toHaveCount(0);
    });
});

/** @returns {object} the answer of a save the protection refuses */
function REFUSAL_ANSWER() {
    return { ok: false, error: REFUSAL.error, coverage: REFUSAL.coverage };
}

describe("The page of the instance", () => {
    beforeEach(() => allowTranslations());

    /**
     * The page's methods and getters over a bare state, without mounting it.
     *
     * @param {object} over what to replace in ``{props, env, state}``
     * @returns {object}
     */
    function page(over = {}) {
        const ctx = Object.create(InstanceDetail.prototype);
        ctx.props = { instance_id: 7, ...(over.props || {}) };
        ctx.env = { permissions: { can_edit_instance: true }, ...(over.env || {}) };
        ctx.state = {
            inst: { deployed: true, protect_installed_modules: true },
            form: { repos: [] },
            coverageRefusal: null,
            fitOpen: false,
            storageVersion: 0,
            syncModal: null,
            ...(over.state || {}),
        };
        return ctx;
    }

    test("Fit to installed is for a deployed instance and whoever can edit it", () => {
        expect(page().canFit).toBe(true);
        expect(page({ env: { permissions: { can_edit_instance: false } } }).canFit).toBe(false);
        expect(page({ state: { inst: { deployed: false, protect_installed_modules: true } } }).canFit).toBe(false);
        expect(page({ props: { instance_id: undefined } }).canFit).toBe(false);
    });

    test("with the protection of the installed modules off, Fit to installed is not offered", () => {
        const ctx = page({ state: { inst: { deployed: true, protect_installed_modules: false } } });
        expect(ctx.canFit).toBe(false);
        ctx.openFit();
        expect(ctx.state.fitOpen).toBe(false);
    });

    test("without permission openFit does nothing", () => {
        const ctx = page({ env: { permissions: { can_edit_instance: false } } });
        ctx.openFit();
        expect(ctx.state.fitOpen).toBe(false);
    });

    test("a refusal of Sync is kept with the way to try the same Sync again", async () => {
        patchWithCleanup(rpc, { _rpc: () => Promise.resolve(REFUSAL_ANSWER()) });
        const ctx = page({
            state: { syncModal: { diff: {}, actions: {
                pip: { push: {}, pull: {}, conflicts: {} },
                apt: { push: {}, pull: {}, conflicts: {} },
                repos: { push: {}, pull: {}, conflicts: {} },
            }, applying: false, error: null } },
        });
        await ctx.applySyncActions();
        expect(ctx.state.coverageRefusal.error).toBe(REFUSAL.error);
        expect(ctx.state.syncModal.applying).toBe(false);
        expect(ctx.state.syncModal.error).toBe(null);
        expect(typeof ctx._coverageRetry).toBe("function");
    });

    test("Save anyway tries the same Sync again with save_anyway, and the refusal keeps the offer", async () => {
        const sent = [];
        const answers = [{ ...REFUSAL_ANSWER(), can_save_anyway: true }, { ok: true }];
        patchWithCleanup(rpc, {
            _rpc: (url, params) => {
                sent.push([url, params]);
                return Promise.resolve(answers.shift());
            },
        });
        const ctx = page({
            state: { syncModal: { diff: {}, actions: {
                pip: { push: {}, pull: {}, conflicts: {} },
                apt: { push: {}, pull: {}, conflicts: {} },
                repos: { push: {}, pull: {}, conflicts: { "https://github.com/OCA/web": "project" } },
            }, applying: false, error: null } },
        });
        ctx.load = async () => {};
        await ctx.applySyncActions();
        expect(ctx.state.coverageRefusal.can_save_anyway).toBe(true);
        expect(sent[0][1].save_anyway).toBe(undefined);
        await ctx.saveCoverageAnyway();
        expect(sent[1][0]).toBe("/cloud/apply_sync");
        expect(sent[1][1].save_anyway).toBe(true);
        expect(sent[1][1].actions).toEqual(sent[0][1].actions);
        expect(ctx.state.coverageRefusal).toBe(null);
    });

    /**
     * Mount the refusal's dialog over the real page *ctx*, as the page's
     * template wires it (``onSaveAnyway`` is the page's own method).
     *
     * @param {object} ctx the page
     */
    async function mountOverPage(ctx) {
        await mountWithCleanup(CoverageRefusalDialog, {
            props: {
                instanceId: 7,
                refusal: ctx.state.coverageRefusal,
                onRetry: () => ctx.retryCoverageSave(),
                onSaveAnyway: () => ctx.saveCoverageAnyway(),
                onClose: () => ctx.closeCoverageRefusal(),
            },
            noMainContainer: true,
        });
        await animationFrame();
    }

    /**
     * Answer the panel's routes one by one from *answers*; other calls (the
     * mounted dialog's own store) get an empty answer. A turn that is an
     * ``Error`` rejects. Keeps every call of the panel in ``sent``.
     *
     * @param {Array<object|Error>} answers
     * @returns {Array<[string, object]>} the calls
     */
    function answerRoutes(answers) {
        const sent = [];
        patchWithCleanup(rpc, {
            _rpc: (url, params) => {
                if (!url.startsWith("/cloud/")) {
                    return Promise.resolve({});
                }
                sent.push([url, params]);
                const answer = answers.shift();
                return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
            },
        });
        return sent;
    }

    /** Click Save anyway and its second question's button. */
    async function confirmSaveAnyway() {
        await click(".ic-cov-anyway");
        await animationFrame();
        await click(".ic-cov-anyway-ok");
        await animationFrame();
    }

    test("a Save anyway of the lines that fails says so in the dialog, which stays open", async () => {
        const toasts = [];
        const sent = answerRoutes([
            { ...REFUSAL_ANSWER(), can_save_anyway: true },
            { ok: false, error: "Something refused it." },
        ]);
        const ctx = page({
            props: { instance_id: 7 },
            env: { toast: { error: (m) => toasts.push(m), success: () => {}, warning: () => {} } },
            state: {
                saving: false,
                form: { name: "web", repos: [] },
                selectedTags: [], pipDeps: "", aptDeps: "", langs: [],
            },
        });
        ctx.validator = { validate: () => ({ isValid: true, firstError: "" }) };
        await ctx.save();
        expect(ctx.state.coverageRefusal.can_save_anyway).toBe(true);
        await mountOverPage(ctx);
        await confirmSaveAnyway();
        expect(sent[1][0]).toBe("/cloud/save_instance");
        expect(sent[1][1].save_anyway).toBe(true);
        expect(".ic-cov-error").toHaveText("Failed to save instance.");
        expect(toasts).toEqual([]);
        expect(ctx.state.coverageRefusal).not.toBe(null);
        expect(ctx.state.saving).toBe(false);
    });

    test("a Save anyway of the lines whose call fails says so in the dialog, which stays open", async () => {
        answerRoutes([{ ...REFUSAL_ANSWER(), can_save_anyway: true }, new Error("offline")]);
        const ctx = page({
            props: { instance_id: 7 },
            env: { toast: { error: () => {}, success: () => {}, warning: () => {} } },
            state: {
                saving: false,
                form: { name: "web", repos: [] },
                selectedTags: [], pipDeps: "", aptDeps: "", langs: [],
            },
        });
        ctx.validator = { validate: () => ({ isValid: true, firstError: "" }) };
        await ctx.save();
        await mountOverPage(ctx);
        await confirmSaveAnyway();
        expect(".ic-cov-error").toHaveText("Failed to save instance.");
        expect(ctx.state.coverageRefusal).not.toBe(null);
    });

    test("a Save anyway of a Sync that fails says so in the dialog, which stays open", async () => {
        answerRoutes([
            { ...REFUSAL_ANSWER(), can_save_anyway: true },
            { ok: false, error: "An internal error occurred. Check server logs." },
        ]);
        const ctx = page({
            state: { syncModal: { diff: {}, actions: {
                pip: { push: {}, pull: {}, conflicts: {} },
                apt: { push: {}, pull: {}, conflicts: {} },
                repos: { push: {}, pull: {}, conflicts: { "https://github.com/OCA/web": "project" } },
            }, applying: false, error: null } },
        });
        ctx.load = async () => {};
        await ctx.applySyncActions();
        await mountOverPage(ctx);
        await confirmSaveAnyway();
        expect(".ic-cov-error").toHaveText("Failed to save instance.");
        expect(ctx.state.coverageRefusal).not.toBe(null);
        expect(ctx.state.syncModal.applying).toBe(false);
        expect(ctx.state.syncModal.error).toBe("An internal error occurred. Check server logs.");
    });

    test("a Save anyway that is saved closes the dialog without an error", async () => {
        answerRoutes([{ ...REFUSAL_ANSWER(), can_save_anyway: true }, { ok: true, config_dirty: true }]);
        const ctx = page({
            props: { instance_id: 7 },
            env: { toast: { error: () => {}, success: () => {}, warning: () => {} } },
            state: {
                saving: false,
                form: { name: "web", repos: [] },
                selectedTags: [], pipDeps: "", aptDeps: "", langs: [],
            },
        });
        ctx.validator = { validate: () => ({ isValid: true, firstError: "" }) };
        await ctx.save();
        await mountOverPage(ctx);
        await confirmSaveAnyway();
        expect(ctx.state.coverageRefusal).toBe(null);
        expect(ctx.state.inst.config_dirty).toBe(true);
    });

    test("what Fit saved enters the page as saved, and a removed line leaves it", () => {
        const form = { repos: [{ id: 11, addons: "", excludes: "" }, { id: 12, addons: "", excludes: "" }, { id: null, addons: "" }] };
        const ctx = page({ state: { form, inst: { deployed: true, config_dirty: false } } });
        ctx._savedForm = JSON.stringify({ repos: [{ id: 11, addons: "", excludes: "" }, { id: 12, addons: "", excludes: "" }] });
        ctx.state.fitOpen = true;
        ctx.onFitApplied({ repos: [{ id: 11, addons: "a,b", excludes: "" }], config_dirty: true });
        expect(ctx.state.form.repos).toEqual([{ id: 11, addons: "a,b", excludes: "" }, { id: null, addons: "" }]);
        expect(JSON.parse(ctx._savedForm).repos).toEqual([{ id: 11, addons: "a,b", excludes: "" }]);
        expect(ctx.state.inst.config_dirty).toBe(true);
        expect(ctx.state.fitOpen).toBe(false);
        expect(ctx.state.storageVersion).toBe(1);
    });
});
