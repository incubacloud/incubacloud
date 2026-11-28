import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { click } from "@odoo/hoot-dom";
import {
    allowTranslations,
    mountWithCleanup,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import { user } from "@web/core/user";
import { getTemplate } from "@web/core/templates";
import { relayIcon } from "@incubacloud/utils/icons";
import { HostDegradedBand } from "@incubacloud/components/host_degraded_band/host_degraded_band";
import { HostDetail } from "@incubacloud/components/host_detail/host_detail";

/**
 * Why a host is degraded (18-nov-2026): under the host page's header, an
 * amber band with one line per cause of its open alerts, what is wrong
 * and what to do, and the action beside it: Docker Prune for a disk
 * short of room, Prepare server for missing tools. No cause, no band.
 */
describe("HostDegradedBand — what it paints", () => {
    beforeEach(() => allowTranslations());

    const LOW_DISK = {
        cause: "low_disk", free_gb: 3.1, needed_gb: 10, used_pct: 96, by_usage: false,
    };
    const NEARLY_FULL = {
        cause: "low_disk", free_gb: 45, needed_gb: 10, used_pct: 92, by_usage: true,
    };
    const TOOLS = { cause: "missing_tools", tools: ["docker", "copier"] };

    /**
     * Mount the band with these props; the calls of its buttons are kept.
     *
     * @param {object} props the band's props but its callbacks
     * @returns {Promise<{prune: number, prepare: number}>} the calls
     */
    async function mountBand(props) {
        const calls = { prune: 0, prepare: 0 };
        await mountWithCleanup(HostDegradedBand, {
            env: { icon: relayIcon },
            noMainContainer: true,
            props: {
                canAct: true,
                ...props,
                onPrune: () => { calls.prune += 1; },
                onPrepare: () => { calls.prepare += 1; },
            },
        });
        return calls;
    }

    test("no cause, no band", async () => {
        await mountBand({ causes: [] });
        expect(".ic-degraded-band").toHaveCount(0);
    });

    test("a low disk says the GB free and needed, what to do, and offers Docker Prune", async () => {
        const calls = await mountBand({ causes: [LOW_DISK] });
        expect(".ic-degraded-band.rl-sevban.warning").toHaveCount(1);
        expect(".ic-db-line").toHaveCount(1);
        expect(".ic-db-low_disk .ic-db-text").toHaveText(
            "Low disk: 3.1 GB free (10 GB needed). Free space (Docker's build cache, unused images) or grow the disk."
        );
        expect(".ic-db-low_disk .ic-db-prune").toHaveText("Docker Prune");
        expect(".ic-db-prepare").toHaveCount(0);
        await click(".ic-db-prune");
        expect(calls.prune).toBe(1);
    });

    test("the GB are written with the reader's decimal separator", async () => {
        patchWithCleanup(user, { get lang() { return "es-ES"; } });
        await mountBand({ causes: [LOW_DISK] });
        expect(".ic-db-low_disk strong").toHaveText("Low disk: 3,1 GB free (10 GB needed).");
    });

    test("a nearly full disk writes its free GB with the reader's separator too", async () => {
        patchWithCleanup(user, { get lang() { return "es-ES"; } });
        await mountBand({ causes: [{ ...NEARLY_FULL, free_gb: 12345.5 }] });
        expect(".ic-db-low_disk strong").toHaveText("Low disk: 92% full (12.345,5 GB free).");
    });

    test("a disk the readings find nearly full says how full", async () => {
        await mountBand({ causes: [NEARLY_FULL] });
        expect(".ic-db-low_disk strong").toHaveText("Low disk: 92% full (45 GB free).");
    });

    test("missing tools are named, with Prepare server", async () => {
        const calls = await mountBand({ causes: [TOOLS] });
        expect(".ic-db-missing_tools .ic-db-text").toHaveText(
            "Missing tools: docker, copier. Prepare server installs them."
        );
        expect(".ic-db-prune").toHaveCount(0);
        await click(".ic-db-missing_tools .ic-db-prepare");
        expect(calls.prepare).toBe(1);
    });

    test("both causes, one line each, disk first", async () => {
        await mountBand({ causes: [LOW_DISK, TOOLS] });
        expect(".ic-db-line").toHaveCount(2);
        expect(".ic-db-line:first-child").toHaveClass("ic-db-low_disk");
        expect(".ic-db-line:last-child").toHaveClass("ic-db-missing_tools");
        expect(".ic-degraded-band").toHaveCount(1);
    });

    test("a reader who does not manage hosts gets the reasons without the buttons", async () => {
        await mountBand({ causes: [LOW_DISK, TOOLS], canAct: false });
        expect(".ic-db-line").toHaveCount(2);
        expect(".ic-degraded-band button").toHaveCount(0);
    });

    test("Docker Prune waits while the server is being prepared, and says why", async () => {
        await mountBand({ causes: [LOW_DISK], preparing: true });
        expect(".ic-db-prune").toHaveAttribute("disabled");
        expect(".ic-db-prune").toHaveAttribute(
            "title", "The server is being prepared: prune it once that finishes."
        );
    });

    test("Docker Prune is not pressed twice while it is being queued", async () => {
        await mountBand({ causes: [LOW_DISK], pruneBusy: true });
        expect(".ic-db-prune").toHaveAttribute("disabled");
        expect(".ic-db-prune .fa-spinner").toHaveCount(1);
    });

    test("a cause the page does not know is left out", async () => {
        await mountBand({ causes: [{ cause: "other" }] });
        expect(".ic-degraded-band").toHaveCount(0);
    });
});

describe("HostDetail — the degraded band", () => {
    beforeEach(() => allowTranslations());

    test("sits under the header, before the tabs, fed by the host's causes", () => {
        const root = getTemplate("incubacloud.HostDetail");
        const band = root.querySelector("HostDegradedBand");
        expect(band.getAttribute("causes")).toBe("state.host.degraded_causes || []");
        expect(band.getAttribute("canAct")).toBe("!!env.permissions?.can_manage_hosts");
        expect(band.getAttribute("preparing")).toBe("!!state.host.preparing");
        expect(band.getAttribute("onPrepare")).toBe("() => this.openHardeningModal()");
        const order = [...root.querySelectorAll("HostDegradedBand, .ic-detail-tabs")];
        expect(order[0].tagName).toBe("HostDegradedBand");
    });

    test("its Docker Prune queues the host's docker_prune as the other host actions", async () => {
        const seen = [];
        const comp = Object.create(HostDetail.prototype);
        comp.hostAction = (action) => { seen.push(action); };
        await comp.runDockerPrune();
        expect(seen).toHaveLength(1);
        expect(seen[0].code).toBe("docker_prune");
        expect(String(seen[0].name)).toBe("Docker Prune");
    });
});
