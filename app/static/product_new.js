document.querySelectorAll('[data-foreign-names]').forEach((section) => {
    const rows = section.querySelector('[data-foreign-name-rows]');
    const add = section.querySelector('[data-add-foreign-name]');
    add.addEventListener('click', () => {
        rows.append(section.querySelector('template').content.cloneNode(true));
        rows.lastElementChild.querySelector('input').focus();
    });
    rows.addEventListener('click', (event) => {
        const remove = event.target.closest('[data-remove-foreign-name]');
        if (remove) {
            remove.closest('[data-foreign-name-row]').remove();
            add.focus();
        }
    });
});

function setupProductAgreements(form) {
    const fieldset = form.querySelector('[data-product-agreements]');
    if (!fieldset) return;

    const dra = form.elements.namedItem('mah_partner_id');
    const notApplicable = form.elements.namedItem('pv_contract_not_applicable');
    const rows = fieldset.querySelector('[data-product-agreement-rows]');
    const rowTemplate = fieldset.querySelector('[data-product-agreement-template]');
    const contractCatalogue = fieldset.querySelector('[data-product-contract-catalog]').content;
    const addendumCatalogue = fieldset.querySelector('[data-product-addendum-catalog]').content;
    const add = fieldset.querySelector('[data-add-product-agreement]');

    function updateOptions(select, catalogue, owner) {
        const selected = select.dataset.selected ?? select.value;
        delete select.dataset.selected;
        const options = Array.from(catalogue.querySelectorAll('option')).filter(
            (option) => owner && option.dataset.owner === owner
        );
        select.replaceChildren(new Option(owner ? select.dataset.prompt : select.dataset.noParent, ''),
            ...options.map((option) => option.cloneNode(true)));
        select.value = options.some((option) => option.value === selected) ? selected : '';
        select.disabled = !owner;
    }

    function updateRow(row) {
        const contract = row.querySelector('[data-product-contract]');
        updateOptions(contract, contractCatalogue, dra.value);
        updateOptions(row.querySelector('[data-product-addendum]'), addendumCatalogue, contract.value);
    }

    function updateVisibility() {
        fieldset.hidden = notApplicable.checked;
        fieldset.disabled = notApplicable.checked;
        add.disabled = !dra.value;
        rows.querySelectorAll('[data-remove-product-agreement]').forEach((button) => {
            button.disabled = !dra.value;
        });
    }

    notApplicable.addEventListener('change', updateVisibility);
    dra.addEventListener('change', () => {
        Array.from(rows.children).forEach(updateRow);
        updateVisibility();
    });
    rows.addEventListener('change', (event) => {
        if (event.target.matches('[data-product-contract]')) {
            const row = event.target.closest('[data-product-agreement-row]');
            updateOptions(row.querySelector('[data-product-addendum]'), addendumCatalogue, event.target.value);
        }
    });
    add.addEventListener('click', () => {
        const row = rowTemplate.content.firstElementChild.cloneNode(true);
        const index = Number(rows.dataset.nextRow);
        rows.dataset.nextRow = index + 1;
        row.querySelectorAll('select').forEach((select) => { select.name += index; });
        updateRow(row);
        rows.append(row);
        row.querySelector('[data-product-contract]').focus();
    });
    rows.addEventListener('click', (event) => {
        const remove = event.target.closest('[data-remove-product-agreement]');
        if (remove) {
            const row = remove.closest('[data-product-agreement-row]');
            if (rows.children.length === 1) {
                row.querySelector('[data-product-contract]').value = '';
                updateRow(row);
            } else {
                row.remove();
            }
            add.focus();
        }
    });
    Array.from(rows.children).forEach(updateRow);
    updateVisibility();
}

