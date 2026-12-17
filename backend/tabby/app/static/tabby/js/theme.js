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

    function copyText(input, button) {
        if (!input) return;
        input.focus();
        input.select();

        var original = button.getAttribute("data-original-label") || button.textContent.trim();
        button.setAttribute("data-original-label", original);

        function markCopied() {
            button.textContent = "Copied!";
            window.setTimeout(function () {
                button.textContent = original;
            }, 1800);
        }

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(input.value).then(markCopied, function () {
                document.execCommand("copy");
                markCopied();
            });
        } else {
            document.execCommand("copy");
            markCopied();
        }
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

            var closeBtn = event.target.closest("[data-dialog-close]");
            if (closeBtn) {
                var parentDialog = closeBtn.closest("dialog");
                if (parentDialog) {
                    parentDialog.close();
                }
            }
        });
    });
})();
