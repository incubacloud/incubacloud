/**
 * Tests for the written confirmation on "Delete completely".
 *
 * Deleting an instance now takes its backups with it, so there is no
 * way back from that button and it asks for the instance name first.
 *
 * The name, not a fixed word like DELETE: the expensive mistake here is
 * almost never "I did not mean to delete", it is "I deleted the wrong
 * one" — two similarly named instances, the wrong tab. Typing the name
 * catches that; a fixed word catches nothing.
 *
 * And the match is exact — no trimming, no case folding. A barrier that
 * forgives is a barrier you clear on autopilot, which is the same
 * reflex the whole thing exists to interrupt.
 *
 * Why no mounting: ``removeConfirmed`` is a getter over
 * ``state.removeModal`` and nothing else, so the contract can be
 * asserted against a plain object without dragging in the bus/mail mock
 * stack (same reasoning as ic_confirm_dialog.test.js).
 */
import { describe, expect, test } from "@odoo/hoot";
import { allowTranslations } from "@web/../tests/web_test_helpers";
import { getTemplate } from "@web/core/templates";

import { InstanceDetail } from "@incubacloud/components/instance_detail/instance_detail";

/** Read the getter against a hand-made state, without mounting. */
function confirmedWith(typed, name = "prod-eu") {
    const stub = { state: { removeModal: { instance: { name }, typed } } };
    return Object.getOwnPropertyDescriptor(
        InstanceDetail.prototype, "removeConfirmed",
    ).get.call(stub);
}

describe("remove modal — written confirmation", () => {
    test("the exact name unlocks the button", () => {
        expect(confirmedWith("prod-eu")).toBe(true);
    });

    test("an empty box keeps it locked", () => {
        expect(confirmedWith("")).toBe(false);
    });

    test("a prefix of the name is not enough", () => {
        expect(confirmedWith("prod")).toBe(false);
    });

    test("a different case does not pass", () => {
        // Case folding here would let "PROD-EU" through for an
        // instance called "prod-eu" — and, worse, would blur two
        // instances whose names differ only in case.
        expect(confirmedWith("PROD-EU")).toBe(false);
    });

    test("surrounding whitespace does not pass", () => {
        // Trimming looks helpful and quietly widens what counts as a
        // match; a stray paste should be re-read, not accepted.
        expect(confirmedWith(" prod-eu ")).toBe(false);
    });

    test("another instance's name does not pass", () => {
        // The mistake this whole barrier is built for.
        expect(confirmedWith("prod-us")).toBe(false);
    });

    test("no open modal means nothing is confirmed", () => {
        const stub = { state: { removeModal: null } };
        const confirmed = Object.getOwnPropertyDescriptor(
            InstanceDetail.prototype, "removeConfirmed",
        ).get.call(stub);
        expect(confirmed).toBe(false);
    });
});

/**
 * The note the Remove dialog shows for an instance: the template's
 * ``t-if`` / ``t-elif`` / ``t-else`` paragraphs of the dialog, each
 * condition evaluated against the instance as the serializer sends it.
 * The page is not mounted (see above); the conditions are the shipped
 * ones, read from the template.
 */
function removeNoteFor(instance) {
    const state = { removeModal: { instance, typed: "" } };
    const notes = [...getTemplate("incubacloud.InstanceDetail").querySelectorAll(
        "p.ic-remove-note",
    )].filter((p) => {
        const cond = p.getAttribute("t-if") || p.getAttribute("t-elif") || "";
        return cond.includes("removeModal") || p.hasAttribute("t-else");
    });
    for (const note of notes) {
        const cond = note.getAttribute("t-if") ?? note.getAttribute("t-elif");
        // eslint-disable-next-line no-new-func
        if (cond === null || new Function("state", `return !!(${cond});`)(state)) {
            return note.textContent.replace(/\s+/g, " ").trim();
        }
    }
    return null;
}

describe("remove modal — what it says about the copy of the data", () => {
    test("an instance with the backup service promises the archive copy", () => {
        allowTranslations();
        const note = removeNoteFor({
            renders_backup_service: true,
            effective_backup_backend_id: 3,
            effective_backup_backend_name: "bucket",
        });
        expect(note.includes("a fresh full backup is taken now")).toBe(true);
    });

    test("one with a destination but no backup service keeps no copy", () => {
        allowTranslations();
        const note = removeNoteFor({
            renders_backup_service: false,
            effective_backup_backend_id: 3,
            effective_backup_backend_name: "bucket",
        });
        expect(note.includes("takes no backups of its own, so no copy of its data is kept")).toBe(true);
        expect(note.includes("a fresh full backup")).toBe(false);
    });

    test("one with no destination at all says what is destroyed", () => {
        allowTranslations();
        const note = removeNoteFor({
            renders_backup_service: false,
            effective_backup_backend_id: false,
        });
        expect(note.includes("has no backup destination")).toBe(true);
    });
});
