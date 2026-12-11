(() => {
    const root = document.querySelector("[data-lit-weekly]");
    if (!root) return;

    const messages = JSON.parse(root.dataset.messages);
    const writeForm = root.querySelector("[data-write-form]");
    const dialog = root.querySelector("[data-lit-dialog]");
    const choices = dialog?.querySelector("[data-choices]");
    const apply = dialog?.querySelector('button[value="apply"]');
    let pending = null;
    let writing = false;

    root.querySelectorAll("[data-week-form] input[type=date], [data-select-form] select").forEach(field => {
        field.addEventListener("change", () => {
            if (field.value) field.form.requestSubmit();
        });
    });

    function filterRows(source, inn) {
        for (const group of source.querySelectorAll("[data-row-group]")) {
            const visible = new Set();
            for (const row of group.querySelectorAll("[data-row]")) {
                row.hidden = Boolean(inn && !row.dataset.inns.split(" ").includes(inn));
                if (!row.hidden) visible.add(row.dataset.position);
            }
            for (const title of group.querySelectorAll("[data-position-heading]")) {
                title.hidden = !visible.has(title.dataset.positionHeading);
            }
            group.hidden = visible.size === 0;
        }
    }

    const opened = document.getElementById(location.hash.slice(1));
    if (opened?.matches("[data-source]")) {
        opened.open = true;
        const select = opened.querySelector("[data-inn]");
        const inn = new URLSearchParams(location.search).get("inn");
        if (inn && Array.from(select.options).some(option => option.value === inn)) {
            select.value = inn;
            filterRows(opened, inn);
        }
    }

    function selectedRows() {
        if (!pending.bulk) return pending.rows;
        const scope = dialog.querySelector('input[name="scope"]:checked')?.value;
        if (scope === "all") return pending.rows;
        if (scope !== "selected") return [];
        const checked = new Set(Array.from(choices.querySelectorAll("input:checked"), input => input.value));
        return pending.rows.filter(row => checked.has(row.dataset.row));
    }

    function hasOpposite(row, action) {
        return row.dataset.state !== "unknown" && row.dataset.state !== action.split("_").at(-1);
    }

    function makeChoice(row) {
        const item = document.createElement("label");
        item.className = "lit-choice";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = row.dataset.row;
        const name = document.createElement("span");
        name.textContent = row.dataset.product;
        const details = document.createElement("small");
        details.textContent = [row.dataset.variant, row.dataset.partner, row.dataset.innName].filter(Boolean).join(" · ");
        name.append(details);
        const badge = document.createElement("span");
        badge.className = "lit-state";
        badge.dataset.state = row.dataset.state;
        badge.textContent = row.dataset.stateLabel;
        item.append(input, name, badge);
        return item;
    }

    function updateDialog() {
        const scope = dialog.querySelector('input[name="scope"]:checked')?.value;
        const selectable = pending.bulk && scope === "selected";
        choices.hidden = pending.bulk && !scope;
        for (const input of choices.querySelectorAll("input")) {
            input.hidden = !selectable;
            input.disabled = !selectable;
        }
        const selected = selectedRows();
        const replaced = selected.filter(row => hasOpposite(row, pending.action)).length;
        const warning = dialog.querySelector("[data-replace]");
        warning.hidden = replaced === 0;
        warning.textContent = `${messages.replace} ${replaced}`;
        apply.disabled = writing || selected.length === 0;
    }

    function openDecision(source, action, rows, inn) {
        pending = { source, action, rows, inn, bulk: action === "search_yes" };
        dialog.querySelector("h2").textContent = messages[action];
        const select = source.querySelector("[data-inn]");
        dialog.querySelector("[data-dialog-source]").textContent = inn
            ? `${source.dataset.name} · ${select.selectedOptions[0].textContent}`
            : source.dataset.name;
        dialog.querySelector("[data-bulk-choice]").hidden = !pending.bulk;
        dialog.querySelectorAll('input[name="scope"]').forEach(input => { input.checked = false; });
        dialog.querySelector("[data-dialog-error]").hidden = true;
        choices.replaceChildren(...rows.map(makeChoice));
        updateDialog();
        dialog.showModal();
    }

    async function save(values, rows = [], visibleInn = "") {
        if (writing) return;
        const error = dialog.open ? dialog.querySelector("[data-dialog-error]") : root.querySelector("[data-lit-error]");
        const body = new FormData(writeForm);
        for (const [field, value] of Object.entries(values)) body.set(field, value);
        for (const row of rows) body.append("selected", row.dataset.row);
        writing = true;
        apply.disabled = true;
        error.hidden = true;
        try {
            const response = await fetch(writeForm.action, { method: "POST", body });
            if (!response.ok || response.redirected) throw new Error();
            const result = await response.json();
            const target = new URL(result.location, location.origin);
            if (visibleInn) target.searchParams.set("inn", visibleInn);
            location.assign(target);
        } catch {
            writing = false;
            if (dialog.open) updateDialog();
            error.textContent = messages.failure;
            error.hidden = false;
            error.scrollIntoView({ block: "nearest" });
        }
    }

    function submitDecision(source, action, inn, rows, replace = false, scope = "") {
        save({
            action, source_key: source.dataset.source, token: source.dataset.token, inn, replace, scope,
        }, rows, source.querySelector("[data-inn]").value);
    }

    root.addEventListener("change", event => {
        if (event.target.matches("[data-inn]")) {
            filterRows(event.target.closest("[data-source]"), event.target.value);
        } else if (dialog?.contains(event.target)) {
            updateDialog();
        }
    });

    if (!writeForm) return;
    root.addEventListener("click", event => {
        const button = event.target.closest("button[data-action], button[data-undo]");
        if (!button || writing) return;
        if (button.dataset.undo) {
            const prior = JSON.parse(button.dataset.undo);
            save({ action: "undo", ...prior }, [], new URLSearchParams(location.search).get("inn"));
            return;
        }
        const source = button.closest("[data-source]");
        const action = button.dataset.action;
        const row = button.closest("[data-row]");
        const inn = action.startsWith("search_") ? source.querySelector("[data-inn]").value : "";
        const rows = row ? [row] : Array.from(source.querySelectorAll('[data-row][data-editable="yes"]')).filter(
            candidate => !inn || candidate.dataset.inns.split(" ").includes(inn)
        );
        if (row && !hasOpposite(row, action)) {
            if (row.dataset.state === "unknown") submitDecision(source, action, inn, rows);
            return;
        }
        openDecision(source, action, rows, inn);
    });

    dialog.addEventListener("cancel", event => {
        if (writing) event.preventDefault();
    });
    dialog.querySelector("form").addEventListener("submit", event => {
        if (!writing && event.submitter?.value === "cancel") return;
        event.preventDefault();
        if (writing || event.submitter?.value !== "apply") return;
        const rows = selectedRows();
        const scope = dialog.querySelector('input[name="scope"]:checked')?.value || "";
        const { source, action, inn } = pending;
        submitDecision(source, action, inn, rows, rows.some(row => hasOpposite(row, action)), scope);
    });
})();