function setupProductInn(form) {
    const inn = form.elements.namedItem('active_substance_id');
    const search = form.querySelector('[data-inn-search]');
    const suggestions = form.querySelector('#product-inn-suggestions');
    const noMatches = form.querySelector('[data-inn-no-matches]');
    const feedback = form.querySelector('[data-inn-feedback]');
    const editor = form.querySelector('[data-inn-editor]');
    const createForm = document.querySelector('[data-inn-create-form]');
    const register = form.querySelector('[data-register-inn]');
    const error = form.querySelector('[data-inn-create-error]');
    const dates = form.elements.namedItem('international_registration_date_id');
    const dateCatalogue = dates.nextElementSibling.content;
    const catalogueField = form.querySelector('[data-ibd-catalogue]');
    const noInn = form.querySelector('[data-ibd-select-inn]');
    const manualField = form.querySelector('[data-ibd-enter]');
    const enteredDate = form.elements.namedItem('entered_registration_date');
    const shareScope = form.querySelector('[data-ibd-scope]');
    const options = new Map(Array.from(inn.options, (option) => [option.value, option]));
    const normalize = (value) => value.normalize('NFC').trim().toLowerCase().replaceAll('ё', 'е').replace(/\s+/g, ' ');
    let activeSuggestion = -1;

    function filterOptions(selected = inn.value) {
        const query = normalize(search.value);
        const matches = Array.from(options.values()).filter(
            (option) => option.value && normalize(option.textContent).includes(query)
        );
        const selectedOption = options.get(selected);
        const pinned = selected && selectedOption && !matches.includes(selectedOption) ? [selectedOption] : [];
        inn.replaceChildren(options.get(''), ...pinned, ...matches);
        inn.value = selected;
        noMatches.hidden = !query || matches.length > 0;
        return query ? matches : [];
    }

    function closeSuggestions() {
        suggestions.hidden = true;
        search.setAttribute('aria-expanded', 'false');
        search.removeAttribute('aria-activedescendant');
        activeSuggestion = -1;
    }

    function showSuggestions() {
        const matches = filterOptions();
        closeSuggestions();
        suggestions.replaceChildren(...matches.map((option, index) => {
            const item = document.createElement('li');
            item.id = 'product-inn-suggestion-' + index;
            item.dataset.innId = option.value;
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', 'false');
            item.textContent = option.textContent;
            return item;
        }));
        if (matches.length) {
            suggestions.hidden = false;
            search.setAttribute('aria-expanded', 'true');
        }
    }

    function chooseSuggestion(item) {
        closeSuggestions();
        search.value = '';
        filterOptions(item.dataset.innId);
        inn.dispatchEvent(new Event('change', { bubbles: true }));
        inn.focus();
    }

    search.addEventListener('input', showSuggestions);
    search.addEventListener('focus', showSuggestions);
    search.addEventListener('blur', closeSuggestions);
    suggestions.addEventListener('mousedown', (event) => event.preventDefault());
    suggestions.addEventListener('click', (event) => {
        const item = event.target.closest('[data-inn-id]');
        if (item) chooseSuggestion(item);
    });
    search.addEventListener('keydown', (event) => {
        if (event.isComposing) return;
        if (event.key === 'Enter') {
            event.preventDefault();
            if (suggestions.hidden) return;
            const item = suggestions.children[activeSuggestion]
                || (suggestions.children.length === 1 ? suggestions.firstElementChild : null);
            if (item) chooseSuggestion(item);
        } else if (event.key === 'Escape' && !suggestions.hidden) {
            event.preventDefault();
            closeSuggestions();
        } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            if (suggestions.hidden) showSuggestions();
            if (suggestions.hidden) return;
            event.preventDefault();
            const items = suggestions.children;
            const direction = event.key === 'ArrowDown' ? 1 : -1;
            items[activeSuggestion]?.setAttribute('aria-selected', 'false');
            activeSuggestion = activeSuggestion < 0 && direction < 0
                ? items.length - 1
                : Math.max(0, Math.min(items.length - 1, activeSuggestion + direction));
            const item = items[activeSuggestion];
            item.setAttribute('aria-selected', 'true');
            search.setAttribute('aria-activedescendant', item.id);
            item.scrollIntoView({ block: 'nearest' });
        }
    });
    function updateScope() {
        if (!shareScope) return;
        shareScope.hidden = enteredDate.disabled || !enteredDate.value;
        shareScope.disabled = shareScope.hidden;
        if (shareScope.hidden) {
            shareScope.querySelectorAll('input').forEach((choice) => { choice.checked = false; });
            const scope = shareScope.querySelector('select');
            if (scope) scope.value = '';
        }
    }

    function updateRegistrationDate() {
        const fromCatalogue = Boolean(inn.value && dates.options.length > 1);
        const allowInput = Boolean(inn.value && !fromCatalogue);
        catalogueField.hidden = !fromCatalogue;
        dates.disabled = !fromCatalogue;
        noInn.hidden = Boolean(inn.value);
        manualField.hidden = !allowInput;
        enteredDate.disabled = !allowInput;
        dates.options[0].disabled = dates.options.length === 2;
        if (dates.options.length === 2) dates.selectedIndex = 1;
        updateScope();
    }

    let activeInn = inn.value;
    inn.addEventListener('change', () => {
        if (activeInn !== inn.value) {
            enteredDate.value = '';
            updateScope();
        }
        activeInn = inn.value;
        updateRegistrationDate();
    });
    enteredDate.addEventListener('input', updateScope);
    createForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const data = new FormData(createForm);
        data.set('product_setup_inline', 'true');
        data.set('partner_id', form.elements.namedItem('mah_partner_id').value);
        register.disabled = true;
        error.hidden = true;
        feedback.hidden = true;
        try {
            const response = await fetch(createForm.action, { method: 'POST', body: data });
            const entry = await response.json();
            if (!response.ok) {
                error.textContent = entry.message || createForm.dataset.error;
                error.hidden = false;
                return;
            }
            const label = entry.inn ? entry.name + ' · ' + entry.inn : entry.name;
            options.set(entry.id, new Option(label, entry.id));
            for (const option of dateCatalogue.querySelectorAll('option')) {
                if (option.dataset.substanceId === entry.id) option.remove();
            }
            for (const date of entry.dates) {
                const option = new Option(date.label, date.id);
                option.dataset.substanceId = entry.id;
                dateCatalogue.append(option);
            }
            search.value = '';
            filterOptions(entry.id);
            inn.dispatchEvent(new Event('change', { bubbles: true }));
            createForm.reset();
            editor.open = false;
            feedback.textContent = entry.message;
            feedback.hidden = false;
            inn.focus();
        } catch {
            error.textContent = createForm.dataset.error;
            error.hidden = false;
        } finally {
            register.disabled = false;
        }
    });
    filterOptions();
    updateRegistrationDate();
}

