(() => {
    function setFields(group, enabled) {
        group.hidden = !enabled;
        group.querySelectorAll('input, select').forEach(field => {
            field.disabled = !enabled;
            field.required = enabled;
        });
    }

    document.querySelectorAll('[data-plan-deadline]').forEach(deadline => {
        const precision = deadline.querySelector('[name="due_precision"]');
        const update = () => {
            deadline.querySelectorAll('[data-deadline-fields]').forEach(group => {
                setFields(group, group.dataset.deadlineFields === precision.value);
            });
        };
        precision.addEventListener('change', update);
        update();
    });

    const form = document.querySelector('[data-event-wizard]');
    if (!form) return;

    const steps = [...form.querySelectorAll('[data-event-step]')];
    const progress = form.querySelector('[data-event-progress]');
    const markers = [...progress.querySelectorAll('li')];
    const detailsLabels = form.querySelectorAll('[data-event-details-label]');
    const back = form.querySelector('[data-event-back]');
    const next = form.querySelector('[data-event-next]');
    const save = form.querySelector('[data-event-save]');
    const review = form.querySelector('[data-event-review]');
    const fields = form.elements;
    let index = 0;

    function updateDetails() {
        const type = fields.event_type.value;
        const label = {audit: 'Участники аудита', inspection: 'Орган и объект инспекции'}[type];
        detailsLabels.forEach(element => { element.textContent = label || 'Участники'; });
        form.querySelectorAll('[data-event-fields]').forEach(group => {
            setFields(group, group.dataset.eventFields === type);
        });
    }

    function reviewEntries() {
        const isAudit = fields.event_type.value === 'audit';
        const timing = fields.due_precision.value;
        let deadline = fields.due_date.value.split('-').reverse().join('.');
        if (timing === 'month') {
            const [year, month] = fields.due_month.value.split('-');
            deadline = `${month}.${year} (ориентировочно)`;
        }
        if (timing === 'quarter') {
            deadline = `${fields.due_quarter.value} квартал ${fields.due_year.value} (ориентировочно)`;
        }
        return [
            ['Тип события', isAudit ? 'Аудит' : 'Инспекция'],
            [isAudit ? 'Кто проводит аудит' : 'Орган инспекции', isAudit ? fields.audit_organizer.value : fields.inspection_authority.value],
            ['Объект', isAudit ? fields.audit_target.value : fields.inspection_target.value],
            ['Срок', deadline],
            ['Ответственный', fields.responsible_person.value],
        ];
    }

    function showStep(focus = true) {
        const last = index === steps.length - 1;
        steps.forEach((step, position) => { step.hidden = position !== index; });
        markers.forEach((marker, position) => {
            if (position === index) marker.setAttribute('aria-current', 'step');
            else marker.removeAttribute('aria-current');
            marker.firstElementChild.classList.toggle('pv-pill-warning', position === index);
            marker.hidden = position === 1 && !fields.event_type.value;
        });
        back.hidden = index === 0;
        next.hidden = last;
        save.hidden = !last;
        if (last) {
            review.replaceChildren();
            for (const [label, value] of reviewEntries()) {
                const term = document.createElement('dt');
                term.className = 'col-sm-4';
                term.textContent = label;
                const description = document.createElement('dd');
                description.className = 'col-sm-8 text-break';
                description.textContent = value;
                review.append(term, description);
            }
        }
        if (focus) steps[index].querySelector('legend').focus();
    }

    function advance() {
        for (const field of steps[index].querySelectorAll('input, select')) {
            if (!field.reportValidity()) return;
        }
        index += 1;
        showStep();
    }

    form.querySelectorAll('[name="event_type"]').forEach(radio => radio.addEventListener('change', () => {
        updateDetails();
        showStep(false);
    }));
    back.querySelector('button').addEventListener('click', () => {
        index -= 1;
        showStep();
    });
    next.querySelector('button').addEventListener('click', advance);
    form.addEventListener('submit', event => {
        if (index < steps.length - 1) {
            event.preventDefault();
            advance();
        } else {
            save.querySelector('button').disabled = true;
        }
    });
    form.addEventListener('keydown', event => {
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement && index < steps.length - 1) {
            event.preventDefault();
            advance();
        }
    });

    progress.hidden = false;
    updateDetails();
    showStep(false);
})();
