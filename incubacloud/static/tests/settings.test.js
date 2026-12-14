import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { clear, click, edit, queryOne, waitFor } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { reactive } from "@odoo/owl";
import { patchTranslations, mountWithCleanup } from "@web/../tests/web_test_helpers";
import { relayIcon } from "@incubacloud/utils/icons";
import { _buildUrl, _parseRoute } from "@incubacloud/app/app";
import {
    changedKeys, changedValues, Settings, snapshot,
} from "@incubacloud/components/settings/settings";
import {
    blocksOf, fieldProblem, legacySection, sectionFor, sectionShown, settingField, settingsIndex,
    settingsMenu, settingsSections,
} from "@incubacloud/components/settings/settings_registry";
import {
    editDistance, fold, markMatch, scoreField, searchElsewhere, searchSettings, suggestion,
} from "@incubacloud/components/settings/settings_search";
import {
    centralAction, coreForm, CORE_PARTS, coreSaveVals, CoreSettingsBlock,
} from "@incubacloud/components/settings/core_settings_block";
import { SettingField, SettingRow } from "@incubacloud/components/settings_form/settings_form";
import { GithubSettingsBlock } from "@incubacloud/components/settings/github_settings_block";
import { logSizeProblem, looksLikeRange, rangesProblem } from "@incubacloud/components/settings/core_sections";
import {
    CORE_RATE_DEFAULTS,
    CoreRatesTab,
} from "@incubacloud/components/core_rates_tab/core_rates_tab";

/**
 * Settings (ESTANDAR-FORMULARIOS, option A): a menu of sections, one page
 * each, a search over one index of declared fields, and a save bar that
 * covers the page. The pieces are pure enough to test without mounting.
 */

// The labels are lazy translations, read here as text.
beforeEach(() => patchTranslations());

/** An env as the panel gives one: who may see what. */
const env = (features = {}) => ({ features, permissions: { can_manage_settings: true } });

describe("Settings — the menu", () => {
    test("core's groups and sections, in order", () => {
        const menu = settingsMenu(env());
        const ids = menu.map((g) => g.id);
        expect(ids.slice(0, 3)).toEqual(["platform", "integrations", "limits"]);
        const platform = menu[0].sections.map((s) => s.id);
        expect(platform).toEqual(["general", "instances", "logs", "edge"]);
        const integrations = menu[1].sections.map((s) => s.id);
        expect(integrations.slice(0, 3)).toEqual(["github", "git-providers", "monitoring"]);
        expect(menu[2].sections.map((s) => s.id)).toEqual(["rates"]);
    });

    test("Monitoring hides where the platform runs observability", () => {
        const ids = (features) => settingsMenu(env(features))
            .flatMap((g) => g.sections.map((s) => s.id));
        expect(ids({}).includes("monitoring")).toBe(true);
        expect(ids({ observability: { configure: false } }).includes("monitoring")).toBe(false);
    });

    test("a section shows the blocks registered for it", () => {
        expect(blocksOf("logs", env()).map((b) => b.key)).toEqual(["core-logs"]);
        expect(blocksOf("rates", env())[0].Component).toBe(CoreRatesTab);
        expect(blocksOf("github", env())[0].Component).toBe(GithubSettingsBlock);
    });

    test("the old tabs land on their sections", () => {
        expect(sectionFor(undefined, undefined)).toBe("general");
        expect(sectionFor("logs", "github")).toBe("logs");
        expect(sectionFor(undefined, "git_providers")).toBe("git-providers");
        expect(sectionFor(undefined, "rates")).toBe("rates");
        expect(legacySection("no-such-tab")).toBe(undefined);
    });

    test("each module names its own old tabs", () => {
        // Core names no section of another module: a tab is found only in
        // the section its module registered.
        for (const [id, section] of settingsSections.getEntries()) {
            if (section.legacyTab) {
                expect(legacySection(section.legacyTab)).toBe(id);
            }
        }
    });

    test("a section of a module absent or hidden opens the first", () => {
        const agents = settingsSections.get("agents", null);
        if (agents) {
            settingsSections.remove("agents");
        }
        try {
            expect(sectionShown("agents", undefined, env())).toBe("general");
            expect(sectionShown(undefined, "agents", env())).toBe("general");
        } finally {
            if (agents) {
                settingsSections.add("agents", agents);
            }
        }
        const hidden = env({ observability: { configure: false } });
        expect(sectionShown("monitoring", undefined, hidden)).toBe("general");
        expect(sectionShown("monitoring", undefined, env())).toBe("monitoring");
        expect(sectionShown("logs", undefined, env())).toBe("logs");
    });
});

