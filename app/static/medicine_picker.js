(() => {
    'use strict';
    const english = document.documentElement.lang === 'en';
    const words = english ? {
        edit: 'Edit', empty: 'No products selected', selected: 'selected',
        title: 'Select products', search: 'Search products', placeholder: 'Trade name, active substance or registration no.',
        cancel: 'Cancel', done: 'Done', close: 'Close without changes',
        noResults: 'No products found', options: 'Select one or more products',
        current: 'Current registration', registrations: 'Choose a registration',
        otherRegistrations: 'Choose another registration', selectedRegistration: 'Selected registration',
    } : {
        edit: 'Изменить', empty: 'Препараты не выбраны', selected: 'выбрано',
        title: 'Выбор препаратов', search: 'Поиск препарата', placeholder: 'Торговое название, МНН или номер РУ',
        cancel: 'Отмена', done: 'Готово', close: 'Закрыть без изменений',
        noResults: 'Препараты не найдены', options: 'Можно выбрать несколько препаратов',
        current: 'Действующее РУ', registrations: 'Выбрать РУ',
        otherRegistrations: 'Выбрать другое РУ', selectedRegistration: 'Выбранное РУ',
    };
    const catalog = JSON.parse(document.getElementById('medicine-picker-catalog')?.textContent || '{}');
    const normalize = value => value.normalize('NFKC').toLowerCase().replaceAll('ё', 'е').replace(/\s+/g, ' ').trim();
    const normalizeRegistration = value => normalize(value).replace(/[‐‑‒–—−]/g, '-').replace(/\s+/g, '');
    const make = (tag, className, text) => {
        const node = document.createElement(tag);
        node.className = className;
        if (text) node.textContent = text;
        return node;
    };
    let active = null;
    let rows = [];
    let groups = [];
    let serial = 0;
    const dialog = make('dialog', 'medicine-dialog');
    dialog.id = 'medicine-picker-dialog';
    dialog.setAttribute('aria-labelledby', 'medicine-picker-title');
    const header = make('div', 'medicine-dialog-header');
    const title = make('h2', 'medicine-dialog-title', words.title);
    title.id = 'medicine-picker-title';
    const closeButton = make('button', 'medicine-dialog-close', '×');
    closeButton.type = 'button';
    closeButton.setAttribute('aria-label', words.close);
    header.append(title, closeButton);
    const search = make('input', 'medicine-dialog-search');
    search.type = 'search';
    search.placeholder = words.placeholder;
    search.autocomplete = 'off';
    search.setAttribute('aria-label', words.search);
    const list = make('div', 'medicine-dialog-options');
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', words.options);
    const empty = make('div', 'medicine-dialog-empty', words.noResults);
    empty.setAttribute('role', 'status');
    const footer = make('div', 'medicine-dialog-footer');
    const count = make('span', 'medicine-dialog-count');
    count.setAttribute('aria-live', 'polite');
    const actions = make('div', 'medicine-dialog-actions');
    const cancel = make('button', 'medicine-dialog-button', words.cancel);
    const done = make('button', 'medicine-dialog-button medicine-dialog-primary', words.done);
    cancel.type = done.type = 'button';
    actions.append(cancel, done);
    footer.append(count, actions);
    list.append(empty);
    dialog.append(header, search, list, footer);

    const updateCount = () => {
        count.textContent = `${words.selected}: ${rows.filter(row => row.box.checked).length}`;
    };
    const namesFor = option => catalog[option.value] || {label: option.textContent.trim(), names: [], registrations: []};
    const formatRegistration = entry => [entry.number, entry.status].filter(Boolean).join(' · ');
    const describeCard = item => [item.partner, item.form, ...item.registrations.map(formatRegistration)].filter(Boolean).join(' · ');

    function createChoice(option) {
        const item = namesFor(option);
        const label = make('label', 'medicine-dialog-option');
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.value = option.value;
        box.checked = option.selected;
        box.disabled = option.disabled || Boolean(option.closest('optgroup:disabled'));
        const content = make('span', 'medicine-dialog-option-content');
        content.append(make('span', '', item.label));
        const description = describeCard(item);
        if (description) content.append(make('small', 'medicine-dialog-meta', description));
        label.append(box, content);
        return {option, item, label, box, content};
    }

    function createGroup(members) {
        const searchable = members.map(({item}) => normalize([
            item.label, ...item.names, item.partner, item.form, ...item.registrations.map(entry => entry.number),
        ].filter(Boolean).join(' ')));
        if (members.length === 1) {
            const [row] = members;
            row.box.addEventListener('change', updateCount);
            return {element: row.label, searchable};
        }

        const element = make('div', 'medicine-dialog-product');
        const preferred = members.find(row => row.option.value === row.item.preferred && !row.box.disabled);
        const primaryItem = preferred?.item || members[0].item;
        const details = make('details', 'medicine-dialog-registrations');
        const disclosure = make('summary', '', preferred ? words.otherRegistrations : words.registrations);
        details.append(disclosure);
        const shortTitle = make('span', 'medicine-dialog-product-name', primaryItem.label);
        const groupMeta = make('small', 'medicine-dialog-meta');
        const groupDescription = make('span', 'medicine-dialog-option-content');
        groupDescription.append(shortTitle, groupMeta);
        let groupBox;
        if (preferred) {
            const label = make('label', 'medicine-dialog-option');
            groupBox = document.createElement('input');
            groupBox.type = 'checkbox';
            label.append(groupBox, groupDescription);
            element.append(label);
            groupBox.addEventListener('change', () => {
                for (const row of members) {
                    if (!row.box.disabled) row.box.checked = groupBox.checked && row === preferred;
                }
                refreshGroup();
            });
        } else {
            element.append(groupDescription);
        }
        for (const row of members) {
            const text = row.item.registrations.map(formatRegistration).join(' / ');
            const market = row.item.registrations.map(entry => entry.country).filter(Boolean);
            row.content.replaceChildren(make('span', '', text || row.item.label));
            if (market.length) row.content.append(make('small', 'medicine-dialog-meta', [...new Set(market)].join(', ')));
            if (row.box.checked && row !== preferred) details.open = true;
            row.box.addEventListener('change', () => {
                if (row.box.checked) {
                    for (const other of members) {
                        if (other !== row && !other.box.disabled) other.box.checked = false;
                    }
                }
                refreshGroup();
            });
            details.append(row.label);
        }
        element.append(details);

        function refreshGroup() {
            const selectedRows = members.filter(row => row.box.checked);
            if (groupBox) groupBox.checked = selectedRows.length > 0;
            const selectedNumbers = selectedRows.flatMap(row => row.item.registrations.map(entry => entry.number));
            const currentNumbers = primaryItem.registrations.filter(entry => entry.active).map(entry => entry.number);
            const registrationText = selectedRows.some(row => row !== preferred)
                ? `${words.selectedRegistration} · ${selectedNumbers.join(', ')}`
                : preferred ? `${words.current} · ${currentNumbers.join(', ')}` : '';
            groupMeta.textContent = [registrationText, primaryItem.partner, primaryItem.form].filter(Boolean).join(' · ');
            updateCount();
        }
        refreshGroup();
        return {element, searchable, details, members};
    }
    function close() {
        if (!active) return;
        const button = active.button;
        button.setAttribute('aria-expanded', 'false');
        active = null;
        dialog.close();
        button.focus();
    }
    function open(picker) {
        if (picker.select.matches(':disabled')) return;
        active = picker;
        rows = Array.from(picker.select.options, createChoice);
        const membersByGroup = new Map();
        for (const row of rows) {
            const key = row.item.group || row.option.value;
            if (!membersByGroup.has(key)) membersByGroup.set(key, []);
            membersByGroup.get(key).push(row);
        }
        groups = Array.from(membersByGroup.values(), createGroup);
        list.replaceChildren(...groups.map(group => group.element), empty);
        empty.hidden = groups.length > 0;
        search.value = '';
        list.scrollTop = 0;
        updateCount();
        // Keep an enclosing Bootstrap modal's focus trap around this dialog.
        (picker.select.closest('.modal.show') || document.body).append(dialog);
        picker.button.setAttribute('aria-expanded', 'true');
        dialog.showModal();
        search.focus();
    }
    closeButton.addEventListener('click', close);
    cancel.addEventListener('click', close);
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    dialog.addEventListener('click', event => {
        if (event.target !== dialog) return;
        const bounds = dialog.getBoundingClientRect();
        if (event.clientX < bounds.left || event.clientX > bounds.right ||
            event.clientY < bounds.top || event.clientY > bounds.bottom) close();
    });
    dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') event.stopPropagation();
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault();
    });
    search.addEventListener('input', () => {
        const query = normalize(search.value);
        const terms = query.split(' ');
        const number = normalizeRegistration(query);
        groups.forEach(group => {
            const matchingRegistration = number.replace(/\D/g, '').length >= 3 && group.members?.some(row =>
                row.item.registrations.some(entry => normalizeRegistration(entry.number).includes(number)));
            group.element.hidden = !matchingRegistration && !group.searchable.some(text => terms.every(term => text.includes(term)));
            if (matchingRegistration) group.details.open = true;
        });
        empty.hidden = groups.some(group => !group.element.hidden);
    });
    done.addEventListener('click', () => {
        const picker = active;
        if (!picker || picker.select.matches(':disabled')) { close(); return; }
        const changed = rows.some(row => row.option.selected !== row.box.checked);
        rows.forEach(row => { row.option.selected = row.box.checked; });
        picker.refresh();
        close();
        if (changed) {
            picker.select.dispatchEvent(new Event('input', {bubbles: true}));
            picker.select.dispatchEvent(new Event('change', {bubbles: true}));
        }
    });

    document.querySelectorAll('select[multiple][data-medicine-picker]').forEach(select => {
        const wrapper = make('div', 'medicine-picker');
        const summary = make('span', 'medicine-picker-summary');
        summary.id = `medicine-picker-summary-${++serial}`;
        summary.setAttribute('aria-live', 'polite');
        const names = make('span', 'medicine-picker-names');
        const total = make('span', 'medicine-picker-total');
        summary.append(names, total);
        const button = make('button', 'medicine-picker-edit', words.edit);
        button.type = 'button';
        button.setAttribute('aria-haspopup', 'dialog');
        button.setAttribute('aria-controls', dialog.id);
        button.setAttribute('aria-expanded', 'false');
        button.setAttribute('aria-describedby', summary.id);
        const refresh = () => {
            const selected = Array.from(select.selectedOptions);
            names.textContent = selected.length ? selected.map(option => {
                const item = namesFor(option);
                const numbers = item.registrations.map(entry => entry.number).join(', ');
                return item.preferred && item.preferred !== option.value && numbers ? `${item.label} (${numbers})` : item.label;
            }).join(', ') : words.empty;
            total.textContent = ` (${words.selected}: ${selected.length})`;
            button.disabled = select.matches(':disabled');
        };
        const picker = {select, button, refresh};
        button.addEventListener('click', () => open(picker));
        // Keep native IDs, field names and option values for existing form logic.
        const labels = Array.from(select.labels);
        select.before(wrapper);
        wrapper.append(summary, button, select);
        select.hidden = true;
        labels.forEach(label => label.addEventListener('click', event => {
            if (event.target === label) { event.preventDefault(); button.focus(); }
        }));
        select.addEventListener('change', refresh);
        select.addEventListener('medicine-picker:refresh', refresh);
        select.addEventListener('invalid', () => { button.classList.add('is-invalid'); button.focus(); });
        select.form?.addEventListener('reset', () => window.setTimeout(refresh, 0));
        new MutationObserver(refresh).observe(select, {childList: true, subtree: true, attributes: true});
        refresh();
    });
})();
