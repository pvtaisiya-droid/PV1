document.querySelectorAll("[data-meddra-picker]").forEach((picker) => {
    const lookup = picker.querySelector("[data-meddra-lookup]");
    const query = lookup.querySelector("input");
    const status = lookup.querySelector("[role=status]");
    const results = lookup.querySelector("[data-meddra-results]");
    const selection = picker.querySelector("[name=meddra_selection]");
    const selected = picker.querySelector("[data-meddra-selected]");
    const summary = selected.querySelector("[data-meddra-summary]");
    const clear = selected.querySelector("[data-meddra-clear]");
    const current = picker.querySelector("[data-meddra-current]");
    const manual = picker.querySelector("[data-meddra-manual]");
    const prompt = status.textContent;
    let pending;
    let timer;

    function showSearchStatus(value) {
        const ready = value.length >= 2;
        status.toggleAttribute("data-help-hint", !ready);
        status.textContent = ready ? "Поиск в MedDRA…" : prompt;
        return ready;
    }

    function cancelSearch() {
        window.clearTimeout(timer);
        pending?.abort();
        results.replaceChildren();
        results.hidden = true;
    }

    function codingLabels(coding) {
        return [
            `LLT ${coding.meddra_llt_code} · ${coding.meddra_llt_name}`,
            `PT ${coding.meddra_pt_code} · ${coding.meddra_pt_name}`,
            `Основной SOC ${coding.meddra_soc_code} · ${coding.meddra_soc_name}`,
        ];
    }

    function choose(coding) {
        selection.value = `${coding.meddra_version}:${coding.meddra_llt_code}`;
        const lines = [`Выбранный термин · MedDRA ${coding.meddra_version}`, ...codingLabels(coding)];
        summary.replaceChildren(...lines.map((label, index) => {
            const line = document.createElement(index === 0 ? "strong" : "div");
            line.textContent = label;
            return line;
        }));
        lookup.hidden = true;
        manual.hidden = true;
        if (current) current.hidden = true;
        selected.hidden = false;
        clear.focus();
    }

    async function search() {
        cancelSearch();
        const value = query.value.trim();
        if (!showSearchStatus(value)) return;
        const request = new AbortController();
        pending = request;
        try {
            const response = await fetch(picker.dataset.searchUrl, {
                method: "POST",
                body: new URLSearchParams({q: value, csrf: picker.dataset.csrf}),
                signal: request.signal,
            });
            if (request.signal.aborted) return;
            if (!response.ok) {
                status.textContent = response.status === 503
                    ? "Справочник MedDRA недоступен."
                    : "Поиск недоступен. Обновите страницу и повторите запрос.";
                return;
            }
            const data = await response.json();
            if (request.signal.aborted) return;
            if (!data.results.length) {
                status.textContent = `MedDRA ${data.version} · совпадений нет.`;
                return;
            }
            status.textContent = data.more
                ? `MedDRA ${data.version} · первые 20 результатов. Уточните запрос для сужения списка.`
                : `MedDRA ${data.version} · результатов: ${data.results.length}.`;
            for (const coding of data.results) {
                const item = document.createElement("button");
                item.type = "button";
                item.className = "list-group-item list-group-item-action";
                for (const [index, label] of codingLabels(coding).entries()) {
                    const line = document.createElement("div");
                    line.className = index === 0 ? "fw-semibold" : "small text-secondary";
                    line.textContent = label;
                    item.append(line);
                }
                item.addEventListener("click", () => choose(coding));
                results.append(item);
            }
            results.hidden = false;
        } catch (error) {
            if (!request.signal.aborted) status.textContent = "Не удалось выполнить поиск. Повторите запрос.";
        }
    }

    query.addEventListener("input", () => {
        cancelSearch();
        showSearchStatus(query.value.trim());
        timer = window.setTimeout(search, 250);
    });
    query.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || event.isComposing) return;
        event.preventDefault();
        search();
    });
    clear.addEventListener("click", () => {
        selection.value = "";
        selected.hidden = true;
        lookup.hidden = false;
        manual.hidden = false;
        if (current) current.hidden = false;
        query.focus();
    });
    lookup.hidden = false;
});