describe("Settings — the URL", () => {
    test("a section and a field", () => {
        expect(_buildUrl("settings", {})).toBe("/cloud/settings");
        expect(_buildUrl("settings", { section: "logs" })).toBe("/cloud/settings/logs");
        expect(_buildUrl("settings", { section: "logs", field: "log_search_timeout_s" }))
            .toBe("/cloud/settings/logs#log_search_timeout_s");
        expect(_buildUrl("settings", { tab: "github" })).toBe("/cloud/settings/github");
    });

    test("the path names the section", () => {
        const { route, params } = _parseRoute("/cloud/settings/edge");
        expect(route).toBe("settings");
        expect(params.section).toBe("edge");
    });

    test("the page takes a section, a field and an old tab", () => {
        for (const name of ["section", "field", "tab"]) {
            expect(Settings.props[name].optional).toBe(true);
        }
    });
});

describe("Settings — the fields", () => {
    test("each is declared once, with a unique label", () => {
        const index = settingsIndex(env());
        const ids = index.map((f) => f.id);
        expect(new Set(ids).size).toBe(ids.length);
        const labels = index.map((f) => String(f.label));
        expect(new Set(labels).size).toBe(labels.length);
    });

    test("the three retentions no longer share a label", () => {
        expect(String(settingField("audit_log_retention_days").label)).toBe("Audit log retention");
        expect(String(settingField("job_retention_days").label)).toBe("Job retention");
        expect(String(settingField("job_log_retention_days").label)).toBe("Job log retention");
    });

    test("labels are in sentence case and carry no unit", () => {
        for (const field of settingsIndex(env())) {
            const label = String(field.label);
            expect(/\((days|hours|seconds|MB|%|EUR)\)$/.test(label)).toBe(false);
        }
    });

    test("every field the core forms hold is declared", () => {
        for (const keys of Object.values(CORE_PARTS)) {
            for (const key of keys) {
                expect(Boolean(settingField(key))).toBe(true);
            }
        }
        for (const key of Object.keys(CORE_RATE_DEFAULTS)) {
            expect(Boolean(settingField(key))).toBe(true);
        }
    });

    test("numbers are checked by their declaration", () => {
        const timeout = settingField("log_search_timeout_s");
        expect(fieldProblem(timeout, 3)).toBe("Must be 5 seconds or more.");
        expect(fieldProblem(timeout, 30)).toBe(null);
        expect(fieldProblem(timeout, "2.5")).toBe("Use a whole number.");
        const pct = settingField("default_backup_alert_threshold_pct");
        expect(fieldProblem(pct, 101)).toBe("Must be 100 or less.");
        expect(fieldProblem(pct, "")).toBe(null);
    });

    test("ranges and log sizes say how to fix them", () => {
        expect(looksLikeRange("198.51.100.0/24")).toBe(true);
        expect(looksLikeRange("2001:db8::/32")).toBe(true);
        expect(looksLikeRange("300.1.1.1")).toBe(false);
        expect(rangesProblem("198.51.100.0/24\n10.0.0.1")).toBe(null);
        expect(rangesProblem("198.51.100.0/24\nproxy")).toInclude("Not a range: proxy.");
        expect(logSizeProblem("10m")).toBe(null);
        expect(logSizeProblem("lots")).toInclude("such as 10m");
    });
});

