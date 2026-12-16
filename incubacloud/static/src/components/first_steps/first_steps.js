/** @odoo-module **/
import { Component, onWillUnmount, reactive, useEffect, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { rpc } from "@web/core/network/rpc";
import { createMyOdoo, FirstStepsQuick } from "./first_steps_quick";

// ── Extension registries ─────────────────────────────────────────────────────
// A layer opens a dialog of its own from a step (an action with
// ``client: true``) and hangs a header of its own over the steps.
const _actionHandlers = new Map();
let _headerComponent = null;

/**
 * Register what an action with ``client: true`` does when clicked.
 *
 * @param {string} code - the action's code, as ``cloud.first.steps._steps`` gives it
 * @param {function} handler - ``(env, action) => void``
 */
export function registerFirstStepAction(code, handler) {
    _actionHandlers.set(code, handler);
}

/**
 * Register the component drawn over the steps, with the state's ``header``
 * as its ``header`` prop. One at most: the last registered wins.
 *
 * @param {typeof Component|null} component
 */
export function registerFirstStepsHeader(component) {
    _headerComponent = component;
}

/** @returns {typeof Component|null} the header a layer registered, if any */
export function firstStepsHeader() {
    return _headerComponent;
}

// A deploy that waits for an alert leads to it: the alerts panel, open on it.
registerFirstStepAction("open_alert", (env, action) => env.openAlert(action.alert_id));

// ── Shared state ─────────────────────────────────────────────────────────────
// The home page's card, its link under the title and the entry of the user
// menu read the same answer of ``/cloud/first_steps``.
export const firstStepsStore = reactive({ loaded: false, data: { enabled: false } });

/**
 * Ask ``/cloud/first_steps`` again. A failure leaves the card out: the
 * home page works the same without it.
 *
 * @returns {Promise<object>} the state, ``{enabled: false}`` on a failure
 */
export async function loadFirstSteps() {
    try {
        firstStepsStore.data = (await rpc("/cloud/first_steps", {}, { silent: true }))
            || { enabled: false };
    } catch {
        firstStepsStore.data = { enabled: false };
    }
    firstStepsStore.loaded = true;
    return firstStepsStore.data;
}

/**
 * Close the card for the signed-in user, or open it again.
 *
 * @param {boolean} hidden - close it
 * @returns {Promise<object>} the state after the change
 */
export async function setFirstStepsHidden(hidden) {
    try {
        firstStepsStore.data = (await rpc("/cloud/first_steps/set_hidden", { hidden }))
            || { enabled: false };
    } catch {
        // Kept as it was: the click did nothing, the page goes on.
    }
    firstStepsStore.loaded = true;
    return firstStepsStore.data;
}

/**
 * Whether there is a way back to a card the user does not see now: it is
 * on, something is left and it does not show.
 *
 * @param {object} data - a state of ``/cloud/first_steps``
 * @returns {boolean}
 */
export function canReopenFirstSteps(data) {
    return !!(data && data.enabled && data.pending && !data.visible);
}

/** How often the card asks again while a step is in progress. */
export const PROGRESS_POLL_MS = 10 * 1000;
/**
 * For how long at most it asks, from the moment a step is in progress: a
 * new server's setup (an order, its hardening and a Full Setup of up to
 * an hour) and the deploy that follows, under one count. An OVH server
 * took 38 minutes, past the 30 asked before; a stuck job still ends it.
 */
export const PROGRESS_POLL_LIMIT_MS = 2 * 60 * 60 * 1000;

const STATE_LABELS = {
    done: () => _t("Done"),
    started: () => _t("Started"),
    failed: () => _t("Failed"),
    todo: () => _t("To do"),
};

/**
 * The first steps card of the home page.
 *
 * Draws the state ``/cloud/first_steps`` answers: the steps in order, the
 * one that comes next said in words and with the primary button, the
 * count, a layer's header. Folded to a line once the required steps are
 * done, which keeps in view what a done step offers; ``×`` closes it for
 * this user.
 *
 * Until Odoo is deployed the ``deploy`` step may draw the short form
 * (``FirstStepsQuick``). While a step is in progress (``progress``) the
 * card asks for its state again every ``PROGRESS_POLL_MS``, with the tab
 * in view and for ``PROGRESS_POLL_LIMIT_MS`` at most.
 */
export class FirstSteps extends Component {
    static template = "incubacloud.FirstSteps";
    static components = { FirstStepsQuick };
    static props = {
        // Called once «Create my Odoo» made something: the home page lists
        // its projects again.
        onCreated: { type: Function, optional: true },
    };

    setup() {
        this.store = useState(firstStepsStore);
        this.state = useState({ expanded: false, calling: "" });
        this.poll = { timer: null, since: 0 };
        useEffect(
            (progress) => {
                if (progress) {
                    this.startPolling();
                } else {
                    this.stopPolling();
                }
            },
            () => [this.hasProgress],
        );
        onWillUnmount(() => this.stopPolling());
    }

    /** @returns {object} the state drawn */
    get data() {
        return this.store.data || { enabled: false };
    }

    /** @returns {boolean} whether the card is drawn */
    get shown() {
        return !!(this.data.enabled && this.data.visible);
    }

    /** @returns {boolean} whether the steps are folded to one line */
    get folded() {
        return !!this.data.collapsed && !this.state.expanded;
    }

    /** @returns {typeof Component|null} a layer's header */
    get headerComponent() {
        return firstStepsHeader();
    }

    /** @returns {string} how many required steps are done */
    get countText() {
        return _t("%(done)s of %(required)s done", {
            done: this.data.done || 0,
            required: this.data.required || 0,
        });
    }

    /** @returns {string} the folded line: the count and the optional steps left */
    get foldText() {
        const left = this.data.optional_left || 0;
        const optional = left === 1
            ? _t("1 optional left")
            : _t("%(left)s optional left", { left });
        // The card's title says First steps just above.
        return `${this.countText} · ${optional}`;
    }

    /** @returns {string} the folded line's name, First steps said: the title is not in it */
    get foldLabel() {
        return _t("First steps: %(line)s", { line: this.foldText });
    }

    /** @returns {string} what follows an optional step's title */
    get optionalMark() {
        return ` ${_t("· optional")}`;
    }

    /**
     * @param {string} state - ``done``, ``started`` or ``todo``
     * @returns {string} what the state says in words
     */
    stepStateLabel(state) {
        return (STATE_LABELS[state] || STATE_LABELS.todo)();
    }

    /**
     * The done steps that offer something, which the folded line keeps in
     * view: what a layer gave a step to show once done (``done_actions``),
     * and a done step still in progress, whose help says what it waits for
     * until its actions come (a certificate being issued).
     *
     * @returns {object[]}
     */
    get results() {
        return (this.data.steps || []).filter(
            (step) => step.state === "done"
                && (this.stepActions(step).length || step.progress),
        );
    }

    /**
     * @param {object} step
     * @returns {string} what its state says in words: a layer's word for a
     *     done step (``done_label``), «Failed» for a step not done whose last
     *     attempt failed, else the state's own
     */
    stepStateText(step) {
        if (step.state === "done" && step.done_label) {
            return step.done_label;
        }
        if (step.state !== "done" && step.failed) {
            return this.stepStateLabel("failed");
        }
        return this.stepStateLabel(step.state);
    }

    /**
     * The buttons a step draws. Its actions but the short form's button
     * (``quick``), which the form draws; a layer leaves out one it knows
     * cannot be used now.
     *
     * @param {object} step
     * @returns {object[]}
     */
    stepActions(step) {
        return (step.actions || []).filter((action) => !action.quick);
    }

    /**
     * @param {object} step
     * @returns {boolean} whether the step draws the short form
     */
    quickForm(step) {
        return step.quick?.phase === "form";
    }

    /**
     * The actions offered beside the short form's notice. A layer leaves
     * out one it knows cannot be used now.
     *
     * @param {object} step
     * @returns {object[]}
     */
    quickNoticeActions(step) {
        return step.quick?.notice_actions || [];
    }

    /** @returns {boolean} whether a step shown is in progress */
    get hasProgress() {
        return !!(this.shown && (this.data.steps || []).some((step) => step.progress));
    }

    /** Ask for the state every ``PROGRESS_POLL_MS``, from now on. */
    startPolling() {
        if (this.poll.timer) {
            return;
        }
        this.poll.since = Date.now();
        this.poll.timer = setInterval(() => this.pollOnce(), PROGRESS_POLL_MS);
    }

    /** Stop asking. */
    stopPolling() {
        if (this.poll.timer) {
            clearInterval(this.poll.timer);
            this.poll.timer = null;
        }
    }

    /** One tick: nothing with the tab hidden, and an end after the limit. */
    pollOnce() {
        if (Date.now() - this.poll.since > PROGRESS_POLL_LIMIT_MS) {
            this.stopPolling();
            return;
        }
        if (document.hidden) {
            return;
        }
        loadFirstSteps();
    }

    /**
     * Put the state the panel answered in place of the card's.
     *
     * @param {object} data - a state of ``/cloud/first_steps``
     */
    setData(data) {
        firstStepsStore.data = data || { enabled: false };
        firstStepsStore.loaded = true;
    }

    /** A call that failed without an answer: say so and show what is left. */
    failed() {
        this.env.toast?.error(_t("Something went wrong. Check the steps below."));
        loadFirstSteps();
    }

    /**
     * Run an action that calls «Create my Odoo» again (``call``): Retry,
     * with the project and the production it retries (``params``). Its
     * button is busy meanwhile; a refusal is said in a toast.
     *
     * @param {object} action
     */
    async callAction(action) {
        if (this.state.calling) {
            return;
        }
        this.state.calling = action.code;
        try {
            const answer = await createMyOdoo(action.params || {});
            if (!answer || (!answer.ok && !answer.state)) {
                this.failed();
                return;
            }
            if (!answer.ok && answer.error) {
                this.env.toast?.error(answer.error);
            }
            this.setData(answer.state);
        } finally {
            this.state.calling = "";
        }
    }

    /**
     * @param {object} step
     * @param {number} index - the action's place in the step
     * @returns {string} the button's classes: primary only for the next step's first
     */
    actionClass(step, index) {
        const primary = step.code === this.data.next && index === 0;
        return `rl-btn ${primary ? "rl-btn-primary" : "rl-btn-ghost"} ic-fs-action`;
    }

    /**
     * Run an action: a page of the panel, an address in a new tab, what
     * a layer registered, or «Create my Odoo» again.
     *
     * @param {object} action - ``{code, label, route, params}``,
     *     ``{code, label, url}``, ``{code, label, client: true}`` or
     *     ``{code, label, call: true}``
     */
    runAction(action) {
        if (action.call) {
            this.callAction(action);
            return;
        }
        if (action.url) {
            // Only a web address: never a script the state could carry.
            if (/^https?:\/\//i.test(action.url)) {
                window.open(action.url, "_blank", "noopener,noreferrer");
            }
            return;
        }
        if (action.client) {
            const handler = _actionHandlers.get(action.code);
            if (handler) {
                handler(this.env, action);
            }
            return;
        }
        this.env.navigate(action.route, action.params || {});
    }

    /** Unfold or fold the steps once the required ones are done. */
    toggleExpanded() {
        this.state.expanded = !this.state.expanded;
    }

    /** Close the card for this user; the home page offers the way back. */
    async hide() {
        await setFirstStepsHidden(true);
        // The card is gone: the link under the title takes the focus, once
        // the page is drawn again (the render waits for the next frame).
        requestAnimationFrame(() => document.querySelector(".ic-fs-reopen")?.focus());
    }
}
