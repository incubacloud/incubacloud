import { beforeEach, Deferred, describe, expect, test } from "@odoo/hoot";
import { allowTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import { ProjectDetail } from "@incubacloud/components/project_detail/project_detail";

/**
 * ProjectDetail uses useEnv, rpc, onWillStart, onMounted, onWillUnmount,
 * TagSelector, and RepoEditor. We test exported/extractable pure logic:
 * _parseReqLine, _buildPkgMap, mergeRequirements, applyPipResolutions,
 * isValid, hasUnsavedChanges, statusLabel, getLineNumbers, and ODOO_VERSIONS.
 */

describe("ProjectDetail — «Freeze all»", () => {
    /**
     * A project with one saved line not pinned, whose «Freeze all» the
     * server answers with *answer*.
     *
     * @param {object} answer what the route answers
     * @returns {ProjectDetail} a stand-in on the real prototype
     */
    function page(answer) {
        allowTranslations();
        patchWithCleanup(rpc, { _rpc: () => Promise.resolve(answer) });
        const comp = Object.create(ProjectDetail.prototype);
        comp.toasts = [];
        comp.env = { toast: { error: (text) => comp.toasts.push(text) } };
        comp.state = {
            repos: [{ id: 5, url: "https://github.com/OCA/web", branch: "gone", commit_sha: "" }],
        };
        return comp;
    }

    test("names the repositories it could not freeze", async () => {
        const comp = page({
            ok: true, results: {}, failed: [{ id: 5, repo: "web", error: "No such branch" }],
        });
        await comp.freezeAllRepos();
        expect(comp.state.repos[0].commit_sha).toBe("");
        expect(comp.toasts).toEqual(["Not frozen: web (No such branch)"]);
    });

    test("a refusal is said", async () => {
        const comp = page({ ok: false, error: "Refused" });
        await comp.freezeAllRepos();
        expect(comp.toasts).toEqual(["Refused"]);
    });
});

describe("ProjectDetail — class structure", () => {
    test("template name is set", () => {
        expect(ProjectDetail.template).toBe("incubacloud.ProjectDetail");
    });

    test("props defines project_id as optional Number", () => {
        expect(ProjectDetail.props.project_id.type).toBe(Number);
        expect(ProjectDetail.props.project_id.optional).toBe(true);
    });

    test("props defines embedded as optional Boolean", () => {
        expect(ProjectDetail.props.embedded.type).toBe(Boolean);
        expect(ProjectDetail.props.embedded.optional).toBe(true);
    });

    test("props defines tab as an optional String", () => {
        expect(ProjectDetail.props.tab.type).toBe(String);
        expect(ProjectDetail.props.tab.optional).toBe(true);
    });

    test("?tab= opens Archived only while something is archived", () => {
        const page = Object.create(ProjectDetail.prototype);
        page.state = { tab: "general", archived: [], pipFocusName: null };
        page._openLinkedTab("archived");
        expect(page.state.tab).toBe("general");
        page.state.archived = [{ id: 1 }];
        page._openLinkedTab("archived");
        expect(page.state.tab).toBe("archived");
        page._openLinkedTab("nonsense");
        expect(page.state.tab).toBe("archived");
        page._openLinkedTab(undefined);
        expect(page.state.tab).toBe("archived");
    });

    test("a job that ends for this project re-reads the archived list", () => {
        const page = Object.create(ProjectDetail.prototype);
        let calls = 0;
        page._triggerArchivedRefresh = () => { calls++; };
        page.props = { project_id: 7 };
        page.state = { archived: [{ id: 1 }] };
        page._handleJobEvent({ state: "done", project_id: 7 });
        page._handleJobEvent({ state: "failed", project_id: null });
        expect(calls).toBe(2);
        page._handleJobEvent({ state: "done", project_id: 8 });
        page._handleJobEvent({ kind: "progress", project_id: 7 });
        page._handleJobEvent({ state: "running", project_id: 7 });
        expect(calls).toBe(2);
        page.state.archived = [];
        page._handleJobEvent({ state: "done", project_id: 7 });
        expect(calls).toBe(2);
    });

    test("components includes TagSelector and RepoEditor", () => {
        expect("TagSelector" in ProjectDetail.components).toBe(true);
        expect("RepoEditor" in ProjectDetail.components).toBe(true);
    });
});

describe("ProjectDetail — _parseReqLine logic", () => {
    // Extracted from source (not exported, so we re-implement)
    function _parseReqLine(line) {
        const stripped = line.split("#")[0].trim();
        if (!stripped) return null;
        const m = stripped.match(/^([A-Za-z0-9_.-]+)/);
        if (!m) return null;
        const name = m[1].toLowerCase();
        const markerM = stripped.match(/;(.+)/);
        const marker = markerM ? markerM[1].trim().toLowerCase() : "";
        return { name, raw: stripped, key: marker ? `${name}|${marker}` : name };
    }

    test("parses simple package name", () => {
        const result = _parseReqLine("requests==2.28.0");
        expect(result.name).toBe("requests");
        expect(result.raw).toBe("requests==2.28.0");
        expect(result.key).toBe("requests");
    });

    test("returns null for empty line", () => {
        expect(_parseReqLine("")).toBe(null);
    });

    test("returns null for comment-only line", () => {
        expect(_parseReqLine("# this is a comment")).toBe(null);
    });

    test("strips inline comments", () => {
        const result = _parseReqLine("flask>=2.0 # web framework");
        expect(result.raw).toBe("flask>=2.0");
    });

    test("parses package with environment marker", () => {
        const result = _parseReqLine("pymssql<=2.5 ; python_version <= '3.10'");
        expect(result.name).toBe("pymssql");
        expect(result.key).toBe("pymssql|python_version <= '3.10'");
    });

    test("normalizes package name to lowercase", () => {
        const result = _parseReqLine("Flask>=2.0");
        expect(result.name).toBe("flask");
    });

    test("handles package with dots and hyphens", () => {
        const result = _parseReqLine("my-pkg.v2>=1.0");
        expect(result.name).toBe("my-pkg.v2");
    });

    test("returns null for line with only whitespace", () => {
        expect(_parseReqLine("   ")).toBe(null);
    });
});

describe("ProjectDetail — _formatSource logic", () => {
    function _formatSource(url, branch) {
        const m = (url || "").match(/github\.com[:/](.+)/);
        const name = m ? m[1].replace(/\.git$/, "") : (url || "").replace(/\/$/, "");
        return branch ? `${name} (${branch})` : name;
    }

    test("extracts GitHub org/repo from HTTPS URL", () => {
        expect(_formatSource("https://github.com/odoo/odoo.git", "17.0"))
            .toBe("odoo/odoo (17.0)");
    });

    test("extracts GitHub org/repo from SSH URL", () => {
        expect(_formatSource("git@github.com:odoo/enterprise.git", "main"))
            .toBe("odoo/enterprise (main)");
    });

    test("handles non-GitHub URL", () => {
        expect(_formatSource("https://gitlab.com/foo/bar", "dev"))
            .toBe("https://gitlab.com/foo/bar (dev)");
    });

    test("strips trailing slash from non-GitHub URL", () => {
        expect(_formatSource("https://gitlab.com/foo/bar/", "dev"))
            .toBe("https://gitlab.com/foo/bar (dev)");
    });

    test("returns name without branch when branch is empty", () => {
        expect(_formatSource("https://github.com/odoo/odoo.git", ""))
            .toBe("odoo/odoo");
    });

    test("handles null URL", () => {
        expect(_formatSource(null, "main")).toBe(" (main)");
    });
});

describe("ProjectDetail — mergeRequirements logic", () => {
    // Re-implement the core merge logic for testing
    function _parseReqLine(line) {
        const stripped = line.split("#")[0].trim();
        if (!stripped) return null;
        const m = stripped.match(/^([A-Za-z0-9_.-]+)/);
        if (!m) return null;
        const name = m[1].toLowerCase();
        const markerM = stripped.match(/;(.+)/);
        const marker = markerM ? markerM[1].trim().toLowerCase() : "";
        return { name, raw: stripped, key: marker ? `${name}|${marker}` : name };
    }

    function _escapeRegex(str) {
        return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }

    function _formatSource(url, branch) {
        const m = (url || "").match(/github\.com[:/](.+)/);
        const name = m ? m[1].replace(/\.git$/, "") : (url || "").replace(/\/$/, "");
        return branch ? `${name} (${branch})` : name;
    }

    function _buildPkgMap(text) {
        const pkgMap = {};
        const re =
            /<<<<<<< (?<eSrc>[^\n]*)\n(?<eLine>[^\n]*)\n=======\n(?<iLine>[^\n]*)\n>>>>>>> (?<iSrc>[^\n]*)/g;
        let m;
        while ((m = re.exec(text || "")) !== null) {
            const parsed = _parseReqLine(m.groups.eLine.trim());
            if (parsed) {
                pkgMap[parsed.key] = {
                    type: "conflict",
                    spec: parsed.raw,
                    name: parsed.name,
                    existingSrc: m.groups.eSrc.trim(),
                    block: m[0],
                };
            }
        }
        const cleanOnly = (text || "").replace(
            /<<<<<<< [^\n]*\n[^\n]*\n=======\n[^\n]*\n>>>>>>> [^\n]*/g,
            ""
        );
        for (const line of cleanOnly.split("\n")) {
            const parsed = _parseReqLine(line);
            if (parsed && !(parsed.key in pkgMap)) {
                pkgMap[parsed.key] = {
                    type: "clean",
                    spec: parsed.raw,
                    name: parsed.name,
                    block: null,
                };
            }
        }
        return pkgMap;
    }

    function mergeRequirements(existingText, incomingText, repoUrl, repoBranch) {
        const sourceLabel = _formatSource(repoUrl, repoBranch);
        const pkgMap = _buildPkgMap(existingText);
        let newText = existingText || "";
        const added = [];
        const conflicts = [];

        for (const line of (incomingText || "").split("\n")) {
            const parsed = _parseReqLine(line);
            if (!parsed) continue;
            const { name, raw, key } = parsed;

            if (!(key in pkgMap)) {
                added.push(raw);
                pkgMap[key] = { type: "clean", spec: raw, name, block: null };
            } else if (pkgMap[key].spec === raw) {
                // exact duplicate
            } else if (pkgMap[key].type === "conflict") {
                const oldBlock = pkgMap[key].block;
                const existingSrc = pkgMap[key].existingSrc;
                const existingSpec = pkgMap[key].spec;
                const newBlock = `<<<<<<< ${existingSrc}\n${existingSpec}\n=======\n${raw}\n>>>>>>> ${sourceLabel}`;
                newText = newText.replace(oldBlock, newBlock);
                pkgMap[key].block = newBlock;
                conflicts.push({
                    name,
                    existing: existingSpec,
                    existingSource: existingSrc,
                    incoming: raw,
                    incomingSource: sourceLabel,
                });
            } else {
                const existingSpec = pkgMap[key].spec;
                const newBlock = `<<<<<<< existing\n${existingSpec}\n=======\n${raw}\n>>>>>>> ${sourceLabel}`;
                newText = newText.replace(
                    new RegExp("^" + _escapeRegex(existingSpec) + "$", "m"),
                    newBlock
                );
                pkgMap[key] = {
                    type: "conflict",
                    spec: existingSpec,
                    name,
                    existingSrc: "existing",
                    block: newBlock,
                };
                conflicts.push({
                    name,
                    existing: existingSpec,
                    existingSource: "existing",
                    incoming: raw,
                    incomingSource: sourceLabel,
                });
            }
        }

        if (added.length) {
            const base = newText.trimEnd();
            newText = base + (base ? "\n" : "") + added.join("\n");
        }

        return { content: newText, conflicts };
    }

    test("adds new packages to existing text", () => {
        const result = mergeRequirements("requests==2.28", "flask>=2.0", "repo", "main");
        expect(result.content).toBe("requests==2.28\nflask>=2.0");
        expect(result.conflicts.length).toBe(0);
    });

    test("skips exact duplicates", () => {
        const result = mergeRequirements("requests==2.28", "requests==2.28", "repo", "main");
        expect(result.content).toBe("requests==2.28");
        expect(result.conflicts.length).toBe(0);
    });

    test("creates conflict for version mismatch", () => {
        const result = mergeRequirements(
            "requests==2.28",
            "requests==2.31",
            "https://github.com/org/repo.git",
            "main"
        );
        expect(result.conflicts.length).toBe(1);
        expect(result.conflicts[0].name).toBe("requests");
        expect(result.conflicts[0].existing).toBe("requests==2.28");
        expect(result.conflicts[0].incoming).toBe("requests==2.31");
        expect(result.content).toInclude("<<<<<<< existing");
        expect(result.content).toInclude("=======");
        expect(result.content).toInclude(">>>>>>> org/repo (main)");
    });

    test("handles empty existing text", () => {
        const result = mergeRequirements("", "flask>=2.0\nrequests==2.28", "repo", "main");
        expect(result.content).toBe("flask>=2.0\nrequests==2.28");
        expect(result.conflicts.length).toBe(0);
    });

    test("handles empty incoming text", () => {
        const result = mergeRequirements("requests==2.28", "", "repo", "main");
        expect(result.content).toBe("requests==2.28");
        expect(result.conflicts.length).toBe(0);
    });

    test("skips comment lines in incoming", () => {
        const result = mergeRequirements("", "# comment\nflask>=2.0", "repo", "main");
        expect(result.content).toBe("flask>=2.0");
    });
});

describe("ProjectDetail — applyPipResolutions logic", () => {
    function applyPipResolutions(text, choices) {
        return (text || "").replace(
            /<<<<<<< [^\n]*\n([^\n]*)\n=======\n[^\n]*\n>>>>>>> [^\n]*/g,
            (block, existingLine) => {
                const stripped = existingLine.trim().split("#")[0].trim();
                const m = stripped.match(/^([A-Za-z0-9_.-]+)/);
                const name = m ? m[1].toLowerCase() : null;
                return name && name in choices ? choices[name] : block;
            }
        );
    }

    test("resolves conflict with chosen spec", () => {
        const text =
            "<<<<<<< existing\nrequests==2.28\n=======\nrequests==2.31\n>>>>>>> repo (main)";
        const result = applyPipResolutions(text, { requests: "requests==2.31" });
        expect(result).toBe("requests==2.31");
    });

    test("leaves unresolved conflicts intact", () => {
        const text =
            "<<<<<<< existing\nflask>=2.0\n=======\nflask>=3.0\n>>>>>>> repo (main)";
        const result = applyPipResolutions(text, {});
        expect(result).toBe(text);
    });

    test("handles multiple conflicts", () => {
        const text = [
            "<<<<<<< existing",
            "requests==2.28",
            "=======",
            "requests==2.31",
            ">>>>>>> repo (main)",
            "<<<<<<< existing",
            "flask>=2.0",
            "=======",
            "flask>=3.0",
            ">>>>>>> repo (main)",
        ].join("\n");
        const result = applyPipResolutions(text, {
            requests: "requests==2.31",
            flask: "flask>=2.0",
        });
        expect(result).toBe("requests==2.31\nflask>=2.0");
    });

    test("returns empty for null text", () => {
        expect(applyPipResolutions(null, {})).toBe("");
    });
});

describe("ProjectDetail — _escapeRegex logic", () => {
    function _escapeRegex(str) {
        return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }

    test("escapes dots", () => {
        expect(_escapeRegex("file.txt")).toBe("file\\.txt");
    });

    test("escapes brackets", () => {
        expect(_escapeRegex("[test]")).toBe("\\[test\\]");
    });

    test("escapes parentheses", () => {
        expect(_escapeRegex("func()")).toBe("func\\(\\)");
    });

    test("passes plain string through", () => {
        expect(_escapeRegex("hello")).toBe("hello");
    });
});

describe("ProjectDetail — isValid getter logic", () => {
    function isValid(name) {
        return !!(name && name.trim());
    }

    test("empty string is invalid", () => {
        expect(isValid("")).toBe(false);
    });

    test("whitespace only is invalid", () => {
        expect(isValid("   ")).toBe(false);
    });

    test("null is invalid", () => {
        expect(isValid(null)).toBe(false);
    });

    test("non-empty name is valid", () => {
        expect(isValid("My Project")).toBe(true);
    });
});

describe("ProjectDetail — hasUnsavedChanges logic", () => {
    // hasUnsavedChanges: _savedForm && JSON.stringify(form) !== _savedForm

    function hasUnsavedChanges(savedForm, currentForm) {
        return savedForm && JSON.stringify(currentForm) !== savedForm;
    }

    test("no saved form means no unsaved changes", () => {
        expect(hasUnsavedChanges(null, { name: "test" })).toBe(null);
    });

    test("identical forms means no changes", () => {
        const form = { name: "test", description: "" };
        const saved = JSON.stringify(form);
        expect(hasUnsavedChanges(saved, form)).toBe(false);
    });

    test("different form means unsaved changes", () => {
        const saved = JSON.stringify({ name: "test", description: "" });
        const current = { name: "test changed", description: "" };
        expect(hasUnsavedChanges(saved, current)).toBe(true);
    });
});

describe("ProjectDetail — statusLabel helper", () => {
    function statusLabel(status) {
        return { ok: "OK", warning: "Warning", error: "Error" }[status] || status;
    }

    test("maps ok", () => {
        expect(statusLabel("ok")).toBe("OK");
    });

    test("maps warning", () => {
        expect(statusLabel("warning")).toBe("Warning");
    });

    test("maps error", () => {
        expect(statusLabel("error")).toBe("Error");
    });

    test("unknown returns itself", () => {
        expect(statusLabel("degraded")).toBe("degraded");
    });
});

describe("ProjectDetail — getLineNumbers logic", () => {
    function getLineNumbers(text) {
        const lines = Math.max(1, text.split("\n").length);
        return Array.from({ length: lines }, (_, i) => i + 1);
    }

    test("empty string returns [1]", () => {
        expect(getLineNumbers("")).toEqual([1]);
    });

    test("single line returns [1]", () => {
        expect(getLineNumbers("hello")).toEqual([1]);
    });

    test("three lines returns [1, 2, 3]", () => {
        expect(getLineNumbers("a\nb\nc")).toEqual([1, 2, 3]);
    });

    test("trailing newline counts as extra line", () => {
        expect(getLineNumbers("a\nb\n")).toEqual([1, 2, 3]);
    });
});

describe("ProjectDetail — ODOO_VERSIONS constant", () => {
    // The component defines ODOO_VERSIONS
    const ODOO_VERSIONS = [
        "7.0", "8.0", "9.0", "10.0", "11.0", "12.0", "13.0",
        "14.0", "15.0", "16.0", "17.0", "18.0", "19.0", "20.0",
    ];

    test("starts with 7.0", () => {
        expect(ODOO_VERSIONS[0]).toBe("7.0");
    });

    test("ends with 20.0", () => {
        expect(ODOO_VERSIONS[ODOO_VERSIONS.length - 1]).toBe("20.0");
    });

    test("contains 14 versions", () => {
        expect(ODOO_VERSIONS.length).toBe(14);
    });
});

describe("ProjectDetail — method existence", () => {
    test("save method exists", () => {
        expect(typeof ProjectDetail.prototype.save).toBe("function");
    });

    test("deleteProject method exists", () => {
        expect(typeof ProjectDetail.prototype.deleteProject).toBe("function");
    });

    test("addRepo method exists", () => {
        expect(typeof ProjectDetail.prototype.addRepo).toBe("function");
    });

    test("removeRepo method exists", () => {
        expect(typeof ProjectDetail.prototype.removeRepo).toBe("function");
    });

    test("confirmPipResolve method exists", () => {
        expect(typeof ProjectDetail.prototype.confirmPipResolve).toBe("function");
    });
});

describe("ProjectDetail — what the form offers is what the server takes", () => {
    test("only who manages backups chooses where they are kept", () => {
        const comp = Object.create(ProjectDetail.prototype);
        comp.env = { permissions: { can_manage_backups: true } };
        expect(comp.backupBackendLocked).toBe(false);
        comp.env = { permissions: { can_manage_backups: false } };
        expect(comp.backupBackendLocked).toBe(true);
        comp.env = {};
        expect(comp.backupBackendLocked).toBe(true);
    });
});

describe("ProjectDetail — what the page offers is what the server takes", () => {
    /**
     * A project page as the template reads it, for a reader with *permissions*.
     *
     * @param {object} permissions the reader's ``env.permissions``
     * @returns {ProjectDetail}
     */
    function page(permissions) {
        const comp = Object.create(ProjectDetail.prototype);
        comp.env = { permissions };
        return comp;
    }

    test("only a manager is offered to delete the project", () => {
        expect(page({ can_delete_project: true }).canDeleteProject).toBe(true);
        expect(page({ can_delete_project: false }).canDeleteProject).toBe(false);
        expect(page({}).canDeleteProject).toBe(false);
    });

    test("reviving restores a copy, so it is offered to who manages backups", () => {
        expect(page({ can_deploy: true, can_manage_backups: true }).canReviveArchived).toBe(true);
        expect(page({ can_deploy: true, can_manage_backups: false }).canReviveArchived).toBe(false);
    });
});

describe("ProjectDetail — the save bar", () => {
    /**
     * A stand-in with what the page edits, taken as saved.
     *
     * @returns {object} the stand-in
     */
    function page() {
        const comp = Object.create(ProjectDetail.prototype);
        comp.state = {
            form: { name: "shop", odoo_initial_lang: null },
            selectedTags: [{ id: 1, name: "eu" }],
            repos: [{ _key: "srv_4", id: 4, url: "https://x/y.git", commit_sha: "" }],
            pipDeps: "requests",
            aptDeps: "",
            members: [],
            langs: [],
            project: { name: "shop" },
        };
        // Takes only the call Discard makes, and logs it.
        comp.validator = { clearErrors: () => expect.step("clearErrors") };
        comp._snapshotForm();
        return comp;
    }

    test("a new repository shows under All with the filter cleared", () => {
        const comp = page();
        comp.state.repoSearch = "web";
        comp.state.repoGroup = "oca";
        comp.addRepo();
        expect(comp.state.repoGroup).toBe("all");
        expect(comp.state.repoSearch).toBe("");
        expect(comp.state.repos[0].id).toBe(null);
        expect(comp.state.repos[0].url).toBe("");
    });

    test("tags, repositories and dependencies count, and Discard puts them back", () => {
        const comp = page();
        expect(comp.unsavedCount).toBe(0);
        comp.state.form.name = "shop2";
        comp.state.selectedTags.push({ id: 2, name: "prod" });
        comp.state.pipDeps = "requests\nlxml";
        expect(comp.unsavedCount).toBe(3);
        expect(comp.hasUnsavedChanges).toBe(true);
        comp.discard();
        expect(comp.state.form.name).toBe("shop");
        expect(comp.state.selectedTags).toEqual([{ id: 1, name: "eu" }]);
        expect(comp.state.pipDeps).toBe("requests");
        expect(comp.hasUnsavedChanges).toBe(false);
        expect.verifySteps(["clearErrors"]);
    });

    test("a pin the server stored is not an unsaved change", () => {
        const comp = page();
        comp.onRepoChange("srv_4", "commit_sha", "abc123");
        expect(comp.state.repos[0].commit_sha).toBe("abc123");
        expect(comp.unsavedCount).toBe(0);
        comp.onRepoChange("srv_4", "addons", "sale_x");
        expect(comp.unsavedCount).toBe(1);
    });

    test("what was sent is saved, with the ids of new rows; a later edit stays unsaved", async () => {
        const answer = new Deferred();
        patchWithCleanup(rpc, { _rpc: () => answer });
        const comp = page();
        comp.props = { project_id: 3 };
        comp.validator = { validate: () => ({ isValid: true, firstError: "" }) };
        comp.env = {
            toast: { success: () => expect.step("saved") },
            refreshAlertCount: () => expect.step("alerts"),
        };
        comp.state.repos.unshift({ _key: "new_1", id: null, url: "https://x/z.git", commit_sha: "" });
        const saving = comp.save();
        comp.state.form.name = "shop2";
        answer.resolve({ repos: [{ id: 9 }, { id: 4 }] });
        await saving;
        expect.verifySteps(["saved", "alerts"]);
        expect(comp.state.repos[0].id).toBe(9);
        expect(JSON.parse(comp._savedForm).repos[0].id).toBe(9);
        // Only the name typed while the save was out is unsaved.
        expect(comp.unsavedCount).toBe(1);
    });

    test("requirements fetched after Discard leave the dependencies as saved", async () => {
        const answer = new Deferred();
        patchWithCleanup(rpc, { _rpc: () => answer });
        const comp = page();
        comp.state.form.name = "shop2";
        const fetching = comp._fetchAndMergeRequirements("https://x/y.git", "19.0");
        comp.discard();
        answer.resolve({ ok: true, found: true, content: "lxml\n" });
        await fetching;
        expect(comp.state.pipDeps).toBe("requests");
        expect(comp.unsavedCount).toBe(0);
        expect.verifySteps(["clearErrors"]);
    });
});

describe("ProjectDetail — reviving an archived instance", () => {
    // Its notices are translated strings.
    beforeEach(() => allowTranslations());

    test("the domains it comes back without are told", async () => {
        for (const warning of [undefined, "prod comes back without shop.example.com"]) {
            patchWithCleanup(rpc, {
                _rpc: () => Promise.resolve({ ok: true, job_ids: [3], warning }),
            });
            const comp = Object.create(ProjectDetail.prototype);
            comp.props = { project_id: 2 };
            comp.state = { reviveModal: { instance: { id: 5, name: "prod" }, hostId: 7 } };
            comp.env = {
                toast: {
                    success: () => expect.step("reviving"),
                    warning: (msg) => expect.step(`warning: ${msg}`),
                },
                navigate: (page) => expect.step(page),
            };
            comp.refreshArchived = async () => expect.step("refresh");
            await comp.confirmRevive();
            expect.verifySteps([
                "reviving",
                ...(warning ? [`warning: ${warning}`] : []),
                "refresh",
                "instance_detail",
            ]);
        }
    });
});

describe("ProjectDetail — deleting an archived instance", () => {
    // Its notices are translated strings.
    beforeEach(() => allowTranslations());

    /**
     * A page with no archived row, whose toasts, list refresh and tab
     * change are logged as steps.
     *
     * @returns {ProjectDetail} the page, built without mounting it
     */
    function page() {
        const comp = Object.create(ProjectDetail.prototype);
        comp.state = { archived: [], deleteArchivedModal: null };
        comp.env = {
            toast: {
                success: () => expect.step("deleting"),
                error: (msg) => expect.step(`error: ${msg}`),
            },
        };
        comp.refreshArchived = async () => expect.step("refresh");
        comp.setTab = (tab) => expect.step(`tab ${tab}`);
        return comp;
    }

    /**
     * Answer the page's calls as the server would, logging each.
     *
     * @param {Array} calls receives ``[route, params]`` per call
     */
    function answer(calls) {
        patchWithCleanup(rpc, {
            _rpc: (url, params) => {
                calls.push([url, params]);
                if (url === "/cloud/get_hosts") {
                    return Promise.resolve({ hosts: [
                        { id: 7, name: "srv-live", status: "compatible", traefik_deployed: true },
                        { id: 8, name: "srv-new", status: "unknown", traefik_deployed: false },
                    ] });
                }
                return Promise.resolve({ ok: true, job_ids: [3] });
            },
        });
    }

    test("one with no server left to delete its copy asks for one and sends it", async () => {
        const calls = [];
        answer(calls);
        const comp = page();
        await comp.openDeleteArchived({ id: 5, name: "prod", has_copy: true, needs_host: true });
        expect(comp.deleteArchivedHostOptions).toEqual([{ value: 7, label: "srv-live" }]);
        comp.onDeleteArchivedInput({ target: { value: "prod" } });
        expect(comp.deleteArchivedConfirmed).toBe(false);
        comp.setDeleteArchivedHost(7);
        expect(comp.deleteArchivedConfirmed).toBe(true);
        await comp.confirmDeleteArchived();
        expect(calls.at(-1)).toEqual([
            "/cloud/delete_archived_instance",
            { instance_id: 5, confirm_name: "prod", host_id: 7 },
        ]);
        expect.verifySteps(["deleting", "refresh", "tab general"]);
    });

    test("one whose server can delete its copy asks for none", async () => {
        const calls = [];
        answer(calls);
        const comp = page();
        await comp.openDeleteArchived({ id: 6, name: "stg", has_copy: true, needs_host: false });
        expect(calls).toEqual([]);
        comp.onDeleteArchivedInput({ target: { value: "stg" } });
        expect(comp.deleteArchivedConfirmed).toBe(true);
        await comp.confirmDeleteArchived();
        expect(calls).toEqual([
            ["/cloud/delete_archived_instance", { instance_id: 6, confirm_name: "stg" }],
        ]);
        expect.verifySteps(["deleting", "refresh", "tab general"]);
    });
});
