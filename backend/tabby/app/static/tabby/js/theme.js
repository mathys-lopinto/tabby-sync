/* Tabby Sync — lightweight palette switcher, copy-to-clipboard, and native dialog helpers */
(function () {
    "use strict";

    var STORAGE_KEY = "tabby_palette";
    var VALID_PALETTES = ["tabby", "swiss", "nord"];

    function getDefaultPalette() {
        var meta = document.querySelector('meta[name="tabby-default-palette"]');
        var fallback = meta ? meta.getAttribute("content") : "tabby";
        return VALID_PALETTES.indexOf(fallback) !== -1 ? fallback : "tabby";
    }

    function applyPalette(palette) {
        var chosen = VALID_PALETTES.indexOf(palette) !== -1 ? palette : getDefaultPalette();
        document.documentElement.dataset.palette = chosen;
        var buttons = document.querySelectorAll("[data-tabby-palette]");
        for (var i = 0; i < buttons.length; i++) {
            var btn = buttons[i];
            btn.setAttribute("aria-pressed", btn.getAttribute("data-tabby-palette") === chosen ? "true" : "false");
        }
    }

    // Apply immediately before first paint to avoid theme flash.
    try {
        applyPalette(window.localStorage.getItem(STORAGE_KEY) || getDefaultPalette());
    } catch (_err) {
        applyPalette(getDefaultPalette());
    }

    function copyText(target, button) {
        if (!target) return;
        var text = typeof target.value === "string" ? target.value : target.textContent;
        if (typeof target.select === "function") {
            target.focus();
            target.select();
        }

        var original = button.getAttribute("data-original-label") || button.textContent.trim();
        button.setAttribute("data-original-label", original);

        function markCopied() {
            button.textContent = "Copied!";
            window.setTimeout(function () {
                button.textContent = original;
            }, 1800);
        }

        function fallbackCopy() {
            var ta = document.createElement("textarea");
            ta.value = text;
            ta.style.position = "fixed";
            ta.style.opacity = "0";
            document.body.appendChild(ta);
            ta.select();
            document.execCommand("copy");
            document.body.removeChild(ta);
            markCopied();
        }

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text).then(markCopied, fallbackCopy);
        } else {
            fallbackCopy();
        }
    }

    function openConfirmDialog(trigger) {
        var dialog = document.getElementById("tabby-confirm-dialog");
        if (!dialog || typeof dialog.showModal !== "function") return;
        var title = trigger.getAttribute("data-confirm-title") || "Confirm action";
        var message = trigger.getAttribute("data-confirm-message") || "Are you sure?";
        var action = trigger.getAttribute("data-confirm-action");
        var submitLabel = trigger.getAttribute("data-confirm-submit") || "Confirm";
        var nextUrl = trigger.getAttribute("data-confirm-next") || "";

        var titleEl = dialog.querySelector("[data-dialog-title]");
        var msgEl = dialog.querySelector("[data-dialog-message]");
        var formEl = dialog.querySelector("[data-dialog-form]");
        var submitEl = dialog.querySelector("[data-dialog-submit]");
        var nextEl = dialog.querySelector("[data-dialog-next]");

        if (titleEl) titleEl.textContent = title;
        if (msgEl) msgEl.textContent = message;
        if (formEl && action) formEl.setAttribute("action", action);
        if (submitEl) submitEl.textContent = submitLabel;
        if (nextEl) nextEl.value = nextUrl;
        dialog.showModal();
    }

    document.addEventListener("DOMContentLoaded", function () {
        applyPalette(document.documentElement.dataset.palette);

        document.addEventListener("click", function (event) {
            var paletteBtn = event.target.closest("[data-tabby-palette]");
            if (paletteBtn) {
                var next = paletteBtn.getAttribute("data-tabby-palette");
                applyPalette(next);
                try {
                    window.localStorage.setItem(STORAGE_KEY, next);
                } catch (_err) {
                    // Ignore storage restrictions (e.g. private browsing).
                }
                return;
            }

            var copyBtn = event.target.closest("[data-copy-target]");
            if (copyBtn) {
                var target = document.getElementById(copyBtn.getAttribute("data-copy-target"));
                copyText(target, copyBtn);
                return;
            }

            var openBtn = event.target.closest("[data-dialog-open]");
            if (openBtn) {
                var dialog = document.getElementById(openBtn.getAttribute("data-dialog-open"));
                if (dialog && typeof dialog.showModal === "function") {
                    dialog.showModal();
                }
                return;
            }

            var confirmBtn = event.target.closest("[data-confirm-action]");
            if (confirmBtn) {
                openConfirmDialog(confirmBtn);
                return;
            }

            var menuBtn = event.target.closest("[data-mobile-menu-toggle]");
            if (menuBtn) {
                var drawerId = menuBtn.getAttribute("aria-controls");
                var drawer = drawerId ? document.getElementById(drawerId) : null;
                if (drawer) {
                    var willOpen = drawer.hasAttribute("hidden");
                    if (willOpen) {
                        drawer.removeAttribute("hidden");
                    } else {
                        drawer.setAttribute("hidden", "");
                    }
                    menuBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
                }
                return;
            }

            var closeBtn = event.target.closest("[data-dialog-close]");
            if (closeBtn) {
                var parentDialog = closeBtn.closest("dialog");
                if (parentDialog) {
                    parentDialog.close();
                }
            }
        });

        var yamlEditor = document.querySelector("[data-yaml-editor]");
        var editorDirty = false;
        if (yamlEditor) {
            yamlEditor.addEventListener("input", function () {
                editorDirty = true;
            });
            var editorForm = yamlEditor.closest("form");
            if (editorForm) {
                editorForm.addEventListener("submit", function () {
                    editorDirty = false;
                });
            }
            window.addEventListener("beforeunload", function (event) {
                if (editorDirty) {
                    event.preventDefault();
                    event.returnValue = "";
                }
            });
        }

        document.addEventListener("keydown", function (event) {
            if (event.target && event.target.matches("[data-yaml-editor]")) {
                if (event.key === "Tab") {
                    event.preventDefault();
                    var ta = event.target;
                    var start = ta.selectionStart;
                    var end = ta.selectionEnd;
                    ta.value = ta.value.substring(0, start) + "  " + ta.value.substring(end);
                    ta.selectionStart = ta.selectionEnd = start + 2;
                    editorDirty = true;
                    return;
                }
                if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
                    event.preventDefault();
                    var form = event.target.closest("form");
                    if (form) {
                        editorDirty = false;
                        form.requestSubmit ? form.requestSubmit() : form.submit();
                    }
                    return;
                }
            }
            if (event.key !== "Escape") return;
            var drawer = document.getElementById("tabby-mobile-drawer");
            var menuBtn = document.querySelector("[data-mobile-menu-toggle]");
            if (drawer && !drawer.hasAttribute("hidden")) {
                drawer.setAttribute("hidden", "");
                if (menuBtn) menuBtn.setAttribute("aria-expanded", "false");
            }
        });
    });
})();
