document.querySelectorAll("[data-dra-picker]").forEach((picker) => {
    const toggle = picker.querySelector("[data-dra-archive-toggle]");
    if (!toggle) return;
    picker.querySelectorAll("[data-dra-select]").forEach((select) => {
        const template = select.nextElementSibling;
        const archiveOptions = [
            ...select.querySelectorAll("[data-dra-archived]"),
            ...template.content.querySelectorAll("option"),
        ];

        function updateArchiveOptions() {
            const clearSelection = !toggle.checked && select.selectedOptions[0]?.hasAttribute("data-dra-archived");
            if (clearSelection) select.value = "";
            for (const option of archiveOptions) {
                const container = toggle.checked ? select : template.content;
                if (option.parentNode !== container) container.append(option);
            }
            select.dispatchEvent(new Event("dra-options-change"));
            if (clearSelection) select.dispatchEvent(new Event("change", {bubbles: true}));
        }

        toggle.addEventListener("change", updateArchiveOptions);
        window.addEventListener("pageshow", updateArchiveOptions);
    });
    const archivedGroup = picker.querySelector("[data-dra-archived-group]");
    if (archivedGroup) {
        function updateArchiveGroup() {
            archivedGroup.hidden = archivedGroup.disabled = !toggle.checked;
            if (!toggle.checked) {
                archivedGroup.querySelectorAll("input").forEach((input) => { input.checked = false; });
            }
        }

        toggle.addEventListener("change", updateArchiveGroup);
        window.addEventListener("pageshow", updateArchiveGroup);
    }
});
