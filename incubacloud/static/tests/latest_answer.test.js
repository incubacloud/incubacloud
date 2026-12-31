import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { Deferred, animationFrame } from "@odoo/hoot-mock";
import { allowTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { ORM } from "@web/core/orm_service";
import { rpc } from "@web/core/network/rpc";
import { AlertHistory } from "@incubacloud/components/alert_history/alert_history";
import { HostDetail } from "@incubacloud/components/host_detail/host_detail";
import { AuditMixin } from "@incubacloud/components/instance_detail/instance_detail_audit";
import { BackupsMixin } from "@incubacloud/components/instance_detail/instance_detail_backups";
import { InstanceStorageDetails } from "@incubacloud/components/instance_storage/instance_storage_details";
import { JobHistory } from "@incubacloud/components/job_history/job_history";

/**
 * The lists that ask the server again with each filter, tab or page show
 * the answer of the last request only: one that arrives after a newer one
 * is dropped, so the list always matches the filter marked.
 */

/**
 * Hold every call of *match* until the test answers it.
 *
 * @param {function(string, object): boolean} match tells the calls to hold
 * @returns {Array<{params: object, answer: function(object): void, fail: function(Error): void}>}
 *   the calls held, in the order asked
 */
function holdCalls(match) {
    const held = [];
    patchWithCleanup(rpc, {
        _rpc(url, params) {
            if (!match(url, params)) {
                return Promise.resolve({});
            }
            const deferred = new Deferred();
            held.push({
                url,
                params,
                answer: (value) => deferred.resolve(value),
                fail: (error) => deferred.reject(error),
            });
            return deferred;
        },
    });
    return held;
}

/**
 * The state of a list that keeps its audit log and backups in plain data.
 *
 * @returns {object}
 */
function listState() {
    return {
        auditLog: [], auditTotal: 0, auditActions: [], auditLogLoading: false, auditOffset: 0,
        auditFilter: { q: "", action: "", date_from: "", date_to: "" },
        backupsData: null, backupsLoading: false, backupsError: null, backupsOffset: 0,
    };
}

describe("The list shows the last request, not the last answer", () => {
    beforeEach(() => allowTranslations());

    test("Job History: the answer of the older filter arriving late is dropped", async () => {
        const held = holdCalls((url) => url.includes("load_history"));
        const history = Object.create(JobHistory.prototype);
        history.props = {};
        history.orm = new ORM();
        history.state = {
            loading: false, applied: {}, jobs: [], hosts: [], instances: [], users: [],
            filter: { states: [], job_category: "operational" },
        };
        const answer = (name) => ({ jobs: [{ id: 1, name }], hosts: [], instances: [], users: [] });
        history.loadHistory();
        history.loadHistory();
        held[1].answer(answer("newer"));
        await animationFrame();
        held[0].answer(answer("older"));
        await animationFrame();
        expect(history.state.jobs[0].name).toBe("newer");
        expect(history.state.loading).toBe(false);
    });

    test("Alert History: the page of the older filter arriving late is dropped", async () => {
        const held = holdCalls((url) => url === "/cloud/get_alert_history");
        const alerts = Object.create(AlertHistory.prototype);
        alerts.props = {};
        alerts.env = { refreshAlertCount() {} };
        alerts.state = {
            alerts: [], total: 0, offset: 0, loading: false, stateFilter: "active",
            levelFilter: "all", expanded: {}, focusedId: null,
        };
        const page = (id) => ({ alerts: [{ id }], total: 1 });
        alerts.setFilter("resolved");
        alerts.setFilter("dismissed");
        held[1].answer(page(3));
        await animationFrame();
        held[0].answer(page(2));
        await animationFrame();
        expect(alerts.state.alerts.map((a) => a.id)).toEqual([3]);
        expect(alerts.state.loading).toBe(false);
    });

    test("the audit log of an instance: the page of the older filter is dropped", async () => {
        const held = holdCalls((url) => url === "/cloud/get_audit_log");
        class Audit extends AuditMixin(Object) {}
        const list = Object.assign(new Audit(), {
            state: listState(), props: { instance_id: 4 }, pageSize: 10,
        });
        list._loadAuditLog();
        list._loadAuditLog();
        held[1].answer({ entries: [{ id: "newer" }], total: 1 });
        await animationFrame();
        held[0].answer({ entries: [{ id: "older" }], total: 1 });
        await animationFrame();
        expect(list.state.auditLog).toEqual([{ id: "newer" }]);
        expect(list.state.auditLogLoading).toBe(false);
    });

    test("the audit log of a host: the page of the older filter is dropped", async () => {
        const held = holdCalls((url) => url === "/cloud/get_audit_log");
        const host = { state: listState(), props: { host_id: 4 }, pageSize: 10 };
        HostDetail.prototype._loadAuditLog.call(host);
        HostDetail.prototype._loadAuditLog.call(host);
        held[1].answer({ entries: [{ id: "newer" }], total: 1 });
        await animationFrame();
        held[0].answer({ entries: [{ id: "older" }], total: 1 });
        await animationFrame();
        expect(host.state.auditLog).toEqual([{ id: "newer" }]);
        expect(host.state.auditLogLoading).toBe(false);
    });

    test("the backups of an instance: the page asked for first arriving last is dropped", async () => {
        const held = holdCalls((url) => url === "/cloud/list_backups");
        class Backups extends BackupsMixin(Object) {}
        const list = Object.assign(new Backups(), {
            state: listState(), props: { instance_id: 4 }, pageSize: 10,
        });
        list.backupsGoPage(10);
        list.backupsGoPage(20);
        held[1].answer({ ok: true, result: { page: "third" } });
        await animationFrame();
        held[0].answer({ ok: true, result: { page: "second" } });
        await animationFrame();
        expect(list.state.backupsData).toEqual({ page: "third" });
        expect(list.state.backupsLoading).toBe(false);
    });

    test("the storage of an instance: the window chosen first arriving last is dropped", async () => {
        const held = holdCalls((url) => url === "/cloud/get_instance_storage");
        const details = Object.create(InstanceStorageDetails.prototype);
        details.props = { instanceId: 7 };
        details.state = { loaded: false, error: "", data: null, window: "90d" };
        const reading = (window) => ({ ok: true, window, series: [], latest: null });
        details.setWindow("2y");
        details.setWindow("90d");
        held[1].answer(reading("90d"));
        await animationFrame();
        held[0].answer(reading("2y"));
        await animationFrame();
        expect(details.state.window).toBe("90d");
        expect(details.state.data.window).toBe("90d");
    });
});
