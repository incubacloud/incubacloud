import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { allowTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { user } from "@web/core/user";
import { InstanceDetail } from "@incubacloud/components/instance_detail/instance_detail";
import { ProjectDetail } from "@incubacloud/components/project_detail/project_detail";
import { CoreSettingsBlock } from "@incubacloud/components/settings/core_settings_block";
import { formatNumber } from "@incubacloud/components/metrics/formatters";

/**
 * The sizes and figures the panel writes for a person, in the decimal
 * separator of the person's language: Spanish reads 3,1 GB, English 3.1 GB.
 */
describe("number formats — the user's decimal separator", () => {
    beforeEach(() => allowTranslations());

    const spanish = () => patchWithCleanup(user, { get lang() { return "es-ES"; } });

    test("formatNumber can keep trailing zeros up to a minimum of decimals", () => {
        expect(formatNumber(3, 1, 1)).toBe("3.0");
        expect(formatNumber(3, 1)).toBe("3");
        spanish();
        expect(formatNumber(3, 1, 1)).toBe("3,0");
        expect(formatNumber(1.5, 2, 2)).toBe("1,50");
    });

    test("a minimum of decimals above the maximum is held to the maximum", () => {
        expect(formatNumber(3, 1, 3)).toBe("3.0");
        expect(formatNumber(1.234, 2, 5)).toBe("1.23");
        spanish();
        expect(formatNumber(3, 1, 3)).toBe("3,0");
    });

    test("a negative zero or a value that rounds to it has no minus sign", () => {
        expect(formatNumber(-0)).toBe("0");
        expect(formatNumber(-0.04, 1)).toBe("0");
        expect(formatNumber(-0, 1, 1)).toBe("0.0");
        expect(formatNumber(-1.5, 1)).toBe("-1.5");
        spanish();
        expect(formatNumber(-0)).toBe("0");
        expect(formatNumber(-0.04, 1)).toBe("0");
        expect(formatNumber(-1.5, 1)).toBe("-1,5");
    });

    test("a missing or non-finite figure is a dash", () => {
        for (const value of [null, undefined, "", NaN, Infinity, -Infinity, "abc"]) {
            expect(formatNumber(value, 1)).toBe("—");
        }
        expect(formatNumber(0, 1)).toBe("0");
        expect(formatNumber("2.5", 1)).toBe("2.5");
    });

    test("digits are grouped as the language does: English from four digits, Spanish from five", () => {
        expect(formatNumber(1024)).toBe("1,024");
        expect(formatNumber(10240)).toBe("10,240");
        spanish();
        expect(formatNumber(1024)).toBe("1024");
        expect(formatNumber(10240)).toBe("10.240");
    });

    test("the restore door's limit is written in GiB with the user's separator", () => {
        const comp = Object.create(InstanceDetail.prototype);
        comp.state = { restoreDialog: { limitBytes: 13.5 * 1024 ** 3 } };
        expect(String(comp.doorLimitText())).toInclude("of at most 13.5 GiB:");
        spanish();
        expect(String(comp.doorLimitText())).toInclude("of at most 13,5 GiB:");
    });

    test("a backup's size is written with the user's separator", () => {
        const comp = Object.create(InstanceDetail.prototype);
        expect(comp.formatSize(1536)).toBe("1.5 KB");
        expect(comp.formatSize(512)).toBe("512 B");
        spanish();
        expect(comp.formatSize(1536)).toBe("1,5 KB");
    });

    test("a mail's size is written with the user's separator", () => {
        const comp = Object.create(InstanceDetail.prototype);
        const size = 2.5 * 1024 * 1024;
        expect(comp.formatMailSize(size)).toBe("2.5 MB");
        expect(comp.formatMailSize(2048)).toBe("2 KB");
        spanish();
        expect(comp.formatMailSize(size)).toBe("2,5 MB");
    });

    test("the host picker says the free CPU and GB with the user's separator", () => {
        const host = { id: 1, name: "srv-01", available_cpus: 1.5, available_ram_gb: 3.25 };
        const instance = Object.create(InstanceDetail.prototype);
        instance.state = { hosts: [host] };
        const project = Object.create(ProjectDetail.prototype);
        project.state = { reviveModal: { hosts: [host] } };
        expect(instance.hostOptions[0].label).toBe("srv-01 (1.5 CPU / 3.25 GB free)");
        expect(project.reviveHostOptions[0].label).toBe("srv-01 (1.5 CPU / 3.25 GB free)");
        spanish();
        expect(instance.hostOptions[0].label).toBe("srv-01 (1,5 CPU / 3,25 GB free)");
        expect(project.reviveHostOptions[0].label).toBe("srv-01 (1,5 CPU / 3,25 GB free)");
    });

    test("the central's sizing summary says its disk and memory with the user's separator", () => {
        const comp = Object.create(CoreSettingsBlock.prototype);
        comp.state = {
            centralSizing: { measured: true, fits: true, disk_free_gb: 20.5, ram_total_gb: 3.8, cpu_cores: 4 },
        };
        expect(String(comp.centralSizingSummary))
            .toBe("It fits: 20.5 GB of disk free, 3.8 GB of memory, 4 cores.");
        spanish();
        expect(String(comp.centralSizingSummary))
            .toBe("It fits: 20,5 GB of disk free, 3,8 GB of memory, 4 cores.");
    });
});
