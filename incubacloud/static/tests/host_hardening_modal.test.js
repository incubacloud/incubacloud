import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { click, edit, waitFor } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { Component, markup, useState, xml } from "@odoo/owl";
import {
    allowTranslations,
    mountWithCleanup,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import { HostHardeningModal } from "@incubacloud/components/host_hardening_modal/host_hardening_modal";
import { relayIcon } from "@incubacloud/utils/icons";

/**
 * The hardening dialog's production gate (27-oct-2026).
 *
 * "Type <name> to confirm:" was two terms around the name, and "Type" is
 * also the noun of every type column: Spanish read "Tipo <name> para
 * confirmar:". The sentence is now one term with the name as its
 * placeholder, drawn as markup so the name keeps its code style.
 *
 * No mounting (see ic_confirm_dialog.test.js): the getter under test is
 * the shipped one, read on a stand-in holding the props it reads.
 */

/**
 * The gate's sentence for a host called *hostName*.
 *
 * @param {string} hostName
 * @returns {unknown} what the getter returns
 */
function prompt(hostName) {
    const comp = Object.create(HostHardeningModal.prototype);
    comp.props = { hostName };
    return comp.prodConfirmPrompt;
}

describe("HostHardeningModal production gate", () => {
    beforeEach(() => allowTranslations());

    test("asks in one sentence, the name drawn as code", () => {
        const sentence = prompt("host-202610082249");
        expect(sentence).toBeInstanceOf(markup("").constructor);
        expect(String(sentence)).toBe(
            'Type <code class="rl-mono">host-202610082249</code> to confirm:'
        );
    });

    test("a host name is shown, never read as markup", () => {
        expect(String(prompt("<img src=x onerror=alert(1)>"))).toBe(
            'Type <code class="rl-mono">&lt;img src=x onerror=alert(1)&gt;</code> to confirm:'
        );
    });
});

/**
 * Who can open SSH after the hardening.
 *
 * The dialog says it whenever the hardening is ticked, and the asker's
 * own address enters the host's list only by its checkbox: nothing is
 * added by itself. The getters and ``prepare`` are the shipped ones, on
 * a stand-in; the server is ``rpc`` answering what each test says.
 */

const PANEL = "198.51.100.126";
const PERSON = "81.40.12.7";

/**
 * A dialog stand-in whose preflight said *access* about SSH.
 *
 * @param {object} access the preflight's ``ssh_access``
 * @param {object} [options]
 * @param {boolean} [options.ticked=false] the box as the user left it
 * @param {Array} [options.applied] receives each ``onApplied`` call
 * @param {boolean} [options.harden=true] "Harden the server" as left
 * @param {object} [options.support] the preflight's ``hardening_support``
 * @param {object} [options.orm] the ORM service the dialog queues with
 * @param {object} [options.preflight] what else the preflight says
 * @returns {object} the stand-in
 */
function dialog(
    access,
    {
        ticked = false,
        applied = [],
        harden = true,
        support = undefined,
        orm = undefined,
        preflight = {},
    } = {}
) {
    const comp = Object.create(HostHardeningModal.prototype);
    comp.env = {};
    comp.orm = orm;
    comp.props = {
        hostId: 7,
        hostName: "pool-1",
        onClose: () => {},
        onApplied: (...args) => applied.push(args),
    };
    comp.state = {
        loading: false,
        error: null,
        preflight: {
            ok: true,
            prod_running: 0,
            has_known_hosts_key: true,
            has_active_job: false,
            has_hardened_before: false,
            ssh_access: access,
            hardening_support: support,
            ...preflight,
        },
        prodConfirmInput: "",
        submitting: false,
        allowMyIp: ticked,
        harden,
    };
    return comp;
}

/**
 * The preflight's ``ssh_access`` for a host in *state*.
 *
 * @param {string} state ``open``, ``edge``, ``panel_only`` or ``list``
 * @param {object} [fields] what else it says
 * @returns {object}
 */
function access(state, fields = {}) {
    return {
        state,
        panel_ip: PANEL,
        entries: [],
        person: "",
        person_ip: "",
        person_family: "",
        host_family: "",
        ...fields,
    };
}

/**
 * Have the server answer the apply with *answer*; return what it was sent.
 *
 * @param {object} answer what ``/cloud/apply_host_hardening`` answers
 * @returns {Array} the params of every apply request, as they arrive
 */
function answeringApply(answer) {
    const sent = [];
    patchWithCleanup(rpc, {
        _rpc(url, params) {
            if (url === "/cloud/apply_host_hardening") {
                sent.push(params);
                return Promise.resolve(answer);
            }
            // ``announceJob`` asks how the job started.
            return Promise.resolve({ ok: true, job_id: 9, state: "pending" });
        },
    });
    return sent;
}

describe("HostHardeningModal says who can open SSH", () => {
    beforeEach(() => allowTranslations());

    test("only the panel: the box offers the asker's address", () => {
        const comp = dialog(access("panel_only", { person: "offer", person_ip: PERSON }));
        expect(comp.sshAccessLevel).toBe("warning");
        expect(String(comp.sshAccessText)).toBe(
            `Only this panel's server (${PANEL}) will be able to open SSH on this server. ` +
                "Any other address, yours included, will be refused."
        );
        expect(comp.showAllowMyIp).toBe(true);
        expect(String(comp.allowMyIpLabel)).toBe(`Also allow my IP (${PERSON})`);
    });

    test("unticked, the apply sends no address", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9] });
        const applied = [];
        const comp = dialog(access("panel_only", { person: "offer", person_ip: PERSON }), {
            applied,
        });
        await comp.prepare();
        expect(sent).toEqual([{ host_id: 7, chain_full_setup: true }]);
        expect(applied).toEqual([[[9], undefined]]);
    });

    test("ticked, the apply sends the address shown and hands back the list", async () => {
        const list = `45.10.20.0/24, ${PERSON}`;
        const sent = answeringApply({ ok: true, job_ids: [9, 10], allowed_ssh_ips: list });
        const applied = [];
        const comp = dialog(
            access("list", { entries: ["45.10.20.0/24"], person: "offer", person_ip: PERSON }),
            { ticked: true, applied }
        );
        await comp.prepare();
        expect(sent).toEqual([{ host_id: 7, chain_full_setup: true, allow_ip: PERSON }]);
        expect(applied).toEqual([[[9, 10], list]]);
    });

    test("open to any address: a warning, and no box", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9] });
        const comp = dialog(access("open", { panel_ip: "" }), { ticked: true });
        expect(comp.sshAccessLevel).toBe("warning");
        expect(String(comp.sshAccessText)).toBe(
            "SSH on this server will stay open to any address. Only key logins are " +
                "accepted, and fail2ban bans for an hour any address that fails three " +
                "times within ten minutes."
        );
        expect(comp.showAllowMyIp).toBe(false);
        expect(comp.sshPersonNote).toBe("");
        await comp.prepare();
        expect(sent).toEqual([{ host_id: 7, chain_full_setup: true }]);
    });

    test("closed by IncubaCloud's edge: said so, and no box", () => {
        const comp = dialog(access("edge", { panel_ip: "198.51.100.82" }));
        expect(comp.sshAccessLevel).toBe("info");
        expect(String(comp.sshAccessText)).toBe(
            "Only IncubaCloud and this panel's server can open SSH on this server: " +
                "a server IncubaCloud provides admits no other address."
        );
        expect(comp.showAllowMyIp).toBe(false);
    });

    test("an asker already allowed is told, and not counted as refused", () => {
        const comp = dialog(access("panel_only", { person: "allowed", person_ip: PANEL }));
        expect(String(comp.sshAccessText)).toBe(
            `Only this panel's server (${PANEL}) will be able to open SSH on this server. ` +
                "Any other address will be refused."
        );
        expect(comp.showAllowMyIp).toBe(false);
        expect(String(comp.sshPersonNote)).toBe(`Your IP (${PANEL}) is already allowed.`);
    });

    test("the list is named, with the panel or without it", () => {
        const withPanel = dialog(
            access("list", { entries: ["45.10.20.0/24", "foo"], person: "unknown" })
        );
        expect(withPanel.sshAccessLevel).toBe("info");
        expect(String(withPanel.sshAccessText)).toBe(
            `Only this panel's server (${PANEL}) and these addresses will be able to ` +
                "open SSH on this server: 45.10.20.0/24, foo."
        );
        expect(String(withPanel.sshPersonNote)).toBe(
            "This panel cannot tell your public address, so it cannot offer to allow it."
        );
        const corePanel = dialog(access("list", { panel_ip: "", entries: ["45.10.20.0/24"] }));
        expect(String(corePanel.sshAccessText)).toBe(
            "Only this panel's server and these addresses will be able to open SSH on " +
                "this server: 45.10.20.0/24."
        );
    });

    test("an address of the other family is explained, not offered", () => {
        const comp = dialog(
            access("panel_only", {
                person: "family",
                person_ip: "2a01:4f8:c0c:1234::1",
                person_family: "IPv6",
                host_family: "IPv4",
            })
        );
        expect(comp.showAllowMyIp).toBe(false);
        expect(String(comp.sshPersonNote)).toBe(
            "This panel sees you over IPv6 (2a01:4f8:c0c:1234::1), but SSH to this " +
                "server goes over IPv4, so allowing that address would not let you in."
        );
    });
});

