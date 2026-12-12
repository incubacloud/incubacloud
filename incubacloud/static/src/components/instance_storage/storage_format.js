import {_t} from "@web/core/l10n/translation";
import {agoText, parseUTC, userLocale} from "../../utils/dates";
import {formatBytes} from "../metrics/formatters";

/** Seconds in a day: the step of the daily readings. */
export const DAY_S = 86400;

/** Days each window of the chart reaches back, as the route names them. */
export const WINDOW_DAYS = {"90d": 90, "2y": 730};

/** The most names a warning about modules spells out. */
const MAX_NAMES = 5;

/**
 * A change of size over 30 days, signed: "+1.2 GiB in 30 days".
 *
 * @param {number|null} delta bytes gained (negative: lost); null when
 *   there is no reading from 30 days back to compare with
 * @returns {string} "" when there is nothing to compare
 */
export function formatDelta(delta) {
  if (delta === null || delta === undefined) {
    return "";
  }
  const text = formatBytes(delta);
  return _t("%s in 30 days", delta > 0 ? `+${text}` : text);
}

/**
 * How long ago a reading was taken, as the card says it.
 *
 * @param {string} measuredAt ISO instant of the reading
 * @param {string} readAt ISO instant the server answered at: the clock
 *   of the age, so a browser with a wrong clock does not skew it
 * @returns {string}
 */
export function measuredText(measuredAt, readAt) {
  const secs = Math.max(0, Math.floor((parseUTC(readAt) - parseUTC(measuredAt)) / 1000));
  return _t("Measured %s", agoText(secs));
}

/**
 * A date as the reader writes dates, without the time.
 *
 * @param {string} iso ISO instant
 * @returns {string}
 */
export function formatDay(iso) {
  return parseUTC(iso).toLocaleDateString(userLocale(), {
    year: "numeric", month: "short", day: "numeric",
  });
}

/**
 * The window of a chart: from the span back to the answer's instant.
 *
 * @param {string} windowKey ``90d`` or ``2y``
 * @param {string} readAt ISO instant the server answered at
 * @returns {{start: number, end: number}} unix seconds
 */
export function chartWindow(windowKey, readAt) {
  const end = Math.floor(parseUTC(readAt).getTime() / 1000);
  return {start: end - WINDOW_DAYS[windowKey] * DAY_S, end};
}

/**
 * The lines of the chart of the readings, as ``TimeSeriesChart`` takes
 * them.
 *
 * @param {Array<Object>} series the route's ``series``
 * @param {boolean} total one line adding database and filestore (the
 *   card) instead of one line for each (the details); see below for the
 *   readings with no filestore size
 * @returns {Array<Object>} ``[]`` when there are fewer than two readings:
 *   a line needs two points
 */
export function chartSeries(series, total) {
  if (!series || series.length < 2) {
    return [];
  }
  const at = (row) => Math.floor(parseUTC(row.measured_at).getTime() / 1000);
  if (total) {
    // A reading with no filestore size (it timed out, or could not be
    // read) would drop the line by the filestore's size: it is left out
    // while two others give the total. With fewer, the database alone.
    const known = series.filter((r) => r.filestore_bytes !== null && r.filestore_bytes !== undefined);
    const whole = known.length > 1;
    return [{
      name: _t("Storage"),
      label: _t("Storage"),
      role: "total",
      points: (whole ? known : series).map((r) => [at(r), r.db_bytes + (whole ? r.filestore_bytes : 0)]),
    }];
  }
  const lines = [{
    name: _t("Database"),
    label: _t("Database"),
    role: "database",
    points: series.map((r) => [at(r), r.db_bytes]),
  }];
  const filestore = series.filter((r) => r.filestore_bytes !== null && r.filestore_bytes !== undefined);
  if (filestore.length > 1) {
    lines.push({
      name: _t("Filestore"),
      label: _t("Filestore"),
      role: "filestore",
      points: filestore.map((r) => [at(r), r.filestore_bytes]),
    });
  }
  return lines;
}

/**
 * The first names of a list, and an ellipsis when there are more.
 *
 * @param {Array<string>} names
 * @returns {string}
 */
function shownNames(names) {
  return names.slice(0, MAX_NAMES).join(", ") + (names.length > MAX_NAMES ? ", …" : "");
}

/**
 * The warning about installed modules no repository line serves: the next
 * rebuild would fail, and Fit to installed proposes the lines.
 *
 * @param {Array<string>|null} names the route's ``uncovered_modules``
 * @returns {string} "" when there are none
 */
export function uncoveredModulesText(names) {
  if (!names || !names.length) {
    return "";
  }
  return _t(
    "%(n)s installed modules are not in the repositories: %(names)s. The next rebuild would fail.",
    {n: names.length, names: shownNames(names)},
  );
}

/**
 * The warning about installed modules whose code the instance does not
 * have at all: no line change fits them, so it offers no Fit. Those a
 * subfolder of one of its repositories holds are named with where they
 * are: declaring the subfolder on the line brings them.
 *
 * @param {Array<string>|null} names the route's ``missing_modules``
 * @param {Array<{name: string, alias: string, path: string}>|null} [hints]
 *     the route's ``missing_hints``
 * @returns {string} "" when there are none
 */
export function missingModulesText(names, hints) {
  if (!names || !names.length) {
    return "";
  }
  const text = _t(
    "%(n)s installed modules have no code in this instance: %(names)s. Add their repository, or uninstall them in Odoo.",
    {n: names.length, names: shownNames(names)},
  );
  if (!hints || !hints.length) {
    return text;
  }
  const where = shownNames(hints.map((h) => `${h.name} (${h.alias}/${h.path})`));
  // Outside the template literal: the term export misses a _t() inside one.
  const subfolders = _t(
    "Some are in subfolders of a repository: %(list)s. Add the subfolder to that repository and rebuild.",
    {list: where},
  );
  return `${text} ${subfolders}`;
}

/**
 * Why a reading cannot be asked for now.
 *
 * @param {string|null} blocked the route's ``measure_blocked``
 * @returns {string} "" when it can be asked for
 */
export function measureBlockedText(blocked) {
  if (blocked === "stopped") {
    return _t("Start the instance to measure it.");
  }
  if (blocked === "not_deployed") {
    return _t("This instance is not deployed, so there is nothing to measure yet.");
  }
  return "";
}
