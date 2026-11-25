/** @odoo-module **/

import { reactive } from "@odoo/owl";

// The signed-in user's own e-mail address, where alerts and test mails
// go. ``/cloud/get_config`` fills it (``loaded``) and the notification
// preferences change it. ``editRequests`` grows each time a page asks the
// header to open the address (``askForEmail``); the header watches it.
export const userEmailStore = reactive({ loaded: false, email: "", editRequests: 0 });

/**
 * Record the address ``/cloud/get_config`` or a save answered.
 *
 * @param {string} email the address, "" for none
 */
export function setUserEmail(email) {
    userEmailStore.email = email || "";
    userEmailStore.loaded = true;
}

/** Ask the header to open the notification preferences on the address. */
export function askForEmail() {
    userEmailStore.editRequests += 1;
}
