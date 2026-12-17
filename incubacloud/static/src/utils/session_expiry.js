/**
 * watchSessionExpiry — a call that finds the session gone takes the
 * browser to the sign-in, which brings it back to the same page.
 *
 * Every call of the panel goes through Odoo's ``rpc``, which announces
 * each answer on ``rpcBus``: one listener there covers every page, the
 * polls and the header's calls, here and in the layers above. Before
 * it, each page caught the error and showed "Session expired" with a
 * Retry that could only fail again.
 *
 * ``/web/login`` is the sign-in in every mode: the form on a panel of
 * its own and at the manager, and on a tenant's panel the redirect to
 * the manager's sign-in, which keeps ``redirect`` in its state. Either
 * way the browser comes back to the page it left.
 *
 * Several calls fail together (the page's, a poll, the header's): the
 * first one leaves, the rest find the browser already leaving. A
 * session that dies again as soon as it is made would send the browser
 * round in a loop, most of all where the sign-in needs no click (a
 * tenant's panel): back from the sign-in less than ``LOOP_WINDOW_MS``
 * ago, the page stays with the error it shows today.
 */
import { browser } from "@web/core/browser/browser";
import { rpcBus } from "@web/core/network/rpc";

/** The exception Odoo answers a call with when the session is gone. */
const SESSION_EXPIRED = "odoo.http.SessionExpiredException";
/** Where this tab keeps the time it was last sent to the sign-in. */
export const SENT_AT_KEY = "ic-session-expired-sent-at";
/** An expiry this soon after the last trip to the sign-in is a loop. */
export const LOOP_WINDOW_MS = 60 * 1000;

/**
 * The sign-in, asked to come back to *location*.
 *
 * @param {{pathname: string, search: string, hash: string}} location
 * @returns {string}
 */
export function loginUrl(location) {
    const back = `${location.pathname}${location.search}${location.hash}`;
    return `/web/login?redirect=${encodeURIComponent(back)}`;
}

/**
 * Send the browser to the sign-in on the first call that finds the
 * session expired.
 *
 * @param {object} [options] the defaults are the page's own; a test
 *     passes its own
 * @param {import("@odoo/owl").EventBus} [options.bus] where ``rpc``
 *     announces its answers
 * @param {Storage} [options.storage] the tab's storage, which remembers
 *     the last trip to the sign-in across it
 * @param {{pathname: string, search: string, hash: string}} [options.location]
 *     the page to come back to
 * @param {function(string): void} [options.go] leaves for a URL
 * @param {function(): number} [options.now] the time, in milliseconds
 * @returns {function(): void} stops watching
 */
export function watchSessionExpiry({
    bus = rpcBus,
    storage = browser.sessionStorage,
    location = browser.location,
    go = (url) => browser.location.assign(url),
    now = () => Date.now(),
} = {}) {
    let leaving = false;
    const onResponse = ({ detail }) => {
        if (leaving || detail?.error?.exceptionName !== SESSION_EXPIRED) {
            return;
        }
        const time = now();
        try {
            const last = Number(storage.getItem(SENT_AT_KEY));
            if (last && time - last < LOOP_WINDOW_MS) {
                return;
            }
            storage.setItem(SENT_AT_KEY, String(time));
        } catch {
            // No storage (a private window): no loop guard, still leave.
        }
        leaving = true;
        go(loginUrl(location));
    };
    bus.addEventListener("RPC:RESPONSE", onResponse);
    return () => bus.removeEventListener("RPC:RESPONSE", onResponse);
}
