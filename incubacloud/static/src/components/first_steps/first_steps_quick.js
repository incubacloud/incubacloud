/** @odoo-module **/
import { Component, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { rpc } from "@web/core/network/rpc";
import { RlSelect } from "../rl_select/rl_select";

/** The route «Create my Odoo» and Retry call. */
export const CREATE_ODOO_ROUTE = "/cloud/first_steps/create_odoo";

/**
 * Ask the panel to make what is missing of the first Odoo: its project,
 * its production and its deploy.
 *
 * @param {object} params - ``{project_id, instance_id}`` of what the card
 *     shows, with ``{name, odoo_version}`` from a form that asks for them
 * @returns {Promise<object|null>} the route's answer, ``null`` when the
 *     call failed without one (a server error, or a request Odoo repeated
 *     until it gave up)
 */
export async function createMyOdoo(params) {
    try {
        return (await rpc(CREATE_ODOO_ROUTE, params, { silent: true })) || null;
    } catch {
        return null;
    }
}

/**
 * The short form of the ``deploy`` step: a name and a series when there is
 * no project, the server the panel chose, and «Create my Odoo».
 *
 * Drawn inside the step's ``li`` while ``step.quick.phase`` is ``form``.
 * It never navigates: once the panel answers it hands the new state to
 * ``onState``, and ``onCreated`` refreshes what the home page lists. The
 * step's other actions (More options, or the page of what exists) are
 * drawn beside the button and run by ``runAction``.
 */
export class FirstStepsQuick extends Component {
    static template = "incubacloud.FirstStepsQuick";
    static components = { RlSelect };
    static props = {
        step: Object,
        actions: Array,
        noticeActions: Array,
        runAction: Function,
        onState: Function,
        onFailure: Function,
        onCreated: { type: Function, optional: true },
    };

    setup() {
        this.state = useState({
            name: "",
            version: this.quick.version || "",
            busy: false,
            error: "",
            field: null,
        });
    }

    /** @returns {object} the step's ``quick`` */
    get quick() {
        return this.props.step.quick || {};
    }

    /** @returns {object[]} the series offered, as the select takes them */
    get versionOptions() {
        return (this.quick.versions || []).map(([value, label]) => ({ value, label }));
    }

    /** @returns {string} where the new Odoo runs */
    get hostText() {
        return _t("It will run on %(server)s.", { server: this.quick.host_name || "" });
    }

    /** @returns {string} the project and series of a production that exists or is to be */
    get projectText() {
        return _t("In your project %(project)s, Odoo %(version)s.", {
            project: this.quick.project_name || "",
            version: this.quick.version || "",
        });
    }

    /** @returns {boolean} whether the button cannot be pressed */
    get disabled() {
        return this.state.busy || !!this.quick.blocked;
    }

    /** @returns {string} the button's words */
    get submitLabel() {
        return this.state.busy ? _t("Creating…") : _t("Create my Odoo");
    }

    /**
     * @param {string|null} field - ``name``, ``odoo_version`` or null
     * @returns {string} the error shown under that field, or under the button
     */
    errorFor(field) {
        return this.state.error && this.state.field === field ? this.state.error : "";
    }

    /** @param {string} value - the series picked */
    onVersion(value) {
        this.state.version = value;
    }

    /**
     * Send the form, from its button or Enter in a field (which the browser
     * turns into a click on the button). One request at a time; the
     * answer's state replaces the card's, and a refusal is said under its
     * field or under the button.
     *
     * @param {Event} [ev]
     */
    async submit(ev) {
        ev?.preventDefault();
        if (this.disabled) {
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        this.state.field = null;
        // What the card shows goes with the call: the panel refuses it when
        // the project or the production changed meanwhile.
        const params = {
            project_id: this.quick.project_id || false,
            instance_id: this.quick.instance_id || false,
            ...(this.quick.needs_name
                ? { name: this.state.name, odoo_version: this.state.version }
                : {}),
        };
        const answer = await createMyOdoo(params);
        this.state.busy = false;
        if (!answer || (!answer.ok && !answer.state)) {
            this.props.onFailure();
            return;
        }
        if (!answer.ok) {
            this.state.error = answer.error || "";
            this.state.field = answer.field || null;
        }
        this.props.onState(answer.state);
        if (answer.ok) {
            this.props.onCreated?.();
        }
    }
}
