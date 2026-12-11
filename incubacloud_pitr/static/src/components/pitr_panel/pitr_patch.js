/** Puts the continuous recovery panel at the top of the Backups tab, and
 *  its note under the retention editor. */
import { InstanceDetail } from "@incubacloud/components/instance_detail/instance_detail";
import { PitrPanel } from "./pitr_panel";
import { PitrRetentionNote } from "../pitr_retention_note/pitr_retention_note";

InstanceDetail.components = Object.assign(
    InstanceDetail.components || {}, { PitrPanel, PitrRetentionNote },
);
