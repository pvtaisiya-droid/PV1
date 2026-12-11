const psmfWorkspace = document.querySelector("[data-psmf-workspace]");

if (psmfWorkspace) {
    const panes = psmfWorkspace.querySelector(".psmf-panes");
    const focusToggle = psmfWorkspace.querySelector("[data-psmf-focus-toggle]");
    const layoutButtons = [...psmfWorkspace.querySelectorAll("[data-psmf-layout]")];
    const splitter = psmfWorkspace.querySelector("[data-psmf-splitter]");
    const partnerSelect = psmfWorkspace.querySelector("#psmf-partner");
    let preferredLayout = localStorage.getItem("psmfLayout") || "side";

    function setFocus(active) {
        psmfWorkspace.toggleAttribute("data-focus", active);
        const label = active ? "Показать меню" : "Скрыть меню";
        focusToggle.setAttribute("aria-expanded", String(!active));
        focusToggle.setAttribute("aria-label", label);
        focusToggle.title = label;
        sessionStorage.setItem("psmfFocus", active ? "1" : "0");
    }

    function setSplit(value) {
        const size = Math.max(30, Math.min(70, Math.round(value)));
        const layout = psmfWorkspace.dataset.layout;
        psmfWorkspace.style.setProperty("--psmf-first", size + "fr");
        psmfWorkspace.style.setProperty("--psmf-second", (100 - size) + "fr");
        splitter.setAttribute("aria-valuenow", size);
        localStorage.setItem("psmfSplit-" + layout, size);
    }

    function syncLayout() {
        const wide = panes.clientWidth >= 740;
        const split = !psmfWorkspace.dataset.pane && !psmfWorkspace.hasAttribute("data-partner-empty");
        const layout = wide && preferredLayout === "side" ? "side" : "stack";
        psmfWorkspace.toggleAttribute("data-split", split);
        psmfWorkspace.dataset.layout = layout;
        splitter.hidden = !split;
        splitter.setAttribute("aria-orientation", layout === "side" ? "vertical" : "horizontal");
        setSplit(Number(localStorage.getItem("psmfSplit-" + layout)) || 50);
        for (const button of layoutButtons) {
            button.disabled = !wide && button.dataset.psmfLayout === "side";
            button.setAttribute("aria-pressed", String(button.dataset.psmfLayout === layout));
        }
    }

    if (panes) {
        const address = new URL(location.href);
        const windowView = address.searchParams.get("window") === "1";
        if (windowView) {
            address.searchParams.delete("window");
            history.replaceState(history.state, "", address);
        }
        setFocus(windowView || sessionStorage.getItem("psmfFocus") === "1");
        focusToggle.hidden = false;
        focusToggle.addEventListener("click", () => {
            setFocus(!psmfWorkspace.hasAttribute("data-focus"));
            syncLayout();
        });
        for (const button of layoutButtons) {
            button.parentElement.hidden = false;
            button.addEventListener("click", () => {
                preferredLayout = button.dataset.psmfLayout;
                localStorage.setItem("psmfLayout", preferredLayout);
                syncLayout();
            });
        }
        syncLayout();
        new ResizeObserver(syncLayout).observe(panes);

        splitter.addEventListener("pointerdown", event => {
            if (event.button !== 0) return;
            splitter.setPointerCapture(event.pointerId);
            event.preventDefault();
        });
        splitter.addEventListener("pointermove", event => {
            if (!splitter.hasPointerCapture(event.pointerId)) return;
            const bounds = panes.getBoundingClientRect();
            const side = psmfWorkspace.dataset.layout === "side";
            const position = side ? event.clientX - bounds.left : event.clientY - bounds.top;
            setSplit(100 * position / (side ? bounds.width : bounds.height));
        });
        splitter.addEventListener("keydown", event => {
            const side = psmfWorkspace.dataset.layout === "side";
            const size = Number(splitter.getAttribute("aria-valuenow"));
            let next;
            if (event.key === (side ? "ArrowLeft" : "ArrowUp")) next = size - 5;
            if (event.key === (side ? "ArrowRight" : "ArrowDown")) next = size + 5;
            if (event.key === "Home") next = 30;
            if (event.key === "End") next = 70;
            if (next === undefined) return;
            event.preventDefault();
            setSplit(next);
        });
    }

    function showPsmfPane(pane) {
        psmfWorkspace.dataset.pane = pane;
        syncLayout();
        const address = new URL(window.location.href);
        const current = psmfWorkspace.querySelector("[data-psmf-view='']");
        if (current) {
            const canonical = new URL(current.href);
            for (const key of ["tab", "component_id"]) {
                address.searchParams.set(key, canonical.searchParams.get(key));
            }
        }
        if (pane) address.searchParams.set("pane", pane);
        else address.searchParams.delete("pane");
        window.history.replaceState(window.history.state, "", address);

        for (const element of psmfWorkspace.querySelectorAll("[data-psmf-pane-url]")) {
            const attribute = element instanceof HTMLFormElement ? "action" : "href";
            const url = new URL(element.getAttribute(attribute), window.location.origin);
            if (pane) url.searchParams.set("pane", pane);
            else url.searchParams.delete("pane");
            element.setAttribute(attribute, url.pathname + url.search + url.hash);
        }
        psmfWorkspace.querySelector("[data-psmf-pane-field]").value = pane;
        psmfWorkspace.querySelector("[data-psmf-current]").focus({preventScroll: true});
    }

    psmfWorkspace.addEventListener("click", event => {
        if (event.target.closest("[data-psmf-choose-partner]")) {
            partnerSelect.focus();
            try {
                partnerSelect.showPicker?.();
            } catch {
                // A focused select is still operable on browsers that decline showPicker.
            }
            return;
        }
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const windowLink = event.target.closest("[data-psmf-window]");
        if (windowLink) {
            const popup = window.open("about:blank", "_blank", "popup,width=1000,height=740,resizable=yes,scrollbars=yes");
            if (popup) {
                event.preventDefault();
                popup.opener = null;
                popup.location.replace(windowLink.href);
            }
            windowLink.closest("details").open = false;
            return;
        }
        const link = event.target.closest("[data-psmf-view]");
        if (!link) return;
        event.preventDefault();
        showPsmfPane(link.dataset.psmfView);
    });

    psmfWorkspace.addEventListener("change", event => {
        if (event.target.matches("[data-psmf-switch] select")) event.target.form.requestSubmit();
    });

    for (const [navigation, axis] of [[psmfWorkspace.querySelector(".psmf-sections"), "vertical"],
        [psmfWorkspace.querySelector(".psmf-subsections"), "horizontal"]]) {
        const selected = navigation?.querySelector("[aria-current]");
        if (!selected) continue;
        const viewport = navigation.getBoundingClientRect();
        const link = selected.getBoundingClientRect();
        if (axis === "vertical" && link.bottom > viewport.bottom) {
            navigation.scrollTop += link.bottom - viewport.bottom;
        } else if (axis === "horizontal" && link.right > viewport.right) {
            navigation.scrollLeft += link.right - viewport.right;
        }
    }

    document.addEventListener("click", event => {
        for (const menu of psmfWorkspace.querySelectorAll("details[open]")) {
            if (!menu.contains(event.target) || event.target.closest("[data-bs-toggle='modal']")) menu.open = false;
        }
    });
    psmfWorkspace.addEventListener("keydown", event => {
        const menu = event.target.closest("details[open]");
        if (event.key === "Escape" && menu) {
            menu.open = false;
            menu.querySelector("summary").focus();
        }
    });
    window.addEventListener("beforeunload", event => {
        if (psmfWorkspace.querySelector("[data-psmf-editor][data-dirty]")) {
            event.preventDefault();
            event.returnValue = "";
        }
    });

    for (const editor of psmfWorkspace.querySelectorAll("[data-psmf-editor]")) {
        const fields = [editor.elements.content, editor.elements.formatted, editor.elements.change_summary];
        let initial = fields.map(field => field.value);
        let saving = false;
        const pane = editor.closest("[data-psmf-part]");
        const reading = pane.querySelector("[data-psmf-reading]");
        const editToggle = pane.querySelector("[data-psmf-edit-toggle]");
        const controls = pane.querySelector("[data-psmf-editor-controls]");
        const formatMenuToggle = pane.querySelector("[data-psmf-format-menu-toggle]");
        const save = pane.querySelector("[data-psmf-save]");
        const submit = pane.querySelector("[data-psmf-submit]");
        const notice = editor.querySelector("[data-psmf-unsaved]");
        const windowNote = pane.querySelector("[data-psmf-window-note]");
        const importNotice = editor.querySelector("[data-psmf-import-notice]");
        const status = pane.querySelector("[data-psmf-save-feedback]");
        const rendered = pane.querySelector("[data-psmf-saved-text]");
        const body = editor.parentElement;
        let readingScroll = 0;

        const showFormatToolbar = visible => {
            controls.hidden = !visible;
            formatMenuToggle.setAttribute("aria-expanded", String(visible));
        };
        editToggle.addEventListener("click", () => {
            const editing = editor.hidden;
            if (editing) readingScroll = body.scrollTop;
            editor.hidden = !editing;
            reading.hidden = editing;
            save.hidden = !editing;
            formatMenuToggle.hidden = !editing;
            showFormatToolbar(editing);
            if (editing) controls.querySelector("[data-psmf-preview-toggle][aria-pressed='true']")?.click();
            else body.scrollTop = readingScroll;

            const label = editing ? "К чтению" : "Редактировать";
            editToggle.querySelector("span").hidden = editing;
            editToggle.setAttribute("aria-label", label);
            editToggle.setAttribute("aria-expanded", String(editing));
            editToggle.title = label;
        });
        formatMenuToggle.addEventListener("click", () => showFormatToolbar(controls.hidden));
        controls.addEventListener("keydown", event => {
            if (event.key === "Escape") {
                showFormatToolbar(false);
                formatMenuToggle.focus();
            }
        });

        const update = () => {
            const changed = fields.some((field, index) => field.value !== initial[index]);
            editor.toggleAttribute("data-dirty", changed);
            save.disabled = saving || !changed || !editor.elements.content.value.trim();
            notice.hidden = !changed;
            windowNote.hidden = !changed;
            if (submit) submit.disabled = saving || changed;
        };
        editor.addEventListener("submit", async event => {
            event.preventDefault();
            if (save.disabled) return;
            const payload = new FormData(editor);
            const sent = fields.map(field => field.value);
            status.hidden = true;
            saving = true;
            update();

            try {
                const response = await fetch(editor.action, {
                    method: "POST",
                    headers: {Accept: "application/json"},
                    body: payload,
                });
                if (!response.headers.get("content-type")?.includes("application/json")) {
                    throw new Error("Сохранение не подтверждено. Проверьте подключение и вход в систему.");
                }
                const result = await response.json();
                if (!response.ok) {
                    throw new Error(typeof result.detail === "string" ? result.detail : "Не удалось сохранить текст.");
                }

                for (const name of ["expected_version", "expected_content_version"]) {
                    for (const input of pane.querySelectorAll("input[name='" + name + "']")) input.value = result[name];
                }
                initial = [result.content, String(result.formatted), result.change_summary];
                fields.forEach((field, index) => {
                    if (field.value === sent[index]) field.value = initial[index];
                });
                if (fields[0].value === initial[0] && fields[1].value === initial[1]) importNotice.hidden = true;
                rendered.innerHTML = result.rendered;
                status.textContent = result.message;
                status.removeAttribute("data-error");
            } catch (error) {
                status.textContent = error.message || "Не удалось сохранить текст.";
                status.setAttribute("data-error", "");
            } finally {
                saving = false;
                status.hidden = false;
                update();
            }
        });
        editor.addEventListener("input", update);
        editor.elements.change_summary.addEventListener("input", update);
        window.addEventListener("pageshow", update);
        update();
    }
}
