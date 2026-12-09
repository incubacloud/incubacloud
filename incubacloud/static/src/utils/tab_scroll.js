/**
 * Keep the open tab of a scrolling tab bar clear of its fade.
 *
 * A tab bar (``.rl-tabs``) that scrolls fades out its sides
 * (``TABS_FADE`` wide), and the tab that is open, at an edge, ends
 * under the fade, or out of the bar when it was opened by the address.
 */

/** Width of the fade at each side of a scrolling tab bar, in pixels. */
export const TABS_FADE = 28;

/**
 * Scroll *bar* the least that leaves its open tab out of both fades.
 *
 * A bar that does not scroll, or one whose open tab is clear already, is
 * left as it is; the scroll stops at the bar's ends, where there is no fade.
 *
 * @param {HTMLElement} bar a ``.rl-tabs`` element
 * @returns {boolean} whether the bar was scrolled
 */
export function scrollActiveTabIntoView(bar) {
    const tab = bar.querySelector(".rl-tab.active");
    if (!tab || bar.scrollWidth <= bar.clientWidth) return false;
    const box = bar.getBoundingClientRect();
    const rect = tab.getBoundingClientRect();
    const before = bar.scrollLeft;
    if (rect.left < box.left + TABS_FADE) {
        bar.scrollLeft -= box.left + TABS_FADE - rect.left;
    } else if (rect.right > box.right - TABS_FADE) {
        bar.scrollLeft += rect.right - (box.right - TABS_FADE);
    }
    return bar.scrollLeft !== before;
}

/**
 * Watch the page and keep every tab bar's open tab in view.
 *
 * Runs :func:`scrollActiveTabIntoView` for the bar of a tab that becomes
 * the open one (``active`` class) and for the bars a render adds with one
 * already open (a page opened on a tab by ``?tab=``).
 *
 * The bars already in the page when it starts are seen to as well, and
 * again once the fonts are loaded: a page opened by its address is drawn
 * before this starts, and a bar that fits with a fallback font may not
 * with the real one.
 *
 * @param {HTMLElement} [root=document.body] where to watch
 * @returns {function} stops watching
 */
export function watchActiveTabs(root = document.body) {
    let stopped = false;
    const seeToAll = () => {
        if (!stopped) root.querySelectorAll(".rl-tabs").forEach(scrollActiveTabIntoView);
    };
    seeToAll();
    document.fonts?.ready.then(seeToAll);
    const observer = new MutationObserver((records) => {
        const bars = new Set();
        for (const record of records) {
            if (record.type === "attributes") {
                const tab = record.target;
                if (tab.classList.contains("rl-tab") && tab.classList.contains("active")) {
                    const bar = tab.closest(".rl-tabs");
                    if (bar) bars.add(bar);
                }
            } else {
                for (const node of record.addedNodes) {
                    if (node.nodeType !== Node.ELEMENT_NODE) continue;
                    const own = node.closest?.(".rl-tabs");
                    if (own) bars.add(own);
                    node.querySelectorAll?.(".rl-tabs").forEach((bar) => bars.add(bar));
                }
            }
        }
        bars.forEach(scrollActiveTabIntoView);
    });
    observer.observe(root, {
        subtree: true, childList: true, attributes: true, attributeFilter: ["class"],
    });
    return () => {
        stopped = true;
        observer.disconnect();
    };
}
