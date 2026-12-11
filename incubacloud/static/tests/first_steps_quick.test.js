import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { click, edit, queryOne } from "@odoo/hoot-dom";
import { advanceTime, animationFrame, Deferred } from "@odoo/hoot-mock";
import { allowTranslations, mountWithCleanup, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { rpc } from "@web/core/network/rpc";
import {
    FirstSteps,
    firstStepsStore,
    PROGRESS_POLL_LIMIT_MS,
    PROGRESS_POLL_MS,
    registerFirstStepsHeader,
} from "@incubacloud/components/first_steps/first_steps";
import { CREATE_ODOO_ROUTE } from "@incubacloud/components/first_steps/first_steps_quick";
import { relayIcon } from "@incubacloud/utils/icons";

/**
 * «Create my Odoo»: the short form of the deploy step, Retry, the card asking
 * again while something runs, and what a call that fails leaves.
 */

/**
 * The deploy step in one of the short form's phases.
 *
 * @param {object} over - what differs from a form asking for a name
 * @returns {object}
 */
function deployStep(over = {}) {
    return {
        code: "deploy", title: "Deploy Odoo", help: "A project holds your instances.",
        optional: false, state: "todo", failed: false, waiting: false, progress: false,
        actions: [
            { code: "create_odoo", label: "Create my Odoo", quick: true },
            { code: "more_options", label: "More options", route: "new_project", params: {} },
        ],
        guide_url: "https://docs.incubacloud.io/getting-started/first-deploy/",
        quick: {
            phase: "form", needs_name: true, project_name: "",
            versions: [["19.0", "19.0"], ["18.0", "18.0"]], version: "19.0",
            host_name: "fs-host", blocked: false, notice: "", notice_actions: [],
        },
        ...over,
    };
}

/**
 * A state of ``/cloud/first_steps`` with *deploy* as its third step, next.
 *
 * @param {object} deploy - the deploy step
 * @returns {object}
 */
function stateWith(deploy) {
    return {
        enabled: true, visible: true, hidden: false, pending: true,
        collapsed: false, done: 2, required: 3, optional_left: 2, next: "deploy",
        header: {},
        steps: [
            { code: "server", title: "Get a server", help: "", optional: false,
              state: "done", failed: false, waiting: false, progress: false, actions: [], guide_url: "" },
            { code: "backups", title: "Set up backups", help: "", optional: false,
              state: "done", failed: false, waiting: false, progress: false, actions: [], guide_url: "" },
            deploy,
        ],
    };
}

/**
 * Answer the card's calls: *answers* by route, a function or a value.
 *
 * @param {object} answers - ``{route: value | (params) => value}``
 * @returns {Array} the calls made, ``[route, params]``
 */
function answerCalls(answers) {
    const calls = [];
    patchWithCleanup(rpc, {
        _rpc(url, params) {
            calls.push([url, params]);
            const answer = answers[url];
            const value = typeof answer === "function" ? answer(params) : answer;
            return value instanceof Promise ? value : Promise.resolve(value);
        },
    });
    return calls;
}

async function mountCard(data, env = {}) {
    firstStepsStore.data = data;
    firstStepsStore.loaded = true;
    await mountWithCleanup(FirstSteps, {
        env: {
            icon: relayIcon, navigate: () => {},
            toast: { error: () => {}, success: () => {} },
            ...env,
        },
        noMainContainer: true,
    });
}

describe("FirstStepsQuick — Create my Odoo", () => {
    beforeEach(() => {
        allowTranslations();
        registerFirstStepsHeader(null);
    });

    test("the form: a name, the series as New project picks it, the server, the button", async () => {
        await mountCard(stateWith(deployStep()));
        expect("form.ic-fs-quick").toHaveCount(1);
        expect("input.ic-fs-quick-name").toHaveAttribute("placeholder", "My company");
        expect('button.rl-sel__trigger[aria-label="Odoo version"]').toHaveCount(1);
        expect(".ic-fs-quick-host").toHaveText("It will run on fs-host.");
        expect("button.ic-fs-quick-submit").toHaveText("Create my Odoo");
        expect("button.ic-fs-quick-submit").toHaveClass("rl-btn-primary");
        expect("button.ic-fs-quick-more").toHaveText("More options");
        // The form's button is drawn once, by the form.
        expect(".ic-fs-action:contains(Create my Odoo)").toHaveCount(1);
    });

    test("with a project, no field: the project and the series are said", async () => {
        const deploy = deployStep({
            actions: [
                { code: "create_odoo", label: "Create my Odoo", quick: true },
                { code: "open_instance", label: "Open the instance", route: "instance_detail",
                  params: { project_id: 1, instance_id: 2 } },
            ],
        });
        deploy.quick = { ...deploy.quick, needs_name: false, project_name: "Acme", versions: [] };
        await mountCard(stateWith(deploy));
        expect("input.ic-fs-quick-name").toHaveCount(0);
        expect(".ic-fs-quick-project").toHaveText("In your project Acme, Odoo 19.0.");
        expect(".ic-fs-quick-more").toHaveCount(0);
        expect(".ic-fs-quick .ic-fs-action:contains(Open the instance)").toHaveCount(1);
    });

    test("the button is off while the call runs and while something blocks it", async () => {
        const answer = new Deferred();
        const calls = answerCalls({ [CREATE_ODOO_ROUTE]: () => answer });
        await mountCard(stateWith(deployStep()));
        await click("input.ic-fs-quick-name");
        await edit("Acme");
        await click("button.ic-fs-quick-submit");
        await animationFrame();
        expect("button.ic-fs-quick-submit").toHaveAttribute("disabled");
        expect("button.ic-fs-quick-submit").toHaveText("Creating…");
        expect(calls).toEqual([[CREATE_ODOO_ROUTE, {
            project_id: false, instance_id: false, name: "Acme", odoo_version: "19.0",
        }]]);
        answer.resolve({ ok: true, state: stateWith(deployStep({ quick: { phase: "deploying" } })) });
        await animationFrame();
        expect("form.ic-fs-quick").toHaveCount(0);

        const blocked = deployStep();
        blocked.quick = {
            ...blocked.quick, blocked: true,
            notice: "Production needs a backup destination before it deploys.",
            notice_actions: [{ code: "new_backup_backend", label: "Add a backup destination",
                               route: "new_backup_backend", params: {} }],
        };
        firstStepsStore.data = stateWith(blocked);
        await animationFrame();
        expect("button.ic-fs-quick-submit").toHaveAttribute("disabled");
        expect(".ic-fs-quick-notice .ic-fs-help").toHaveText(
            "Production needs a backup destination before it deploys.",
        );
        expect(".ic-fs-quick-notice .ic-fs-action").toHaveText("Add a backup destination");
    });

    test("a refusal goes under its field, or under the button without one", async () => {
        let field = "name";
        answerCalls({
            [CREATE_ODOO_ROUTE]: () => ({
                ok: false, error: "Give your Odoo a name.", field,
                state: stateWith(deployStep()),
            }),
        });
        await mountCard(stateWith(deployStep()));
        await click("button.ic-fs-quick-submit");
        await animationFrame();
        expect(".ic-fs-quick-field .ic-fs-quick-error").toHaveText("Give your Odoo a name.");
        expect(".ic-fs-quick-field .ic-fs-quick-error").toHaveAttribute("role", "alert");
        expect("input.ic-fs-quick-name").toHaveAttribute("aria-invalid", "true");
        field = null;
        await click("button.ic-fs-quick-submit");
        await animationFrame();
        expect(".ic-fs-quick-field .ic-fs-quick-error").toHaveCount(0);
        expect("form.ic-fs-quick > .ic-fs-quick-error").toHaveText("Give your Odoo a name.");
    });

    test("deploying draws no form, and the card asks again while it runs", async () => {
        const calls = answerCalls({
            "/cloud/first_steps": () => stateWith(deployStep({
                quick: { phase: "deploying" }, progress: true, actions: [],
            })),
        });
        await mountCard(stateWith(deployStep({
            quick: { phase: "deploying" }, progress: true, help: "Deploying your Odoo.",
            actions: [{ code: "view_log", label: "View the log", route: "instance_detail",
                        params: { project_id: 1, instance_id: 2 } }],
        })));
        expect("form.ic-fs-quick").toHaveCount(0);
        expect("li.ic-fs-step--progress").toHaveCount(1);
        expect(".ic-fs-action:contains(View the log)").toHaveCount(1);
        await advanceTime(PROGRESS_POLL_MS);
        expect(calls.filter(([url]) => url === "/cloud/first_steps").length).toBe(1);
        await advanceTime(PROGRESS_POLL_MS);
        expect(calls.filter(([url]) => url === "/cloud/first_steps").length).toBe(2);
    });

    test("a server set up for longer than half an hour is still asked about, up to the limit", async () => {
        const waiting = () => stateWith(deployStep({
            quick: { phase: "waiting_server" }, progress: true, actions: [],
            help: "Your server is being set up. Your Odoo comes next.",
        }));
        const calls = answerCalls({ "/cloud/first_steps": waiting });
        await mountCard(waiting());
        const asked = () => calls.filter(([url]) => url === "/cloud/first_steps").length;
        await advanceTime(40 * 60 * 1000);
        expect(asked()).toBeGreaterThan((30 * 60 * 1000) / PROGRESS_POLL_MS + 1);
        await advanceTime(PROGRESS_POLL_LIMIT_MS);
        const atLimit = asked();
        expect(atLimit).toBeLessThan((PROGRESS_POLL_LIMIT_MS / PROGRESS_POLL_MS) + 2);
        await advanceTime(10 * PROGRESS_POLL_MS);
        expect(asked()).toBe(atLimit);
    });

    test("nothing in progress, nothing asked again", async () => {
        const calls = answerCalls({});
        await mountCard(stateWith(deployStep()));
        await advanceTime(3 * PROGRESS_POLL_MS);
        expect(calls).toEqual([]);
    });

    test("without a name to ask, the button sends what the card shows", async () => {
        const calls = answerCalls({
            [CREATE_ODOO_ROUTE]: () => ({ ok: true, state: stateWith(deployStep({ quick: { phase: "deploying" } })) }),
        });
        const deploy = deployStep();
        deploy.quick = {
            ...deploy.quick, needs_name: false, project_name: "Acme", versions: [],
            project_id: 1, instance_id: 2,
        };
        await mountCard(stateWith(deploy));
        await click("button.ic-fs-quick-submit");
        await animationFrame();
        expect(calls).toEqual([[CREATE_ODOO_ROUTE, { project_id: 1, instance_id: 2 }]]);
    });

    test("Retry sends the project and the production it retries and shows what it answers", async () => {
        const calls = answerCalls({
            [CREATE_ODOO_ROUTE]: () => ({
                ok: true, state: stateWith(deployStep({ quick: { phase: "deploying" }, actions: [] })),
            }),
        });
        await mountCard(stateWith(deployStep({
            quick: { phase: "failed" }, state: "started", failed: true,
            help: "The last attempt failed.",
            actions: [
                { code: "see_failure", label: "See what failed", route: "instance_detail",
                  params: { project_id: 1, instance_id: 2 } },
                { code: "retry_deploy", label: "Retry", call: true,
                  params: { project_id: 1, instance_id: 2 } },
            ],
        })));
        await click(".ic-fs-action:contains(Retry)");
        await animationFrame();
        expect(calls).toEqual([[CREATE_ODOO_ROUTE, { project_id: 1, instance_id: 2 }]]);
        expect(".ic-fs-action:contains(Retry)").toHaveCount(0);
    });

    test("More options and the project's settings navigate", async () => {
        const navigated = [];
        const deploy = deployStep();
        deploy.quick = {
            ...deploy.quick, blocked: true,
            notice: "Choose the backup destination in the project's settings.",
            notice_actions: [{ code: "project_settings", label: "Open the project's settings",
                               route: "project_settings", params: { project_id: 3 } }],
        };
        await mountCard(stateWith(deploy), {
            navigate: (route, params) => navigated.push([route, params]),
        });
        await click("button.ic-fs-quick-more");
        await click(".ic-fs-action:contains(Open the project's settings)");
        expect(navigated).toEqual([
            ["new_project", {}],
            ["project_settings", { project_id: 3 }],
        ]);
    });

    test("a call that fails without an answer says so and asks for the state", async () => {
        const toasts = [];
        const calls = answerCalls({
            [CREATE_ODOO_ROUTE]: () => Promise.reject(new Error("down")),
            "/cloud/first_steps": () => stateWith(deployStep()),
        });
        await mountCard(stateWith(deployStep()), {
            toast: { error: (message) => toasts.push(String(message)), success: () => {} },
        });
        await click("button.ic-fs-quick-submit");
        await animationFrame();
        expect(toasts).toEqual(["Something went wrong. Check the steps below."]);
        expect(calls.map(([url]) => url)).toEqual([CREATE_ODOO_ROUTE, "/cloud/first_steps"]);
        expect(queryOne("button.ic-fs-quick-submit").disabled).toBe(false);
    });
});
