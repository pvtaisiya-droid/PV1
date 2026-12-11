(() => {
    const root = document.querySelector('[data-medical-card]');
    let dirty = false;
    if (root) {
        const tabs = [...root.querySelectorAll('.med-tabs [data-med-tab]')];
        const selectStep = step => {
            root.querySelectorAll('[data-med-panel]').forEach(panel => { panel.hidden = panel.dataset.medPanel !== step; });
            tabs.forEach(tab => tab.setAttribute('aria-selected', String(tab.dataset.medTab === step)));
            const url = new URL(location.href); url.searchParams.set('step', step);
            history.replaceState(null, '', url); root.dataset.medicalStep = step;
        };
        root.querySelectorAll('[data-med-tab]').forEach(tab => tab.addEventListener('click', event => { event.preventDefault(); selectStep(tab.dataset.medTab); }));
        root.querySelector('.med-tabs').addEventListener('keydown', event => {
            if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
            event.preventDefault();
            const current = tabs.findIndex(tab => tab.getAttribute('aria-selected') === 'true');
            const index = event.key === 'Home' ? 0 : event.key === 'End' ? 2 : (current + (event.key === 'ArrowRight' ? 1 : 2)) % 3;
            selectStep(tabs[index].dataset.medTab); tabs[index].focus();
        });
        const form = root.querySelector('[data-med-form]');
        const data = JSON.parse(document.getElementById('medical-contact-data').textContent);
        const source = form.elements.person_source, contact = form.elements.contact_id;
        const contactVisibility = () => {
            root.querySelector('[data-med-contact-picker]').hidden = source.value !== 'manual';
            const save = root.querySelector('[data-med-contact-save]');
            if (save) { save.hidden = source.value !== 'manual' || Boolean(contact.value); if (save.hidden) form.elements.save_contact.checked = false; }
        };
        const fillPerson = person => {
            for (const key of ['name','email','phone']) form.elements[key].value = person?.[key] || '';
        };
        source.addEventListener('change', () => { if (source.value !== 'manual') fillPerson(data.people[source.value]); contactVisibility(); });
        contact.addEventListener('change', () => { if (contact.value) fillPerson(data.contacts[contact.value]); contactVisibility(); });
        contactVisibility();
        const replyForm = root.querySelector('#med-panel-response form');
        const channel = replyForm.elements.channel;
        channel.addEventListener('change', () => {
            replyForm.elements.destination.value = channel.value === 'email' ? form.elements.email.value : channel.value === 'phone' ? form.elements.phone.value : '';
            root.querySelector('[data-med-response-note]').textContent = document.body.dataset.lang === 'en'
                ? (channel.value === 'phone' ? 'Telephone response record' : 'Outcome comment')
                : (channel.value === 'phone' ? 'Запись о телефонном ответе' : 'Комментарий по результату');
        });
        root.querySelectorAll('form').forEach(form => {
            form.addEventListener('input', () => { dirty = true; });
            form.addEventListener('change', () => { dirty = true; });
            form.addEventListener('submit', () => { dirty = false; });
        });
    }
    // Lists may refresh; an editor keeps its unsaved text and shows a refresh link.
    if (globalThis.BroadcastChannel) {
        const updates = new BroadcastChannel('pv-medical-requests');
        let pending = false;
        updates.onmessage = event => {
            if (!event.data?.routeId) return;
            if (root && event.data.routeId === root.dataset.medicalCard) {
                const warning = root.querySelector('[data-medical-refresh]');
                if (warning) warning.hidden = false;
            } else if (document.querySelector('[data-medical-list-sync]')) {
                if (document.visibilityState === 'visible' && !dirty) location.reload(); else pending = true;
            }
        };
        document.addEventListener('visibilitychange', () => { if (pending && document.visibilityState === 'visible' && !dirty) location.reload(); });
        const url = new URL(location.href);
        if (root && url.searchParams.get('saved') === '1') {
            updates.postMessage({routeId:root.dataset.medicalCard});
            url.searchParams.delete('saved'); history.replaceState(null,'',url);
        }
    }
})();
