import { Component, useState } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { _t } from "@web/core/l10n/translation";
import { ModuleSelector } from "../module_selector/module_selector";
import { SearchSelect } from "../search_select/search_select";

/**
 * The settings tab a read error points to.
 *
 * @param {string|boolean} hint the route's ``settings_hint``: "github",
 *     "git_providers", or true from an older answer (GitHub)
 * @returns {string|boolean} the tab, or false for none
 */
export function settingsTab(hint) {
    if (!hint) {
        return false;
    }
    return hint === "git_providers" ? "git_providers" : "github";
}

/** The ``line_model`` of ``/cloud/register_git_hook``, per repository model. */
export const HOOK_LINE_MODELS = Object.freeze({
    "cloud.project.repo": "project",
    "cloud.instance.repo": "instance",
});

/** What a webhook's state means for push-to-rebuild (``repo_capabilities``). */
const HOOK_STATE_CAPABILITY = Object.freeze({
    pending: "hook_pending", active: "ok", failing: "hook_failing", orphan: "hook_pending",
});

/**
 * The push-to-rebuild state of a webhook, as ``repo_capabilities`` says it.
 *
 * @param {string} state a webhook's state (``cloud.gitlab.hook``)
 * @returns {string} ``ok``, ``hook_pending`` or ``hook_failing``
 */
export function pushRebuildOfHook(state) {
    return HOOK_STATE_CAPABILITY[state] || "hook_pending";
}

/**
 * The GitLab lines whose pushes do not rebuild: unfrozen, saved with a
 * webhook that is missing, without deliveries or disabled by GitLab.
 *
 * @param {Object[]} repos repository lines with ``repo_capabilities``
 * @returns {Object[]} those lines
 */
export function gitlabReposWithoutHook(repos) {
    return (repos || []).filter((repo) => {
        const caps = repo.repo_capabilities;
        return caps?.provider === "gitlab" && !repo.commit_sha && caps.push_rebuild !== "ok";
    });
}

/**
 * The origins the Repositories tab sorts its lines by, in the pills' order
 * after «All»: OCA's (github.com/OCA/…), Odoo S.A.'s (github.com/odoo/…),
 * and every other one, the project's own included. Read from the URL in
 * the browser: nothing is stored.
 */
export const REPO_GROUPS = Object.freeze(["oca", "odoo", "other"]);

/** The GitHub owner of a repository URL: https, SSH (git@github.com:) or bare. */
const GITHUB_OWNER_RE = /^(?:[a-z][a-z0-9+.-]*:\/\/)?(?:[^@/\s]+@)?(?:www\.)?github\.com[/:]([^/\s]+)\/[^/\s]/i;

/**
 * The origin of a repository line, read from its URL.
 *
 * @param {string} url the line's URL, as typed or saved
 * @returns {string} ``oca``, ``odoo`` or ``other``
 */
export function repoGroup(url) {
    const match = GITHUB_OWNER_RE.exec((url || "").trim());
    const owner = match ? match[1].toLowerCase() : "";
    return owner === "oca" || owner === "odoo" ? owner : "other";
}

/**
 * The label of an origin, on its pill and at the start of each line.
 *
 * @param {string} group ``oca``, ``odoo`` or ``other``
 * @returns {string}
 */
export function repoGroupLabel(group) {
    if (group === "oca") {
        return _t("OCA");
    }
    return group === "odoo" ? _t("Odoo") : _t("Other");
}

/**
 * Whether a repository line matches the Repositories tab's filter: its URL,
 * or a module it names, to use or to leave out, at its root or in one of
 * its module subfolders.
 *
 * @param {Object} repo the line: ``url``, ``addons``, ``excludes``, ``addons_paths``
 * @param {string} query the filter, already in lower case; empty matches all
 * @returns {boolean}
 */
export function repoMatches(repo, query) {
    if (!query) {
        return true;
    }
    const texts = [repo.url, repo.addons, repo.excludes];
    for (const entry of repo.addons_paths || []) {
        texts.push(entry.addons, entry.excludes);
    }
    return texts.some((text) => (text || "").toLowerCase().includes(query));
}