function setupCompactProductSections(form) {
    const groups = Array.from(form.querySelectorAll('[data-compact-product-sections]'), (group) => ({
        picker: group.querySelector('[data-compact-product-choice]'),
        panes: Array.from(group.querySelectorAll('[data-compact-product-pane]')),
    }));

    function syncGroup({ picker, panes }) {
        const available = new Set(panes.filter((pane) => !pane.hidden).map((pane) => pane.dataset.compactProductPane));
        Array.from(picker.options).forEach((option) => {
            option.hidden = !available.has(option.value);
            option.disabled = option.hidden;
        });
        if (!available.has(picker.value)) {
            picker.value = Array.from(picker.options).find((option) => !option.disabled)?.value ?? '';
        }
        panes.forEach((pane) => {
            pane.toggleAttribute('data-inactive-compact-pane', pane.dataset.compactProductPane !== picker.value);
        });
    }

    groups.forEach((group) => group.picker.addEventListener('change', () => syncGroup(group)));
    return () => groups.forEach(syncGroup);
}

document.querySelectorAll('[data-product-wizard]').forEach((form) => {
    const status = form.elements.namedItem('registered');
    const step = form.elements.namedItem('setup_step');
    const tabs = Array.from(form.querySelectorAll('[role=tab]'));
    const previous = form.querySelector('[data-product-previous]');
    const next = form.querySelector('[data-product-next]');
    const save = form.querySelector('[data-product-save]');
    const repeat = form.querySelector('[data-product-repeat]');
    const advance = form.querySelector('[data-product-advance]');
    const onboardingContent = form.querySelector('.pv-onboarding-content');
    setupProductAgreements(form);
    setupProductInn(form);
    const syncCompactSections = setupCompactProductSections(form);

    const activeTab = () => tabs.find((tab) => tab.classList.contains('active'));
    const availableTabs = () => tabs.filter((tab) => !tab.hidden && !tab.disabled);
    const show = (tab) => tab && bootstrap.Tab.getOrCreateInstance(tab).show();

    function updateNavigation() {
        const available = availableTabs();
        const active = activeTab();
        const index = available.indexOf(active);
        step.value = active.getAttribute('aria-controls').replace('product-step-', '');
        previous.disabled = index < 1;
        const isDocuments = step.value === 'documents';
        next.hidden = isDocuments;
        next.disabled = index === -1 || index === available.length - 1;
        save.hidden = !isDocuments;
        if (advance) advance.hidden = isDocuments;
        if (onboardingContent) {
            const tabBar = active.parentElement;
            const tabBounds = active.getBoundingClientRect();
            const barBounds = tabBar.getBoundingClientRect();
            if (tabBounds.left < barBounds.left) {
                tabBar.scrollLeft += tabBounds.left - barBounds.left;
            } else if (tabBounds.right > barBounds.right) {
                tabBar.scrollLeft += tabBounds.right - barBounds.right;
            }
        }
    }

    function updateFields() {
        const draft = status.value === 'no';
        form.querySelectorAll('[data-registered-only]').forEach((element) => {
            element.hidden = draft;
            if (element.matches('[role=tab]')) element.disabled = draft;
        });
        form.querySelectorAll('[data-draft-only]').forEach((element) => { element.hidden = !draft; });
        form.querySelectorAll('[data-registered-only] input, [data-product-document-fields] input').forEach((field) => {
            const marked = field.closest('[data-product-document-fields]')
                ?.closest('[data-product-document]').querySelector('[data-not-developed]')?.checked;
            field.disabled = Boolean(draft ? field.closest('[data-registered-only]') : marked);
        });
        syncCompactSections();
        updateNavigation();
    }

    form.addEventListener('shown.bs.tab', () => {
        if (onboardingContent) onboardingContent.scrollTop = 0;
        updateNavigation();
    });
    form.addEventListener('change', (event) => {
        if (event.target.matches('[name="registered"], [data-not-developed]')) updateFields();
    });
    form.addEventListener('submit', (event) => {
        if (step.value !== 'documents' && (!repeat || event.submitter !== repeat)) {
            event.preventDefault();
            event.stopPropagation();
            next.click();
        }
    });
    if (repeat) {
        const inn = form.elements.namedItem('active_substance_id');
        const tradeName = form.elements.namedItem('product_name');
        function updateRepeat() {
            repeat.disabled = !status.value || !inn.value || !tradeName.value.trim();
            repeat.title = repeat.disabled ? repeat.dataset.productRepeat : '';
        }
        form.addEventListener('change', updateRepeat);
        tradeName.addEventListener('input', updateRepeat);
        updateRepeat();
    }
    previous.addEventListener('click', () => show(availableTabs()[availableTabs().indexOf(activeTab()) - 1]));
    next.addEventListener('click', () => show(availableTabs()[availableTabs().indexOf(activeTab()) + 1]));
    let handlingInvalid = false;
    form.addEventListener('invalid', (event) => {
        if (handlingInvalid || event.target.form !== form) return;
        handlingInvalid = true;
        window.setTimeout(() => { handlingInvalid = false; }, 0);
        const pane = event.target.closest('.tab-pane');
        if (pane && !pane.classList.contains('active')) {
            show(tabs.find((tab) => tab.getAttribute('aria-controls') === pane.id));
        }
        const compactPane = event.target.closest('[data-compact-product-pane]');
        const group = compactPane?.closest('[data-compact-product-sections]');
        if (group) {
            group.querySelector('[data-compact-product-choice]').value = compactPane.dataset.compactProductPane;
            syncCompactSections();
        }
    }, true);
    const cancel = form.querySelector('[data-product-cancel]');
    const dra = form.elements.namedItem('mah_partner_id');
    if (cancel) {
        dra.addEventListener('change', () => {
            const url = new URL('/products', window.location.origin);
            if (dra.value) url.searchParams.set('partner_id', dra.value);
            cancel.href = url.href;
        });
    }
    updateFields();
});
