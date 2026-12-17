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

    function openEditUserDialog(trigger) {
        var dialog = document.getElementById("edit-user-dialog");
        if (!dialog || typeof dialog.showModal !== "function") return;
        var form = dialog.querySelector("[data-edit-user-form]");
        var title = dialog.querySelector("[data-edit-user-title]");
        var firstNameInput = document.getElementById("edit-user-first-name");
        var lastNameInput = document.getElementById("edit-user-last-name");
        var emailInput = document.getElementById("edit-user-email");
        var passwordInput = document.getElementById("edit-user-password");
        var passwordConfirm = document.getElementById("edit-user-password-confirm");
        var activeBox = document.getElementById("edit-user-active");
        var staffBox = document.getElementById("edit-user-staff");
        var superBox = document.getElementById("edit-user-superuser");
        var rolesWrap = dialog.querySelector("[data-edit-user-roles]");
        var selfNote = dialog.querySelector("[data-edit-user-self-note]");

        var username = trigger.getAttribute("data-edit-user-username") || "";
        var isSelf = trigger.getAttribute("data-edit-user-self") === "1";

        if (title) title.textContent = "Edit " + username;
        if (form) form.setAttribute("action", trigger.getAttribute("data-edit-user-action") || "");
        if (firstNameInput) firstNameInput.value = trigger.getAttribute("data-edit-user-first-name") || "";
        if (lastNameInput) lastNameInput.value = trigger.getAttribute("data-edit-user-last-name") || "";
        if (emailInput) emailInput.value = trigger.getAttribute("data-edit-user-email") || "";
        if (passwordInput) passwordInput.value = "";
        if (passwordConfirm) passwordConfirm.value = "";
        if (activeBox) {
            activeBox.checked = trigger.getAttribute("data-edit-user-active") === "1";
            activeBox.disabled = isSelf;
        }
        if (staffBox) {
            staffBox.checked = trigger.getAttribute("data-edit-user-staff") === "1";
            staffBox.disabled = isSelf;
        }
        if (superBox) {
            superBox.checked = trigger.getAttribute("data-edit-user-superuser") === "1";
            superBox.disabled = isSelf;
        }
        if (rolesWrap) rolesWrap.removeAttribute("hidden");
        if (selfNote) {
            if (isSelf) {
                selfNote.removeAttribute("hidden");
            } else {
                selfNote.setAttribute("hidden", "");
            }
        }
        dialog.showModal();
    }

    function closeAllMenus(except) {
        var menus = document.querySelectorAll("details.tabby-menu[open]");
        for (var i = 0; i < menus.length; i++) {
            if (menus[i] !== except) {
                menus[i].removeAttribute("open");
                menus[i].classList.remove("is-dropup");
            }
        }
    }

    function openInlineRename(trigger) {
        var scope = trigger.closest("[data-ws-pane], .tabby-portal-card") || document;
        var container = scope.querySelector("[data-inline-rename]");
        if (!container) return;
        var display = container.querySelector("[data-inline-rename-display]");
        var form = container.querySelector("[data-inline-rename-form]");
        if (!display || !form) return;
        display.setAttribute("hidden", "");
        form.removeAttribute("hidden");
        var input = form.querySelector('input[name="name"]');
        if (input) {
            input.focus();
            input.select();
        }
    }

    function closeInlineRename(container) {
        if (!container) return;
        var display = container.querySelector("[data-inline-rename-display]");
        var form = container.querySelector("[data-inline-rename-form]");
        if (!display || !form) return;
        form.setAttribute("hidden", "");
        display.removeAttribute("hidden");
    }

    document.addEventListener("DOMContentLoaded", function () {
        applyPalette(document.documentElement.dataset.palette);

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

        function switchWorkspaceTab(pane, mode) {
            var viewPanel = pane.querySelector('[data-ws-panel="view"]');
            var editPanel = pane.querySelector('[data-ws-panel="edit"]');
            if (!viewPanel || !editPanel) return false;
            if (mode === "view" && editorDirty) {
                if (!window.confirm("Discard unsaved YAML changes?")) {
                    return true;
                }
                editorDirty = false;
            }
            var isEdit = mode === "edit";
            if (isEdit) {
                viewPanel.setAttribute("hidden", "");
                editPanel.removeAttribute("hidden");
            } else {
                editPanel.setAttribute("hidden", "");
                viewPanel.removeAttribute("hidden");
            }
            var tabs = pane.querySelectorAll("[data-ws-tab]");
            for (var i = 0; i < tabs.length; i++) {
                var t = tabs[i];
                if (t.classList.contains("tabby-seg-item")) {
                    var active = t.getAttribute("data-ws-tab") === mode;
                    t.classList.toggle("is-active", active);
                    t.setAttribute("aria-selected", active ? "true" : "false");
                }
            }
            var viewOnly = pane.querySelectorAll("[data-ws-view-only]");
            for (var j = 0; j < viewOnly.length; j++) {
                if (isEdit) {
                    viewOnly[j].setAttribute("hidden", "");
                } else {
                    viewOnly[j].removeAttribute("hidden");
                }
            }
            var cfgId = pane.getAttribute("data-config-id");
            if (cfgId && window.history && window.history.replaceState) {
                var nextUrl = "/sync/?config=" + encodeURIComponent(cfgId) + (isEdit ? "&tab=edit" : "");
                window.history.replaceState(null, "", nextUrl);
            }
            if (isEdit && yamlEditor) {
                yamlEditor.focus();
            }
            return true;
        }

        document.addEventListener(
            "toggle",
            function (event) {
                var details = event.target;
                if (!details || !details.matches || !details.matches("details.tabby-menu")) return;
                if (details.open) {
                    closeAllMenus(details);
                    var rect = details.getBoundingClientRect();
                    var spaceBelow = window.innerHeight - rect.bottom;
                    details.classList.toggle("is-dropup", spaceBelow < 180);
                } else {
                    details.classList.remove("is-dropup");
                }
            },
            true
        );

        document.addEventListener("change", function (event) {
            if (event.target && event.target.matches("[data-auto-submit]")) {
                var form = event.target.closest("form");
                if (form) form.submit();
            }
        });

        document.addEventListener("click", function (event) {
            if (!event.target.closest("details.tabby-menu")) {
                closeAllMenus(null);
            }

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

            var toggleBtn = event.target.closest("[data-toggle-target]");
            if (toggleBtn) {
                var panel = document.getElementById(toggleBtn.getAttribute("data-toggle-target"));
                if (panel) {
                    var opening = panel.hasAttribute("hidden");
                    if (opening) {
                        panel.removeAttribute("hidden");
                    } else {
                        panel.setAttribute("hidden", "");
                    }
                    toggleBtn.setAttribute("aria-expanded", opening ? "true" : "false");
                }
                return;
            }

            var renameOpen = event.target.closest("[data-inline-rename-open]");
            if (renameOpen) {
                closeAllMenus(null);
                openInlineRename(renameOpen);
                return;
            }

            var renameCancel = event.target.closest("[data-inline-rename-cancel]");
            if (renameCancel) {
                closeInlineRename(renameCancel.closest("[data-inline-rename]"));
                return;
            }

            var wsTab = event.target.closest("[data-ws-tab]");
            if (wsTab && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
                var pane = wsTab.closest("[data-ws-pane]");
                if (pane && switchWorkspaceTab(pane, wsTab.getAttribute("data-ws-tab"))) {
                    event.preventDefault();
                    return;
                }
            }

            var copyBtn = event.target.closest("[data-copy-target]");
            if (copyBtn) {
                var target = document.getElementById(copyBtn.getAttribute("data-copy-target"));
                copyText(target, copyBtn);
                return;
            }

            var openBtn = event.target.closest("[data-dialog-open]");
            if (openBtn) {
                closeAllMenus(null);
                var dialog = document.getElementById(openBtn.getAttribute("data-dialog-open"));
                if (dialog && typeof dialog.showModal === "function") {
                    dialog.showModal();
                }
                return;
            }

            var confirmBtn = event.target.closest("[data-confirm-action]");
            if (confirmBtn) {
                closeAllMenus(null);
                openConfirmDialog(confirmBtn);
                return;
            }

            var editUserBtn = event.target.closest("[data-edit-user-action]");
            if (editUserBtn) {
                closeAllMenus(null);
                openEditUserDialog(editUserBtn);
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
            closeAllMenus(null);
            var openRenames = document.querySelectorAll("[data-inline-rename]");
            for (var r = 0; r < openRenames.length; r++) {
                closeInlineRename(openRenames[r]);
            }
            var drawer = document.getElementById("tabby-mobile-drawer");
            var menuBtn = document.querySelector("[data-mobile-menu-toggle]");
            if (drawer && !drawer.hasAttribute("hidden")) {
                drawer.setAttribute("hidden", "");
                if (menuBtn) menuBtn.setAttribute("aria-expanded", "false");
            }
        });
    });
})();
