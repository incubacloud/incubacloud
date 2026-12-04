import { describe, expect, test } from "@odoo/hoot";
import { patchTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { browser } from "@web/core/browser/browser";
import { rpc } from "@web/core/network/rpc";
import { InstanceDetail } from "@incubacloud/components/instance_detail/instance_detail";

const PREFS = "/odoo/action-base.action_res_users_my/2";
const REFUSAL = "Your user has no e-mail address to send the test to. "
    + "Add one under My Preferences, in Odoo.";

/**
 * "Send test mail" goes to the asker's own address (GitHub issue #14):
 * the button never waits for one, the server refuses without it, and the
 * refusal's toast opens where the address is added. On the real
 * component's methods, without mounting it.
 *
 * @param {object} userInfo ``env.userInfo``: ``email`` and ``preferencesUrl``
 * @param {string} [refusal] the server's reason (``relay_test_refusal``)
 * @returns {object} the stand-in, with the error toasts it showed in ``errors``
 */
function relay(userInfo, refusal = "") {
    patchTranslations();
    const ctx = Object.create(InstanceDetail.prototype);
    ctx.props = { instance_id: 7 };
    ctx.state = { inst: { relay_test_refusal: refusal } };
    ctx._silentRefresh = () => {};
    ctx.errors = [];
    ctx.env = {
        userInfo,
        toast: {
            error(msg, action) { ctx.errors.push({ msg: String(msg), action }); },
        },
    };
    return ctx;
}

/** Make the test-mail route answer with the server's refusal. */
function refuseForTheAddress() {
    patchWithCleanup(rpc, {
        _rpc(url) {
            if (url === "/cloud/instance_relay_test_mail") {
                return Promise.resolve({ ok: false, error: REFUSAL });
            }
            return Promise.resolve({});
        },
    });
}

describe("Send test mail and the user's own address", () => {
    test("no address does not hold the button back", () => {
        const ctx = relay({ email: "", preferencesUrl: PREFS });
        expect(ctx.relayTestDisabledReason).toBe("");
    });

    test("the refusal's toast offers to open My Preferences", async () => {
        refuseForTheAddress();
        const opened = [];
        patchWithCleanup(browser.location, { assign: (url) => opened.push(url) });
        const ctx = relay({ email: "", preferencesUrl: PREFS });
        await ctx.sendRelayTestMail();
        expect(ctx.errors.length).toBe(1);
        expect(ctx.errors[0].msg).toBe(REFUSAL);
        expect(ctx.errors[0].action.label).toBe("Open My Preferences");
        ctx.errors[0].action.onClick();
        expect(opened).toEqual([PREFS]);
    });

    test("where the panel serves no link, the toast has no button", async () => {
        refuseForTheAddress();
        const ctx = relay({ email: "", preferencesUrl: "" });
        await ctx.sendRelayTestMail();
        expect(ctx.errors[0].msg).toBe(REFUSAL);
        expect(ctx.errors[0].action).toBe(undefined);
    });

    test("with an address, another refusal has no button", () => {
        expect(relay({ email: "me@example.org", preferencesUrl: PREFS }).relayTestEmailAction)
            .toBe(undefined);
    });
});
