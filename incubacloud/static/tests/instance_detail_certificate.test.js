import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { advanceTime } from "@odoo/hoot-mock";
import { patchTranslations } from "@web/../tests/web_test_helpers";
import {
    CERTIFICATE_POLL_MS,
    CERTIFICATE_POLL_TICKS,
    InstanceDetail,
} from "@incubacloud/components/instance_detail/instance_detail";
import { useSafePoll } from "@incubacloud/utils/use_safe_poll";

/**
 * The instance's page while its HTTPS certificate is being issued.
 *
 * The check that settles it is a hidden job of the server, which sends
 * the page no event when it ends: the page refreshes itself every few
 * seconds while the state is ``checking``, and stops when it changes,
 * after about four minutes, or when the page goes. Driven on the real
 * component's methods, without mounting it.
 */

/**
 * A page whose refresh reads the state *stateAt* gives for its n-th call.
 *
 * @param {Function} stateAt ``(n) => certificate_state``
 * @param {string} [first] the state the page opened with
 */
function page(stateAt, first = "checking") {
    const ctx = Object.create(InstanceDetail.prototype);
    let unmount;
    ctx._safePoll = useSafePoll({ unmountHook: (fn) => { unmount = fn; } });
    ctx.state = { inst: { certificate_state: first } };
    ctx.refreshes = 0;
    ctx._silentRefresh = async function () {
        this.refreshes += 1;
        this.state.inst = { certificate_state: stateAt(this.refreshes) };
        this._watchCertificate();
    };
    ctx.leave = () => unmount();
    return ctx;
}

describe("Instance page: a certificate being issued", () => {
    test("refreshes every few seconds until the state changes", async () => {
        const p = page((n) => (n >= 3 ? "valid" : "checking"));
        p._watchCertificate();
        expect(p.refreshes).toBe(0);
        await advanceTime(CERTIFICATE_POLL_MS);
        expect(p.refreshes).toBe(1);
        for (let i = 0; i < 5; i++) {
            await advanceTime(CERTIFICATE_POLL_MS);
        }
        expect(p.refreshes).toBe(3);
        expect(p.state.inst.certificate_state).toBe("valid");
    });

    test("gives up after about four minutes", async () => {
        const p = page(() => "checking");
        p._watchCertificate();
        for (let i = 0; i < CERTIFICATE_POLL_TICKS + 5; i++) {
            await advanceTime(CERTIFICATE_POLL_MS);
        }
        expect(p.refreshes).toBe(CERTIFICATE_POLL_TICKS);
        const span = CERTIFICATE_POLL_TICKS * CERTIFICATE_POLL_MS;
        expect(span >= 230000 && span <= 250000).toBe(true);
    });

    test("stops when the page goes", async () => {
        const p = page(() => "checking");
        p._watchCertificate();
        await advanceTime(CERTIFICATE_POLL_MS);
        p.leave();
        await advanceTime(CERTIFICATE_POLL_MS * 3);
        expect(p.refreshes).toBe(1);
    });

    test("one chain at a time, and none when nothing is being issued", async () => {
        const p = page(() => "checking");
        p._watchCertificate();
        p._watchCertificate();
        await advanceTime(CERTIFICATE_POLL_MS);
        expect(p.refreshes).toBe(1);
        const valid = page(() => "valid", "valid");
        valid._watchCertificate();
        await advanceTime(CERTIFICATE_POLL_MS * 3);
        expect(valid.refreshes).toBe(0);
    });
});

describe("Instance page: what a pending certificate asks of the user", () => {
    beforeEach(() => patchTranslations());

    /** A page showing *inst*, as the server sent it. */
    function showing(inst) {
        const ctx = Object.create(InstanceDetail.prototype);
        ctx.state = { inst };
        return ctx;
    }

    test("nothing to do while the panel retries", () => {
        const note = showing({ certificate_state: "pending" }).certificateNote;
        expect(note).toInclude("you do not have to do anything");
    });

    test("the DNS of a domain of the user's own that could not be checked", () => {
        const note = showing({
            certificate_state: "pending", certificate_check_dns: true,
        }).certificateNote;
        expect(note).toInclude("DNS");
        expect(note).not.toInclude("you do not have to do anything");
    });

    test("no note when nothing is pending", () => {
        expect(showing({ certificate_state: "checking" }).certificateNote).toBe("");
        expect(showing({ certificate_state: "valid" }).certificateNote).toBe("");
    });
});

describe("Instance page: when its address is a link", () => {
    /** A page showing *inst*, as the server sent it. */
    function showing(inst) {
        const ctx = Object.create(InstanceDetail.prototype);
        ctx.state = { inst };
        return ctx;
    }

    test("not while its certificate is being issued or pending", () => {
        expect(showing({ certificate_state: "checking" }).certificatePending).toBe(true);
        expect(showing({ certificate_state: "pending" }).certificatePending).toBe(true);
        expect(showing({ certificate_state: "valid" }).certificatePending).toBe(false);
        expect(showing({ certificate_state: "" }).certificatePending).toBe(false);
    });

    test("pending for another name, the address that has one is a link", () => {
        const inst = { certificate_state: "pending", certificate_domain_ready: true };
        expect(showing(inst).certificatePending).toBe(false);
    });

    test("the address is the one web.base.url names, once it has a certificate", () => {
        const own = { domain: "acme-prod.panel.example", open_domain: "erp.acme.example" };
        expect(showing(own).openDomain).toBe("erp.acme.example");
        const panel = { domain: "acme-prod.panel.example", open_domain: "acme-prod.panel.example" };
        expect(showing(panel).openDomain).toBe("acme-prod.panel.example");
        expect(showing({ domain: "acme-prod.panel.example" }).openDomain).toBe(
            "acme-prod.panel.example"
        );
        expect(showing({}).openDomain).toBe("");
    });
});
