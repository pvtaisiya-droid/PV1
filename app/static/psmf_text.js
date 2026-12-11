// The editor and preview use the stored text format in app/psmf_text.py.
const psmfInline = /\\[^\n]|\*\*\*((?:\\[^\n]|[^*\\\n])+)\*\*\*|\*\*((?:\\[^\n]|[^*\\\n])+)\*\*|\*((?:\\[^\n]|[^*\\\n])+)\*/g;
const psmfPrefix = /^(###|[-+]|[0-9]{1,6}\.)[ \t]+(\S.*)$/;
const psmfEscapes = /\\([\\*#+.|\-])/g;

function appendPsmfRuns(parent, text) {
    let start = 0;
    for (const match of text.matchAll(psmfInline)) {
        parent.append(text.slice(start, match.index).replace(psmfEscapes, "$1"));
        let destination = parent;
        if (match[1] || match[2]) destination = destination.appendChild(document.createElement("strong"));
        if (match[1] || match[3]) destination = destination.appendChild(document.createElement("em"));
        destination.append((match[1] || match[2] || match[3] || match[0]).replace(psmfEscapes, "$1"));
        start = match.index + match[0].length;
    }
    parent.append(text.slice(start).replace(psmfEscapes, "$1"));
}

function psmfTableRow(line) {
    const tokens = line.trim().match(/\\[^\n]|[^|\\]+|\||\\/g) || [];
    if (tokens.length < 2 || tokens[0] !== "|" || tokens.at(-1) !== "|") return [];
    const cells = [""];
    for (const token of tokens.slice(1, -1)) {
        if (token === "|") cells.push("");
        else cells[cells.length - 1] += token;
    }
    return cells.map(cell => cell.trim());
}

function appendPsmfTable(body, rows) {
    const table = body.appendChild(document.createElement("table"));
    table.className = "psmf-formatted-table";
    const header = table.createTHead();
    const data = table.createTBody();
    rows.forEach((row, index) => {
        const tr = (index === 0 ? header : data).insertRow();
        for (const value of row) {
            const cell = tr.appendChild(document.createElement(index === 0 ? "th" : "td"));
            if (index === 0) cell.scope = "col";
            appendPsmfRuns(cell, value);
        }
    });
}

function renderPsmfDraft(preview, text, formatted, editing = false) {
    preview.replaceChildren();
    if (!formatted) {
        preview.textContent = text;
        return;
    }
    const body = editing ? preview : document.createElement("div");
    if (!editing) body.className = "psmf-formatted-text";
    let group = null;
    const lines = text.split("\n");
    for (let index = 0; index < lines.length; index++) {
        const line = lines[index];
        if (!line.trim()) {
            group = null;
            continue;
        }
        const headers = psmfTableRow(line);
        const separator = headers.length && index + 1 < lines.length ? psmfTableRow(lines[index + 1]) : [];
        if (headers.length && headers.length === separator.length && separator.every(cell => /^:?-{3,}:?$/.test(cell))) {
            const rows = [headers];
            index += 2;
            while (index < lines.length) {
                const row = psmfTableRow(lines[index]);
                if (row.length !== headers.length) break;
                rows.push(row);
                index++;
            }
            appendPsmfTable(body, rows);
            index--;
            group = null;
            continue;
        }
        const match = psmfPrefix.exec(line);
        const marker = match?.[1];
        if (marker === "###") {
            appendPsmfRuns(body.appendChild(document.createElement("h4")), match[2]);
            group = null;
        } else if (marker) {
            const tag = marker.endsWith(".") ? "ol" : "ul";
            if (group?.localName !== tag) group = body.appendChild(document.createElement(tag));
            const item = group.appendChild(document.createElement("li"));
            if (tag === "ol") item.value = Number(marker.slice(0, -1));
            appendPsmfRuns(item, match[2]);
        } else {
            if (group?.localName === "p") group.append(document.createElement("br"));
            else group = body.appendChild(document.createElement("p"));
            appendPsmfRuns(group, line);
        }
    }
    if (!editing) preview.append(body);
}

function psmfInlineSource(nodes, singleLine = false) {
    const runs = [];

    function append(text, bold, italic) {
        const previous = runs.at(-1);
        if (previous?.bold === bold && previous.italic === italic) previous.text += text;
        else runs.push({text, bold, italic});
    }

    function visit(node, bold = false, italic = false) {
        if (node.nodeType === Node.TEXT_NODE) {
            append(node.data, bold, italic);
            return;
        }
        if (node.nodeType !== Node.ELEMENT_NODE) return;

        if (node.localName === "br") {
            append("\n", false, false);
            return;
        }
        const {fontWeight, fontStyle} = node.style;
        const strong = fontWeight
            ? fontWeight === "bold" || Number(fontWeight) >= 600
            : bold || node.matches("b, strong");
        const emphasis = fontStyle ? fontStyle === "italic" : italic || node.matches("i, em");
        for (const child of node.childNodes) visit(child, strong, emphasis);
        if (node.matches("div, p")) append("\n", false, false);
    }

    for (const node of nodes) visit(node);
    return runs.map(run => {
        const marker = (run.bold ? "**" : "") + (run.italic ? "*" : "");
        const text = singleLine ? run.text.replace(/\r?\n/g, " ") : run.text;
        return text.split("\n").map(line => {
            const escaped = line.replace(/[\\*#+.|\-]/g, "\\$&");
            return escaped.trim() ? marker + escaped + marker : escaped;
        }).join("\n");
    }).join("");
}

function psmfBlockSource(container) {
    const blocks = [];
    let inline = [];

    function flushInline() {
        if (inline.length) blocks.push(psmfInlineSource(inline).trimEnd());
        inline = [];
    }

    for (const node of container.childNodes) {
        switch (node.localName) {
        case "p":
        case "div":
            flushInline();
            blocks.push(psmfBlockSource(node));
            break;
        case "h4":
            flushInline();
            blocks.push(psmfInlineSource(node.childNodes).split("\n")
                .map(line => line.trim() ? "### " + line.trim() : "").join("\n"));
            break;
        case "ul":
        case "ol": {
            flushInline();
            const ordered = node.localName === "ol";
            let number = ordered ? node.start : 1;
            const items = [];
            for (const item of node.children) {
                if (item.localName !== "li") continue;
                if (item.hasAttribute("value")) number = item.value;
                const line = psmfInlineSource(item.childNodes, true).trim();
                if (line) items.push((ordered ? String(number) + ". " : "- ") + line);
                number++;
            }
            blocks.push(items.join("\n"));
            break;
        }
        case "table": {
            flushInline();
            const rows = [...node.rows].map(row => [...row.cells]
                .map(cell => psmfInlineSource(cell.childNodes, true).trim()));
            if (!rows[0]?.length) break;
            const width = Math.max(...rows.map(row => row.length));
            rows.splice(1, 0, Array(width).fill("---"));
            blocks.push(rows.map(row => {
                const cells = Array.from({length: width}, (_, column) => row[column] || "");
                return "| " + cells.join(" | ") + " |";
            }).join("\n"));
            break;
        }
        default:
            inline.push(node);
        }
    }

    flushInline();
    return blocks.join("\n\n");
}

function applyPsmfFormatting(command) {
    const isHeading = document.queryCommandValue("formatBlock").replace(/[<>]/g, "").toLowerCase() === "h4";
    if (command === "heading") {
        for (const list of ["insertUnorderedList", "insertOrderedList"]) {
            if (document.queryCommandState(list)) document.execCommand(list);
        }
        document.execCommand("formatBlock", false, isHeading ? "p" : "h4");
    } else if (command === "bullet" || command === "number") {
        if (isHeading) document.execCommand("formatBlock", false, "p");
        document.execCommand(command === "bullet" ? "insertUnorderedList" : "insertOrderedList");
    } else {
        document.execCommand(command);
    }
}

for (const editor of document.querySelectorAll("[data-psmf-source-editor]")) {
    const textarea = editor.querySelector(".psmf-source-input");
    const toolbar = document.getElementById(`${textarea.id}-toolbar`);
    const format = editor.querySelector("[name=formatted]");
    const rich = editor.querySelector("[data-psmf-rich-input]");
    const preview = editor.querySelector("[data-psmf-source-preview]");
    const toggle = toolbar.querySelector("[data-psmf-preview-toggle]");
    const commands = toolbar.querySelectorAll("[data-psmf-format]");
    const importNotice = editor.querySelector("[data-psmf-import-notice]");
    const importWarnings = editor.querySelector("[data-psmf-import-warnings]");
    let keepFormatted = format.value === "true";
    let lastRange = null;

    const refreshEditor = () => {
        renderPsmfDraft(rich, textarea.value, format.value === "true", true);
        lastRange = null;
    };
    const syncSource = () => {
        const formatted = keepFormatted || Boolean(rich.querySelector(
            "h4, ul, ol, table, b, strong, i, em, [style*='font-weight'], [style*='font-style']"
        ));
        const value = formatted ? psmfBlockSource(rich) : rich.innerText;
        textarea.value = value.trim() ? value : "";
        format.value = String(formatted);
        if (textarea.value) rich.removeAttribute("aria-invalid");
        textarea.dispatchEvent(new Event("input", {bubbles: true}));
    };
    const showPreview = show => {
        if (show) renderPsmfDraft(preview, textarea.value, format.value === "true");
        rich.hidden = show;
        preview.hidden = !show;
        toggle.setAttribute("aria-pressed", String(show));
        toggle.textContent = show ? "К редактированию" : "Предпросмотр";
        for (const button of commands) button.disabled = show;
    };

    refreshEditor();
    textarea.hidden = true;
    rich.hidden = false;
    toolbar.hidden = false;

    toggle.addEventListener("click", () => showPreview(preview.hidden));
    textarea.addEventListener("invalid", event => {
        event.preventDefault();
        showPreview(false);
        rich.setAttribute("aria-invalid", "true");
        rich.focus();
    });
    rich.addEventListener("focus", () => {
        document.execCommand("defaultParagraphSeparator", false, "p");
        document.execCommand("styleWithCSS", false, false);
    });
    rich.addEventListener("input", syncSource);
    rich.addEventListener("paste", event => {
        event.preventDefault();
        const text = event.clipboardData.getData("text/plain");
        if (text) document.execCommand("insertText", false, text);
    });
    rich.addEventListener("drop", event => event.preventDefault());
    document.addEventListener("selectionchange", () => {
        const selection = document.getSelection();
        if (selection.rangeCount && rich.contains(selection.anchorNode) && rich.contains(selection.focusNode)) {
            lastRange = selection.getRangeAt(0).cloneRange();
        }
    });
    for (const button of commands) {
        button.addEventListener("mousedown", event => event.preventDefault());
        button.addEventListener("click", () => {
            const selection = document.getSelection();
            const currentRange = selection.rangeCount ? selection.getRangeAt(0) : null;
            const range = currentRange && rich.contains(currentRange.commonAncestorContainer)
                ? currentRange.cloneRange() : lastRange;
            rich.focus();
            if (range && rich.contains(range.commonAncestorContainer)) {
                selection.removeAllRanges();
                selection.addRange(range);
            }
            applyPsmfFormatting(button.dataset.psmfFormat);
            syncSource();
        });
    }

    const importer = document.getElementById(`${textarea.id}-docx`);
    if (importer) {
        const picker = importer.querySelector("input");
        const button = importer.querySelector("button");
        const feedback = importer.querySelector("[role=status]");
        const setFeedback = (message, isError = false) => {
            feedback.hidden = !message;
            feedback.textContent = message;
            feedback.classList.toggle("text-danger", isError);
        };
        button.addEventListener("click", () => picker.click());
        picker.addEventListener("change", async () => {
            const file = picker.files[0];
            picker.value = "";
            if (!file) return;
            const previousText = textarea.value;
            const previousFormat = format.value;
            const workspaceDraft = textarea.form?.matches("[data-psmf-editor]");
            const changed = workspaceDraft ? textarea.form.hasAttribute("data-dirty")
                : previousText !== textarea.defaultValue || previousFormat !== importer.dataset.initialFormat;
            if (changed && previousText.trim() && !window.confirm("Заменить несохранённый текст содержимым файла?")) return;
            const body = new FormData();
            body.append("document", file);
            body.append("csrf", importer.dataset.csrf);
            button.disabled = true;
            setFeedback("Чтение DOCX…");
            try {
                const response = await fetch("/psmf/import-docx", {method: "POST", body});
                const result = await response.json();
                if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Не удалось открыть DOCX.");
                if (textarea.value !== previousText || format.value !== previousFormat) {
                    setFeedback("Текст изменился во время загрузки. Выберите DOCX ещё раз.", true);
                    return;
                }
                const draft = textarea.form;
                if (draft?.hidden) draft.closest("[data-psmf-part]").querySelector("[data-psmf-edit-toggle]").click();
                textarea.value = result.content;
                format.value = "true";
                keepFormatted = true;
                refreshEditor();
                importWarnings.replaceChildren();
                for (const warning of result.notices || []) {
                    importWarnings.appendChild(document.createElement("li")).textContent = warning;
                }
                importWarnings.hidden = !importWarnings.childElementCount;
                importNotice.hidden = false;
                textarea.dispatchEvent(new Event("input", {bubbles: true}));
                showPreview(true);
                preview.scrollTop = 0;
                setFeedback("");
            } catch (error) {
                setFeedback(error instanceof SyntaxError ? "Не удалось открыть DOCX. Обновите страницу и повторите загрузку." : error.message, true);
            } finally {
                button.disabled = false;
            }
        });
        importer.dataset.initialFormat = format.value;
    }
}
