(() => {
    const workspace = document.querySelector('.journal-workspace');
    if (!workspace) return;
    const russian = document.documentElement.lang !== 'en';
    workspace.querySelectorAll('[data-journal-navigation]').forEach(select => {
        select.addEventListener('change', () => window.location.assign(select.value));
    });
    workspace.querySelectorAll('[data-card-toggle]').forEach(button => {
        button.addEventListener('click', () => {
            const detail = document.getElementById(button.getAttribute('aria-controls'));
            const expanded = button.getAttribute('aria-expanded') !== 'true';
            detail.hidden = !expanded;
            button.setAttribute('aria-expanded', String(expanded));
            button.textContent = expanded ? (russian ? 'Скрыть карточки' : 'Hide cards') :
                (russian ? 'Показать карточки' : 'Show cards');
        });
    });
    const preview = document.getElementById('journal-export-preview');
    const results = document.getElementById('journal-results');
    workspace.querySelectorAll('[data-export-preview]').forEach(button => {
        button.addEventListener('click', () => {
            const open = preview.hidden;
            preview.hidden = !open;
            results.hidden = open;
            workspace.classList.remove('is-filter-open');
            workspace.querySelector('[data-filter-toggle]')?.setAttribute('aria-expanded', 'false');
            workspace.querySelector('[aria-controls="journal-export-preview"]')?.setAttribute('aria-expanded', String(open));
            (open ? preview : results).focus({ preventScroll: true });
        });
    });
    workspace.querySelector('[data-filter-toggle]')?.addEventListener('click', event => {
        const open = workspace.classList.toggle('is-filter-open');
        event.currentTarget.setAttribute('aria-expanded', String(open));
    });
    const form = workspace.querySelector('#journal-filters');
    if (form) {
        const start = form.elements.date_from;
        const end = form.elements.date_to;
        const validate = () => {
            end.setCustomValidity(start.value && end.value && start.value > end.value ?
                (russian ? 'Дата начала периода не может быть позже даты окончания.' : 'Start date must not be after end date.') : '');
        };
        start.addEventListener('input', validate);
        end.addEventListener('input', validate);
        validate();
    }
})();
