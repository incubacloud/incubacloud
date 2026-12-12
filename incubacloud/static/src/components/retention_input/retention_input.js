import {Component} from "@odoo/owl";
import {_t} from "@web/core/l10n/translation";
import {RlSelect} from "../rl_select/rl_select";

/** The units a retention takes, as duplicity reads them, in the selector's order. */
export const RETENTION_UNITS = Object.freeze(["D", "W", "M", "Y"]);

/** A retention as stored: a count of at least one and its unit (``3M``). */
const RETENTION_RE = /^([1-9][0-9]*)([DWMY])$/;

/**
 * A retention as the number and the unit the inputs show.
 *
 * @param {string} value as stored (``3M``, ``14D``); anything else reads as
 *     no number, in months
 * @returns {{count: string, unit: string}}
 */
export function parseRetention(value) {
    const match = RETENTION_RE.exec((value || "").trim());
    return match ? {count: match[1], unit: match[2]} : {count: "", unit: "M"};
}

/**
 * A retention as it is stored, from the number and the unit typed: the
 * count as typed, so the server's rule (``valid_backup_retention``) and
 * the form's (``validators.retention``) refuse a wrong one.
 *
 * @param {string|number} count the number typed
 * @param {string} unit ``D``, ``W``, ``M`` or ``Y``
 * @returns {string}
 */
export function formatRetention(count, unit) {
    return `${String(count ?? "").trim()}${unit || "M"}`;
}

/**
 * A retention in words: «3 months», «1 week».
 *
 * @param {string} value as stored (``3M``)
 * @returns {string} the words, or the value as it is when it is not one
 */
export function retentionText(value) {
    const match = RETENTION_RE.exec((value || "").trim());
    if (!match) {
        return value || "";
    }
    const count = Number(match[1]);
    const one = count === 1;
    switch (match[2]) {
        case "D":
            return one ? _t("1 day") : _t("%(count)s days", {count});
        case "W":
            return one ? _t("1 week") : _t("%(count)s weeks", {count});
        case "M":
            return one ? _t("1 month") : _t("%(count)s months", {count});
        default:
            return one ? _t("1 year") : _t("%(count)s years", {count});
    }
}

/**
 * RetentionInput — how long backups are kept, as a number (at least one)
 * and a unit (days, weeks, months, years); stored as duplicity reads it
 * (``3M``). The backup destination's form and the instance's Backups tab
 * use it.
 *
 * Props:
 *   value     — the retention as stored (``3M``)
 *   onChange  — (value) => void, with the retention as stored
 *   id        — the number's id, for a ``<label for>``
 *   disabled  — read-only
 *   ariaInvalid     — the row is in error (aria-invalid on the number)
 *   ariaDescribedby — ids of the notes and errors under it
 */
export class RetentionInput extends Component {
    static template = "incubacloud.RetentionInput";
    static components = {RlSelect};
    static props = {
        value: {type: String, optional: true},
        onChange: {type: Function},
        id: {type: String, optional: true},
        disabled: {type: Boolean, optional: true},
        ariaInvalid: {type: Boolean, optional: true},
        ariaDescribedby: {type: String, optional: true},
    };

    /** @returns {{count: string, unit: string}} the value, as the inputs show it */
    get parts() {
        return parseRetention(this.props.value);
    }

    /** @returns {{value: string, label: string}[]} the unit selector's options */
    get unitOptions() {
        return [
            {value: "D", label: _t("days")},
            {value: "W", label: _t("weeks")},
            {value: "M", label: _t("months")},
            {value: "Y", label: _t("years")},
        ];
    }

    /**
     * The number typed: the retention with the unit shown.
     *
     * @param {Event} ev the number's input event
     */
    onCount(ev) {
        this.props.onChange(formatRetention(ev.target.value, this.unitShown));
    }

    /**
     * A unit chosen: the retention with the number shown.
     *
     * @param {string} unit ``D``, ``W``, ``M`` or ``Y``
     */
    onUnit(unit) {
        this.props.onChange(formatRetention(this.countShown, unit));
    }

    /**
     * The number shown, kept as typed when the value is not a retention yet
     * (``0M``, ``M``), so changing the unit does not drop it.
     *
     * @returns {string}
     */
    get countShown() {
        const raw = (this.props.value || "").trim();
        return this.parts.count || raw.replace(/[DWMY]$/, "");
    }

    /**
     * The unit shown, also while the number is still to fix.
     *
     * @returns {string}
     */
    get unitShown() {
        const raw = (this.props.value || "").trim();
        const last = raw.slice(-1);
        return RETENTION_UNITS.includes(last) ? last : this.parts.unit;
    }
}