/**
 * The lines the Repositories tab shows: those matching the filter, within
 * the open origin.
 *
 * @param {Object[]} repos the lines, as the page keeps them
 * @param {string} query the filter, as typed
 * @param {string} group ``all`` or one of :data:`REPO_GROUPS`
 * @returns {Object[]} the lines shown, in their order
 */
export function filterRepos(repos, query, group) {
    const q = (query || "").trim().toLowerCase();
    return (repos || []).filter(
        (repo) => repoMatches(repo, q) && (group === "all" || repoGroup(repo.url) === group)
    );
}

/**
 * The pills above the Repositories tab's lines: «All» and one per origin,
 * each counting the lines that match the filter. A line without a URL yet
 * (a new one) has no origin: «All» counts it, no origin does.
 *
 * @param {Object[]} repos the lines, as the page keeps them
 * @param {string} query the filter, as typed
 * @returns {{key: string, label: string, count: number}[]}
 */
export function repoGroupPills(repos, query) {
    const matching = filterRepos(repos, query, "all");
    return [
        {key: "all", label: _t("All"), count: matching.length},
        ...REPO_GROUPS.map((group) => ({
            key: group,
            label: repoGroupLabel(group),
            count: matching.filter(
                (repo) => (repo.url || "").trim() && repoGroup(repo.url) === group
            ).length,
        })),
    ];
}

/**
 * The first seven characters of a commit, as the panel shows one.
 *
 * @param {string} sha a commit
 * @returns {string}
 */
export function shortCommit(sha) {
    return (sha || "").slice(0, 7);
}

/**
 * What the Repositories tab says of the commit a line runs.
 *
 * @param {Object|null} running ``{sha, state, url}`` as ``/cloud/get_instance``
 *     gives it (``running_commit``, ``running_state``,
 *     ``running_commit_url``), or null where nothing runs
 * @param {string} pinned the line's pinned commit, "" when it follows its branch
 * @returns {string} ``none``, ``unknown``, ``changed``, ``running``,
 *     ``frozen_running`` or ``frozen_other``
 */
export function runningView(running, pinned) {
    if (!running) {
        return "none";
    }
    if (running.state !== "running" && running.state !== "changed") {
        return "unknown";
    }
    if (running.state === "changed") {
        return "changed";
    }
    if (!pinned) {
        return "running";
    }
    return running.sha.startsWith(pinned.toLowerCase()) ? "frozen_running" : "frozen_other";
}

/**
 * What «Freeze all» says of the repositories it could not freeze.
 *
 * @param {{repo: string, error: string}[]} [failed] what the route answered
 * @returns {string} each one with its reason, or "" when all were frozen
 */
export function notFrozenText(failed = []) {
    if (!failed.length) return "";
    return _t("Not frozen: %(repos)s", {
        repos: failed
            .map(({ repo, error }) => (error ? `${repo} (${error})` : repo))
            .join(", "),
    });
}

/** Stands for the linked commit inside a translated sentence. */
const COMMIT_MARK = "\u0001";

/**
 * What the Repositories tab says of what a line runs, as the text before
 * its commit and the text after it: the commit goes between, linked.
 *
 * @param {string} view what ``runningView`` answered
 * @param {string} [pinned] the line's pinned commit
 * @param {string} [alias] the line's alias, as repos.yaml names it
 * @returns {string[]} ``[]`` for nothing to say, ``[text]`` for a sentence
 *     without a commit, ``[before, after]`` around it
 */
export function runningSentence(view, pinned = "", alias = "") {
    const commit = COMMIT_MARK;
    let text;
    switch (view) {
        case "running":
            text = _t("Running %(commit)s", { commit });
            break;
        case "frozen_running":
            text = _t("Frozen at the running commit %(commit)s", { commit });
            break;
        case "frozen_other":
            text = _t("Frozen at %(pinned)s · running %(commit)s: rebuild to apply", {
                pinned: shortCommit(pinned),
                commit,
            });
            break;
        case "changed":
            text = _t("Changed since the last rebuild: %(alias)s runs %(commit)s", { alias, commit });
            break;
        case "unknown":
            return [_t("Not recorded yet: the next rebuild records it")];
        default:
            return [];
    }
    return String(text).split(COMMIT_MARK);
}

