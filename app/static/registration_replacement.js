function normalizeRegistrationSearch(value) {
    return value.replace(/[®™*]/g, "").normalize("NFKC").toLowerCase()
        .replaceAll("ё", "е").replace(/[‐‑‒–—−]/g, "-").replace(/\s+/g, " ").trim();
}

for (const field of document.querySelectorAll("[data-registration-replacement]")) {
    const checkbox = field.querySelector("[name=replaces]");
    const previous = field.querySelector("[data-previous-registration]");
    const search = previous.querySelector("[data-registration-search]");
    const allPartners = previous.querySelector("[data-all-registration-partners]");
    const select = previous.querySelector("select");
    const suggestions = previous.querySelector("[data-registration-suggestions]");
    const empty = previous.querySelector("[data-registration-no-results]");
    const tradeNames = new Set(JSON.parse(field.dataset.tradeNames).map(normalizeRegistrationSearch).filter(Boolean));
    const partnerIds = new Set(JSON.parse(field.dataset.partnerIds));
    const [placeholder, ...certificates] = select.options;
    const options = certificates.map(element => {
        const names = JSON.parse(element.dataset.tradeNames);
        return {
            element,
            samePartner: JSON.parse(element.dataset.partnerIds).some(id => partnerIds.has(id)),
            sameName: names.some(name => tradeNames.has(normalizeRegistrationSearch(name))),
            text: normalizeRegistrationSearch([element.textContent, ...names].join(" ")),
        };
    }).sort((a, b) => Number(b.samePartner) - Number(a.samePartner) || Number(b.sameName) - Number(a.sameName));

    function showResults() {
        const query = normalizeRegistrationSearch(search.value);
        const selected = select.value;
        const matches = options.filter(option => (allPartners.checked || option.samePartner) && option.text.includes(query));
        empty.hidden = matches.length > 0;
        const chosen = options.find(option => option.element.value === selected);
        if (chosen && !matches.includes(chosen)) matches.unshift(chosen);
        select.replaceChildren(placeholder, ...matches.map(option => option.element));
        select.value = selected;
        suggestions.hidden = allPartners.checked;
    }

    const update = () => {
        previous.hidden = search.disabled = allPartners.disabled = select.disabled = !checkbox.checked;
        select.required = checkbox.checked;
        if (checkbox.checked) showResults();
    };
    checkbox.addEventListener("change", () => {
        search.value = "";
        allPartners.checked = false;
        update();
        if (checkbox.checked) search.focus();
    });
    search.addEventListener("input", showResults);
    allPartners.addEventListener("change", showResults);
    update();
}
