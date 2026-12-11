for (const fields of document.querySelectorAll("[data-contract-validity]")) {
    const indefinite = fields.querySelector("[data-contract-indefinite]");
    const endDate = fields.querySelector("[data-contract-end-date]");

    function syncEndDate() {
        endDate.disabled = indefinite.checked;
        endDate.required = endDate.hasAttribute("data-end-date-required") && !indefinite.checked;
        endDate.setAttribute("aria-required", String(endDate.required));
    }

    indefinite.addEventListener("change", syncEndDate);
    window.addEventListener("pageshow", syncEndDate);
    syncEndDate();
}