describe("Settings — the search", () => {
    const index = settingsIndex(env());

    test("folds case and accents", () => {
        expect(fold("  Días  de RETENCIÓN ")).toBe("dias de retencion");
    });

    test("scores the label first, then synonyms, titles and help", () => {
        const field = {
            label: "Default backup destination", synonyms: ["s3"], blockTitle: "Backups",
            sectionTitle: "General", groupTitle: "Platform", help: "Used by production instances",
        };
        expect(scoreField(field, "default")).toBe(120);
        expect(scoreField(field, "backup")).toBe(100);
        expect(scoreField(field, "s3")).toBe(70);
        expect(scoreField(field, "platform")).toBe(50);
        expect(scoreField(field, "production")).toBe(30);
        expect(scoreField(field, "nothing")).toBe(0);
    });

    test("needs two characters", () => {
        expect(searchSettings(index, "b").total).toBe(0);
    });

    test("groups by section in the menu's order, three each", () => {
        const { total, groups } = searchSettings(index, "retention");
        expect(total > 3).toBe(true);
        const sections = groups.map((g) => g.section);
        expect(sections.indexOf("logs") >= 0).toBe(true);
        const logs = groups.find((g) => g.section === "logs");
        expect(logs.fields.length).toBe(3);
        expect(logs.fields.length + logs.more >= 3).toBe(true);
    });

    test("backup finds General's backup settings first", () => {
        // Backup downloads starts with the word, so its label ranks first.
        const { groups } = searchSettings(index, "backup");
        expect(groups[0].section).toBe("general");
        expect(groups[0].fields.map((f) => f.id).slice(0, 2)).toEqual([
            "backup_download_delivery", "default_backup_backend_id",
        ]);
    });

    test("a typo is offered the word it missed", () => {
        expect(searchSettings(index, "bakcup").total).toBe(0);
        expect(suggestion(index, "bakcup")).toBe("backup");
        expect(editDistance("bakcup", "backup")).toBe(2);
    });

    test("pages outside Settings are found too", () => {
        const entries = [{ key: "b", label: "Backup destinations", synonyms: ["s3"] }];
        expect(searchElsewhere(entries, "s3").length).toBe(1);
        expect(searchElsewhere(entries, "smtp").length).toBe(0);
    });

    test("marks the match in the label", () => {
        expect(markMatch("Default backup destination", "backup")).toEqual({
            before: "Default ", match: "backup", after: " destination",
        });
    });
});

