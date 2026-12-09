import { describe, expect, test } from "@odoo/hoot";
import { scrollActiveTabIntoView, TABS_FADE, watchActiveTabs } from "@incubacloud/utils/tab_scroll";

/**
 * A 200 px tab bar of five 100 px tabs, the ``active``-th one open.
 *
 * @param {number} active index of the open tab
 * @returns {HTMLElement} the bar, in the page
 */
function makeBar(active) {
    const bar = document.createElement("div");
    bar.className = "rl-tabs";
    bar.style.cssText = "display:flex;overflow-x:auto;width:200px;";
    for (let i = 0; i < 5; i++) {
        const tab = document.createElement("button");
        tab.className = i === active ? "rl-tab active" : "rl-tab";
        // A box without height adds nothing to the bar's scrollable width.
        tab.style.cssText = "flex:none;width:100px;height:20px;padding:0;border:0;";
        bar.append(tab);
    }
    document.body.append(bar);
    return bar;
}

describe("scrollActiveTabIntoView", () => {
    test("a tab out of the bar is brought in, clear of the fade", () => {
        const bar = makeBar(3);
        expect(scrollActiveTabIntoView(bar)).toBe(true);
        const box = bar.getBoundingClientRect();
        const tab = bar.querySelector(".rl-tab.active").getBoundingClientRect();
        expect(tab.right).not.toBeGreaterThan(box.right - TABS_FADE + 0.5);
        bar.remove();
    });

    test("a tab at the right edge, half under the fade, is brought clear of it", () => {
        const bar = makeBar(1);
        expect(scrollActiveTabIntoView(bar)).toBe(true);
        const box = bar.getBoundingClientRect();
        const tab = bar.querySelector(".rl-tab.active").getBoundingClientRect();
        expect(tab.right).not.toBeGreaterThan(box.right - TABS_FADE + 0.5);
        bar.remove();
    });

    test("a tab already clear of both fades leaves the bar where it is", () => {
        const bar = makeBar(0);
        expect(scrollActiveTabIntoView(bar)).toBe(false);
        expect(bar.scrollLeft).toBe(0);
        bar.remove();
    });

    test("the last tab stops at the end of the bar", () => {
        const bar = makeBar(4);
        scrollActiveTabIntoView(bar);
        expect(bar.scrollLeft).toBe(bar.scrollWidth - bar.clientWidth);
        bar.remove();
    });

    test("a bar that fits is not scrolled", () => {
        const bar = makeBar(2);
        bar.style.width = "600px";
        expect(scrollActiveTabIntoView(bar)).toBe(false);
        bar.remove();
    });
});

describe("watchActiveTabs", () => {
    /** Let the observer's callback run. */
    const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

    test("a bar added later with its tab open is scrolled", async () => {
        const stop = watchActiveTabs();
        const bar = makeBar(3);
        await settle();
        expect(bar.scrollLeft).toBeGreaterThan(0);
        stop();
        bar.remove();
    });

    test("a tab that becomes the open one is scrolled to", async () => {
        const bar = makeBar(0);
        const stop = watchActiveTabs();
        const tabs = bar.querySelectorAll(".rl-tab");
        tabs[0].classList.remove("active");
        tabs[3].classList.add("active");
        await settle();
        expect(bar.scrollLeft).toBeGreaterThan(0);
        stop();
        bar.remove();
    });

    test("a bar already in the page when it starts is scrolled", () => {
        const bar = makeBar(3);
        const stop = watchActiveTabs();
        expect(bar.scrollLeft).toBeGreaterThan(0);
        stop();
        bar.remove();
    });

    test("a bar inside a block added later is scrolled", async () => {
        const stop = watchActiveTabs();
        const block = document.createElement("div");
        document.body.append(block);
        const bar = makeBar(3);
        block.append(bar);
        await settle();
        expect(bar.scrollLeft).toBeGreaterThan(0);
        stop();
        block.remove();
    });
});