/**
 * RepoEditor — single repo card with branch and module selectors read from
 * GitHub or from a Git provider (GitLab).
 *
 * Props:
 *   repo      — { id, url, branch, addons?, excludes?, addons_paths?,
 *                 commit_sha?, repo_capabilities? }
 *   hasAddons — bool (true for instance repos, false for project repos)
 *   onChange  — (field, value) => void
 *   onRemove  — () => void
 *   running   — what the line runs, ``{sha, state, url}``, or null where
 *               the instance runs nothing (not deployed, a project's line)
 *   freezeRefusal — why freezing is refused now, or ""
 */
export class RepoEditor extends Component {
    static template = "incubacloud.RepoEditor";
    static components = { SearchSelect, ModuleSelector };
    static props = {
        repo:               { type: Object },
        hasAddons:          { type: Boolean },
        onChange:           { type: Function },
        onRemove:           { type: Function },
        preferredBranch:    { type: String, optional: true },
        onFetchRequirements: { type: Function, optional: true },
        repoModel:          { type: String, optional: true },
        hideFreeze:         { type: Boolean, optional: true },
        running:            { type: [Object, { value: null }], optional: true },
        freezeRefusal:      { type: String, optional: true },
    };

    setup() {
        this.state = useState({
            branches:        [],
            modules:         [],
            // The modules the branch holds outside its root, by subfolder
            // (``/cloud/get_repo_modules``'s ``subdirs``).
            subdirs:         {},
            loadingBranches: false,
            loadingModules:  false,
            branchError:     null,
            // Which settings tab fixes the read error: "github",
            // "git_providers", or false.
            branchSettingsHint: false,
            moduleError:     null,
            freezing:        false,
            // The Git provider's host the last branch read named, for a
            // line not saved yet (GitLab only), or null.
            providerHost:    null,
            // The webhook's push-to-rebuild state after «Register
            // webhook», over the saved capabilities, or null.
            pushRebuild:     null,
            registering:     false,
            // Why the panel could not register the webhook by itself.
            hookManualReason: null,
            hookError:       null,
        });
        // The URL the line was saved with: its capabilities describe it,
        // not one typed since.
        this.savedUrl = this.props.repo.url;
    }

    get isFrozen() {
        return !!this.props.repo.commit_sha;
    }

    /**
     * The origin of the line (``oca``, ``odoo``, ``other``), or nothing
     * while it has no URL yet.
     *
     * @returns {string}
     */
    get group() {
        return this.props.repo.url ? repoGroup(this.props.repo.url) : "";
    }

    /**
     * The origin label at the start of the line (OCA, Odoo, Other), or
     * nothing while it has no URL yet.
     *
     * @returns {string}
     */
    get groupLabel() {
        return this.group ? repoGroupLabel(this.group) : "";
    }

    /**
     * Whether this line's URL is read-only for the user: a saved line, or a
     * new instance's line that comes from its project (``from_project``),
     * names another repository only from Project Manager up, as the server
     * checks (``can_change_repo_url``). Its branch stays editable.
     *
     * @returns {boolean}
     */
    get urlLocked() {
        const repo = this.props.repo;
        return (!!repo.id || !!repo.from_project) && !this.env.permissions?.can_change_repo_url;
    }

    /** The URL field's tooltip while it is read-only. */
    get urlLockedTitle() {
        return _t("Only a Project Manager or higher can change the repository URL.");
    }

    get shortSha() {
        return shortCommit(this.props.repo.commit_sha);
    }

    /**
     * What runs of this saved line, or null for a line not saved yet or an
     * instance that runs nothing.
     *
     * @returns {Object|null} ``{sha, state, url}``
     */
    get running() {
        return this.props.repo.id ? this.props.running || null : null;
    }

    /** How the line shows what it runs (``runningView``). */
    get runningView() {
        return runningView(this.running, this.props.repo.commit_sha || "");
    }

