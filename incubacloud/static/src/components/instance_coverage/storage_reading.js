import {rpc} from "@web/core/network/rpc";
import {_t} from "@web/core/l10n/translation";
import {MEASURE_POLL_CAP_MS, MEASURE_POLL_MS} from "../instance_storage/instance_storage";

/**
 * Whether a reading was taken after another one.
 *
 * A reading that fails stores nothing and ends all the same, quietly: the
 * waiter learns it only because the latest reading is still the one it
 * had before.
 *
 * @param {string|null|undefined} measuredAt ISO instant of the reading now
 * @param {string|null|undefined} before ISO instant of the one before;
 *   none when there was none
 * @returns {boolean}
 */
export function readAfter(measuredAt, before) {
  if (!measuredAt) {
    return false;
  }
  return !before || Date.parse(measuredAt) > Date.parse(before);
}

/**
 * Queue a reading of an instance's storage and wait until it ends.
 *
 * The job is hidden and the bus does not announce it, so this asks
 * ``/cloud/get_instance_storage`` every few seconds, like the Storage
 * card, until it answers no reading in progress, up to the card's cap.
 * A reading that failed ends too: the caller compares ``measuredAt`` with
 * the reading it had (``readAfter``).
 *
 * @param {number} instanceId the instance
 * @param {function(): boolean} [isAlive] false once whoever waits is gone
 * @returns {Promise<{ok: boolean, error: string, measuredAt: (string|null)}>}
 *   ``ok`` when the reading ended, with ``measuredAt`` the latest reading's
 *   instant then; otherwise ``error`` says why not ("" when the caller left)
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
      return {ok: true, error: "", measuredAt: answer.latest?.measured_at || null};
    }
    if (waited >= MEASURE_POLL_CAP_MS) {
      return {ok: false, error: _t("The reading is taking longer than usual. Try again in a few minutes.")};
    }
    await new Promise((resolve) => setTimeout(resolve, MEASURE_POLL_MS));
  }
  return {ok: false, error: ""};
}
