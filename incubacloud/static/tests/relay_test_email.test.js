import { describe, expect, test } from "@odoo/hoot";
import { allowTranslations } from "@web/../tests/web_test_helpers";
import { InstanceDetail } from "@incubacloud/components/instance_detail/instance_detail";
import { setUserEmail, userEmailStore } from "@incubacloud/store/user_email";

/**
 * "Send test mail" goes to the asker's own address (GitHub issue #14):
 * without one the button says so and offers to add it, on the real
 * component's getters, without mounting it.
 *
 * @param {string} refusal the server's reason (``relay_test_refusal``)
 * @returns {object} the stand-in
 */
function relay(refusal = "") {
    allowTranslations();
    const ctx = Object.create(InstanceDetail.prototype);
    ctx.state = { inst: { relay_test_refusal: refusal } };
    ctx.userEmail = userEmailStore;
    return ctx;
}

describe("Send test mail and the user's own address", () => {
    test("without an address the note says so and offers to add one", () => {
        setUserEmail("");
        const ctx = relay();
        expect(ctx.relayTestNeedsEmail).toBe(true);
        expect(ctx.relayTestDisabledReason).toBe(
            "Your user has no e-mail address to send the test to.",
        );
    });

    test("with an address nothing holds the test back", () => {
        setUserEmail("me@example.org");
        const ctx = relay();
        expect(ctx.relayTestNeedsEmail).toBe(false);
        expect(ctx.relayTestDisabledReason).toBe("");
    });

    test("the server's reason comes first, with no offer", () => {
        setUserEmail("");
        const ctx = relay("Deploy the instance first.");
        expect(ctx.relayTestNeedsEmail).toBe(false);
        expect(ctx.relayTestDisabledReason).toBe("Deploy the instance first.");
    });

    test("before the config answered, no warning", () => {
        userEmailStore.loaded = false;
        userEmailStore.email = "";
        expect(relay().relayTestNeedsEmail).toBe(false);
    });

    test("the offer asks the header for the address", () => {
        setUserEmail("");
        const before = userEmailStore.editRequests;
        relay().addRelayTestEmail();
        expect(userEmailStore.editRequests).toBe(before + 1);
    });
});
