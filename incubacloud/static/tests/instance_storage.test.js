import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { click, edit, select } from "@odoo/hoot-dom";
import { advanceTime, animationFrame } from "@odoo/hoot-mock";
import {
    allowTranslations,
    mountWithCleanup,
    patchWithCleanup,
    preloadBundle,
} from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import { user } from "@web/core/user";
import {
    InstanceStorageCard,
    MEASURE_POLL_CAP_MS,
    MEASURE_POLL_MS,
} from "@incubacloud/components/instance_storage/instance_storage";
import {
    chartSeries,
    missingModulesText,
} from "@incubacloud/components/instance_storage/storage_format";
import { InstanceStorageDetails } from "@incubacloud/components/instance_storage/instance_storage_details";

/**
 * The Storage card of an instance's Overview and its details panel
 * (R-DBSIZE, block B): what the routes answer, drawn; the reading that
 * runs, followed until it ends; and who may ask for one.
 */

const GIB = 1024 ** 3;
const MIB = 1024 ** 2;
const READ_AT = "2026-12-04T12:00:00Z";

/**
 * The route's answer, with *over* laid on a reading from 3 hours ago.
 *
 * @param {object} [over] fields of the answer to replace
 * @returns {object}
 */
function storage(over = {}) {
    const series = [];
    for (let day = 3; day >= 0; day--) {
        const at = new Date(Date.parse(READ_AT) - day * 86400000 - 3 * 3600000).toISOString();
        series.push({
            measured_at: at,
            db_bytes: 1.5 * GIB - day * 10 * MIB,
            filestore_bytes: 3 * GIB,
        });
    }
    return {
        ok: true,
        read_at: READ_AT,
        window: "90d",
        can_measure: true,
        measure_blocked: null,
        measuring: null,
        stale: false,
        latest: {
            measured_at: "2026-12-04T09:00:00Z",
            db_bytes: 1.5 * GIB,
            db_delta_30d: 120 * MIB,
            filestore_bytes: 3 * GIB,
            filestore_timed_out: false,
            filestore_delta_30d: -50 * MIB,
            missing_modules: null,
            uncovered_modules: null,
        },
        series,
        ...over,
    };
}

/**
 * Answer the storage routes from *state* and keep every call.
 *
 * @param {object} state ``{get: answer or function, measure: answer}``
 * @returns {{calls: Array<[string, object]>}}
 */
function serve(state) {
    const calls = [];
    patchWithCleanup(rpc, {
        _rpc(url, params) {
            if (url.startsWith("/cloud/")) {
                calls.push([url, params]);
            }
            const answer = state[url === "/cloud/get_instance_storage" ? "get" : "measure"];
            return Promise.resolve(typeof answer === "function" ? answer(params) : answer);
        },
    });
    return { calls };
}

/** @returns {number} how many times the readings were asked for */
function reads(calls) {
    return calls.filter(([url]) => url === "/cloud/get_instance_storage").length;
}

/**
 * Mount the card for instance 7.
 *
 * @param {object} [props]
 * @returns {Promise<{opened: number}>}
 */
async function mountCard(props = {}) {
    const seen = { opened: 0 };
    await mountWithCleanup(InstanceStorageCard, {
        props: { instanceId: 7, onDetails: () => { seen.opened += 1; }, ...props },
        noMainContainer: true,
    });
    await animationFrame();
    return seen;
}

describe("The chart of the readings", () => {
    beforeEach(() => allowTranslations());

    test("the total leaves out a reading with no filestore size, which would drop the line", () => {
        const series = storage().series;
        series[3].filestore_bytes = null;
        const [line] = chartSeries(series, true);
        expect(line.points).toHaveLength(3);
        expect(line.points[0][1]).toBe(series[0].db_bytes + series[0].filestore_bytes);
    });

    test("with no filestore size at all the total is the database's", () => {
        const series = storage().series.map((r) => ({ ...r, filestore_bytes: null }));
        const [line] = chartSeries(series, true);
        expect(line.points).toHaveLength(4);
        expect(line.points[0][1]).toBe(series[0].db_bytes);
    });

    test("the details draw a line for each, named", () => {
        const lines = chartSeries(storage().series, false);
        expect(lines.map((l) => l.label)).toEqual(["Database", "Filestore"]);
    });
});

