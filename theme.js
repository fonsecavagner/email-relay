/* Email Relay — tema (auto → claro → escuro) e utilitários de cópia. Sem dependências.
 * Os textos passam por window.ER_I18N (i18n.js); sem tradução, vale o português. */
(function () {
  "use strict";

  var STORAGE_KEY = "email-relay-theme";
  var ORDER = ["auto", "light", "dark"];
  var root = document.documentElement;

  function t(key, text) {
    return (window.ER_I18N && window.ER_I18N.t(key, text)) || text;
  }

  function label(theme) {
    return {
      auto: t("theme.auto", "Automático"),
      light: t("theme.light", "Claro"),
      dark: t("theme.dark", "Escuro")
    }[theme];
  }

  function readStored() {
    try {
      var value = window.localStorage.getItem(STORAGE_KEY);
      return ORDER.indexOf(value) >= 0 ? value : "auto";
    } catch (e) {
      return "auto"; // modo privado / armazenamento bloqueado
    }
  }

  function apply(theme) {
    root.setAttribute("data-theme", theme);
    var colorScheme = theme === "auto" ? "light dark" : theme;
    root.style.colorScheme = colorScheme;
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("data-state", theme);
      var node = button.querySelector("[data-theme-label]");
      if (node) node.textContent = label(theme);
      button.setAttribute("title", t("theme.title", "Tema: {tema} (clique para trocar)").replace("{tema}", label(theme)));
    });
  }

  function store(theme) {
    try {
      if (theme === "auto") window.localStorage.removeItem(STORAGE_KEY);
      else window.localStorage.setItem(STORAGE_KEY, theme);
    } catch (e) { /* sem persistência: o tema vale só para esta página */ }
  }

  apply(readStored());
  // i18n.js recarregou o idioma: refaz os rótulos do botão de tema
  document.addEventListener("er-lang", function () { apply(root.getAttribute("data-theme") || "auto"); });

  document.addEventListener("click", function (event) {
    var toggle = event.target.closest("[data-theme-toggle]");
    if (toggle) {
      var next = ORDER[(ORDER.indexOf(root.getAttribute("data-theme")) + 1) % ORDER.length];
      apply(next);
      store(next);
      return;
    }

    var copyButton = event.target.closest("[data-copy], [data-copy-code]");
    if (copyButton) {
      var text = copyButton.getAttribute("data-copy");
      if (!text && copyButton.hasAttribute("data-copy-code")) {
        var source = document.getElementById(copyButton.getAttribute("data-copy-code"));
        text = source ? source.innerText : "";
      }
      copy(text || "", copyButton);
    }
  });

  function feedback(button, ok) {
    var status = button.parentElement && button.parentElement.querySelector(".copy-status");
    if (status) status.textContent = ok ? t("copy.done", "Copiado") : t("copy.manual", "Selecione e copie manualmente");
    button.textContent = ok ? t("copy.done", "Copiado") + " ✓" : t("copy.fail", "Falha");
    window.setTimeout(function () {
      var key = button.getAttribute("data-i18n-restore") ||
        (button.hasAttribute("data-copy-code") ? "btn.copy" : "btn.copy_pix");
      button.textContent = t(key, button.hasAttribute("data-copy-code") ? "Copiar" : "Copiar chave Pix");
      if (status) status.textContent = "";
    }, 2200);
  }

  function copy(text, button) {
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () { feedback(button, true); }, function () { fallback(text, button); });
    } else {
      fallback(text, button);
    }
  }

  function fallback(text, button) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    feedback(button, ok);
  }

  document.querySelectorAll("[data-year]").forEach(function (node) { node.textContent = String(new Date().getFullYear()); });
})();