describe("Settings — unsaved changes", () => {
    test("a snapshot tells what changed since", () => {
        const form = { a: 1, b: "x", c: [1] };
        const saved = snapshot(form);
        expect(changedKeys(form, saved)).toEqual([]);
        form.b = "y";
        form.c = [1, 2];
        expect(changedKeys(form, saved)).toEqual(["b", "c"]);
    });

    test("each core section loads its own fields only", () => {
        const form = coreForm("general", {
            autoassign_enabled: 1, default_backup_backend_id: 0, job_retention_days: 5,
        });
        expect(Object.keys(form)).toEqual(CORE_PARTS.general);
        expect(form.autoassign_enabled).toBe(true);
        expect(form.default_backup_backend_id).toBe(null);
        expect(form.default_backup_alert_threshold_pct).toBe(80);
    });

    test("Backup downloads sits in Backups with the ways offered, Automatic first", () => {
        const field = settingField("backup_download_delivery");
        expect(field.type).toBe("select");
        expect(String(field.block)).toBe("Backups");
        expect(CORE_PARTS.general).toInclude("backup_download_delivery");
        expect(coreForm("general", {}).backup_download_delivery).toBe("auto");
        expect(coreForm("general", { backup_download_delivery: "panel" }).backup_download_delivery)
            .toBe("panel");
        const block = Object.create(CoreSettingsBlock.prototype);
        expect(block.backupDeliveryOptions.map((option) => option.value))
            .toEqual(["auto", "panel", "server"]);
        expect(String(field.help)).toInclude("always on Odoo.sh, the instance's server serves it");
        // One sentence for each other way, as long as the field's width fits.
        expect(String(field.help)).toInclude(
            "Keep it on the panel works up to 2 GiB and only with enough room; "
            + "otherwise the job fails before anything moves."
        );
        expect(String(field.help)).toInclude(
            "Serve it from the instance's server needs a domain with a certificate "
            + "on a server with the panel's proxy; its link works for 2 hours."
        );
        expect(field.width).toBe("m");
    });

    test("a retention of 0 stays 0; a log bound of 0 is its default", () => {
        const form = coreForm("logs", { audit_log_retention_days: 0, log_search_timeout_s: 0 });
        expect(form.audit_log_retention_days).toBe(0);
        expect(form.log_search_timeout_s).toBe(30);
    });

    test("secrets come back empty", () => {
        const form = coreForm("monitoring", { metrics_remote_write_token: "x" });
        expect(form.metrics_remote_write_token).toBe("");
    });

    test("a block sends the fields it changed, not the whole form", () => {
        // A job may write the others meanwhile ("Enable observability"
        // fills the metrics URLs): sending them back would undo it.
        const form = coreForm("monitoring", { metrics_central_url: "" });
        const saved = snapshot(form);
        form.metrics_retention_days = 30;
        expect(coreSaveVals(changedValues(form, saved))).toEqual({ metrics_retention_days: 30 });
        expect(Object.keys(changedValues(form, undefined))).toEqual(CORE_PARTS.monitoring);
    });

    test("a host other than the central's offers an empty central, never a plain deploy", () => {
        const central = { id: 7, name: "metrics-1" };
        expect(centralAction(central, 9)).toBe("empty");
        expect(centralAction(central, 7)).toBe("enable");
        expect(centralAction(central, null)).toBe("enable");
        expect(centralAction(null, 9)).toBe("enable");
    });

    test("no default destination is sent as 0, and only when it changed", () => {
        const form = coreForm("general", { default_backup_backend_id: 4 });
        const saved = snapshot(form);
        expect(coreSaveVals(changedValues(form, saved))).toEqual({});
        form.default_backup_backend_id = null;
        expect(coreSaveVals(changedValues(form, saved))).toEqual({ default_backup_backend_id: 0 });
    });

    test("a save called off leaves the page as it was, and says nothing", async () => {
        const toasts = [];
        const block = { form: { github_webhook_allowlist: true } };
        const page = Object.create(Settings.prototype);
        page.env = { toast: { success: (message) => toasts.push(message) } };
        page.state = { saving: false, pageError: null };
        page.store = { saved: { Edge: snapshot(block.form) }, errors: {}, found: null };
        page._tabs = new Map([["Edge", {
            state: block,
            writeOnly: [],
            save: async () => {
                // The user called it off: the block puts its form back.
                block.form.github_webhook_allowlist = true;
                return { cancelled: true };
            },
        }]]);
        block.form.github_webhook_allowlist = false;
        expect(page.changedCount).toBe(1);
        await page.save();
        expect(page.state.pageError).toBe(null);
        expect(page.changedCount).toBe(0);
        expect(toasts).toEqual([]);
    });
});

