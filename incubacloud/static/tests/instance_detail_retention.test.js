import {beforeEach, describe, expect, test} from "@odoo/hoot";
import {allowTranslations} from "@web/../tests/web_test_helpers";
import {getTemplate} from "@web/core/templates";
import {FIELD_TABS, InstanceDetail} from "@incubacloud/components/instance_detail/instance_detail";
import {
    formatRetention,
    parseRetention,
    RetentionInput,
    retentionText,
} from "@incubacloud/components/retention_input/retention_input";

/**
 * The retention of an instance's backups: the number and unit that store
 * it as duplicity reads it, and the Backups tab's «Retention» line.
 */

describe("RetentionInput — number and unit", () => {
    beforeEach(() => allowTranslations());

    test("reads a stored retention as its number and unit", () => {
        expect(parseRetention("3M")).toEqual({count: "3", unit: "M"});
        expect(parseRetention(" 14D ")).toEqual({count: "14", unit: "D"});
        expect(parseRetention("")).toEqual({count: "", unit: "M"});
        expect(parseRetention("0W")).toEqual({count: "", unit: "M"});
    });

    test("stores the number as typed, so a wrong one is refused, not hidden", () => {
        expect(formatRetention("2", "W")).toBe("2W");
        expect(formatRetention(" 12 ", "M")).toBe("12M");
        expect(formatRetention("", "Y")).toBe("Y");
        expect(formatRetention("0", "D")).toBe("0D");
    });

    test("says a retention in words", () => {
        expect(retentionText("1D")).toBe("1 day");
        expect(retentionText("14D")).toBe("14 days");
        expect(retentionText("1W")).toBe("1 week");
        expect(retentionText("3M")).toBe("3 months");
        expect(retentionText("2Y")).toBe("2 years");
        expect(retentionText("odd")).toBe("odd");
    });

    test("a number or a unit changed keeps the other", () => {
        const input = Object.create(RetentionInput.prototype);
        input.props = {value: "3M", onChange: (value) => expect.step(value)};
        input.onCount({target: {value: "6"}});
        input.onUnit("W");
        input.props = {value: "0M", onChange: (value) => expect.step(value)};
        input.onUnit("Y");
        expect.verifySteps(["6M", "3W", "0Y"]);
    });
});

describe("InstanceDetail — the Backups tab's retention", () => {
    beforeEach(() => allowTranslations());

    /**
     * A saved instance's page with one destination.
     *
     * @param {object} [inst] what ``/cloud/get_instance`` says, over defaults
     * @param {object} [destination] the destination as the list gives it
     * @param {object} [extra] state over the defaults
     * @returns {InstanceDetail}
     */
    function page(inst = {}, destination = {}, extra = {}) {
        const comp = Object.create(InstanceDetail.prototype);
        comp.props = {instance_id: 9, project_id: 1};
        comp.env = {permissions: {can_manage_backups: true}};
        comp.state = {
            inst: {
                effective_backup_backend_id: 4,
                inherited_backup_backend_id: 4,
                effective_backup_retention: "3M",
                effective_retention_owner: "cron",
                imposed_backup_retention: "",
                ...inst,
            },
            backupBackends: [
                {id: 4, name: "r2", backup_retention: "3M", retention_owner: "cron", ...destination},
            ],
            form: {backup_backend_id: null, backup_retention: ""},
            retentionEditing: false,
            ...extra,
        };
        comp.validator = {touch: () => {}, fieldError: () => null};
        return comp;
    }

    test("the destination's period, with Change for whoever chooses where backups go", () => {
        expect(page().backupRetention).toEqual({
            mode: "destination", value: "3M", destinationValue: "3M", editable: true,
        });
    });

    test("its own period over the destination's", () => {
        const comp = page();
        comp.state.form.backup_retention = "2W";
        expect(comp.backupRetention.mode).toBe("own");
        expect(comp.backupRetention.value).toBe("2W");
    });

    test("only informs below Developer, with the bucket's rule, with nobody and under a plan", () => {
        const below = page();
        below.env = {permissions: {}};
        expect(below.backupRetention.editable).toBe(false);
        expect(page({}, {retention_owner: "lifecycle"}).backupRetention).toEqual({
            mode: "lifecycle", value: "", destinationValue: "3M", editable: false,
        });
        expect(page({}, {retention_owner: "none"}).backupRetention.mode).toBe("none");
        const plan = page({imposed_backup_retention: "7D"});
        plan.state.form.backup_retention = "1Y";
        expect(plan.backupRetention).toEqual({
            mode: "plan", value: "7D", destinationValue: "3M", editable: false,
        });
    });

    test("follows the destination chosen in the form, before it is saved", () => {
        const comp = page();
        comp.state.backupBackends.push(
            {id: 6, name: "nas", backup_retention: "1Y", retention_owner: "lifecycle"},
        );
        comp.state.form.backup_backend_id = 6;
        expect(comp.backupRetention.mode).toBe("lifecycle");
    });

    test("reads the saved destination from the instance when the list does not say it", () => {
        const comp = page({effective_backup_retention: "1M"});
        comp.state.backupBackends = [];
        expect(comp.backupRetention.value).toBe("1M");
    });

    test("none without a destination, and none on the new-instance page", () => {
        expect(page({inherited_backup_backend_id: null}).backupRetention).toBe(null);
        const create = page();
        create.props = {project_id: 1};
        expect(create.backupRetention).toBe(null);
    });

    test("Change chooses between the destination's and a period of its own", () => {
        const comp = page();
        comp.toggleRetentionEdit();
        expect(comp.state.retentionEditing).toBe(true);
        comp.useOwnRetention();
        expect(comp.state.form.backup_retention).toBe("3M");
        comp.onOwnRetention("2W");
        comp.useOwnRetention();
        expect(comp.state.form.backup_retention).toBe("2W");
        comp.useDestinationRetention();
        expect(comp.state.form.backup_retention).toBe("");
    });

    test("the save bar counts it on the Backups tab", () => {
        expect(FIELD_TABS.backup_retention).toBe("backups");
    });

    test("the line sits under the destination, in the Backups tab", () => {
        const section = getTemplate("incubacloud.InstanceDetail.tabBody").querySelector(
            "section[aria-labelledby='idet-g-destination']",
        );
        expect(section.querySelector("#idet-retention")).not.toBe(null);
        expect(section.querySelector("RetentionInput")).not.toBe(null);
    });
});