/**
 * "Harden the server (recommended)": the hardening and Full Setup as one
 * chain when ticked, Full Setup alone when not, and off with the
 * server's reason where the hardening cannot run there.
 */
describe("HostHardeningModal prepares the server", () => {
    beforeEach(() => allowTranslations());

    /**
     * An ORM stand-in recording each call; ``enqueue`` answers *jobId*.
     *
     * @param {number} jobId
     * @returns {{orm: object, calls: Array}}
     */
    function recordingOrm(jobId) {
        const calls = [];
        return {
            calls,
            orm: {
                call: (...args) => {
                    calls.push(args);
                    return Promise.resolve(jobId);
                },
            },
        };
    }

    test("ticked, the hardening and Full Setup are queued as one chain", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9, 10] });
        const { orm, calls } = recordingOrm(31);
        const comp = dialog(access("panel_only"), { orm });
        expect(comp.willHarden).toBe(true);
        await comp.prepare();
        expect(sent).toEqual([{ host_id: 7, chain_full_setup: true }]);
        expect(calls).toEqual([]);
    });

    test("unticked, Full Setup alone is queued, and no address is sent", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9] });
        const { orm, calls } = recordingOrm(31);
        const applied = [];
        const comp = dialog(access("panel_only", { person: "offer", person_ip: PERSON }), {
            orm,
            applied,
            harden: false,
            ticked: true,
        });
        expect(comp.willHarden).toBe(false);
        // Who can open SSH is the hardening's to change: nothing to say.
        expect(comp.sshAccess).toBe(null);
        expect(comp.showAllowMyIp).toBe(false);
        expect(comp.firstRunWarning).toBe(false);
        await comp.prepare();
        expect(sent).toEqual([]);
        expect(calls).toEqual([["cloud.job", "enqueue", [7, false, "full_setup"]]]);
        expect(applied).toEqual([[[31]]]);
    });

    test("a server the hardening cannot run on gets Full Setup alone", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9] });
        const { orm, calls } = recordingOrm(32);
        const support = { state: "unsupported", system: "AlmaLinux 9.4", reason: "no" };
        const comp = dialog(access("panel_only"), { orm, support });
        expect(comp.hardeningBlocked).toBe(true);
        expect(comp.willHarden).toBe(false);
        await comp.prepare();
        expect(sent).toEqual([]);
        expect(calls).toEqual([["cloud.job", "enqueue", [7, false, "full_setup"]]]);
    });

    test("a Full Setup hardened first all the same is never said to run alone", () => {
        const support = { state: "unsupported", system: "AlmaLinux 9.4", reason: "no" };
        const comp = dialog(access("panel_only"), { support });
        expect(comp.fullSetupAlone).toBe(true);
        comp.state.preflight.hardening_before_full_setup = "Hardened first here.";
        expect(comp.forcedHardening).toBe("Hardened first here.");
        expect(comp.fullSetupAlone).toBe(false);
    });

    test("on a server prepared and hardened before, the hardening alone is asked for", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9] });
        const { orm, calls } = recordingOrm(33);
        const comp = dialog(access("panel_only"), {
            orm,
            preflight: { already_prepared: true, has_hardened_before: true },
        });
        expect(comp.fullSetupRuns).toBe(false);
        expect(comp.hardeningOnly).toBe(true);
        expect(comp.canSubmit).toBe(true);
        await comp.prepare();
        expect(sent).toEqual([{ host_id: 7, chain_full_setup: false }]);
        expect(calls).toEqual([]);
    });

    test("on a prepared server, unticked, nothing is queued", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9] });
        const { orm, calls } = recordingOrm(34);
        const comp = dialog(access("panel_only"), {
            orm,
            harden: false,
            preflight: { already_prepared: true, has_hardened_before: true },
        });
        expect(comp.nothingToRun).toBe(true);
        expect(comp.fullSetupAlone).toBe(false);
        expect(comp.canSubmit).toBe(false);
        await comp.prepare();
        expect(sent).toEqual([]);
        expect(calls).toEqual([]);
    });

    test("the first hardening of a prepared server brings Full Setup after it", async () => {
        const sent = answeringApply({ ok: true, job_ids: [9, 10] });
        const comp = dialog(access("panel_only"), {
            preflight: { already_prepared: true, has_hardened_before: false },
        });
        expect(comp.fullSetupRuns).toBe(true);
        expect(comp.hardeningOnly).toBe(false);
        await comp.prepare();
        expect(sent).toEqual([{ host_id: 7, chain_full_setup: true }]);
        // Unticked, the prepared server has nothing to run.
        comp.state.harden = false;
        expect(comp.nothingToRun).toBe(true);
    });

    test("a server that could not be asked keeps the hardening ticked", () => {
        const support = { state: "unknown", system: "", reason: "timeout" };
        const comp = dialog(access("panel_only"), { support });
        expect(comp.hardeningBlocked).toBe(false);
        expect(comp.hardeningUnchecked).toBe(true);
        expect(comp.willHarden).toBe(true);
        expect(comp.firstRunWarning).toBe(true);
    });
});

