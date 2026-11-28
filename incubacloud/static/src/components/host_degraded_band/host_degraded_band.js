import { Component } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { formatNumber } from "../metrics/formatters";

/**
 * Write a size in GB as the reader's language writes decimals.
 *
 * @param {number} gb the size, rounded to one decimal by the server
 * @returns {string} e.g. "3.1" in English, "3,1" in Spanish, "10" for a
 *   whole number
 */
function formatGb(gb) {
    return formatNumber(gb || 0, 1);
}

/**
 * Why a host is degraded and what to do, under the host page's header.
 *
 * One line per cause the server reads from the host's open alerts
 * (``cloud.host._degraded_causes``): short of disk, with Docker Prune
 * beside it, and short of tools, with Prepare server. Nothing is drawn
 * without a cause, so the band goes as the alerts close. The buttons are
 * for whoever manages hosts, the gate of both jobs; Docker Prune waits
 * while the server's preparation is queued or running.
 */
export class HostDegradedBand extends Component {
    static template = "incubacloud.HostDegradedBand";
    static props = {
        /** The causes as ``/cloud/get_host`` serves them. */
        causes: { type: Array, optional: true },
        /** Whether the buttons are offered (the reader manages hosts). */
        canAct: { type: Boolean, optional: true },
        /** Whether a preparation of the host is queued or running. */
        preparing: { type: Boolean, optional: true },
        /** Whether a Docker Prune is being queued from this page. */
        pruneBusy: { type: Boolean, optional: true },
        /** Queue a Docker Prune of the host. */
        onPrune: { type: Function },
        /** Open the dialog that prepares the server. */
        onPrepare: { type: Function },
    };

    /**
     * The band's lines, one per known cause, in the server's order.
     *
     * @returns {{cause: string, what: string, todo: string}[]}
     */
    get lines() {
        return (this.props.causes || [])
            .map((cause) => HostDegradedBand.describe(cause))
            .filter(Boolean);
    }

    /**
     * Say what is wrong and what to do for one cause.
     *
     * @param {object} cause one of ``degraded_causes``
     * @returns {{cause: string, what: string, todo: string}|null} the
     *   line, or null for a cause this page does not know
     */
    static describe(cause) {
        if (cause.cause === "low_disk") {
            return {
                cause: "low_disk",
                // The readings' usage alerts fire on a disk that full
                // whatever its free GB: the percentage is the news there.
                what: cause.by_usage
                    ? _t("Low disk: %(used)s full (%(free)s GB free).", {
                          used: `${cause.used_pct}%`,
                          free: formatGb(cause.free_gb),
                      })
                    : _t("Low disk: %(free)s GB free (%(needed)s GB needed).", {
                          free: formatGb(cause.free_gb),
                          needed: formatGb(cause.needed_gb),
                      }),
                todo: _t("Free space (Docker's build cache, unused images) or grow the disk."),
            };
        }
        if (cause.cause === "missing_tools") {
            const tools = cause.tools || [];
            return {
                cause: "missing_tools",
                what: tools.length
                    ? _t("Missing tools: %s.", tools.join(", "))
                    : _t("Missing tools."),
                todo: _t("Prepare server installs them."),
            };
        }
        return null;
    }

    /** The title of Docker Prune: why it waits, when it does. */
    get pruneTitle() {
        return this.props.preparing
            ? _t("The server is being prepared: prune it once that finishes.")
            : _t("Remove Docker's build cache and the images no container uses");
    }
}
