for (const form of document.querySelectorAll("[data-contract-edit]")) {
    const type = form.querySelector("[data-contract-type]");
    const parent = form.querySelector("[data-parent-contract]");
    const partner = form.elements.partner_id;

    function syncParent() {
        const availablePartners = new Set([...partner.options].map((option) => option.value));
        for (const option of parent.options) {
            option.hidden = option.disabled = Boolean(option.value) && !availablePartners.has(option.dataset.partnerId);
        }
        parent.disabled = type.value !== "additional_agreement";
        if (parent.disabled || parent.selectedOptions[0]?.disabled) {
            parent.value = "";
        } else if (parent.value) {
            partner.value = parent.selectedOptions[0].dataset.partnerId;
        }
    }

    type.addEventListener("change", syncParent);
    parent.addEventListener("change", syncParent);
    partner.addEventListener("dra-options-change", syncParent);
    syncParent();
}

const wizard = document.querySelector("[data-contract-wizard]");
if (wizard) {
    const form = wizard;
    const panels = [...form.querySelectorAll("[data-wizard-panel]")];
    const steps = [...form.querySelectorAll("[data-go-to]")];
    const back = form.querySelector("[data-wizard-back]");
    const cancel = form.querySelector("[data-wizard-cancel]");
    const next = form.querySelector("[data-wizard-next]");
    const save = form.querySelector("[data-wizard-save]");
    const type = form.elements.contract_type;
    const parent = form.elements.parent_contract_id;
    const partner = form.elements.partner_id;
    const contentOptions = form.querySelector("[data-content-options]");
    const contentChoices = [...contentOptions.querySelectorAll("input")];
    const partnerField = form.querySelector("[data-wizard-partner-field]");
    const detailsSlot = form.querySelector("[data-details-partner-slot]");
    const pvSlot = form.querySelector("[data-pv-partner-slot]");
    const subjectField = form.querySelector("[data-subject-field]");
    const baseField = form.querySelector("[data-base-contract-field]");
    const noBaseContracts = form.querySelector("[data-no-base-contracts]");
    const productSearch = form.querySelector("[data-product-search]");
    const productOptions = [...form.querySelectorAll("[data-product-option]")];
    const noProducts = form.querySelector("[data-no-products]");
    const inheritedProducts = form.querySelector("[data-inherited-products]");
    const fileInput = form.querySelector("[data-contract-files]");
    const fileList = form.querySelector("[data-contract-files-list]");
    const allowedExtensions = fileInput.accept.split(",");
    const addTariff = form.querySelector("[data-add-tariff]");
    const tariffRows = form.querySelector("[data-tariff-rows]");
    const tariffTemplate = form.querySelector("[data-tariff-template]");
    const financeStatus = form.querySelector("[data-financial-status]");
    const retryFinance = form.querySelector("[data-retry-financial-revision]");
    const financialEditor = form.querySelector("[data-financial-editor]");
    const revisionToken = form.elements.financial_revision_token;
    const financialTerms = form.elements.financial_terms;
    const validUntil = form.elements.valid_until;
    const contractDate = form.elements.contract_date;
    let files = [...fileInput.files];
    let activeStep = "content";
    let typeSetByUser = wizard.hasAttribute("data-has-error");
    let selectedContent = new Set();
    let stepOrder = [];
    let financeQuery = null;
    let financeRequest = 0;
    let loadingFinance = false;
    let copyOnLoad = true;

    function currentPanel() {
        return panels.find((panel) => panel.dataset.wizardPanel === activeStep);
    }

    function showStep(step, focus = true) {
        activeStep = step;
        const index = stepOrder.indexOf(step);
        for (const panel of panels) panel.hidden = panel.dataset.wizardPanel !== step;
        for (const button of steps) {
            const position = stepOrder.indexOf(button.dataset.goTo);
            button.hidden = position < 0;
            button.disabled = position > index;
            if (button.dataset.goTo === step) {
                button.setAttribute("aria-current", "step");
            } else {
                button.removeAttribute("aria-current");
            }
        }
        const last = index === stepOrder.length - 1;
        back.hidden = index === 0;
        cancel.hidden = index !== 0;
        next.hidden = last;
        save.hidden = !last;
        if (step === "financial") refreshFinancialRevision();
        if (focus) {
            currentPanel().querySelector("[tabindex='-1']").focus({preventScroll: true});
            window.scrollTo(0, 0);
        }
    }

    function matchingContracts() {
        return [...parent.options].filter((option) => option.value && option.dataset.partnerId === partner.value);
    }

    function syncProductOptions() {
        const inherited = parent.disabled ? "" : parent.selectedOptions[0]?.dataset.productIds || "";
        const inheritedIds = new Set(inherited.split(",").filter(Boolean));
        const search = productSearch.value.trim().toLocaleLowerCase();
        let visible = 0;
        for (const option of productOptions) {
            const checkbox = option.querySelector("input");
            checkbox.disabled = inheritedIds.has(checkbox.value);
            option.hidden = checkbox.disabled || !option.textContent.toLocaleLowerCase().includes(search);
            if (!option.hidden) visible += 1;
        }
        inheritedProducts.hidden = inheritedIds.size === 0;
        noProducts.hidden = visible > 0;
    }

    function syncParent(defaultType = false) {
        const matches = matchingContracts();
        if (defaultType && !typeSetByUser) {
            const change = !selectedContent.has("postmarketing_pv")
                && ["contact_change", "product_change", "financial_change"].some((kind) => selectedContent.has(kind));
            type.value = change && matches.length ? "additional_agreement" : "pharmacovigilance_agreement";
        }
        const isAddendum = type.value === "additional_agreement";
        parent.disabled = baseField.hidden = !isAddendum;
        noBaseContracts.hidden = !partner.value || matches.length > 0;
        for (const option of parent.options) {
            option.hidden = option.disabled = Boolean(option.value) && !matches.includes(option);
        }
        if (!matches.includes(parent.selectedOptions[0])) {
            parent.value = matches.length === 1 ? matches[0].value : "";
        }
        syncProductOptions();
    }

    function syncContent(defaultType = false) {
        selectedContent = new Set(contentChoices.filter((choice) => choice.checked).map((choice) => choice.value));
        contentChoices[0].setCustomValidity(selectedContent.size ? "" : contentOptions.dataset.requiredMessage);
        const isPv = selectedContent.has("postmarketing_pv");
        const partnerSlot = isPv ? pvSlot : detailsSlot;
        if (partnerField.parentElement !== partnerSlot) partnerSlot.append(partnerField);
        detailsSlot.hidden = isPv;
        form.elements.subject.disabled = subjectField.hidden = !selectedContent.has("other");
        stepOrder = isPv ? ["content", "partner", "details"] : ["content", "details"];
        if (selectedContent.has("contact_change")) stepOrder.push("contact");
        if (selectedContent.has("product_change")) stepOrder.push("products");
        if (selectedContent.has("financial_change")) stepOrder.push("financial");
        for (const fieldset of form.querySelectorAll("[data-branch-fields]")) {
            fieldset.disabled = !stepOrder.includes(fieldset.closest("[data-wizard-panel]").dataset.wizardPanel);
        }
        syncParent(defaultType);
        showStep(activeStep, false);
    }

    function firstInvalid(panel) {
        return [...panel.querySelectorAll("input, select, textarea")].find((field) => field.willValidate && !field.validity.valid);
    }

    function currentFinanceQuery() {
        if (parent.disabled || !parent.value || !contractDate.value) return "";
        return new URLSearchParams({
            partner_id: partner.value,
            parent_contract_id: parent.value,
            effective_on: contractDate.value,
        }).toString();
    }

    function appendTariff(tariff) {
        const row = tariffTemplate.content.cloneNode(true);
        const service = row.querySelector("select");
        if (tariff) {
            if (![...service.options].some((option) => option.value === tariff.service_id)) {
                service.add(new Option(tariff.service_name, tariff.service_id));
            }
            service.value = tariff.service_id;
            row.querySelector('[name="tariff_unit"]').value = tariff.unit;
            row.querySelector('[name="tariff_price"]').value = tariff.price;
        }
        tariffRows.append(row);
        return service;
    }

    function copyCurrentFinances(snapshot) {
        financialTerms.value = snapshot?.terms || "";
        tariffRows.replaceChildren();
        for (const tariff of snapshot?.tariffs || []) appendTariff(tariff);
    }

    function setFinanceStatus(message, retry = false) {
        financeStatus.textContent = message;
        financeStatus.hidden = !message;
        retryFinance.hidden = !retry;
    }

    async function refreshFinancialRevision() {
        const query = currentFinanceQuery();
        if (query !== financeQuery) {
            const previousQuery = financeQuery;
            copyOnLoad = !(previousQuery === null && wizard.hasAttribute("data-has-error"));
            financeQuery = query;
            revisionToken.value = "";
            loadingFinance = false;
            financeRequest += 1;
            financialEditor.disabled = Boolean(query);
            setFinanceStatus("");
            if (!query && previousQuery) copyCurrentFinances(null);
        }
        if (!query || revisionToken.value || loadingFinance) return;

        const request = ++financeRequest;
        loadingFinance = true;
        setFinanceStatus(financeStatus.dataset.loading);
        try {
            const response = await fetch(`/contracts/financial-revision?${query}`);
            if (!response.ok) throw new Error(response.statusText);
            const snapshot = await response.json();
            if (request !== financeRequest || query !== currentFinanceQuery()) return;
            revisionToken.value = snapshot.token;
            if (copyOnLoad) copyCurrentFinances(snapshot);
            financialEditor.disabled = false;
            setFinanceStatus("");
        } catch {
            if (request === financeRequest) setFinanceStatus(financeStatus.dataset.loadError, true);
        } finally {
            if (request === financeRequest) loadingFinance = false;
        }
    }

    function syncFiles() {
        const selected = new DataTransfer();
        fileList.replaceChildren();
        let valid = true;
        files.forEach((file, index) => {
            selected.items.add(file);
            valid = allowedExtensions.some((extension) => file.name.toLowerCase().endsWith(extension)) && valid;
            const item = document.createElement("li");
            const name = document.createElement("span");
            name.className = "text-break";
            name.textContent = file.name;
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "btn btn-sm btn-outline-secondary";
            remove.textContent = fileInput.dataset.removeLabel;
            remove.setAttribute("aria-label", `${remove.textContent} ${file.name}`);
            remove.addEventListener("click", () => {
                files.splice(index, 1);
                syncFiles();
                fileList.querySelectorAll("button")[index]?.focus();
                if (!fileList.contains(document.activeElement)) fileInput.focus();
            });
            item.append(name, remove);
            fileList.append(item);
        });
        fileInput.files = selected.files;
        fileInput.setCustomValidity(valid ? "" : fileInput.dataset.formatError);
        fileList.hidden = files.length === 0;
    }

    fileInput.addEventListener("change", () => {
        for (const file of fileInput.files) {
            if (!files.some((item) => item.name === file.name && item.size === file.size && item.lastModified === file.lastModified)) {
                files.push(file);
            }
        }
        syncFiles();
    });

    for (const button of steps) button.addEventListener("click", () => showStep(button.dataset.goTo));
    back.addEventListener("click", () => showStep(stepOrder[stepOrder.indexOf(activeStep) - 1]));
    next.addEventListener("click", () => {
        const invalid = firstInvalid(currentPanel());
        if (invalid) {
            invalid.reportValidity();
            return;
        }
        showStep(stepOrder[stepOrder.indexOf(activeStep) + 1]);
    });
    form.addEventListener("submit", (event) => {
        if (save.hidden) {
            event.preventDefault();
            next.click();
            return;
        }
        for (const step of stepOrder) {
            const panel = panels.find((item) => item.dataset.wizardPanel === step);
            const invalid = firstInvalid(panel);
            if (!invalid) continue;
            event.preventDefault();
            showStep(step);
            invalid.reportValidity();
            return;
        }
        if (selectedContent.has("financial_change") && !parent.disabled
            && (financeQuery !== currentFinanceQuery() || !revisionToken.value)) {
            event.preventDefault();
            showStep("financial");
            return;
        }
        save.disabled = true;
    });

    form.addEventListener("change", (event) => {
        if (event.target.name === "content_kind") syncContent(true);
    });
    partner.addEventListener("change", () => syncParent(true));
    type.addEventListener("change", () => {
        typeSetByUser = true;
        syncParent();
    });
    parent.addEventListener("change", syncProductOptions);
    productSearch.addEventListener("input", syncProductOptions);
    addTariff?.addEventListener("click", () => appendTariff().focus());
    retryFinance.addEventListener("click", refreshFinancialRevision);
    tariffRows.addEventListener("click", (event) => {
        const remove = event.target.closest("[data-remove-tariff]");
        if (!remove) return;
        remove.closest("[data-tariff-row]").remove();
        addTariff?.focus();
    });
    function syncDateRange() {
        validUntil.min = contractDate.value;
    }
    contractDate.addEventListener("input", syncDateRange);
    syncDateRange();
    syncFiles();
    syncContent(!wizard.hasAttribute("data-has-error"));
    const startStep = wizard.dataset.startStep === "last" ? stepOrder.at(-1) : wizard.dataset.startStep;
    if (stepOrder.includes(startStep)) showStep(startStep, false);
    window.addEventListener("pageshow", () => { save.disabled = false; });
}