describe("The Storage card", () => {
    preloadBundle("web.chartjs_lib");
    beforeEach(() => allowTranslations());

    test("with no reading it says the first one comes within a day", async () => {
        serve({ get: storage({ latest: null, series: [] }) });
        await mountCard();
        expect(".ic-st-empty").toHaveText("No measurement yet. The first one runs within a day.");
        expect(".ic-st-open").toHaveCount(0);
        expect("canvas").toHaveCount(0);
        expect(".ic-st-measure").toHaveText("Measure now");
    });

    test("with a reading it gives both sizes, their change in 30 days and the chart", async () => {
        serve({ get: storage() });
        await mountCard();
        expect(".rl-ovtitle").toHaveText("Storage");
        expect(".ic-st-db .ic-st-size").toHaveText("1.5 GiB");
        expect(".ic-st-db .ic-st-delta").toHaveText("+120 MiB in 30 days");
        expect(".ic-st-fs .ic-st-size").toHaveText("3 GiB");
        expect(".ic-st-fs .ic-st-delta").toHaveText("-50 MiB in 30 days");
        expect(".ic-st-chart canvas").toHaveCount(1);
        expect(".ic-st-when").toHaveText("Measured 3h ago");
        expect(".ic-st-stale").toHaveCount(0);
        expect(".ic-st-open").toHaveText("Details");
    });

    test("the sizes use the reader's decimal separator", async () => {
        patchWithCleanup(user, { get lang() { return "es-ES"; } });
        serve({ get: storage() });
        await mountCard();
        expect(".ic-st-db .ic-st-size").toHaveText("1,5 GiB");
        expect(".ic-st-db .ic-st-delta").toHaveText("+120 MiB in 30 days");
    });

    test("one reading draws no chart, and no change is written without a comparison", async () => {
        const one = storage();
        one.series = one.series.slice(-1);
        one.latest.db_delta_30d = null;
        serve({ get: one });
        await mountCard();
        expect("canvas").toHaveCount(0);
        expect(".ic-st-db .ic-st-delta").toHaveCount(0);
    });

    test("a filestore that took too long says so and shows a dash", async () => {
        const answer = storage();
        Object.assign(answer.latest, {
            filestore_bytes: null, filestore_timed_out: true, filestore_delta_30d: null,
        });
        serve({ get: answer });
        await mountCard();
        expect(".ic-st-fs .ic-st-size").toHaveText("—");
        expect(".ic-st-timeout").toHaveText("The filestore took too long to measure.");
    });

    test("an old reading of a running instance says since when", async () => {
        const answer = storage({ stale: true });
        answer.latest.measured_at = "2026-11-28T09:00:00Z";
        serve({ get: answer });
        await mountCard();
        expect(".ic-st-stale").toHaveText("No measurement since Nov 28, 2026.");
    });

    test("an instance that is not running says to start it and offers no button", async () => {
        serve({ get: storage({ measure_blocked: "stopped" }) });
        await mountCard();
        expect(".ic-st-blocked").toHaveText("Start the instance to measure it.");
        expect(".ic-st-measure").toHaveCount(0);
    });

    test("an instance not deployed says there is nothing to measure yet", async () => {
        serve({ get: storage({ measure_blocked: "not_deployed", latest: null, series: [] }) });
        await mountCard();
        expect(".ic-st-blocked").toHaveText("This instance is not deployed, so there is nothing to measure yet.");
        expect(".ic-st-measure").toHaveCount(0);
    });

    test("whoever cannot measure sees no button and no reason to start it", async () => {
        serve({ get: storage({ can_measure: false, measure_blocked: "stopped" }) });
        await mountCard();
        expect(".ic-st-measure").toHaveCount(0);
        expect(".ic-st-blocked").toHaveCount(0);
        expect(".ic-st-open").toHaveCount(1);
    });

    test("installed modules no repository serves are a warning with their names and Fit", async () => {
        const answer = storage();
        answer.latest.uncovered_modules = ["sale_foo", "<b>x</b>"];
        serve({ get: answer });
        let fitted = 0;
        await mountCard({ onFit: () => { fitted += 1; } });
        expect(".ic-st-uncovered span").toHaveText(
            "2 installed modules are not in the repositories: sale_foo, <b>x</b>. The next rebuild would fail."
        );
        expect(".ic-st-uncovered b").toHaveCount(0);
        expect(".ic-st-missing").toHaveCount(0);
        await click(".ic-st-uncovered .ic-st-fit");
        expect(fitted).toBe(1);
    });

    test("a long list of modules no repository serves names five and an ellipsis", async () => {
        const answer = storage();
        answer.latest.uncovered_modules = ["a", "b", "c", "d", "e", "f", "g"];
        serve({ get: answer });
        await mountCard();
        expect(".ic-st-uncovered").toHaveText(/^7 installed modules are not in the repositories: a, b, c, d, e, …\./);
        expect(".ic-st-fit").toHaveCount(0);
    });

    test("installed modules with no code in the instance are a warning of their own, with no Fit", async () => {
        const answer = storage();
        answer.latest.missing_modules = ["gone", "<b>x</b>"];
        serve({ get: answer });
        await mountCard({ onFit: () => {} });
        expect(".ic-st-missing").toHaveText(
            "2 installed modules have no code in this instance: gone, <b>x</b>. Add their repository, or uninstall them in Odoo."
        );
        expect(".ic-st-missing b").toHaveCount(0);
        expect(".ic-st-missing .ic-st-fit").toHaveCount(0);
        expect(".ic-st-uncovered").toHaveCount(0);
    });

    test("both warnings show when both lists hold modules", async () => {
        const answer = storage();
        answer.latest.missing_modules = ["gone"];
        answer.latest.uncovered_modules = ["sale_foo"];
        serve({ get: answer });
        await mountCard({ onFit: () => {} });
        expect(".ic-st-uncovered").toHaveCount(1);
        expect(".ic-st-missing").toHaveCount(1);
        expect(".ic-st-fit").toHaveCount(1);
    });

    test("modules not read, null, change nothing", async () => {
        serve({ get: storage() });
        await mountCard();
        expect(".ic-st-missing").toHaveCount(0);
        expect(".ic-st-uncovered").toHaveCount(0);
    });

    test("a reading that waits for a job says so, and the card follows it until it ends", async () => {
        const answers = [
            storage({ measuring: { job_id: 5, waiting: true } }),
            storage({ measuring: { job_id: 5, waiting: false } }),
            storage(),
        ];
        const { calls } = serve({ get: () => answers.length > 1 ? answers.shift() : answers[0] });
        await mountCard();
        expect(".ic-st-measuring").toHaveText("Waiting for the running job to finish");
        expect(".ic-st-measure").toHaveCount(0);
        await advanceTime(MEASURE_POLL_MS);
        await animationFrame();
        expect(".ic-st-measuring").toHaveText("Measuring…");
        await advanceTime(MEASURE_POLL_MS);
        await animationFrame();
        expect(".ic-st-measuring").toHaveCount(0);
        expect(".ic-st-measure").toHaveCount(1);
        expect(reads(calls)).toBe(3);
        await advanceTime(MEASURE_POLL_MS * 5);
        expect(reads(calls)).toBe(3);
    });

    test("the card stops asking about a reading that never ends", async () => {
        const { calls } = serve({ get: storage({ measuring: { job_id: 5, waiting: false } }) });
        await mountCard();
        for (let waited = 0; waited < MEASURE_POLL_CAP_MS + MEASURE_POLL_MS * 10; waited += MEASURE_POLL_MS) {
            await advanceTime(MEASURE_POLL_MS);
            await Promise.resolve();
        }
        const total = reads(calls);
        expect(total).toBe(MEASURE_POLL_CAP_MS / MEASURE_POLL_MS + 1);
        await advanceTime(MEASURE_POLL_MS * 10);
        expect(reads(calls)).toBe(total);
    });

    test("Measure now asks for a reading and follows it", async () => {
        const answers = [storage(), storage({ measuring: { job_id: 9, waiting: false } }), storage()];
        const { calls } = serve({
            get: () => answers.length > 1 ? answers.shift() : answers[0],
            measure: { ok: true, job_id: 9, state: "queued" },
        });
        await mountCard();
        await click(".ic-st-measure");
        await animationFrame();
        expect(calls.filter(([url]) => url === "/cloud/measure_instance_storage")).toEqual([
            ["/cloud/measure_instance_storage", { instance_id: 7 }],
        ]);
        expect(".ic-st-measuring").toHaveText("Measuring…");
        await advanceTime(MEASURE_POLL_MS);
        await animationFrame();
        expect(".ic-st-measure").toHaveCount(1);
    });

    test("a refusal of the route is written in the card", async () => {
        serve({
            get: storage(),
            measure: { ok: false, error: "Start the instance to measure it." },
        });
        await mountCard();
        await click(".ic-st-measure");
        await animationFrame();
        expect(".ic-st-error").toHaveText("Start the instance to measure it.");
    });

    test("an instance the caller cannot see answers with the route's error", async () => {
        serve({ get: { ok: false, error: "Instance not found" } });
        await mountCard();
        expect(".ic-st-error").toHaveText("Instance not found");
    });

    test("Details asks the page to open the panel", async () => {
        serve({ get: storage() });
        const seen = await mountCard();
        await click(".ic-st-open");
        expect(seen.opened).toBe(1);
    });
});

