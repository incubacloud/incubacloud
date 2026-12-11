/** A line under the instance's retention editor when the instance archives
 *  continuously.
 *
 *  A retention saved on the instance applies at its next rebuild, but the
 *  recovery window is read from it by the nightly cleanup, so a shorter
 *  period drops the oldest minutes from the next night. The line says so
 *  next to the note that speaks of the rebuild.
 */
import { Component, onWillStart, useState } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";

export class PitrRetentionNote extends Component {
    static template = "incubacloud_pitr.PitrRetentionNote";
    static props = { instanceId: Number };

    setup() {
        this.state = useState({ enabled: false });
        onWillStart(() => this.load());
    }

    /** Read whether the instance archives continuously; a failed read
     *  shows nothing rather than an error under a note. */
    async load() {
        try {
            const data = await rpc("/cloud/pitr/status", {
                instance_id: this.props.instanceId,
            });
            this.state.enabled = !!(data.ok && data.enabled);
        } catch (_e) {
            this.state.enabled = false;
        }
    }
}
