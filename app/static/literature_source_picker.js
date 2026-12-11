for (const picker of document.querySelectorAll("[data-plan-source]")) {
    picker.addEventListener("change", () => {
        if (!picker.value) return;
        const field = picker.form.elements.monitoring_sources;
        const sources = field.value.trim().split("\n").filter(Boolean);
        const label = picker.value.normalize("NFKC").toLowerCase();
        if (!sources.some(source => source.trim().normalize("NFKC").toLowerCase() === label)) {
            field.value = [...sources, picker.value].join("\n");
        }
        picker.value = "";
    });
}
