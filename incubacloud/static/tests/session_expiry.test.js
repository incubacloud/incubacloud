import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { EventBus } from "@odoo/owl";
import { ConnectionLostError, makeErrorFromResponse } from "@web/core/network/rpc";
import {
    LOOP_WINDOW_MS,
    SENT_AT_KEY,
    loginUrl,
    watchSessionExpiry,
} from "@incubacloud/utils/session_expiry";

/**
 * watchSessionExpiry — a call that finds the session gone takes the
 * browser to the sign-in, which brings it back to the same page.
 *
 * Before it, each page caught the error and showed "Session expired"
 * with a Retry that could only fail again.
 */

/** The error Odoo answers a call with when the session is gone. */
function expired() {
    return makeErrorFromResponse({
        code: 100,
        message: "Odoo Session Expired",
        data: { name: "odoo.http.SessionExpiredException", message: "Session expired" },
    });
}

const PAGE = { pathname: "/cloud/projects/7/instances/9", search: "?tab=backups", hash: "" };

/**
 * Watch a bus of its own, at a fixed time, recording where it sends the browser.
 *
 * @param {object} [options] what ``watchSessionExpiry`` takes, over the defaults here
 * @returns {{bus: EventBus, sent: string[], stop: Function}}
 */
function watching(options = {}) {
    const bus = new EventBus();
    const sent = [];
    const stop = watchSessionExpiry({
        bus,
        storage: window.sessionStorage,
        location: PAGE,
        go: (url) => sent.push(url),
        now: () => 1_000_000,
        ...options,
    });
    return { bus, sent, stop };
}

/**
 * Answer a call on *bus* with *error*, as ``rpc`` does.
 *
 * @param {EventBus} bus
 * @param {Error} error
 */
function answer(bus, error) {
    bus.trigger("RPC:RESPONSE", { data: {}, settings: {}, error });
}

describe("watchSessionExpiry", () => {
    beforeEach(() => {
        window.sessionStorage.removeItem(SENT_AT_KEY);
    });

    test("a call on an expired session goes to the sign-in, back to this page", () => {
        const { bus, sent } = watching();
        answer(bus, expired());
        expect(sent).toEqual([
            "/web/login?redirect=%2Fcloud%2Fprojects%2F7%2Finstances%2F9%3Ftab%3Dbackups",
        ]);
        expect(window.sessionStorage.getItem(SENT_AT_KEY)).toBe("1000000");
    });

    test("calls that fail together go once", () => {
        // The page's calls, a poll and the header's: all answer at once.
        const { bus, sent } = watching();
        answer(bus, expired());
        answer(bus, expired());
        answer(bus, expired());
        expect(sent.length).toBe(1);
    });

    test("other errors and answers stay on the page", () => {
        const { bus, sent } = watching();
        answer(bus, makeErrorFromResponse({
            code: 200,
            message: "Odoo Server Error",
            data: { name: "odoo.exceptions.UserError", message: "No" },
        }));
        answer(bus, new ConnectionLostError("/cloud/get_projects"));
        bus.trigger("RPC:RESPONSE", { data: {}, settings: {}, result: {} });
        expect(sent).toEqual([]);
    });

    test("back from the sign-in and expired again at once: it stays", () => {
        // A session that dies as soon as it is made would send the
        // browser round in a loop: the page keeps its error instead.
        window.sessionStorage.setItem(SENT_AT_KEY, String(1_000_000 - 5_000));
        const { bus, sent } = watching();
        answer(bus, expired());
        expect(sent).toEqual([]);
    });

    test("a later expiry goes to the sign-in again", () => {
        window.sessionStorage.setItem(SENT_AT_KEY, String(1_000_000 - LOOP_WINDOW_MS - 1));
        const { bus, sent } = watching();
        answer(bus, expired());
        expect(sent.length).toBe(1);
    });

    test("stopped, it does nothing", () => {
        const { bus, sent, stop } = watching();
        stop();
        answer(bus, expired());
        expect(sent).toEqual([]);
    });
});

describe("loginUrl", () => {
    test("the panel's root", () => {
        expect(loginUrl({ pathname: "/cloud", search: "", hash: "" })).toBe(
            "/web/login?redirect=%2Fcloud"
        );
    });

    test("keeps the query and the hash", () => {
        expect(loginUrl({ pathname: "/cloud/hosts/5", search: "?a=1&b=2", hash: "#x" })).toBe(
            "/web/login?redirect=%2Fcloud%2Fhosts%2F5%3Fa%3D1%26b%3D2%23x"
        );
    });
});