describe("Settings — GitHub", () => {
    /**
     * A GitHub block whose loading and detection only record that they ran.
     *
     * @param {string} afterLoad the installation id the reload finds
     * @param {string} afterDetect the installation id the detection takes
     * @returns {{block: object, calls: string[]}}
     */
    function blockCalling(afterLoad, afterDetect) {
        const calls = [];
        const block = Object.create(GithubSettingsBlock.prototype);
        block.state = { configured: true, form: { installation_id: "" } };
        block.env = {
            toast: {
                success: () => calls.push("success"),
                info: () => calls.push("info"),
            },
        };
        block.load = async () => {
            calls.push("load");
            block.state.form.installation_id = afterLoad;
        };
        block.detectInstallation = async () => {
            calls.push("detect");
            block.state.form.installation_id = afterDetect;
        };
        return { block, calls };
    }

    test("the steps follow the App", () => {
        const { block } = blockCalling("", "");
        block.state.configured = false;
        expect(block.currentStep).toBe(1);
        block.state.configured = true;
        expect(block.currentStep).toBe(2);
        block.state.form.installation_id = "77";
        expect(block.currentStep).toBe(3);
    });

    test("an installation the webhook did not take is detected", async () => {
        const { block, calls } = blockCalling("", "5151");
        await block.refresh();
        expect(calls).toEqual(["load", "detect", "success"]);
    });

    test("one the webhook took needs no detection", async () => {
        const { block, calls } = blockCalling("5151", "");
        await block.refresh();
        expect(calls).toEqual(["load", "success"]);
    });

    test("none anywhere is said", async () => {
        const { block, calls } = blockCalling("", "");
        await block.refresh();
        expect(calls).toEqual(["load", "detect", "info"]);
    });

    test("whom the App belongs to is said", () => {
        const { block } = blockCalling("", "");
        Object.assign(block.state, { ownerLogin: "", ownerType: "" });
        expect(block.ownerText).toBe("");
        Object.assign(block.state, { ownerLogin: "acme-co", ownerType: "organization" });
        expect(block.ownerText).toBe("The App belongs to the GitHub organization acme-co.");
        Object.assign(block.state, { ownerLogin: "operator", ownerType: "user" });
        expect(block.ownerText).toBe("The App belongs to the GitHub account operator.");
        Object.assign(block.state, { ownerLogin: "operator", ownerType: "" });
        expect(block.ownerText).toBe("The App belongs to operator on GitHub.");
    });
});

describe("Settings — rate limits", () => {
    test("preview and import defaults are separate hourly caps", () => {
        expect(CORE_RATE_DEFAULTS.rate_limit_github_previews_per_hour).toBe(10);
        expect(CORE_RATE_DEFAULTS.rate_limit_github_imports_per_hour).toBe(5);
        expect(String(settingField("rate_limit_github_imports_per_hour").unit)).toBe("/h");
        expect(settingField("rate_limit_github_imports_per_hour").advanced).toBe(true);
    });

    test("a limit under 1 is refused before it is sent", () => {
        expect(fieldProblem(settingField("rate_limit_webhook_per_min"), 0)).toBe("Must be 1 or more.");
    });
});

