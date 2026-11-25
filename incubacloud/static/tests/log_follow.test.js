import { describe, expect, test } from "@odoo/hoot";
import { createLogFollower, isAtBottom } from "@incubacloud/utils/log_follow";

/** A scroll container with a fixed height that grows as lines are added. */
function makeLog({ height = 200, lines = 0, lineHeight = 20 } = {}) {
    const el = document.createElement("div");
    Object.assign(el.style, { height: `${height}px`, overflowY: "auto" });
    document.body.appendChild(el);
    const log = {
        el,
        add(n) {
            for (let i = 0; i < n; i++) {
                const line = document.createElement("div");
                line.style.height = `${lineHeight}px`;
                el.appendChild(line);
            }
        },
        /** Scroll as the person would, and let the scroll event fire. */
        async scrollTo(top) {
            el.scrollTop = top;
            el.dispatchEvent(new Event("scroll"));
        },
    };
    log.add(lines);
    return log;
}

describe("isAtBottom", () => {
    test("true at the bottom and within the threshold, false above it", () => {
        const { el } = makeLog({ lines: 100 });
        el.scrollTop = el.scrollHeight;
        expect(isAtBottom(el)).toBe(true);
        el.scrollTop = el.scrollHeight - el.clientHeight - 10;
        expect(isAtBottom(el)).toBe(true);
        el.scrollTop = 0;
        expect(isAtBottom(el)).toBe(false);
    });
});

describe("createLogFollower", () => {
    test("a long log opens at the bottom", () => {
        const log = makeLog({ lines: 5000 });
        const follower = createLogFollower(log.el);
        follower.follow();
        expect(log.el.scrollTop + log.el.clientHeight).toBe(log.el.scrollHeight);
        expect(follower.isFollowing()).toBe(true);
    });

    test("it keeps following new lines while at the bottom", async () => {
        const log = makeLog({ lines: 100 });
        const follower = createLogFollower(log.el);
        follower.follow();
        for (let i = 0; i < 3; i++) {
            log.add(50);
            follower.follow();
            await log.scrollTo(log.el.scrollTop);
            expect(log.el.scrollTop + log.el.clientHeight).toBe(log.el.scrollHeight);
        }
        expect(follower.isFollowing()).toBe(true);
    });

    test("scrolling up stops the following", async () => {
        const log = makeLog({ lines: 500 });
        const follower = createLogFollower(log.el);
        follower.follow();
        await log.scrollTo(1000);
        expect(follower.isFollowing()).toBe(false);
        log.add(50);
        follower.follow();
        expect(log.el.scrollTop).toBe(1000);
    });

    test("coming back to the bottom resumes the following", async () => {
        const log = makeLog({ lines: 500 });
        const follower = createLogFollower(log.el);
        follower.follow();
        await log.scrollTo(1000);
        expect(follower.isFollowing()).toBe(false);
        await log.scrollTo(log.el.scrollHeight);
        expect(follower.isFollowing()).toBe(true);
        log.add(50);
        follower.follow();
        expect(log.el.scrollTop + log.el.clientHeight).toBe(log.el.scrollHeight);
    });
});