    /** What the line says of what it runs (``runningSentence``). */
    get runningSentence() {
        return runningSentence(this.runningView, this.props.repo.commit_sha || "", this.alias);
    }

    /** The running commit, shortened. */
    get runningShort() {
        return shortCommit(this.running?.sha);
    }

    /** The line's alias, as repos.yaml names it: its URL's last part. */
    get alias() {
        return (this.props.repo.url || "").trim().replace(/\/+$/, "").replace(/\.git$/, "").split("/").pop();
    }

    /** The freeze button's tooltip. */
    get freezeTitle() {
        if (this.isFrozen) {
            return _t("Pinned to %(sha)s — click to unfreeze", { sha: this.props.repo.commit_sha });
        }
        if (this.props.freezeRefusal) {
            return this.props.freezeRefusal;
        }
        if (this.runningView === "running") {
            return _t("Freeze at the running commit %(sha)s", { sha: this.runningShort });
        }
        if (this.running) {
            return _t("Freeze at the branch's current commit: the running one is not recorded");
        }
        return _t("Freeze to current HEAD");
    }

    /**
     * What the panel does with this line's repository, as the server said
     * (``repo_capabilities``), or null for a line not saved yet.
     */
    get capabilities() {
        return this.props.repo.repo_capabilities || null;
    }

    /**
     * The GitLab host of this line, from the last branch read or the
     * saved line's capabilities, or null for GitHub.
     */
    get gitlabHost() {
        if (this.state.providerHost) {
            return this.state.providerHost;
        }
        const saved = this.props.repo.url === this.savedUrl;
        return saved && this.capabilities?.provider === "gitlab" ? this.capabilities.host : null;
    }

    /**
     * Whether the line on screen is the one saved: a webhook is registered
     * from a saved line, with the URL it was saved with.
     */
    get isSavedLine() {
        return !!this.props.repo.id && this.props.repo.url === this.savedUrl;
    }

    /**
     * The push-to-rebuild state of this GitLab line: ``ok``, ``no_hook``,
     * ``hook_pending``, ``hook_failing``, or ``unsaved`` for a line not
     * saved yet (or with a URL typed since).
     */
    get pushRebuild() {
        if (!this.isSavedLine || this.capabilities?.provider !== "gitlab") {
            return "unsaved";
        }
        return this.state.pushRebuild || this.capabilities.push_rebuild || "no_hook";
    }

    /**
     * «Register webhook»: create the webhook of this line's path in
     * GitLab, or say why it must be set up by hand.
     *
     * @returns {Promise<void>}
     */
    async registerHook() {
        const lineModel = HOOK_LINE_MODELS[this.props.repoModel];
        if (!lineModel || !this.isSavedLine) {
            return;
        }
        this.state.registering = true;
        this.state.hookError = null;
        this.state.hookManualReason = null;
        try {
            const res = await rpc("/cloud/register_git_hook", {
                line_model: lineModel, line_id: this.props.repo.id,
            });
            if (!res.ok) {
                this.state.hookError = res.error;
                return;
            }
            this.state.pushRebuild = pushRebuildOfHook(res.hook.state);
            if (res.manual) {
                this.state.hookManualReason = res.reason;
            }
        } catch {
            this.state.hookError = _t("Could not reach the server.");
        } finally {
            this.state.registering = false;
        }
    }

    // ── GitHub fetchers ────────────────────────────────────────────────────

    async _fetchBranches(url) {
        if (!url) return;
        this.state.loadingBranches = true;
        this.state.branchError = null;
        this.state.branchSettingsHint = false;
        this.state.branches = [];
        this.state.providerHost = null;
        try {
            const data = await rpc("/cloud/get_repo_branches", { url });
            this.state.branches = data.branches || [];
            this.state.providerHost = data.provider === "gitlab" ? data.host : null;
            if (!data.ok && data.error) {
                this.state.branchError = data.error;
                this.state.branchSettingsHint = settingsTab(data.settings_hint);
            }
        } catch {
            this.state.branchError = "Could not reach Odoo server";
        } finally {
            this.state.loadingBranches = false;
        }
    }

