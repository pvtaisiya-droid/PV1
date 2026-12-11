document.querySelectorAll('[data-registration-date-list]').forEach((list) => {
    const rows = list.querySelector('[data-registration-date-rows]');
    const template = list.querySelector('template');
    const add = list.querySelector('[data-add-registration-date]');
    const showRemoveButtons = () => {
        rows.querySelectorAll('[data-remove-registration-date]').forEach((button) => {
            button.hidden = false;
        });
    };
    add.hidden = false;
    showRemoveButtons();
    add.addEventListener('click', () => {
        rows.append(template.content.cloneNode(true));
        showRemoveButtons();
        rows.lastElementChild.querySelector('input').focus();
    });
    rows.addEventListener('click', (event) => {
        const button = event.target.closest('[data-remove-registration-date]');
        if (button) {
            button.closest('[data-registration-date-row]').remove();
            add.focus();
        }
    });
});

document.querySelectorAll('[data-registration-date-select]').forEach((select) => {
    const substance = select.form.elements.namedItem('active_substance_id');
    const catalogue = select.nextElementSibling.content;
    const empty = select.options[0].cloneNode(true);
    const original = select.value;
    const update = (desired = select.value) => {
        const dates = Array.from(catalogue.querySelectorAll('option')).filter(
            (option) => option.dataset.substanceId === substance.value
        );
        select.replaceChildren(empty.cloneNode(true), ...dates.map((option) => option.cloneNode(true)));
        select.value = dates.some((option) => option.value === desired) ? desired : empty.value;
    };
    substance.addEventListener('change', () => update());
    select.form.addEventListener('reset', () => window.setTimeout(() => update(original), 0));
    window.addEventListener('pageshow', () => update());
    update();
});
