/** HostHardeningModal — the dialog behind the host's "Prepare server".
 *
 *  Preparing a server is its hardening, then its Full Setup. The
 *  "Harden the server (recommended)" box, ticked by default, queues the
 *  chain ``host_hardening → full_setup`` (``/cloud/apply_host_hardening``
 *  with ``chain_full_setup``); unticked, Full Setup alone. The hardening
 *  is idempotent, so it runs whenever the box is ticked, on a hardened
 *  host too.
 *
 *  Full Setup restarts the proxy, which cuts every instance on the host
 *  for a few seconds, so it runs only where the host needs it: not set
 *  up, not compatible, with saved settings not shipped (the preflight's
 *  ``already_prepared`` false), or on its first hardening, which moves
 *  the panel's login to a user whose home lacks the tools. On a host
 *  prepared and hardened before, the box queues the hardening alone and
 *  the dialog says so; unticked there, there is nothing to run, and the
 *  button stays disabled with that said. The route that queues follows
 *  the same rule (``cloud.host._prepare_runs_full_setup``).
 *
 *  Loads ``/cloud/preflight_host_hardening`` on open, asking the server
 *  too (``check_system``) whether the hardening can run there: on a
 *  system the recipe does not admit, or a login without root or
 *  passwordless sudo, the box is unticked and disabled with the reason,
 *  and the button runs Full Setup alone. The warnings, the production
 *  gate (the primary button stays disabled until the user types the
 *  host name) and the refusal before the host's SSH key is trusted are
 *  computed from the same answer.
 *
 *  A host whose SSH key is not trusted yet (a server the customer
 *  brings) starts with that step: the dialog shows the fingerprint the
 *  server presents, the person compares it with the one the provider
 *  shows and presses "Trust and continue", which trusts that key and no
 *  other (``/cloud/trust_host_key`` with ``expected_fingerprint``); the
 *  dialog then goes on to the rest. A key that changed in between is
 *  refused by the route, and the dialog says so and shows the new one.
 *  A server whose key was trusted before and revoked (rebuilt, moved,
 *  or refused for presenting another) is said to differ from that one,
 *  both fingerprints shown, before the button.
 *
 *  ``trust`` marks the dialog opened by the host page's "Trust SSH Key"
 *  or "Re-trust Key": it starts on that step whatever key the host holds
 *  (the preflight asked with ``peek_key``), and once the key is trusted
 *  goes on to the preparation only when the page's ``onKeyTrusted``
 *  answers true; otherwise it closes. No way of trusting a key skips
 *  showing it.
 *
 *  Where a Full Setup queued alone is hardened first all the same (the
 *  preflight's ``hardening_before_full_setup``, a module's own rule),
 *  the box stays ticked and locked, with that reason.
 *
 *  ``offer`` marks the dialog opened on the operator's behalf, right
 *  after a newly connected host became reachable: Cancel reads
 *  "Not now".
 *
 *  With the hardening ticked it says who will be able to open SSH
 *  afterwards, as the preflight's ``ssh_access`` works it out, and offers
 *  the asker's own address with an "Also allow my IP" box, unticked on
 *  every opening: nothing joins the host's SSH list unless it is ticked.
 */
import { Component, markup, useState, onWillStart } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { announceJob } from "../../utils/job_queue";

export class HostHardeningModal extends Component {
    static template = "incubacloud.HostHardeningModal";
    static props = {
        hostId: { type: Number },
        hostName: { type: String },
        offer: { type: Boolean, optional: true },
        trust: { type: Boolean, optional: true },
        onClose: { type: Function },
        onApplied: { type: Function, optional: true },
        onKeyTrusted: { type: Function, optional: true },
    };

    setup() {
        this.state = useState({
            loading: true,
            error: null,
            preflight: null,
            prodConfirmInput: "",
            submitting: false,
            // "Also allow my IP", unticked whenever the dialog opens.
            allowMyIp: false,
            // "Harden the server (recommended)", ticked whenever the
            // dialog opens; the server's answer may turn it off.
            harden: true,
            // The trust step: in flight, and why the last try was refused.
            trusting: false,
            trustError: "",
            // Shown whatever key the host holds: opened to trust it.
            trustStep: !!this.props.trust,
        });
        this.orm = useService("orm");
        onWillStart(() => this._loadPreflight());
    }