    async _fetchModules(url, branch) {
        if (!url || !branch) return;
        this.state.loadingModules = true;
        this.state.moduleError = null;
        this.state.modules = [];
        this.state.subdirs = {};
        try {
            const data = await rpc("/cloud/get_repo_modules", { url, branch });
            this.state.modules = data.modules || [];
            this.state.subdirs = data.subdirs || {};
            if (!data.ok && data.error) {
                this.state.moduleError = data.error;
            }
        } catch {
            this.state.moduleError = "Could not reach Odoo server";
        } finally {
            this.state.loadingModules = false;
        }
    }

    // ── URL ────────────────────────────────────────────────────────────────

    onUrlInput(ev) {
        if (this.urlLocked) return;
        this.props.onChange("url", ev.target.value);
    }

    async onUrlBlur(ev) {
        // A read-only URL is focused and left without changing: the branch
        // and the modules stay as they are.
        if (this.urlLocked) return;
        const url = (ev.target.value || "").trim();
        if (!url) return;
        // Normalise URL in parent state first so repo.url is correct when
        // onBranchChange fires and the parent calls _fetchAndMergeRequirements.
        this.props.onChange("url", url);
        // Reset branch/addons/excludes and reload branches whenever URL changes
        this.props.onChange("branch", "");
        if (this.props.hasAddons) {
            this.props.onChange("addons", "");
            this.props.onChange("excludes", "");
        }
        this.state.modules = [];
        await this._fetchBranches(url);
        // Auto-select best branch so requirements fetch is always triggered.
        // Priority: preferredBranch (project version) → main → master → first.
        const branches = this.state.branches;
        if (branches.length) {
            const preferred = this.props.preferredBranch;
            const best = (preferred && branches.includes(preferred) ? preferred : null)
                ?? ["main", "master"].find(b => branches.includes(b))
                ?? branches[0];
            await this.onBranchChange(best);
            // Call explicit callback with the resolved url+branch so the parent
            // can fetch requirements without relying on reactive state timing.
            this.props.onFetchRequirements?.(url, best);
        }
    }

    // ── Branch ────────────────────────────────────────────────────────────

    async onBranchOpen() {
        if (!this.state.branches.length && !this.state.loadingBranches && this.props.repo.url) {
            await this._fetchBranches(this.props.repo.url);
        }
    }

    async onBranchChange(branch) {
        this.props.onChange("branch", branch);
        if (this.props.hasAddons) {
            this.props.onChange("addons", "");
            this.props.onChange("excludes", "");
            this.state.modules = [];
            this.state.moduleError = null;
            if (branch) await this._fetchModules(this.props.repo.url, branch);
        }
    }

    // ── Module selectors ───────────────────────────────────────────────────

    /** Set of module names currently in the "exclude" list. */
    get excludedSet() {
        return new Set(
            (this.props.repo.excludes || "")
                .split(",").map(s => s.trim()).filter(Boolean)
        );
    }

    /** Set of module names currently in the "include" list. */
    get includedSet() {
        return new Set(
            (this.props.repo.addons || "")
                .split(",").map(s => s.trim()).filter(Boolean)
        );
    }

    /** Lazy-load modules when a ModuleSelector is first opened. */
    async onModuleOpen() {
        if (
            !this.state.modules.length &&
            !this.state.loadingModules &&
            this.props.repo.url &&
            this.props.repo.branch
        ) {
            await this._fetchModules(this.props.repo.url, this.props.repo.branch);
        }
    }

    // ── Module subfolders (``addons_paths``) ────────────────────────────

    /** The line's module subfolders, as saved or edited: ``{path, addons, excludes}``. */
    get addonsPaths() {
        return this.props.repo.addons_paths || [];
    }

    /** Subfolders the branch holds modules in that the line does not declare yet. */
    get suggestedSubdirs() {
        const declared = new Set(this.addonsPaths.map((entry) => entry.path));
        return Object.keys(this.state.subdirs || {}).filter((path) => !declared.has(path)).sort();
    }