/**
 * The route's answer with the tables and modules.
 *
 * @param {object} [over]
 * @returns {object}
 */
function detailed(over = {}) {
    const answer = storage(over);
    answer.latest = {
        ...answer.latest,
        tables: [
            { name: "mail_message", bytes: 800 * MIB, index_bytes: 90 * MIB, rows: 1200345, delta_30d: 30 * MIB },
            { name: "<i>odd</i>", bytes: 10 * MIB, index_bytes: 1 * MIB, rows: null, delta_30d: null },
        ],
        modules: [
            { name: "base", state: "installed", auto_install: false, origin: "odoo", depends: [] },
            { name: "web", state: "installed", auto_install: true, origin: "odoo", depends: ["base"] },
            { name: "sale_foo", state: "installed", auto_install: false, origin: "custom", depends: ["base"] },
            { name: "gone", state: "installed", auto_install: false, origin: "missing", depends: [] },
        ],
        ...(over.latest || {}),
    };
    return answer;
}

describe("The details of the storage", () => {
    preloadBundle("web.chartjs_lib");
    beforeEach(() => allowTranslations());

    /** Mount the panel's body for instance 7. */
    async function mountDetails() {
        await mountWithCleanup(InstanceStorageDetails, {
            props: { instanceId: 7 },
            noMainContainer: true,
        });
        await animationFrame();
    }

    test("asks with the details, for 90 days, and draws both lines", async () => {
        const { calls } = serve({ get: detailed() });
        await mountDetails();
        expect(calls[0]).toEqual(["/cloud/get_instance_storage", { instance_id: 7, window: "90d", details: true }]);
        expect(".ic-st-chart canvas").toHaveCount(1);
        expect("[data-window=\"90d\"]").toHaveClass("active");
    });

    test("the selector asks again for two years", async () => {
        const { calls } = serve({ get: detailed() });
        await mountDetails();
        await click("[data-window=\"2y\"]");
        await animationFrame();
        expect(calls.at(-1)).toEqual(["/cloud/get_instance_storage", { instance_id: 7, window: "2y", details: true }]);
        expect("[data-window=\"2y\"]").toHaveClass("active");
    });

    test("lists the largest tables with their indexes, rows and change, escaped", async () => {
        serve({ get: detailed() });
        await mountDetails();
        expect(".ic-st-table").toHaveCount(2);
        expect(".ic-st-table:first-child .ic-st-tname").toHaveText("mail_message");
        expect(".ic-st-table:first-child .ic-st-tsize").toHaveText("800 MiB");
        expect(".ic-st-table:first-child .ic-st-tidx").toHaveText("90 MiB indexes");
        expect(".ic-st-table:first-child .ic-st-trows").toHaveText("1,200,345 rows");
        expect(".ic-st-table:first-child .ic-st-tdelta").toHaveText("+30 MiB in 30 days");
        expect(".ic-st-table:last-child .ic-st-tname").toHaveText("<i>odd</i>");
        expect(".ic-st-table:last-child .ic-st-trows").toHaveText("rows unknown");
        expect(".ic-st-table i").toHaveCount(0);
    });

    test("lists the modules with their origin and the mark of those that install on their own", async () => {
        serve({ get: detailed() });
        await mountDetails();
        expect(".ic-st-module").toHaveCount(4);
        expect(".ic-st-module:nth-child(2) .ic-st-mauto").toHaveText("installs on its own");
        expect(".ic-st-module:nth-child(1) .ic-st-mauto").toHaveCount(0);
        expect(".ic-st-module:nth-child(3) .ic-st-morigin").toHaveText("custom");
        expect(".ic-st-module:nth-child(4) .ic-st-morigin").toHaveClass("ic-st-bad");
    });

    test("filters the modules by repository and by what is typed", async () => {
        serve({ get: detailed() });
        await mountDetails();
        await select("custom", { target: ".ic-st-origin" });
        await animationFrame();
        expect(".ic-st-module").toHaveCount(1);
        expect(".ic-st-mname").toHaveText("sale_foo");
        await select("", { target: ".ic-st-origin" });
        await click(".ic-st-search");
        await edit("WEB");
        await animationFrame();
        expect(".ic-st-module").toHaveCount(1);
        expect(".ic-st-mname").toHaveText("web");
    });

    test("modules not read yet are said, not listed", async () => {
        const answer = detailed();
        answer.latest.modules = null;
        serve({ get: answer });
        await mountDetails();
        expect(".ic-st-module").toHaveCount(0);
        expect(".ic-st-details .ic-st-note").toHaveText("The installed modules have not been read yet.");
    });

    test("repeats both warnings of the modules above the blocks", async () => {
        const answer = detailed();
        answer.latest.missing_modules = ["gone"];
        answer.latest.uncovered_modules = ["sale_foo"];
        serve({ get: answer });
        await mountDetails();
        expect(".ic-st-uncovered").toHaveText(
            "1 installed modules are not in the repositories: sale_foo. The next rebuild would fail."
        );
        expect(".ic-st-missing").toHaveText(
            "1 installed modules have no code in this instance: gone. Add their repository, or uninstall them in Odoo."
        );
    });

    test("with no reading it says so", async () => {
        serve({ get: storage({ latest: null, series: [] }) });
        await mountDetails();
        expect(".ic-st-empty").toHaveText("No measurement yet. The first one runs within a day.");
    });
});

describe("Modules with no code in a subfolder", () => {
    beforeEach(() => allowTranslations());

    test("the warning says where they are and what brings them", () => {
        const hints = [{ name: "fil_x", alias: "filalagulla", path: "addons_external" }];
        expect(missingModulesText(["fil_x", "gone"], hints)).toBe(
            "2 installed modules have no code in this instance: fil_x, gone. Add their repository, or uninstall them in Odoo. " +
            "Some are in subfolders of a repository: fil_x (filalagulla/addons_external). Add the subfolder to that repository and rebuild."
        );
        expect(missingModulesText(["gone"], [])).toBe(
            "1 installed modules have no code in this instance: gone. Add their repository, or uninstall them in Odoo."
        );
    });
});