describe("Settings — the label of a row names its control", () => {
    /**
     * A row stand-in with the props it was drawn with.
     *
     * @param {object} props the row's props
     * @returns {object} the stand-in
     */
    function rowWith(props) {
        const row = Object.create(SettingRow.prototype);
        row.props = props;
        row.store = { errors: {} };
        return row;
    }

    test("the control takes the row's own id unless the slot draws one of its own", () => {
        expect(rowWith({ id: "provider" }).inputId).toBe("ic-set-provider-input");
        expect(rowWith({ id: "provider", control: "ic_asst_provider" }).inputId).toBe(
            "ic_asst_provider"
        );
    });

    test("a button row's control is described by the label, which names it no more", () => {
        expect(rowWith({ id: "read", help: "", button: true }).describedBy).toBe("ic-set-read-label");
        expect(rowWith({ id: "read", help: "" }).describedBy).toBe("");
    });

    test("a stored secret's row is a button row until it is replaced or typed over", () => {
        // ``button`` on the row follows ``showsStored``: the Replace button
        // is described by the label, the input that follows is named by it.
        const fieldWith = (props, state, value) => {
            const stand = Object.create(SettingField.prototype);
            Object.defineProperty(stand, "value", { get: () => value });
            stand.props = props;
            stand.state = state;
            return stand;
        };
        expect(fieldWith({ id: "token", stored: true }, { replacing: false }, "").showsStored).toBe(true);
        expect(fieldWith({ id: "token", stored: true }, { replacing: true }, "").showsStored).toBe(false);
        expect(fieldWith({ id: "token", stored: true }, { replacing: false }, "new").showsStored).toBe(false);
        expect(fieldWith({ id: "token", stored: false }, { replacing: false }, "").showsStored).toBe(false);
    });

    test("a stored secret's row names its control, and keeps the focus where it was", async () => {
        // Mounted, not stood in for: what the reader's tool announces is the
        // template's, and the button the focus was on is gone after a click.
        await mountWithCleanup(SettingField, {
            props: { id: "webhook_secret", form: { webhook_secret: "" }, stored: true },
            env: { icon: relayIcon },
            noMainContainer: true,
        });
        await waitFor("#ic-set-webhook_secret");
        const labelId = "ic-set-webhook_secret-label";
        expect("label.ic-set-label").toHaveAttribute("id", labelId);
        expect(queryOne("label.ic-set-label").getAttribute("for")).toBe(null);
        // The label describes the button (the help line may follow it) and
        // names no one: the button keeps the name its text gives.
        expect(queryOne(".ic-set-secret button").getAttribute("aria-describedby").split(" ")[0]).toBe(
            labelId
        );
        expect(queryOne(".ic-set-secret button").getAttribute("id")).toBe(null);

        await click(".ic-set-secret button");
        await animationFrame();
        const inputId = "ic-set-webhook_secret-input";
        expect("label.ic-set-label").toHaveAttribute("for", inputId);
        expect(`input#${inputId}`).toHaveCount(1);
        expect(`input#${inputId}`).toBeFocused();

        await click(".ic-set-secret-edit button");
        await animationFrame();
        expect(".ic-set-secret button").toHaveCount(1);
        expect(".ic-set-secret button").toBeFocused();
        expect(queryOne("label.ic-set-label").getAttribute("for")).toBe(null);
    });

    test("a secret saved shows as Stored again, what was pasted gone from the screen", async () => {
        // Replace, a key pasted, Save changes: the block empties its
        // write-only field once the server took it, and the field closes
        // on «Stored» with Replace, not open on an empty input (14-dec-2026).
        const form = reactive({ webhook_secret: "" });
        await mountWithCleanup(SettingField, {
            props: { id: "webhook_secret", form, stored: true },
            env: { icon: relayIcon },
            noMainContainer: true,
        });
        await waitFor("#ic-set-webhook_secret");
        await click(".ic-set-secret button");
        await animationFrame();
        await edit("whsec_pasted");
        await animationFrame();
        expect(form.webhook_secret).toBe("whsec_pasted");

        // What the block does once saved. The field closes on the render
        // that follows the one showing the emptied form.
        form.webhook_secret = "";
        await animationFrame();
        await animationFrame();
        expect(".ic-set-secret-edit").toHaveCount(0);
        expect("input").toHaveCount(0);
        expect(".ic-set-secret__state").toHaveText("Stored");
        expect(".ic-set-secret button").toHaveText("Replace");
        // The input the focus was on is gone: the focus is on Replace.
        expect(".ic-set-secret button").toBeFocused();

        // Replace opens it again, empty, for another key.
        await click(".ic-set-secret button");
        await animationFrame();
        expect("input#ic-set-webhook_secret-input").toHaveValue("");
        expect(".ic-set-secret-edit button").toHaveText("Cancel");
    });

    test("a secret cleared by hand stays open on the empty input", async () => {
        // Only a value the form emptied by itself (a save, Discard) closes
        // the field: one the reader erased leaves it open, as after Replace.
        const form = reactive({ webhook_secret: "" });
        await mountWithCleanup(SettingField, {
            props: { id: "webhook_secret", form, stored: true },
            env: { icon: relayIcon },
            noMainContainer: true,
        });
        await waitFor("#ic-set-webhook_secret");
        await click(".ic-set-secret button");
        await animationFrame();
        await edit("typed");
        await animationFrame();
        await clear();
        await animationFrame();
        expect(form.webhook_secret).toBe("");
        expect("input#ic-set-webhook_secret-input").toHaveCount(1);
        expect(".ic-set-secret").toHaveCount(0);
    });
});