    /**
     * The modules the branch holds in a subfolder, for its selectors.
     *
     * @param {string} path the subfolder
     * @returns {string[]}
     */
    subfolderModules(path) {
        return (this.state.subdirs || {})[path] || [];
    }

    /**
     * Whether a subfolder path is one the server would refuse: the same rule
     * as ``is_valid_addons_path``, so the row is marked before it is saved. An
     * empty path is not invalid: the server drops that row.
     *
     * @param {string} path the subfolder as typed
     * @returns {boolean}
     */
    isInvalidSubfolder(path) {
        const text = (path || "").replace(/^\/+|\/+$/g, "");
        return Boolean(text) && (
            text.length > 200 ||
            !/^[A-Za-z0-9_][A-Za-z0-9_.-]*(\/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$/.test(text)
        );
    }

    /**
     * The names a subfolder's ``addons`` or ``excludes`` holds, to block them
     * in its other selector.
     *
     * @param {string} text a comma-separated list
     * @returns {Set<string>}
     */
    namesOf(text) {
        return new Set((text || "").split(",").map((s) => s.trim()).filter(Boolean));
    }

    /**
     * Send the line's subfolders: an empty list is stored as none.
     *
     * @param {Object[]} paths the new list
     */
    _setAddonsPaths(paths) {
        this.props.onChange("addons_paths", paths.length ? paths : false);
    }

    /**
     * «Add subfolder»: a new row, with *path* when it was detected, and
     * the branch's modules read for its selectors.
     *
     * @param {string} [path] the subfolder, or "" for one to type
     */
    addSubfolder(path = "") {
        this._setAddonsPaths([...this.addonsPaths, { path, addons: "", excludes: "" }]);
        this.onModuleOpen();
    }

    /**
     * Change one value of a subfolder row.
     *
     * @param {number} index the row
     * @param {string} field ``path``, ``addons`` or ``excludes``
     * @param {string} value its new value
     */
    updateSubfolder(index, field, value) {
        this._setAddonsPaths(
            this.addonsPaths.map((entry, i) => (i === index ? { ...entry, [field]: value } : entry))
        );
    }

    /**
     * Remove a subfolder row.
     *
     * @param {number} index the row
     */
    removeSubfolder(index) {
        this._setAddonsPaths(this.addonsPaths.filter((_entry, i) => i !== index));
    }

    // ── Freeze / Unfreeze ───────────────────────────────────────────────

    async toggleFreeze() {
        const { id, url, branch } = this.props.repo;
        const model = this.props.repoModel;
        this.state.branchSettingsHint = false;

        if (this.isFrozen) {
            // Unfreeze
            if (id && model) {
                await rpc("/cloud/unfreeze_repo", { repo_id: id, model });
            }
            this.props.onChange("commit_sha", "");
            return;
        }

        if (!url || !branch) return;
        this.state.freezing = true;
        try {
            let sha;
            if (id && model) {
                // Saved repo — freeze directly in DB
                const res = await rpc("/cloud/freeze_repo", { repo_id: id, model });
                if (res.ok) {
                    sha = res.sha;
                    if (res.source === "branch_head" && this.running) {
                        this.env.toast?.warning(
                            _t("Frozen at the branch's current commit %(sha)s: the running one is not recorded.", {
                                sha: shortCommit(sha),
                            })
                        );
                    }
                } else {
                    this.state.branchError = res.error || "Could not freeze";
                    this.state.branchSettingsHint = settingsTab(res.settings_hint);
                    return;
                }
            } else {
                // Unsaved repo — just fetch SHA locally
                const res = await rpc("/cloud/get_branch_head", { url, branch });
                if (res.ok) {
                    sha = res.sha;
                } else {
                    this.state.branchError = res.error || "Could not fetch HEAD";
                    this.state.branchSettingsHint = settingsTab(res.settings_hint);
                    return;
                }
            }
            this.props.onChange("commit_sha", sha);
        } catch {
            this.state.branchError = "Could not reach server";
        } finally {
            this.state.freezing = false;
        }
    }
}
