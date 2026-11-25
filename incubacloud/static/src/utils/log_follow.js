/**
 * Follow mode of a scrolling log, as in a terminal: the view sits at the
 * bottom and keeps following new lines until the person scrolls up, and
 * follows again once they are back at the bottom.
 *
 * Plain ES module with no Odoo imports: the standalone job log page loads
 * it directly, and the unit tests import it the same way.
 */

/** Distance in px from the bottom that still counts as being at the bottom. */
export const FOLLOW_THRESHOLD = 32;

/**
 * Whether a scroll container is at (or within `threshold` px of) its bottom.
 *
 * @param {{scrollHeight: number, scrollTop: number, clientHeight: number}} el
 * @param {number} [threshold]
 * @returns {boolean}
 */
export function isAtBottom(el, threshold = FOLLOW_THRESHOLD) {
    return el.scrollHeight - el.scrollTop - el.clientHeight < threshold;
}

/**
 * Attach follow mode to a scroll container.
 *
 * It starts following. Every scroll event re-reads whether the view is at
 * the bottom, so scrolling up stops the following and coming back resumes
 * it. `follow()` jumps to the bottom instantly (never smoothly: a smooth
 * scroll over a long log fires scroll events on the way, which read as the
 * person scrolling up) and does nothing while following is stopped.
 *
 * @param {HTMLElement} el scroll container
 * @param {number} [threshold]
 * @returns {{follow: function(): void, isFollowing: function(): boolean}}
 */
export function createLogFollower(el, threshold = FOLLOW_THRESHOLD) {
    let following = true;
    el.addEventListener("scroll", () => {
        following = isAtBottom(el, threshold);
    });
    return {
        /** Scroll to the last line when following. */
        follow() {
            if (following) {
                el.scrollTop = el.scrollHeight;
            }
        },
        /** @returns {boolean} whether new lines will be followed. */
        isFollowing() {
            return following;
        },
    };
}