    /**
     * Fetch the host's preflight figures into ``state.preflight``.
     *
     * The server is asked about its system too; where the hardening
     * cannot run, the box starts unticked, and where a Full Setup alone
     * is hardened first anyway, ticked. On the trust step opened to
     * trust the key again, the server is asked for its key instead.
     */
    async _loadPreflight() {
        this.state.loading = true;
        try {
            const params = { host_id: this.props.hostId, check_system: true };
            if (this.state.trustStep) {
                params.peek_key = true;
            }
            const res = await rpc("/cloud/preflight_host_hardening", params);
            if (res?.ok) {
                this.state.preflight = res;
                if (res.hardening_support?.state === "unsupported") {
                    this.state.harden = false;
                } else if (res.hardening_before_full_setup) {
                    this.state.harden = true;
                }
            } else {
                this.state.error = res?.error || _t("Preflight failed.");
            }
        } catch {
            this.state.error = _t("Preflight request failed.");
        } finally {
            this.state.loading = false;
        }
    }

    // ── Derived state ──────────────────────────────────────────────

    /** Whether the host runs production, which asks for a typed name. */
    get prodGated() {
        const pf = this.state.preflight;
        return !!pf && pf.prod_running > 0;
    }

    /**
     * The production gate's request, as one sentence to translate.
     *
     * Two terms around the name read "Tipo <name> para confirmar:" in
     * Spanish: "Type" is also the noun of every type column. The name
     * is escaped and drawn as code inside the translated sentence.
     *
     * @returns {import("@odoo/owl").Markup}
     */
    get prodConfirmPrompt() {
        return _t("Type %(host)s to confirm:", {
            host: markup`<code class="rl-mono">${this.props.hostName}</code>`,
        });
    }

    /** Whether the production gate, if any, has been passed. */
    get prodConfirmOk() {
        if (!this.prodGated) {
            return true;
        }
        return this.state.prodConfirmInput.trim() === this.props.hostName;
    }

    /** What the server said about running the hardening, or null. */
    get hardeningSupport() {
        return this.state.preflight?.hardening_support || null;
    }

    /** Whether the hardening cannot run on this server: the box is off. */
    get hardeningBlocked() {
        return this.hardeningSupport?.state === "unsupported";
    }

    /** Whether the server could not be asked: the box stays, with a note. */
    get hardeningUnchecked() {
        return this.hardeningSupport?.state === "unknown";
    }

    /**
     * Why a Full Setup alone is hardened first here all the same, or "".
     *
     * The box is then kept ticked: unticked, the dialog would say Full
     * Setup runs alone, and it would not.
     */
    get forcedHardening() {
        return this.state.preflight?.hardening_before_full_setup || "";
    }

    /** Whether the preparation queued now includes the hardening. */
    get willHarden() {
        return this.state.harden && !this.hardeningBlocked;
    }

    /**
     * Whether the preparation queued now includes Full Setup.
     *
     * Not on a host the preflight found prepared, unless this is its
     * first hardening, as ``cloud.host._prepare_runs_full_setup`` decides.
     */
    get fullSetupRuns() {
        const pf = this.state.preflight;
        if (!pf?.already_prepared) {
            return true;
        }
        return this.willHarden && !pf.has_hardened_before;
    }

    /** Whether the server is prepared and only the hardening runs again. */
    get hardeningOnly() {
        return this.willHarden && !this.fullSetupRuns;
    }

    /** Whether nothing would run: a prepared server, without the hardening. */
    get nothingToRun() {
        return !this.willHarden && !this.fullSetupRuns;
    }

    /** Whether Full Setup runs alone, as the dialog then says. */
    get fullSetupAlone() {
        return !this.willHarden && !this.forcedHardening && this.fullSetupRuns;
    }

    /**
     * What preparing a prepared server does, or "" on one that is not.
     *
     * @returns {string}
     */
    get preparedText() {
        if (this.hardeningOnly) {
            return _t("This server is already prepared: only the hardening will be re-applied.");
        }
        if (this.nothingToRun) {
            return _t(
                "This server is already prepared: with the hardening off, there is nothing to run."
            );
        }
        if (this.state.preflight?.already_prepared && this.fullSetupRuns) {
            return _t(
                "This server is set up but was never hardened: Full Setup runs again after the hardening."
            );
        }
        return "";
    }

    /** When Full Setup runs, and why only then, as one sentence. */
    get fullSetupWhenText() {
        return _t(
            "Full Setup runs only where it is needed: on a server not set up yet, not compatible, with saved settings not applied yet, or hardened for the first time."
        );
    }

    /** Whether running instances may be cut by what runs now. */
    get interruptsInstances() {
        const pf = this.state.preflight;
        return !!pf && pf.running_instances > 0 && (this.willHarden || this.fullSetupRuns);
    }

