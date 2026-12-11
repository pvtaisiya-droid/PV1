document.querySelectorAll('[data-task-link]').forEach((picker) => {
    const kind = picker.querySelector('[data-task-link-kind]');
    const search = picker.querySelector('[data-task-link-search]');
    const record = picker.querySelector('[data-task-link-record]');
    const empty = picker.querySelector('[data-task-link-empty]');
    const suggested = picker.querySelector('[data-task-link-suggested]');
    const archiveField = picker.querySelector('[data-task-link-archive]');
    const archive = archiveField.querySelector('input');
    const initial = record.selectedOptions[0];
    const [blank, ...options] = record.options;
    options.push(...picker.querySelector('[data-task-link-archived]').content.querySelectorAll('option'));
    const noLinkLabel = blank.textContent;

    function showOptions(previous) {
        const terms = search.value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
        const available = (option) => option?.dataset.type === kind.value &&
            (archive.checked || !option.hasAttribute('data-dra-archived'));
        const matches = options.filter((option) => available(option) &&
            terms.every((term) => option.textContent.toLocaleLowerCase().includes(term)));
        const keep = available(previous) && previous.value ? previous : null;
        record.replaceChildren(blank, ...matches);
        if (keep && !matches.includes(keep)) record.append(keep);
        blank.textContent = kind.value ? blank.dataset.chooseLabel : noLinkLabel;
        record.value = keep?.value || '';
        search.disabled = !kind.value;
        archiveField.hidden = kind.value !== 'Partner';
        record.required = Boolean(kind.value);
        empty.hidden = !kind.value || matches.length > 0;
        if (suggested) suggested.hidden = record.selectedOptions[0] !== initial;
        record.dispatchEvent(new Event('change'));
    }

    picker.querySelectorAll('[data-task-link-enhancement]').forEach((field) => { field.hidden = false; });
    kind.addEventListener('change', () => {
        search.value = '';
        showOptions(record.selectedOptions[0]);
    });
    search.addEventListener('input', () => showOptions(record.selectedOptions[0]));
    archive.addEventListener('change', () => showOptions(record.selectedOptions[0]));
    search.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
            event.preventDefault();
            record.focus();
        }
    });
    record.addEventListener('change', () => {
        if (suggested) suggested.hidden = record.selectedOptions[0] !== initial;
    });
    showOptions(initial);
});
