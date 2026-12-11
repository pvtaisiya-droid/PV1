(() => {
    'use strict';

    const dialog = document.getElementById('new-reference-dialog');
    const form = dialog.querySelector('form');
    const mode = document.getElementById('reference-add-mode');
    const scope = document.getElementById('reference-add-scope');
    const revisionTarget = document.getElementById('reference-revision-target');
    const revisionDocument = document.getElementById('reference-revision-document');
    const expectedVersion = form.elements.namedItem('expected_version');
    const heading = document.getElementById('new-reference-heading');
    const saveButton = document.getElementById('reference-add-save');
    const search = document.getElementById('new-reference-search');
    const products = document.getElementById('new-reference-products');
    const registrationField = document.getElementById('new-reference-registration-field');
    const registrations = document.getElementById('new-reference-registration');
    const noResults = document.getElementById('new-reference-no-results');
    const productId = form.elements.namedItem('product_id');
    const registrationId = form.elements.namedItem('registration_id');
    const catalog = JSON.parse(document.getElementById('reference-product-choices').textContent);
    const byId = new Map(catalog.map(item => [item.id, item]));
    const originalProduct = productId.value;
    const originalGroup = catalog.find(item => item.product_ids.includes(originalProduct));
    const normalize = value => value.normalize('NFKC').toLowerCase().replaceAll('ё', 'е').trim();
    const withoutRegistration = 'unlinked';

    function saveChoice() {
        const group = byId.get(products.value);
        const certificate = group?.registrations.find(row => row.id === registrations.value);
        const anchor = originalGroup === group && originalProduct ? originalProduct : group?.id;
        productId.value = certificate?.product_id || anchor || '';
        registrationId.value = certificate?.id || '';
    }

    function showRegistrations() {
        const rows = byId.get(products.value)?.registrations || [];
        registrations.replaceChildren(...rows.map(row => new Option(row.label, row.id)));
        registrations.add(new Option('Без привязки к РУ', withoutRegistration));
        if (rows.length > 1) {
            const placeholder = new Option('Выберите РУ', '');
            placeholder.disabled = true;
            registrations.add(placeholder, 0);
            registrations.value = '';
        }
        registrationField.hidden = registrations.disabled = rows.length === 0;
        saveChoice();
    }

    function filterProducts(selected) {
        const terms = normalize(search.value).split(/\s+/).filter(Boolean);
        const matches = catalog.filter(item => {
            const text = [normalize(item.label), ...item.names].join(' ');
            return terms.every(term => text.includes(term));
        });
        products.replaceChildren(...matches.map(item => new Option(item.label, item.id)));
        products.value = selected;
        noResults.hidden = matches.length > 0;
        if (products.value !== selected) showRegistrations();
    }

    function showMode() {
        const isRevision = mode.value === 'revision';
        scope.hidden = scope.disabled = isRevision;
        revisionTarget.hidden = revisionDocument.disabled = expectedVersion.disabled = !isRevision;
        heading.textContent = isRevision ? 'Добавить редакцию' : 'Добавить документ';
        saveButton.textContent = isRevision ? 'Сохранить редакцию' : 'Сохранить документ';
    }

    mode?.addEventListener('change', showMode);
    dialog.addEventListener('show.bs.modal', () => {
        form.reset();
        filterProducts(originalGroup?.id || '');
        showRegistrations();
        if (mode) showMode();
    });
    dialog.addEventListener('shown.bs.modal', () => (mode || search).focus());
    search.addEventListener('input', () => filterProducts(products.value));
    search.addEventListener('keydown', event => {
        if (event.key !== 'Enter' && event.key !== 'ArrowDown') return;
        event.preventDefault();
        if (!products.options.length) return;
        if (!products.value) {
            products.selectedIndex = 0;
            showRegistrations();
        }
        products.focus();
    });
    products.addEventListener('change', showRegistrations);
    registrations.addEventListener('change', saveChoice);
    form.addEventListener('submit', () => {
        if (mode?.value !== 'revision') {
            saveChoice();
            return;
        }
        const selected = revisionDocument.selectedOptions[0];
        expectedVersion.value = selected.dataset.version;
        productId.value = selected.dataset.productId;
    });
})();