    /** What Full Setup does to the instances on the server. */
    get proxyRestartText() {
        return _t(
            "Full Setup restarts the proxy: every instance on this server is usually unavailable for a few seconds."
        );
    }

    /** Whether this is the host's first hardening (Docker restarts). */
    get firstRunWarning() {
        const pf = this.state.preflight;
        // live-restore is not active before the first run, so restarting
        // Docker stops the running containers; "hardened before" is the
        // closest thing to knowing the daemon.json the panel has.
        return !!pf && this.willHarden && !pf.has_hardened_before;
    }

    /**
     * Whether the dialog is on its trust step: the host's SSH key is not
     * trusted, or the dialog was opened to trust it again.
     */
    get onTrustStep() {
        const pf = this.state.preflight;
        return !!pf && (!pf.has_known_hosts_key || this.state.trustStep);
    }

    /** The key the server presents, on the trust step, or null. */
    get presentedKey() {
        return this.state.preflight?.presented_key || null;
    }

    /**
     * The key trusted before, when the one presented now is another.
     *
     * The one revoked last (a rebuild, an endpoint change, a key the
     * server stopped presenting), or else the one trusted now; ``""``
     * when there was none or it is the same.
     *
     * @returns {string}
     */
    get previousFingerprint() {
        const key = this.presentedKey;
        const previous = key?.revoked_fingerprint || key?.trusted_fingerprint || "";
        return previous && key.fingerprint && previous !== key.fingerprint ? previous : "";
    }

    /** "This key differs from the one trusted before (…)", or "". */
    get keyDiffersText() {
        const previous = this.previousFingerprint;
        if (!previous) {
            return "";
        }
        return _t("This key differs from the one trusted before (%(fingerprint)s).", {
            fingerprint: previous,
        });
    }

    /** The dialog's title while it only trusts the key. */
    get trustTitle() {
        return _t("Trust the SSH key of %(host)s", { host: this.props.hostName });
    }

    /** Whether "Trust and continue" may be clicked now. */
    get canTrust() {
        return (
            this.onTrustStep
            && !!this.presentedKey?.fingerprint
            && !this.state.trusting
        );
    }

    /**
     * What the preflight says about who can open SSH afterwards.
     *
     * Only the hardening changes who can: without it, nothing to say.
     */
    get sshAccess() {
        if (!this.willHarden) {
            return null;
        }
        return this.state.preflight?.ssh_access || null;
    }

    /** The banner's severity: a warning where SSH is open or panel-only. */
    get sshAccessLevel() {
        const state = this.sshAccess?.state;
        return state === "open" || state === "panel_only" ? "warning" : "info";
    }

    /**
     * Who will be able to open SSH, as one sentence to translate.
     *
     * The addresses are placeholders of the sentence, never terms of
     * their own around it, so a translation can put them where its
     * grammar wants them.
     *
     * @returns {string}
     */
    get sshAccessText() {
        const access = this.sshAccess;
        if (!access) {
            return "";
        }
        const panel = access.panel_ip;
        switch (access.state) {
            case "open":
                return _t(
                    "SSH on this server will stay open to any address. Only key logins are accepted, and fail2ban bans for an hour any address that fails three times within ten minutes."
                );
            case "edge":
                return _t(
                    "Only IncubaCloud and this panel's server can open SSH on this server: a server IncubaCloud provides admits no other address."
                );
            case "panel_only":
                if (access.person === "allowed") {
                    return _t(
                        "Only this panel's server (%(panel)s) will be able to open SSH on this server. Any other address will be refused.",
                        { panel }
                    );
                }
                return _t(
                    "Only this panel's server (%(panel)s) will be able to open SSH on this server. Any other address, yours included, will be refused.",
                    { panel }
                );
            default: {
                const list = (access.entries || []).join(", ");
                if (!panel) {
                    return _t(
                        "Only this panel's server and these addresses will be able to open SSH on this server: %(list)s.",
                        { list }
                    );
                }
                return _t(
                    "Only this panel's server (%(panel)s) and these addresses will be able to open SSH on this server: %(list)s.",
                    { panel, list }
                );
            }
        }
    }

    /** Whether to offer the asker's own address: the server says it can. */
    get showAllowMyIp() {
        return this.sshAccess?.person === "offer";
    }

    /** The "Also allow my IP" box's label, with the address it adds. */
    get allowMyIpLabel() {
        return _t("Also allow my IP (%(ip)s)", { ip: this.sshAccess?.person_ip || "" });
    }

