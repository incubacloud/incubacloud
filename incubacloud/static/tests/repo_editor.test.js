import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { allowTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import { getTemplate } from "@web/core/templates";
import {
    filterRepos,
    gitlabReposWithoutHook,
    pushRebuildOfHook,
    RepoEditor,
    repoGroup,
    repoGroupPills,
    repoMatches,
    runningSentence,
    runningView,
    settingsTab,
    shortCommit,
} from "@incubacloud/components/repo_editor/repo_editor";

/**
 * RepoEditor pure-logic tests.
 *
 * The component uses useState and RPC calls for branch/module fetching.
 * We test the computed properties, class structure, and set logic.
 */

describe("RepoEditor — class structure", () => {
    test("has the correct template name", () => {
        expect(RepoEditor.template).toBe("incubacloud.RepoEditor");
    });

    test("has SearchSelect and ModuleSelector as sub-components", () => {
        expect("SearchSelect" in RepoEditor.components).toBe(true);
        expect("ModuleSelector" in RepoEditor.components).toBe(true);
    });

    test("defines required props", () => {
        const { props } = RepoEditor;
        expect(props.repo.type).toBe(Object);
        expect(props.hasAddons.type).toBe(Boolean);
        expect(props.onChange.type).toBe(Function);
        expect(props.onRemove.type).toBe(Function);
    });

    test("defines optional props", () => {
        const { props } = RepoEditor;
        expect(props.preferredBranch.optional).toBe(true);
        expect(props.onFetchRequirements.optional).toBe(true);
        expect(props.repoModel.optional).toBe(true);
        expect(props.hideFreeze.optional).toBe(true);
    });
});

describe("RepoEditor — isFrozen computed", () => {
    /**
     * get isFrozen() { return !!this.props.repo.commit_sha; }
     */
    function isFrozen(commitSha) {
        return !!commitSha;
    }

    test("returns true when commit_sha is a non-empty string", () => {
        expect(isFrozen("abc1234def5678")).toBe(true);
    });

    test("returns false when commit_sha is empty string", () => {
        expect(isFrozen("")).toBe(false);
    });

    test("returns false when commit_sha is null/undefined", () => {
        expect(isFrozen(null)).toBe(false);
        expect(isFrozen(undefined)).toBe(false);
    });

    test("returns true for any truthy value", () => {
        expect(isFrozen("0")).toBe(true); // string "0" is truthy
    });
});

describe("RepoEditor — shortSha computed", () => {
    /**
     * get shortSha() { return (this.props.repo.commit_sha || "").slice(0, 7); }
     */
    function shortSha(commitSha) {
        return (commitSha || "").slice(0, 7);
    }

    test("returns first 7 characters of a full SHA", () => {
        expect(shortSha("abc1234def5678901234567890abcdef12345678")).toBe("abc1234");
    });

    test("returns the whole string if shorter than 7 chars", () => {
        expect(shortSha("abc")).toBe("abc");
    });

    test("returns empty string for null/undefined", () => {
        expect(shortSha(null)).toBe("");
        expect(shortSha(undefined)).toBe("");
        expect(shortSha("")).toBe("");
    });

    test("returns exactly 7 chars for a 7-char input", () => {
        expect(shortSha("1234567")).toBe("1234567");
    });
});

describe("RepoEditor — excludedSet logic", () => {
    /**
     * get excludedSet() {
     *     return new Set(
     *         (this.props.repo.excludes || "")
     *             .split(",").map(s => s.trim()).filter(Boolean)
     *     );
     * }
     */
    function excludedSet(excludes) {
        return new Set(
            (excludes || "").split(",").map(s => s.trim()).filter(Boolean)
        );
    }

    test("parses comma-separated excludes", () => {
        const result = excludedSet("sale,stock,purchase");
        expect(result.size).toBe(3);
        expect(result.has("sale")).toBe(true);
        expect(result.has("stock")).toBe(true);
        expect(result.has("purchase")).toBe(true);
    });

    test("trims whitespace around entries", () => {
        const result = excludedSet(" sale , stock ");
        expect(result.has("sale")).toBe(true);
        expect(result.has("stock")).toBe(true);
    });

    test("handles empty string", () => {
        const result = excludedSet("");
        expect(result.size).toBe(0);
    });

    test("handles null/undefined", () => {
        expect(excludedSet(null).size).toBe(0);
        expect(excludedSet(undefined).size).toBe(0);
    });

    test("filters out empty entries from trailing commas", () => {
        const result = excludedSet("sale,,stock,");
        expect(result.size).toBe(2);
    });
});

describe("RepoEditor — includedSet logic", () => {
    /**
     * Same logic as excludedSet but uses repo.addons.
     */
    function includedSet(addons) {
        return new Set(
            (addons || "").split(",").map(s => s.trim()).filter(Boolean)
        );
    }

    test("parses comma-separated addons", () => {
        const result = includedSet("crm,website");
        expect(result.size).toBe(2);
        expect(result.has("crm")).toBe(true);
        expect(result.has("website")).toBe(true);
    });

    test("handles empty/null", () => {
        expect(includedSet("").size).toBe(0);
        expect(includedSet(null).size).toBe(0);
    });
});

describe("RepoEditor — method existence", () => {
    const proto = RepoEditor.prototype;

    test("has setup method", () => {
        expect(typeof proto.setup).toBe("function");
    });

    test("has _fetchBranches method", () => {
        expect(typeof proto._fetchBranches).toBe("function");
    });

    test("has _fetchModules method", () => {
        expect(typeof proto._fetchModules).toBe("function");
    });

    test("has onUrlInput method", () => {
        expect(typeof proto.onUrlInput).toBe("function");
    });

    test("has onUrlBlur method", () => {
        expect(typeof proto.onUrlBlur).toBe("function");
    });

    test("has onBranchOpen method", () => {
        expect(typeof proto.onBranchOpen).toBe("function");
    });

    test("has onBranchChange method", () => {
        expect(typeof proto.onBranchChange).toBe("function");
    });

    test("has onModuleOpen method", () => {
        expect(typeof proto.onModuleOpen).toBe("function");
    });

    test("has toggleFreeze method", () => {
        expect(typeof proto.toggleFreeze).toBe("function");
    });
});

describe("RepoEditor — branch auto-selection logic", () => {
    /**
     * From onUrlBlur: auto-select best branch.
     * Priority: preferredBranch > main > master > first
     */
    function selectBest(branches, preferred) {
        return (preferred && branches.includes(preferred) ? preferred : null)
            ?? ["main", "master"].find(b => branches.includes(b))
            ?? branches[0];
    }

    test("selects preferredBranch when available", () => {
        expect(selectBest(["main", "17.0", "dev"], "17.0")).toBe("17.0");
    });

    test("falls back to main when preferred not found", () => {
        expect(selectBest(["main", "master", "dev"], "17.0")).toBe("main");
    });

    test("falls back to master when main not present", () => {
        expect(selectBest(["master", "dev"], "17.0")).toBe("master");
    });

    test("falls back to first branch when no main/master", () => {
        expect(selectBest(["dev", "feature-x"], "17.0")).toBe("dev");
    });

    test("selects main over master", () => {
        expect(selectBest(["master", "main"], null)).toBe("main");
    });

    test("works without preferred branch", () => {
        expect(selectBest(["main", "dev"], "")).toBe("main");
        expect(selectBest(["main", "dev"], null)).toBe("main");
    });
});

describe("RepoEditor — which settings tab a read error opens", () => {
    test("a Git provider's error opens Git providers, any other GitHub", () => {
        expect(settingsTab("git_providers")).toBe("git_providers");
        expect(settingsTab("github")).toBe("github");
        expect(settingsTab(true)).toBe("github");
        expect(settingsTab(false)).toBe(false);
        expect(settingsTab(undefined)).toBe(false);
    });
});

/**
 * A RepoEditor stand-in on a saved GitLab line (no mounting, as
 * git_providers_tab.test.js does).
 *
 * @param {Object} caps the line's ``repo_capabilities``
 * @param {Object} repo values over the saved line
 * @returns {Object} the stand-in
 */
function gitlabEditor(caps = {}, repo = {}) {
    const comp = Object.create(RepoEditor.prototype);
    comp.props = {
        repoModel: "cloud.project.repo",
        repo: {
            id: 12, url: "https://gitlab.com/acme/web.git", branch: "main",
            repo_capabilities: { provider: "gitlab", host: "gitlab.com", push_rebuild: "no_hook", ...caps },
            ...repo,
        },
    };
    comp.savedUrl = "https://gitlab.com/acme/web.git";
    comp.state = {
        pushRebuild: null, registering: false, hookManualReason: null, hookError: null,
    };
    return comp;
}

describe("RepoEditor — the webhook of a GitLab line", () => {
    beforeEach(() => allowTranslations());

    test("the saved capabilities say what a push does", () => {
        expect(gitlabEditor().pushRebuild).toBe("no_hook");
        expect(gitlabEditor({ push_rebuild: "ok" }).pushRebuild).toBe("ok");
        expect(gitlabEditor({ push_rebuild: "hook_failing" }).pushRebuild).toBe("hook_failing");
    });

    test("a line not saved, or with a URL typed since, has no webhook to show", () => {
        expect(gitlabEditor({}, { id: false }).pushRebuild).toBe("unsaved");
        expect(gitlabEditor({}, { url: "https://gitlab.com/acme/other.git" }).pushRebuild).toBe("unsaved");
    });

    test("a webhook's state maps to push-to-rebuild as the server's", () => {
        expect(pushRebuildOfHook("active")).toBe("ok");
        expect(pushRebuildOfHook("pending")).toBe("hook_pending");
        expect(pushRebuildOfHook("failing")).toBe("hook_failing");
        expect(pushRebuildOfHook("orphan")).toBe("hook_pending");
    });

    test("Register webhook registers the saved line and shows its new state", async () => {
        const calls = [];
        patchWithCleanup(rpc, {
            _rpc(url, params) {
                calls.push([url, params]);
                return Promise.resolve({ ok: true, hook: { state: "pending" }, manual: false });
            },
        });
        const comp = gitlabEditor();
        await comp.registerHook();
        expect(calls).toEqual([["/cloud/register_git_hook", { line_model: "project", line_id: 12 }]]);
        expect(comp.pushRebuild).toBe("hook_pending");
        expect(comp.state.hookManualReason).toBe(null);
    });

    test("a webhook GitLab refused says to set it up by hand, and why", async () => {
        patchWithCleanup(rpc, {
            _rpc: () => Promise.resolve({
                ok: true, hook: { state: "pending" }, manual: true,
                reason: "The credential does not have the Maintainer role",
            }),
        });
        const comp = gitlabEditor();
        await comp.registerHook();
        expect(comp.state.hookManualReason).toMatch(/Maintainer/);
        expect(comp.state.registering).toBe(false);
    });

    test("only unfrozen GitLab lines without a working webhook are counted", () => {
        const gl = (push, sha = "") => ({
            commit_sha: sha, repo_capabilities: { provider: "gitlab", push_rebuild: push },
        });
        const repos = [
            gl("no_hook"), gl("hook_failing"), gl("ok"), gl("no_hook", "abc1234"),
            { commit_sha: "", repo_capabilities: { provider: "github", push_rebuild: "no_hook" } },
            { commit_sha: "" },
        ];
        expect(gitlabReposWithoutHook(repos)).toEqual([repos[0], repos[1]]);
        expect(gitlabReposWithoutHook(undefined)).toEqual([]);
    });
});

describe("RepoEditor — who changes a saved line's URL", () => {
    beforeEach(() => allowTranslations());

    /**
     * A RepoEditor stand-in for a reader with *permissions*.
     *
     * @param {Object} permissions the reader's ``env.permissions``
     * @param {Object} repo values over a saved GitHub line
     * @returns {Object} the stand-in, with the ``onChange`` calls it made
     */
    function editor(permissions, repo = {}) {
        const comp = Object.create(RepoEditor.prototype);
        const changes = [];
        comp.env = { permissions };
        comp.props = {
            hasAddons: true,
            onChange: (field, value) => changes.push([field, value]),
            repo: { id: 7, url: "https://github.com/acme/addons", branch: "19.0", ...repo },
        };
        comp.state = { modules: [], branches: [] };
        comp.changes = changes;
        return comp;
    }

    test("a saved line's URL is read-only below Project Manager", () => {
        expect(editor({ can_change_repo_url: false }).urlLocked).toBe(true);
        expect(editor({}).urlLocked).toBe(true);
        expect(editor({ can_change_repo_url: true }).urlLocked).toBe(false);
    });

    test("a line not saved yet keeps its URL editable", () => {
        expect(editor({ can_change_repo_url: false }, { id: false }).urlLocked).toBe(false);
    });

    test("a new instance's line from its project is read-only below Project Manager", () => {
        const fromProject = { id: null, from_project: true };
        expect(editor({ can_change_repo_url: false }, fromProject).urlLocked).toBe(true);
        expect(editor({ can_change_repo_url: true }, fromProject).urlLocked).toBe(false);
    });

    test("leaving a read-only URL keeps the branch and modules", async () => {
        const comp = editor({ can_change_repo_url: false });
        comp.onUrlInput({ target: { value: "https://github.com/acme/private" } });
        await comp.onUrlBlur({ target: { value: "https://github.com/acme/addons" } });
        expect(comp.changes).toEqual([]);
    });

    test("the template makes the URL read-only by it", () => {
        const input = getTemplate("incubacloud.RepoEditor").querySelector("input.rl-repo-url");
        expect(input.getAttribute("t-att-readonly")).toBe("urlLocked");
    });
});

describe("RepoEditor — module subfolders", () => {
    beforeEach(() => allowTranslations());

    /**
     * A RepoEditor stand-in on a saved line with *paths*, whose branch holds
     * modules in two subfolders.
     *
     * @param {Object[]|false} paths the line's ``addons_paths``
     * @returns {Object} the stand-in; its parent applies each ``onChange``
     */
    function editor(paths) {
        const comp = Object.create(RepoEditor.prototype);
        comp.env = { permissions: {} };
        comp.props = {
            hasAddons: true,
            onChange: (field, value) => {
                comp.props.repo = { ...comp.props.repo, [field]: value };
            },
            repo: {
                id: 7, url: "https://github.com/acme/filalagulla", branch: "16.0",
                addons_paths: paths,
            },
        };
        comp.state = {
            modules: ["fil_a"], branches: [], loadingModules: false,
            subdirs: { addons_external: ["ext_a"], "vendor/oca": ["web_x"] },
        };
        return comp;
    }

    test("Add subfolder adds a row, its values change and the cross removes it", () => {
        const comp = editor(false);
        comp.addSubfolder();
        expect(comp.props.repo.addons_paths).toEqual([{ path: "", addons: "", excludes: "" }]);
        comp.updateSubfolder(0, "path", "addons_external");
        comp.updateSubfolder(0, "excludes", "ext_a");
        expect(comp.props.repo.addons_paths).toEqual([
            { path: "addons_external", addons: "", excludes: "ext_a" },
        ]);
        comp.removeSubfolder(0);
        expect(comp.props.repo.addons_paths).toBe(false);
    });

    test("a path the server would refuse marks its row, an empty one does not", () => {
        const comp = editor(false);
        for (const bad of ["../etc", "/abs/../x", ".hidden", "a//b", "a b", "x".repeat(201)]) {
            expect(comp.isInvalidSubfolder(bad)).toBe(true);
        }
        for (const good of ["", "addons_external", "vendor/oca", "a.b/c-d_e", "extras/"]) {
            expect(comp.isInvalidSubfolder(good)).toBe(false);
        }
    });

    test("the folders the branch holds modules in are offered, those declared aside", () => {
        const comp = editor([{ path: "addons_external", addons: "", excludes: "" }]);
        expect(comp.suggestedSubdirs).toEqual(["vendor/oca"]);
        expect(comp.subfolderModules("addons_external")).toEqual(["ext_a"]);
        comp.addSubfolder("vendor/oca");
        expect(comp.props.repo.addons_paths.map((p) => p.path)).toEqual([
            "addons_external", "vendor/oca",
        ]);
        expect(comp.suggestedSubdirs).toEqual([]);
    });

    test("reading the branch's modules keeps its subfolders", async () => {
        patchWithCleanup(rpc, {
            _rpc: () => Promise.resolve({
                ok: true, modules: ["fil_a"], subdirs: { addons_external: ["ext_a"] },
            }),
        });
        const comp = editor(false);
        comp.state.subdirs = {};
        await comp._fetchModules(comp.props.repo.url, "16.0");
        expect(comp.state.subdirs).toEqual({ addons_external: ["ext_a"] });
    });

    test("the template has the block, inside the modules of the line", () => {
        const block = getTemplate("incubacloud.RepoEditor").querySelector(".rl-repo-subdirs");
        expect(block).not.toBe(null);
        expect(block.closest("[t-if='props.hasAddons']")).not.toBe(null);
    });
});

describe("RepoEditor — origin of a line", () => {
    beforeEach(() => allowTranslations());

    /** Lines of the three origins, one naming modules in a subfolder. */
    const LINES = [
        { url: "https://github.com/OCA/web", addons: "web_responsive", excludes: "" },
        { url: "https://github.com/oca/server-tools.git", addons: "", excludes: "base_technical_user" },
        { url: "https://github.com/odoo/enterprise", addons: "", excludes: "" },
        { url: "https://github.com/acme/acme-addons", addons: "acme_sale",
          addons_paths: [{ path: "vendor", addons: "acme_web_tweaks", excludes: "" }] },
        { url: "https://gitlab.com/OCA/web", addons: "", excludes: "" },
        { url: "", addons: "", excludes: "" },
    ];

    test("OCA and Odoo by the GitHub owner, in any case and form; the rest is Other", () => {
        expect(repoGroup("https://github.com/OCA/web")).toBe("oca");
        expect(repoGroup("https://www.github.com/oca/web.git")).toBe("oca");
        expect(repoGroup("git@github.com:OCA/web.git")).toBe("oca");
        expect(repoGroup("github.com/odoo/design-themes")).toBe("odoo");
        expect(repoGroup("https://github.com/odoo-ide/x")).toBe("other");
        expect(repoGroup("https://gitlab.com/OCA/web")).toBe("other");
        expect(repoGroup("https://github.com/OCA")).toBe("other");
        expect(repoGroup("")).toBe("other");
    });

    test("the filter matches the URL and the modules a line names, subfolders included", () => {
        expect(repoMatches(LINES[0], "web_resp")).toBe(true);
        expect(repoMatches(LINES[1], "technical")).toBe(true);
        expect(repoMatches(LINES[3], "tweaks")).toBe(true);
        expect(repoMatches(LINES[3], "enterprise")).toBe(false);
        expect(repoMatches(LINES[2], "")).toBe(true);
    });

    test("lines shown: the filter within the open origin", () => {
        expect(filterRepos(LINES, "", "all")).toHaveLength(6);
        expect(filterRepos(LINES, "", "oca")).toEqual([LINES[0], LINES[1]]);
        expect(filterRepos(LINES, "", "odoo")).toEqual([LINES[2]]);
        expect(filterRepos(LINES, "WEB", "oca")).toEqual([LINES[0]]);
        expect(filterRepos(LINES, "web", "other")).toEqual([LINES[3], LINES[4]]);
    });

    test("the pills count the lines matching the filter, per origin", () => {
        const counts = (query) => repoGroupPills(LINES, query).map((p) => [p.key, p.count]);
        expect(counts("")).toEqual([["all", 6], ["oca", 2], ["odoo", 1], ["other", 2]]);
        expect(counts("web")).toEqual([["all", 3], ["oca", 1], ["odoo", 0], ["other", 2]]);
    });

    test("a new line without a URL is in All only, not in an origin's count", () => {
        const counts = repoGroupPills(LINES, "").map((p) => p.count);
        expect(counts[0]).toBe(counts.slice(1).reduce((a, b) => a + b, 0) + 1);
        const blank = [{ url: "  ", addons: "", excludes: "" }];
        expect(repoGroupPills(blank, "").map((p) => [p.key, p.count])).toEqual(
            [["all", 1], ["oca", 0], ["odoo", 0], ["other", 0]],
        );
        expect(filterRepos(blank, "", "all")).toEqual(blank);
    });

    test("a line labels its origin once it has a URL", () => {
        const line = Object.create(RepoEditor.prototype);
        line.props = { repo: { url: "https://github.com/OCA/web" } };
        expect(line.group).toBe("oca");
        expect(line.groupLabel).toBe("OCA");
        line.props = { repo: { url: "https://github.com/acme/x" } };
        expect(line.groupLabel).toBe("Other");
        line.props = { repo: { url: "" } };
        expect(line.group).toBe("");
        expect(line.groupLabel).toBe("");
    });

    test("the template puts the label at the start of the line", () => {
        const main = getTemplate("incubacloud.RepoEditor").querySelector(".rl-repo-main");
        expect(main.firstElementChild.getAttribute("class")).toBe("rl-repo-group");
    });
});

describe("RepoEditor — the commit a line runs", () => {
    beforeEach(() => allowTranslations());

    const RUNNING = "abc1234" + "0".repeat(33);
    const OTHER = "def5678" + "0".repeat(33);

    /**
     * A RepoEditor stand-in on a saved line pinned at *pinned*, which runs
     * *running*.
     *
     * @param {Object|null} running ``{sha, state, url}``
     * @param {string} pinned the line's ``commit_sha``
     * @param {string} [refusal] the instance's ``freeze_refusal``
     * @returns {Object} the stand-in
     */
    function editor(running, pinned = "", refusal = "") {
        const comp = Object.create(RepoEditor.prototype);
        comp.env = { permissions: {} };
        comp.props = {
            repo: { id: 7, url: "https://github.com/OCA/web.git", branch: "19.0", commit_sha: pinned },
            running,
            freezeRefusal: refusal,
        };
        return comp;
    }

    test("each state of the line", () => {
        expect(runningView(null, "")).toBe("none");
        expect(runningView({ sha: "", state: "unknown" }, "")).toBe("unknown");
        expect(runningView({ sha: RUNNING, state: "changed" }, "")).toBe("changed");
        expect(runningView({ sha: RUNNING, state: "running" }, "")).toBe("running");
        expect(runningView({ sha: RUNNING, state: "running" }, RUNNING)).toBe("frozen_running");
        expect(runningView({ sha: RUNNING, state: "running" }, "ABC1234")).toBe("frozen_running");
        expect(runningView({ sha: RUNNING, state: "running" }, OTHER)).toBe("frozen_other");
    });

    test("a line not saved yet shows nothing of it", () => {
        const comp = editor({ sha: RUNNING, state: "running", url: "" });
        comp.props.repo = { ...comp.props.repo, id: null };
        expect(comp.runningView).toBe("none");
    });

    test("the lock says which commit it freezes", () => {
        expect(editor({ sha: RUNNING, state: "running", url: "" }).freezeTitle).toBe(
            "Freeze at the running commit abc1234"
        );
        expect(editor({ sha: "", state: "unknown", url: "" }).freezeTitle).toBe(
            "Freeze at the branch's current commit: the running one is not recorded"
        );
        expect(editor({ sha: RUNNING, state: "changed", url: "" }).freezeTitle).toBe(
            "Freeze at the branch's current commit: the running one is not recorded"
        );
        expect(editor(null).freezeTitle).toBe("Freeze to current HEAD");
    });

    test("a refusal is the lock's title while it is open", () => {
        const refusal = "A deploy or rebuild of x is queued or running";
        expect(editor({ sha: RUNNING, state: "running", url: "" }, "", refusal).freezeTitle).toBe(refusal);
        expect(editor({ sha: RUNNING, state: "running", url: "" }, RUNNING, refusal).freezeTitle).toInclude(
            "click to unfreeze"
        );
    });

    test("the alias is the URL's last part", () => {
        expect(editor(null).alias).toBe("web");
        expect(shortCommit(RUNNING)).toBe("abc1234");
    });

    test("each state's sentence, split around its commit", () => {
        expect(runningSentence("none")).toEqual([]);
        expect(runningSentence("unknown")).toEqual(["Not recorded yet: the next rebuild records it"]);
        expect(runningSentence("running")).toEqual(["Running ", ""]);
        expect(runningSentence("frozen_running")).toEqual(["Frozen at the running commit ", ""]);
        expect(runningSentence("frozen_other", OTHER)).toEqual([
            "Frozen at def5678 · running ", ": rebuild to apply",
        ]);
        expect(runningSentence("changed", "", "web")).toEqual([
            "Changed since the last rebuild: web runs ", "",
        ]);
    });

    test("the template puts the commit between, linked to its page", () => {
        const row = getTemplate("incubacloud.RepoEditor").querySelector(
            "[t-attf-class^='ic-repo-running']"
        );
        expect(row.getAttribute("t-if")).toBe("runningView !== 'none'");
        expect(row.querySelector("[t-call]").getAttribute("t-call")).toBe("incubacloud.RepoEditor.running");
        const freeze = getTemplate("incubacloud.RepoEditor").querySelector("button.rl-repo-freeze");
        expect(freeze.getAttribute("t-att-title")).toBe("freezeTitle");
        expect(freeze.getAttribute("t-att-disabled")).toInclude("props.freezeRefusal");
        const commit = getTemplate("incubacloud.RepoEditor.commit");
        expect(commit.querySelector("a.ic-repo-commit").getAttribute("rel")).toBe("noopener noreferrer");
    });
});
