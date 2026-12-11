(() => {
    const workspace = document.querySelector(".icsr-workspace");
    const tabs = workspace.querySelector("#caseTabs");
    const content = workspace.querySelector(".icsr-content-column");
    const context = workspace.querySelector("#icsr-context");
    const contextButton = workspace.querySelector("[data-icsr-context]");
    const aliases = {entry: "patient", additional: "medical", submission: "documents", forms: "documents", audit: "history"};
    const clinicalTabs = new Set(["medical", "source", "patient", "product", "reactions"]);
    const params = new URLSearchParams(location.search);
    const subviews = {
        followup: {param: "follow", choices: ["requests", "messages"]},
        documents: {param: "delivery", choices: ["forms", "transfers"]},
    };
    const editor = workspace.querySelector("[data-icsr-draft-editor]");
    let activeTab = "overview";

    for (const view of Object.values(subviews)) {
        const selected = params.get(view.param);
        view.selected = view.choices.includes(selected) ? selected : view.choices[0];
    }

    function showContext(open) {
        workspace.dataset.contextOpen = String(open);
        contextButton.setAttribute("aria-expanded", String(open));
        contextButton.textContent = open ? "К разделу" : "Сейчас в работе";
    }

    function showClinicalTabs(tab) {
        const visible = clinicalTabs.has(tab);
        tabs.querySelectorAll(".icsr-subtab").forEach((item) => {
            item.hidden = !visible;
            const button = item.querySelector("button");
            if (button) button.disabled = !visible;
        });
        tabs.querySelector("#medical-tab").classList.toggle("icsr-parent-active", visible);
    }

    function applyTab(tab) {
        activeTab = tab;
        showClinicalTabs(tab);
        showContext(false);
        const view = subviews[tab];
        if (view) {
            const pane = document.getElementById(tab);
            pane.querySelectorAll("[data-case-subpanel]").forEach((panel) => {
                panel.hidden = panel.dataset.caseSubpanel !== view.selected;
            });
            pane.querySelectorAll("[data-case-subtab]").forEach((link) => {
                if (link.dataset.caseSubtab === view.selected) link.setAttribute("aria-current", "true");
                else link.removeAttribute("aria-current");
            });
        }
        const editorActive = Boolean(editor && tab === "documents" && view.selected === "forms");
        workspace.dataset.editorActive = String(editorActive);
        workspace.dataset.wide = String(editorActive || clinicalTabs.has(tab));
        const activeButton = document.getElementById(tab + "-tab");
        const buttonRect = activeButton.getBoundingClientRect();
        const tabsRect = tabs.getBoundingClientRect();
        if (buttonRect.right > tabsRect.right) tabs.scrollLeft += buttonRect.right - tabsRect.right;
        if (buttonRect.left < tabsRect.left) tabs.scrollLeft += buttonRect.left - tabsRect.left;
        content.scrollTop = 0;
        const url = new URL(location.href);
        url.searchParams.set("tab", tab);
        if (view) url.searchParams.set(view.param, view.selected);
        history.replaceState(null, "", url);
    }

    function openTab(name, selection) {
        const tab = aliases[name] || name;
        const button = tabs.querySelector("#" + CSS.escape(tab + "-tab"));
        if (!button) return;
        const view = subviews[tab];
        if (view && view.choices.includes(selection)) view.selected = selection;
        showClinicalTabs(tab);
        if (button.classList.contains("active")) applyTab(tab);
        else bootstrap.Tab.getOrCreateInstance(button).show();
    }

    function showDraftPreview(show) {
        if (show) {
            editor.querySelectorAll("[data-icsr-preview-value]").forEach((item) => {
                const field = document.getElementById("icsr-field-" + item.dataset.icsrPreviewValue);
                item.textContent = field.value || "—";
            });
        }
        editor.dataset.preview = String(show);
        editor.querySelector("[data-icsr-editor-fields]").hidden = show;
        editor.querySelector("[data-icsr-preview-content]").hidden = !show;
        editor.querySelector(".icsr-section-select").hidden = show;
        editor.querySelector("[data-icsr-preview]").textContent = show ? "Продолжить заполнение" : "Предпросмотр";
        editor.querySelector(".icsr-editor-scroll").scrollTop = 0;
    }

    tabs.addEventListener("shown.bs.tab", (event) => {
        applyTab(event.target.id.replace(/-tab$/, ""));
    });

    workspace.addEventListener("click", (event) => {
        const action = event.target.closest("[data-case-open-tab], [data-case-subtab], [data-icsr-dialog], [data-icsr-context], [data-icsr-preview]");
        if (!action || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        if (action.dataset.caseOpenTab) {
            event.preventDefault();
            openTab(action.dataset.caseOpenTab, action.dataset.caseOpenView);
            if (action.hash.startsWith("#followup-")) {
                document.getElementById(action.hash.slice(1))?.scrollIntoView({block: "nearest"});
            }
        } else if (action.dataset.caseSubtab) {
            event.preventDefault();
            openTab(activeTab, action.dataset.caseSubtab);
        } else if (action.dataset.icsrDialog) {
            const dialog = document.getElementById(action.dataset.icsrDialog);
            const stage = dialog.querySelector("[data-icsr-current-stage]");
            if (stage) stage.value = action.dataset.icsrNextStage || stage.dataset.icsrCurrentStage;
            dialog.showModal();
        } else if (action.hasAttribute("data-icsr-preview")) {
            showDraftPreview(editor.dataset.preview !== "true");
        } else {
            const open = workspace.dataset.contextOpen !== "true";
            showContext(open);
            if (open) context.focus();
        }
    });

    const section = editor?.querySelector("[data-icsr-form-section]");
    section?.addEventListener("change", () => {
        editor.querySelectorAll("[data-icsr-fields-section]").forEach((panel) => {
            panel.hidden = panel.dataset.icsrFieldsSection !== section.value;
        });
        editor.querySelectorAll("[data-icsr-section-value]").forEach((field) => { field.value = section.value; });
        editor.querySelector(".icsr-editor-scroll").scrollTop = 0;
    });

    const followupEntry = workspace.querySelector('#followup form[action$="/followups"]');
    const linkChoices = followupEntry?.querySelector("[data-icsr-request-links]");
    if (linkChoices) {
        const direction = followupEntry.elements.message_direction;
        const syncRequestLinks = () => {
            linkChoices.hidden = direction.value !== "partner_to_our_company";
            linkChoices.disabled = linkChoices.hidden;
        };
        direction.addEventListener("change", syncRequestLinks);
        syncRequestLinks();
    }

    const initialHash = location.hash.startsWith("#followup-") ? location.hash.slice(1) : "";
    if (initialHash) {
        openTab("followup", "messages");
        requestAnimationFrame(() => document.getElementById(initialHash)?.scrollIntoView({block: "nearest"}));
    } else {
        openTab(params.get("tab") || workspace.dataset.initialTab);
    }
})();