    /**
     * Why the asker's address is not offered, when it is not.
     *
     * @returns {string} ``""`` when there is nothing to say
     */
    get sshPersonNote() {
        const access = this.sshAccess;
        switch (access?.person) {
            case "allowed":
                return _t("Your IP (%(ip)s) is already allowed.", { ip: access.person_ip });
            case "unknown":
                return _t(
                    "This panel cannot tell your public address, so it cannot offer to allow it."
                );
            case "family":
                return _t(
                    "This panel sees you over %(fam)s (%(ip)s), but SSH to this server goes over %(fam_host)s, so allowing that address would not let you in.",
                    {
                        fam: access.person_family,
                        ip: access.person_ip,
                        fam_host: access.host_family,
                    }
                );
            default:
                return "";
        }
    }

    /** Whether the primary action may be clicked now. */
    get canSubmit() {
        return (
            !!this.state.preflight
            && !this.state.preflight.has_active_job
            && !this.onTrustStep
            && !this.nothingToRun
            && !this.state.submitting
            && this.prodConfirmOk
        );
    }

    // ── Actions ────────────────────────────────────────────────────

    /**
     * Trust the key shown, and only that one, then go on.
     *
     * The fingerprint the person compared goes as ``expected_fingerprint``:
     * a server presenting another key by now is refused and nothing is
     * trusted. Either way the preflight is asked again: once trusted, for
     * the compatibility check and the rest; refused, for the key the
     * server presents now, shown with the refusal. Opened only to trust
     * the key (``trust``), the dialog closes once it is trusted unless
     * ``onKeyTrusted`` answers that the preparation follows.
     */
    async trustKey() {
        if (!this.canTrust) return;
        this.state.trusting = true;
        this.state.trustError = "";
        try {
            const res = await rpc("/cloud/trust_host_key", {
                host_id: this.props.hostId,
                expected_fingerprint: this.presentedKey.fingerprint,
            });
            if (res?.ok) {
                const goOn = this.props.onKeyTrusted?.(res);
                if (this.props.trust && !goOn) {
                    this.props.onClose();
                    return;
                }
                this.state.trustStep = false;
            } else {
                this.state.trustError = res?.error || _t("Failed to trust SSH host key.");
            }
        } catch {
            this.state.trustError = _t("Failed to trust SSH host key.");
        } finally {
            this.state.trusting = false;
        }
        await this._loadPreflight();
    }

    /** Close the dialog unless a request is in flight. */
    cancel() {
        if (this.state.submitting) return;
        this.props.onClose();
    }

    /** Close when the backdrop itself is clicked. */
    onOverlayClick(ev) {
        if (ev.target.classList.contains("ic-modal-overlay")) {
            this.cancel();
        }
    }

    /**
     * Queue the preparation: the hardening and Full Setup, the hardening
     * alone on a prepared server, or Full Setup alone.
     *
     * With the hardening, ``/cloud/apply_host_hardening`` queues both as
     * one chain where Full Setup runs (``chain_full_setup``), and the
     * hardening alone where it does not; the route decides with the same
     * rule, and never adds a Full Setup the dialog did not announce. With
     * "Also allow my IP" ticked, the address the box
     * showed goes along; the server adds it to the host's SSH list only
     * if it is still the asker's, and answers with the list as stored,
     * which is handed to ``onApplied`` for the page to keep. Without the
     * hardening, Full Setup is queued as the job it is.
     */
    async prepare() {
        if (!this.canSubmit) return;
        this.state.submitting = true;
        try {
            if (!this.willHarden) {
                const jobId = await this.orm.call(
                    'cloud.job', 'enqueue', [this.props.hostId, false, 'full_setup'],
                );
                await announceJob(this.env.toast, jobId);
                this.props.onApplied?.([jobId]);
                this.props.onClose();
                return;
            }
            const params = {
                host_id: this.props.hostId,
                chain_full_setup: this.fullSetupRuns,
            };
            if (this.showAllowMyIp && this.state.allowMyIp) {
                params.allow_ip = this.sshAccess.person_ip;
            }
            const res = await rpc("/cloud/apply_host_hardening", params);
            if (res?.ok) {
                // The hardening, first of the chain: started, or queued
                // behind the host's job.
                await announceJob(this.env.toast, res.job_ids?.[0]);
                this.props.onApplied?.(res.job_ids || [], res.allowed_ssh_ips);
                this.props.onClose();
            } else {
                this.state.error = res?.error || _t("Failed to queue.");
            }
        } catch (e) {
            this.state.error = e?.data?.message || _t("Failed to queue the preparation.");
        } finally {
            this.state.submitting = false;
        }
    }
}
