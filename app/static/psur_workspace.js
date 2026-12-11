(() => {
    const workspace = document.querySelector(".psur-workspace");
    if (!workspace) return;

    workspace.querySelectorAll("[data-psur-periods]").forEach((button) => {
        const row = document.getElementById(button.getAttribute("aria-controls"));
        if (!row) return;
        button.addEventListener("click", () => {
            row.hidden = !row.hidden;
            button.setAttribute("aria-expanded", String(!row.hidden));
        });
    });

    workspace.querySelectorAll("[data-psur-suggest-number]").forEach((button) => {
        button.addEventListener("click", () => {
            const input = button.form.elements.official_number;
            input.value = button.dataset.psurSuggestNumber;
            button.form.elements.confirm_official_number.checked = false;
            input.focus();
        });
    });

    workspace.querySelectorAll("[data-psur-holder-search]").forEach((search) => {
        const select = search.form.elements.holder;
        const archive = search.form.elements.include_archived;
        const planFilter = search.form.hasAttribute("data-psur-holder-filter");
        const normalize = (value) => value.trim().toLocaleLowerCase("ru").replaceAll("ё", "е");
        const update = (selectMatch = false) => {
            const terms = normalize(search.value).split(/\s+/).filter(Boolean);
            const options = Array.from(select.options).filter((option) => option.value);
            const matches = options.filter((option) => (
                (archive.checked || !option.hasAttribute("data-dra-archived"))
                && terms.every((term) => normalize(option.dataset.holderSearch).includes(term))
            ));
            if (selectMatch) {
                if (terms.length && matches.length === 1) select.value = matches[0].value;
                else if (planFilter || (select.value && !matches.includes(select.selectedOptions[0]))) select.value = "";
            }
            options.forEach((option) => { option.hidden = !option.selected && !matches.includes(option); });
            return matches;
        };
        search.addEventListener("input", () => update(true));
        archive.addEventListener("change", () => update(Boolean(search.value.trim())));
        search.addEventListener("keydown", (event) => {
            if (event.key !== "Enter" || planFilter) return;
            if (update(true).length !== 1) {
                event.preventDefault();
                select.focus();
            }
        });
        if (planFilter) {
            select.addEventListener("change", () => {
                search.value = "";
                search.form.elements.substance.value = "";
                search.form.requestSubmit();
            });
        }
        update();
        window.addEventListener("pageshow", () => update());
    });

    workspace.querySelectorAll("[data-psur-include]").forEach((checkbox) => {
        const fields = checkbox.closest("section").querySelector("fieldset");
        const confirmation = checkbox.form.elements.confirm_numbers;
        const number = fields.querySelector("[data-psur-number]");
        const preview = fields.querySelector("[data-psur-number-preview]");
        const sync = () => {
            fields.hidden = fields.disabled = !checkbox.checked;
            const count = fields.querySelector('input[type="checkbox"]:checked').length;
            const separate = fields.querySelector('input[value="separate"]:checked');
            const first = number.valueAsNumber;
            preview.textContent = separate && count > 1 && number.validity.valid
                ? `Номера отчётов: ${first}–${first + count - 1}`
                : "";
        };
        const reset = () => {
            confirmation.checked = false;
            sync();
        };
        checkbox.addEventListener("change", reset);
        fields.addEventListener("change", reset);
        number.addEventListener("input", reset);
        sync();
    });

    const archive = workspace.querySelector("[data-psur-archive]");
    if (archive) {
        const form = archive.form;
        const required = form.querySelectorAll("[data-psur-archive-required]");
        const numbers = form.querySelectorAll("[data-psur-number]");
        const confirmation = form.querySelector("[data-psur-number-confirmation]");
        const help = form.querySelector("[data-psur-archive-help]");
        const updateArchive = () => {
            required.forEach((field) => { field.required = !archive.checked; });
            confirmation.hidden = archive.checked;
            help.hidden = !archive.checked;
            numbers.forEach((number) => {
                if (archive.checked && number.value === number.defaultValue) number.value = "";
                if (!archive.checked && !number.value) number.value = number.defaultValue;
            });
        };
        archive.addEventListener("change", updateArchive);
        updateArchive();
    }

    workspace.querySelectorAll("[data-psur-version]").forEach((form) => {
        const status = form.elements.status;
        const fields = form.querySelector("[data-psur-filing]");
        const toggle = () => {
            const hasReceipt = fields.dataset.receipt === "yes";
            const filing = status.value === "submitted" || (hasReceipt && status.value === fields.dataset.previous);
            fields.hidden = fields.disabled = !filing;
            form.elements.filing_date.required = filing;
            if (form.elements.receipt) form.elements.receipt.required = filing && !hasReceipt;
        };
        status.addEventListener("change", toggle);
        toggle();
    });

    const upload = workspace.querySelector("#upload-version");
    const openCardAnchor = () => {
        const target = document.getElementById(window.location.hash.slice(1));
        const panel = target?.closest("[data-psur-card-panel]");
        if (!panel) return;
        const current = panel.dataset.psurCardPanel;
        workspace.querySelectorAll("[data-psur-card-panel]").forEach((section) => { section.hidden = section !== panel; });
        workspace.querySelectorAll("[data-psur-tab]").forEach((tab) => {
            const active = tab.dataset.psurTab === current;
            tab.classList.toggle("active", active);
            if (active) tab.setAttribute("aria-current", "page");
            else tab.removeAttribute("aria-current");
        });
        if (upload === target) upload.open = true;
        target.scrollIntoView({block: "nearest"});
    };
    window.addEventListener("hashchange", openCardAnchor);
    openCardAnchor();
})();
