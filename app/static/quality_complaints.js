(() => {
    'use strict';
    const root = document.querySelector('[data-quality-card]');
    const en = document.body.dataset.lang === 'en';
    if (root) {
        const form = document.getElementById('quality-form');
        const field = name => form.elements.namedItem(name);
        const tabs = [...root.querySelectorAll('.qc-tabs [data-quality-tab]')];
        const selectStep = step => {
            root.querySelectorAll('[data-quality-panel]').forEach(panel => { panel.hidden = panel.dataset.qualityPanel !== step; });
            root.querySelectorAll('[data-quality-footer]').forEach(footer => { footer.hidden = footer.dataset.qualityFooter !== step; });
            tabs.forEach(tab => { const active = tab.dataset.qualityTab === step; tab.setAttribute('aria-selected', String(active)); tab.tabIndex = active ? 0 : -1; });
            const url = new URL(location.href); url.searchParams.set('step', step);
            history.replaceState(null, '', url); root.dataset.qualityStep = step; field('return_step').value = step;
        };
        tabs.forEach(tab => tab.addEventListener('click', event => { event.preventDefault(); selectStep(tab.dataset.qualityTab); }));
        root.querySelectorAll('[data-quality-next]').forEach(button => button.addEventListener('click', () => { selectStep(button.dataset.qualityNext); tabs.find(tab => tab.dataset.qualityTab === button.dataset.qualityNext)?.focus(); }));
        root.querySelector('.qc-tabs').addEventListener('keydown', event => {
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
            event.preventDefault();
            const current = tabs.findIndex(tab => tab.getAttribute('aria-selected') === 'true');
            const index = event.key === 'Home' ? 0 : event.key === 'End' ? 2 : (current + (event.key === 'ArrowRight' ? 1 : 2)) % 3;
            selectStep(tabs[index].dataset.qualityTab); tabs[index].focus();
        });
        const data = JSON.parse(document.getElementById('quality-contact-data').textContent);
        const source = field('person_source'), contact = field('contact_id');
        const manual = Object.fromEntries(['name', 'email', 'phone'].map(key => [key, source.value === 'manual' ? field(key).value : '']));
        const fillPerson = person => { for (const key of ['name', 'email', 'phone']) field(key).value = person?.[key] || ''; };
        const visibility = () => {
            root.querySelector('[data-quality-contact-picker]').hidden = source.value !== 'manual';
            const save = root.querySelector('[data-quality-contact-save]');
            if (save) { save.hidden = source.value !== 'manual' || Boolean(contact.value); if (save.hidden) field('save_contact').checked = false; }
            root.querySelector('[data-quality-health]').hidden = field('health').value !== 'yes';
            root.querySelectorAll('[data-quality-route]').forEach(panel => { panel.hidden = panel.dataset.qualityRoute !== field('review_route').value; });
            const start = root.querySelector('[data-quality-start]');
            if (start) start.textContent = field('review_route').value === 'external' ? (en ? 'Record transfer' : 'Зафиксировать передачу') : (en ? 'Start internal review' : 'Начать рассмотрение');
            const answering = field('response_mode').value === 'answer';
            root.querySelector('[data-quality-answer]').hidden = !answering;
            root.querySelector('[data-quality-no-answer]').hidden = answering;
            const complete = root.querySelector('button[formaction$="/complete"]');
            if (complete) complete.textContent = answering ? (en ? 'Record response and complete' : 'Зафиксировать ответ и завершить') : (en ? 'Complete without response' : 'Завершить без ответа');
            root.querySelector('[data-quality-answer-label]').textContent = field('channel').value === 'phone' ? (en ? 'Telephone response record' : 'Запись о телефонном ответе') : (en ? 'Response content' : 'Содержание предоставленного ответа');
        };
        source.addEventListener('change', () => { fillPerson(source.value === 'manual' ? manual : data.people[source.value]); visibility(); });
        contact.addEventListener('change', () => { fillPerson(contact.value ? data.contacts[contact.value] : manual); visibility(); });
        for (const key of ['name', 'email', 'phone']) field(key).addEventListener('input', () => { if (source.value === 'manual') manual[key] = field(key).value; });
        field('channel').addEventListener('change', () => { field('destination').value = field('channel').value === 'email' ? field('email').value : field('channel').value === 'phone' ? field('phone').value : ''; });
        for (const name of ['health', 'channel', 'response_mode']) field(name).addEventListener('change', visibility);
        root.querySelectorAll('[name="review_route"]').forEach(input => input.addEventListener('change', visibility));
        // Native validation must reveal the relevant tab before focusing its field.
        form.addEventListener('invalid', event => {
            const panel = event.target.closest('[data-quality-panel]');
            if (panel) selectStep(panel.dataset.qualityPanel);
        }, true);
        selectStep(root.dataset.qualityStep); visibility();
    }
    if (globalThis.BroadcastChannel) {
        const updates = new BroadcastChannel('pv-quality-complaints');
        let pending = false;
        updates.onmessage = event => {
            if (!event.data?.routeId) return;
            if (root && event.data.routeId === root.dataset.qualityCard) root.querySelector('[data-quality-refresh]').hidden = false;
            else if (document.querySelector('[data-quality-list-sync]')) {
                if (document.visibilityState === 'visible') location.reload(); else pending = true;
            }
        };
        document.addEventListener('visibilitychange', () => { if (pending && document.visibilityState === 'visible') location.reload(); });
        const url = new URL(location.href);
        if (root && url.searchParams.get('saved') === '1') {
            updates.postMessage({routeId: root.dataset.qualityCard});
            url.searchParams.delete('saved'); history.replaceState(null, '', url);
        }
    }
})();
