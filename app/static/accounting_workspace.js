document.querySelectorAll('[data-open-details]').forEach(link => link.addEventListener('click', () => {
    const details = document.getElementById(link.dataset.openDetails);
    if (details) details.open = true;
}));
document.querySelectorAll('[data-period-start]').forEach(button => button.addEventListener('click', () => {
    const form = button.closest('form');
    form.elements.date_from.value = button.dataset.periodStart;
    form.elements.date_to.value = button.dataset.periodEnd;
    form.requestSubmit();
}));
const filterPartner = document.getElementById('awPartner');
const filterContract = document.getElementById('awContract');
function syncContractOptions(contract, partner, restrictToSelection = false) {
    if (!contract || !partner) return;
    const availablePartners = new Set([...partner.options].map((option) => option.value));
    for (const option of contract.options) {
        const available = availablePartners.has(option.dataset.partner);
        const matches = !restrictToSelection || !partner.value || option.dataset.partner === partner.value;
        option.hidden = option.disabled = Boolean(option.value) && !(available && matches);
    }
    if (contract.selectedOptions[0]?.disabled) contract.value = '';
}

filterPartner?.addEventListener('change', () => { if (filterContract) filterContract.value = ''; });
filterPartner?.addEventListener('dra-options-change', () => syncContractOptions(filterContract, filterPartner));
filterContract?.addEventListener('change', () => {
    const partner = filterContract.selectedOptions[0]?.dataset.partner;
    if (partner && filterPartner) filterPartner.value = partner;
});
syncContractOptions(filterContract, filterPartner);
const newPartner = document.querySelector('[data-new-partner]');
const newContract = document.querySelector('[data-new-contract]');
function syncContracts() {
    if (!newPartner || !newContract) return;
    syncContractOptions(newContract, newPartner, true);
    const token = newContract.form.elements.expected_contract_version;
    if (token) token.value = newContract.selectedOptions[0]?.dataset.version || '';
}
newPartner?.addEventListener('change', syncContracts);
newPartner?.addEventListener('dra-options-change', syncContracts);
newContract?.addEventListener('change', () => {
    if (newContract.value) newPartner.value = newContract.selectedOptions[0].dataset.partner;
    syncContracts();
});
syncContracts();
document.querySelectorAll('[data-copy-handoff]').forEach(button => button.addEventListener('click', async () => {
    const text = document.getElementById(button.dataset.copyHandoff);
    const status = document.getElementById('handoff-status');
    try {
        await navigator.clipboard.writeText(text.value);
        status.textContent = 'Скопировано. Вставьте текст в задачу Битрикса и приложите Excel.';
    } catch {
        text.focus(); text.select();
        status.textContent = 'Выделен весь текст. Нажмите Ctrl+C, затем вставьте в Битрикс.';
    }
}));
document.querySelectorAll('[data-accounting-line-form]').forEach(form => {
    const quantity = form.querySelector('[data-quantity]');
    const price = form.querySelector('[data-price]');
    const amount = form.querySelector('[data-amount]');
    const service = form.elements.service_id;
    function syncAmount() {
        if (!amount || amount.dataset.manual === 'true') return;
        amount.value = (Number(quantity.value || 0) * Number(price.value || 0)).toFixed(2);
    }
    amount?.addEventListener('input', () => { amount.dataset.manual = amount.value ? 'true' : 'false'; });
    quantity?.addEventListener('input', syncAmount);
    price?.addEventListener('input', syncAmount);
    service?.addEventListener('change', () => {
        const option = service.selectedOptions[0];
        price.value = option.dataset.price || '';
        form.elements.unit.value = option.dataset.unit || '';
        amount.dataset.manual = 'false';
        syncAmount();
    });
});
if (location.hash) {
    const target = document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (target?.tagName === 'DETAILS') target.open = true;
}