/**
 * The real dialog, mounted as the host page mounts it: behind a ``t-if``
 * that a close turns off and the next opening turns back on, so each
 * opening is a new dialog. "Also allow my IP" must be unticked every
 * time: a tick left over from an opening the user cancelled would add
 * an address nobody chose to.
 */
describe("HostHardeningModal, mounted", () => {
    beforeEach(() => allowTranslations());

    /**
     * The environment the dialog is mounted in: the icons, and the ORM
     * service it queues Full Setup alone with, recording each call.
     *
     * @param {Array} [calls] receives the arguments of each ORM call
     * @returns {object}
     */
    function dialogEnv(calls = []) {
        return {
            icon: relayIcon,
            services: {
                orm: {
                    call: (...args) => {
                        calls.push(args);
                        return Promise.resolve(31);
                    },
                },
            },
        };
    }

    /**
     * Have the server answer the preflight with *fields* over a hardened,
     * set-up host; return the params of every preflight request.
     *
     * @param {object} [fields] what differs from that host
     * @returns {Array}
     */
    function answeringPreflight(fields = {}) {
        const asked = [];
        patchWithCleanup(rpc, {
            _rpc(url, params, ...rest) {
                if (!url.startsWith("/cloud/")) {
                    // The mock environment's own requests (the mail store).
                    return super._rpc(url, params, ...rest);
                }
                if (url !== "/cloud/preflight_host_hardening") {
                    return Promise.reject(new Error(`unexpected request to ${url}`));
                }
                asked.push(params);
                return Promise.resolve({
                    ok: true,
                    host_id: 7,
                    host_name: "pool-1",
                    running_instances: 0,
                    prod_running: 0,
                    full_setup_done: true,
                    has_hardened_before: true,
                    has_known_hosts_key: true,
                    connecting_user: "incubacloud",
                    has_active_job: false,
                    active_job_queued: false,
                    ssh_access: access("panel_only", { person: "offer", person_ip: PERSON }),
                    hardening_support: { state: "supported", system: "Debian 13", reason: "" },
                    ...fields,
                });
            },
        });
        return asked;
    }

    /**
     * Mount the dialog for host 7, ``pool-1``.
     *
     * @param {object} [props] what differs from the host page's props
     * @param {Array} [calls] receives the arguments of each ORM call
     */
    function mountDialog(props = {}, calls = []) {
        return mountWithCleanup(HostHardeningModal, {
            props: { hostId: 7, hostName: "pool-1", onClose: () => {}, ...props },
            env: dialogEnv(calls),
            noMainContainer: true,
        });
    }

    test("it prepares the server, the hardening ticked, in one button", async () => {
        const asked = answeringPreflight();
        await mountDialog();
        await waitFor("input.ic-hm-harden-input");
        expect(asked).toEqual([{ host_id: 7, check_system: true }]);
        expect("#ic-hardening-title").toHaveText("Prepare pool-1");
        expect(".ic-hm-steps li").toHaveCount(2);
        expect(".ic-hm-harden-label").toHaveText("Harden the server (recommended)");
        expect("input.ic-hm-harden-input").toBeChecked();
        expect("input.ic-hm-harden-input").toBeEnabled();
        expect(".ic-modal__footer .rl-btn-primary").toHaveCount(1);
        expect(".ic-modal__footer .rl-btn-primary").toHaveText("Prepare server");
        expect(".ic-hm-ssh").toHaveCount(1);
    });

    test("unticked, it says Full Setup alone runs and no longer who can open SSH", async () => {
        answeringPreflight({ has_hardened_before: false });
        await mountDialog();
        await waitFor("input.ic-hm-harden-input");
        await click("input.ic-hm-harden-input");
        await animationFrame();
        expect("input.ic-hm-harden-input").not.toBeChecked();
        expect(".ic-hm-harden-note").toHaveText(
            "Only Full Setup runs. The server keeps its root login, SSH on its " +
                "current port and no firewall from the panel."
        );
        expect(".ic-hm-ssh").toHaveCount(0);
        expect(".ic-hm-step-off").toHaveCount(1);
    });

    test("where the hardening cannot run, the box is off and says why", async () => {
        const reason =
            "Hardening needs Ubuntu 22.04/24.04/26.04 or Debian 12 or later, and " +
            "this server runs AlmaLinux 9.4.";
        answeringPreflight({
            hardening_support: { state: "unsupported", system: "AlmaLinux 9.4", reason },
        });
        await mountDialog();
        await waitFor("input.ic-hm-harden-input");
        expect("input.ic-hm-harden-input").not.toBeChecked();
        expect("input.ic-hm-harden-input").not.toBeEnabled();
        expect(".ic-hm-harden-reason").toHaveText(reason);
        expect(".ic-hm-ssh").toHaveCount(0);
        expect(".ic-modal__footer .rl-btn-primary").toBeEnabled();
    });

    test("a prepared server says only the hardening is re-applied", async () => {
        answeringPreflight({ already_prepared: true, running_instances: 3 });
        await mountDialog();
        await waitFor(".ic-hm-prepared");
        expect(".ic-hm-prepared").toHaveText(
            "This server is already prepared: only the hardening will be re-applied."
        );
        expect(".ic-hm-steps li:last-child").toHaveClass("ic-hm-step-off");
        expect(".ic-hm-full-setup-when").toHaveCount(0);
        // No proxy restart: Docker's own is the only one said.
        expect(".ic-hm-interrupt").toHaveText(/Restarting Docker usually interrupts/);
        expect(".ic-hm-interrupt").not.toHaveText(/restarts the proxy/);
        expect(".ic-modal__footer .rl-btn-primary").toBeEnabled();
    });

    test("a prepared server, unticked, has nothing to run and the button is off", async () => {
        answeringPreflight({ already_prepared: true });
        await mountDialog();
        await waitFor("input.ic-hm-harden-input");
        await click("input.ic-hm-harden-input");
        await animationFrame();
        expect(".ic-hm-prepared").toHaveText(
            "This server is already prepared: with the hardening off, there is nothing to run."
        );
        expect(".ic-hm-step-off").toHaveCount(2);
        expect(".ic-hm-harden-note").toHaveCount(0);
        expect(".ic-modal__footer .rl-btn-primary").not.toBeEnabled();
    });

    test("where Full Setup runs on a server with instances, the proxy restart is said", async () => {
        answeringPreflight({ running_instances: 2 });
        await mountDialog();
        await waitFor("input.ic-hm-harden-input");
        expect(".ic-hm-full-setup-when").toHaveText(
            "Full Setup runs only where it is needed: on a server not set up yet, not " +
                "compatible, with saved settings not applied yet, or hardened for the " +
                "first time."
        );
        expect(".ic-hm-prepared").toHaveCount(0);
        // Unticked, Full Setup alone still cuts the instances: said too.
        await click("input.ic-hm-harden-input");
        await animationFrame();
        expect(".ic-hm-interrupt").toHaveText(
            "Running instances may be interrupted. Full Setup restarts the proxy: " +
                "every instance on this server is usually unavailable for a few seconds."
        );
    });

    test("a host running production asks for its name first", async () => {
        answeringPreflight({ prod_running: 1, running_instances: 1 });
        await mountDialog();
        await waitFor("input.ic-hm-prod-input");
        expect(".ic-modal__footer .rl-btn-danger").toHaveText("Prepare server");
        expect(".ic-modal__footer .rl-btn-danger").not.toBeEnabled();
        await click("input.ic-hm-prod-input");
        await edit("pool-1");
        await animationFrame();
        expect(".ic-modal__footer .rl-btn-danger").toBeEnabled();
    });

    const SHOWN = "SHA256:Bv3dmk1l3kM2VbFZcQH0kKkC7a3Zz2gdq3P8xJ1n0Yc";
    const SWAPPED = "SHA256:9zQk3mUu1d0cXr6Jv8pYb2nTqW4eLs7aHf5gKo1iCx0";

    /**
     * Have the server hold an untrusted key, *presented* in turn, and
     * answer the trust with *trustAnswer*; return what was asked.
     *
     * Before the trust is accepted the preflight says the key is not
     * trusted and which one the server presents (the next of
     * *presented* each time); after, it is the trusted, set-up host.
     *
     * @param {object} trustAnswer what ``/cloud/trust_host_key`` answers
     * @param {string[]} presented the fingerprints presented, in order
     * @returns {{trusts: Array, preflights: Array}}
     */
    function untrustedServer(trustAnswer, presented) {
        const asked = { trusts: [], preflights: [] };
        let trusted = false;
        patchWithCleanup(rpc, {
            _rpc(url, params, ...rest) {
                if (url === "/cloud/trust_host_key") {
                    asked.trusts.push(params);
                    trusted = !!trustAnswer.ok;
                    return Promise.resolve(trustAnswer);
                }
                if (!url.startsWith("/cloud/")) {
                    // The mock environment's own requests (the mail store).
                    return super._rpc(url, params, ...rest);
                }
                if (url !== "/cloud/preflight_host_hardening") {
                    return Promise.reject(new Error(`unexpected request to ${url}`));
                }
                asked.preflights.push(params);
                const base = {
                    ok: true,
                    host_id: 7,
                    host_name: "pool-1",
                    running_instances: 0,
                    prod_running: 0,
                    full_setup_done: false,
                    has_hardened_before: false,
                    connecting_user: "root",
                    has_active_job: false,
                    active_job_queued: false,
                    ssh_access: access("open", { panel_ip: "" }),
                };
                if (trusted) {
                    return Promise.resolve({
                        ...base,
                        has_known_hosts_key: true,
                        hardening_support: { state: "supported", system: "Debian 13", reason: "" },
                    });
                }
                const fingerprint = presented[Math.min(asked.preflights.length, presented.length) - 1];
                return Promise.resolve({
                    ...base,
                    has_known_hosts_key: false,
                    presented_key: { fingerprint, error: "" },
                });
            },
        });
        return asked;
    }

    test("an untrusted key is shown, compared, trusted, and the dialog goes on", async () => {
        const asked = untrustedServer(
            { ok: true, fingerprint: SHOWN, previous_fingerprint: "", changed: false },
            [SHOWN]
        );
        const trusted = [];
        await mountWithCleanup(HostHardeningModal, {
            props: {
                hostId: 7,
                hostName: "pool-1",
                onClose: () => {},
                onKeyTrusted: (res) => trusted.push(res.fingerprint),
            },
            env: dialogEnv(),
            noMainContainer: true,
        });
        await waitFor(".ic-hm-trust");
        expect(".ic-hm-fingerprint").toHaveText(SHOWN);
        expect(".ic-hm-trust").toHaveText(/Check it against the one your provider shows\./);
        // Nothing else to decide before the key is trusted.
        expect("input.ic-hm-harden-input").toHaveCount(0);
        expect(".ic-modal__footer .rl-btn-primary").toHaveCount(1);
        expect(".ic-modal__footer .rl-btn-primary").toHaveText("Trust and continue");

        await click(".ic-hm-trust-btn");
        await waitFor("input.ic-hm-harden-input");
        expect(asked.trusts).toEqual([{ host_id: 7, expected_fingerprint: SHOWN }]);
        expect(trusted).toEqual([SHOWN]);
        expect(".ic-hm-trust").toHaveCount(0);
        expect("input.ic-hm-harden-input").toBeChecked();
        expect(".ic-modal__footer .rl-btn-primary").toHaveText("Prepare server");
    });

    test("a key that changed before the trust is refused, said, and the new one shown", async () => {
        const refusal =
            "The server 'pool-1' did not present the approved SSH key " +
            `${SHOWN}. Nothing was trusted.`;
        const asked = untrustedServer({ ok: false, error: refusal }, [SHOWN, SWAPPED]);
        const trusted = [];
        await mountWithCleanup(HostHardeningModal, {
            props: {
                hostId: 7,
                hostName: "pool-1",
                onClose: () => {},
                onKeyTrusted: (res) => trusted.push(res),
            },
            env: dialogEnv(),
            noMainContainer: true,
        });
        await waitFor(".ic-hm-trust-btn");
        await click(".ic-hm-trust-btn");
        await waitFor(".ic-hm-trust-error");
        expect(asked.trusts).toEqual([{ host_id: 7, expected_fingerprint: SHOWN }]);
        expect(trusted).toEqual([]);
        expect(".ic-hm-trust-error").toHaveText(refusal);
        expect(".ic-hm-fingerprint").toHaveText(SWAPPED);
        expect("input.ic-hm-harden-input").toHaveCount(0);
    });

    test("unticked, it queues Full Setup alone with the ORM service it is given", async () => {
        answeringPreflight();
        const calls = [];
        const applied = [];
        let closed = 0;
        await mountDialog(
            { onApplied: (ids) => applied.push(ids), onClose: () => closed++ },
            calls
        );
        await waitFor("input.ic-hm-harden-input");
        await click("input.ic-hm-harden-input");
        await animationFrame();
        await click(".ic-modal__footer .rl-btn-primary");
        await animationFrame();
        await animationFrame();
        expect(calls).toEqual([["cloud.job", "enqueue", [7, false, "full_setup"]]]);
        expect(applied).toEqual([[31]]);
        expect(closed).toBe(1);
    });

    test("where a Full Setup alone is hardened first all the same, the box says so and stays ticked", async () => {
        const reason = "This server is hardened before its first Full Setup.";
        answeringPreflight({ has_hardened_before: false, hardening_before_full_setup: reason });
        await mountDialog();
        await waitFor("input.ic-hm-harden-input");
        expect("input.ic-hm-harden-input").toBeChecked();
        expect("input.ic-hm-harden-input").not.toBeEnabled();
        expect(".ic-hm-harden-note").toHaveText(reason);
        expect(".ic-hm-ssh").toHaveCount(1);
        expect(".ic-hm-step-off").toHaveCount(0);
    });

    /**
     * Have the server present *presented* and answer the trust with
     * *trustAnswer*; return what was asked.
     *
     * Before a trust is accepted the preflight sends *presented* as its
     * ``presented_key`` (on a host whose key is trusted, only when asked
     * with ``peek_key``); after, it is the trusted host's.
     *
     * @param {object} presented the preflight's ``presented_key``
     * @param {object} [options]
     * @param {boolean} [options.trustedAtStart=false] the host's key trusted already
     * @param {object} [options.trustAnswer] what ``/cloud/trust_host_key`` answers
     * @returns {{trusts: Array, preflights: Array}}
     */
    function serverPresenting(presented, { trustedAtStart = false, trustAnswer } = {}) {
        const answer = trustAnswer || {
            ok: true,
            fingerprint: presented.fingerprint,
            previous_fingerprint: "",
            changed: false,
        };
        const asked = { trusts: [], preflights: [] };
        let trusted = false;
        patchWithCleanup(rpc, {
            _rpc(url, params, ...rest) {
                if (url === "/cloud/trust_host_key") {
                    asked.trusts.push(params);
                    trusted = !!answer.ok;
                    return Promise.resolve(answer);
                }
                if (!url.startsWith("/cloud/")) {
                    // The mock environment's own requests.
                    return super._rpc(url, params, ...rest);
                }
                if (url !== "/cloud/preflight_host_hardening") {
                    return Promise.reject(new Error(`unexpected request to ${url}`));
                }
                asked.preflights.push(params);
                const base = {
                    ok: true,
                    host_id: 7,
                    host_name: "pool-1",
                    running_instances: 0,
                    prod_running: 0,
                    full_setup_done: false,
                    has_hardened_before: false,
                    connecting_user: "root",
                    has_active_job: false,
                    active_job_queued: false,
                    ssh_access: access("open", { panel_ip: "" }),
                };
                if (trusted || (trustedAtStart && !params.peek_key)) {
                    return Promise.resolve({
                        ...base,
                        has_known_hosts_key: true,
                        hardening_support: { state: "supported", system: "Debian 13", reason: "" },
                    });
                }
                return Promise.resolve({
                    ...base,
                    has_known_hosts_key: trustedAtStart,
                    presented_key: { error: "", ...presented },
                });
            },
        });
        return asked;
    }

    test("a key other than the one trusted before says so, both shown, before the button", async () => {
        serverPresenting({ fingerprint: SWAPPED, trusted_fingerprint: "", revoked_fingerprint: SHOWN });
        await mountDialog();
        await waitFor(".ic-hm-trust");
        expect(".ic-hm-fingerprint").toHaveText(SWAPPED);
        expect(".ic-hm-key-differs").toHaveText(
            `This key differs from the one trusted before (${SHOWN}).`
        );
        expect(".ic-modal__footer .rl-btn-primary").toHaveText("Trust and continue");
    });

    test("the key trusted before, presented again, is not said to differ", async () => {
        serverPresenting({ fingerprint: SHOWN, trusted_fingerprint: "", revoked_fingerprint: SHOWN });
        await mountDialog();
        await waitFor(".ic-hm-trust");
        expect(".ic-hm-fingerprint").toHaveText(SHOWN);
        expect(".ic-hm-key-differs").toHaveCount(0);
    });

    test("opened by Trust SSH Key on a trusted host, it shows the key, trusts it and closes", async () => {
        const asked = serverPresenting(
            { fingerprint: SWAPPED, trusted_fingerprint: SHOWN, revoked_fingerprint: "" },
            { trustedAtStart: true }
        );
        let closed = 0;
        const trusted = [];
        await mountDialog({
            trust: true,
            onClose: () => closed++,
            onKeyTrusted: (res) => {
                trusted.push(res.fingerprint);
                return false;
            },
        });
        await waitFor(".ic-hm-trust");
        expect(asked.preflights).toEqual([{ host_id: 7, check_system: true, peek_key: true }]);
        expect("#ic-hardening-title").toHaveText("Trust the SSH key of pool-1");
        expect(".ic-hm-steps").toHaveCount(0);
        expect(".ic-hm-fingerprint").toHaveText(SWAPPED);
        expect(".ic-hm-key-differs").toHaveText(
            `This key differs from the one trusted before (${SHOWN}).`
        );
        expect(".ic-modal__footer .rl-btn-primary").toHaveText("Trust SSH Key");

        await click(".ic-hm-trust-btn");
        await animationFrame();
        await animationFrame();
        expect(asked.trusts).toEqual([{ host_id: 7, expected_fingerprint: SWAPPED }]);
        expect(trusted).toEqual([SWAPPED]);
        expect(closed).toBe(1);
        expect(asked.preflights.length).toBe(1);
    });

    test("opened by Trust SSH Key, it goes on to the preparation when the page says so", async () => {
        const asked = serverPresenting({
            fingerprint: SHOWN,
            trusted_fingerprint: "",
            revoked_fingerprint: "",
        });
        let closed = 0;
        await mountDialog({
            trust: true,
            onClose: () => closed++,
            onKeyTrusted: () => true,
        });
        await waitFor(".ic-hm-trust-btn");
        await click(".ic-hm-trust-btn");
        await waitFor("input.ic-hm-harden-input");
        expect(asked.trusts).toEqual([{ host_id: 7, expected_fingerprint: SHOWN }]);
        expect(asked.preflights).toEqual([
            { host_id: 7, check_system: true, peek_key: true },
            { host_id: 7, check_system: true },
        ]);
        expect(closed).toBe(0);
        expect("#ic-hardening-title").toHaveText("Prepare pool-1");
        expect(".ic-modal__footer .rl-btn-primary").toHaveText("Prepare server");
    });

    test("the box is unticked on opening, and again on reopening", async () => {
        answeringPreflight();

        class HostPage extends Component {
            static template = xml`
                <HostHardeningModal t-if="state.open" hostId="7" hostName="'pool-1'"
                                    onClose.bind="close"/>`;
            static components = { HostHardeningModal };
            static props = {};

            setup() {
                this.state = useState({ open: true });
            }

            /** Close the dialog, as the host page does. */
            close() {
                this.state.open = false;
            }
        }

        const hostPage = await mountWithCleanup(HostPage, {
            env: dialogEnv(),
            noMainContainer: true,
        });
        await waitFor("input.ic-hm-allow-ip-input");
        expect(".ic-hm-allow-ip").toHaveText(`Also allow my IP (${PERSON})`);
        expect("input.ic-hm-allow-ip-input").not.toBeChecked();

        await click("input.ic-hm-allow-ip-input");
        await animationFrame();
        expect("input.ic-hm-allow-ip-input").toBeChecked();

        await click(".ic-modal__footer button:first-child");
        await animationFrame();
        expect(".ic-modal").toHaveCount(0);

        hostPage.state.open = true;
        await waitFor("input.ic-hm-allow-ip-input");
        expect("input.ic-hm-allow-ip-input").not.toBeChecked();
    });
});
