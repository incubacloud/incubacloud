import {rpc} from "@web/core/network/rpc";
import {_t} from "@web/core/l10n/translation";
import {MEASURE_POLL_CAP_MS, MEASURE_POLL_MS} from "../instance_storage/instance_storage";

/**
 * Queue a reading of an instance's storage and wait until it ends.
 *
 * The job is hidden and the bus does not announce it, so this asks
 * ``/cloud/get_instance_storage`` every few seconds, like the Storage
 * card, until it answers no reading in progress, up to the card's cap.
 *
 * @param {number} instanceId the instance
 * @param {function(): boolean} [isAlive] false once whoever waits is gone
 * @returns {Promise<{ok: boolean, error: string}>} ``ok`` when the reading
 *   ended; otherwise ``error`` says why not ("" when the caller left)
 */
export async function measureAndWait(instanceId, isAlive = () => true) {
  let started;
  try {
    started = await rpc("/cloud/measure_instance_storage", {instance_id: instanceId});
  } catch {
    return {ok: false, error: _t("Could not measure the storage of this instance")};
  }
  if (!started.ok) {
    return {ok: false, error: started.error};
  }
  for (let waited = 0; isAlive(); waited += MEASURE_POLL_MS) {
    let answer;
    try {
      answer = await rpc("/cloud/get_instance_storage", {
        instance_id: instanceId,
        window: "90d",
      });
    } catch {
      return {ok: false, error: _t("Could not read the storage of this instance")};
    }
    if (!answer.ok) {
      return {ok: false, error: answer.error};
    }
    if (!answer.measuring) {
      return {ok: true, error: ""};
    }
    if (waited >= MEASURE_POLL_CAP_MS) {
      return {ok: false, error: _t("The reading is taking too long. Try again later.")};
    }
    await new Promise((resolve) => setTimeout(resolve, MEASURE_POLL_MS));
  }
  return {ok: false, error: ""};
}
