/* Email Relay — idioma do site (pt-BR, en, es, zh-Hans). Sem dependências.
 *
 * Textos em português ficam no próprio HTML, marcados com data-i18n="chave"
 * (conteúdo) ou data-i18n-attr="alt,aria-label,title,content" (atributos;
 * a chave do atributo é "<chave>.<atributo>"). As traduções ficam em
 * i18n/<idioma>.json — para trocar um texto, edite o .json (o pt-BR também).
 *
 * Idioma: ?lang= na URL > escolha salva (localStorage) > navegador > pt-BR.
 */
(function () {
  "use strict";

  var DEFAULT = "pt-BR";
  var SUPPORTED = ["pt-BR", "en", "es", "zh-Hans"];
  var ALIASES = {
    pt: "pt-BR", "pt-br": "pt-BR", "pt_br": "pt-BR", ptbr: "pt-BR", br: "pt-BR",
    en: "en", "en-us": "en", "en_us": "en", "en-gb": "en", english: "en",
    es: "es", "es-es": "es", "es_es": "es", "es-419": "es", "es-mx": "es", spanish: "es",
    zh: "zh-Hans", "zh-cn": "zh-Hans", "zh_cn": "zh-Hans", "zh-hans": "zh-Hans",
    "zh-sg": "zh-Hans", "zh-tw": "zh-Hans", chinese: "zh-Hans"
  };
  var STORAGE_KEY = "email-relay-lang";
  var dict = {};
  var lang = DEFAULT;

  function normalize(value) {
    if (!value) return "";
    var text = String(value).trim().toLowerCase();
    if (ALIASES[text]) return ALIASES[text];
    text = text.replace(/_/g, "-");
    for (var i = 0; i < SUPPORTED.length; i++) {
      if (SUPPORTED[i].toLowerCase() === text) return SUPPORTED[i];
    }
    return "";
  }

  function fromUrl() {
    var match = /[?&]lang=([^&]+)/.exec(window.location.search);
    try { return match ? normalize(decodeURIComponent(match[1])) : ""; } catch (e) { return ""; }
  }

  function fromStorage() {
    try { return normalize(window.localStorage.getItem(STORAGE_KEY)); } catch (e) { return ""; }
  }

  function fromNavigator() {
    var list = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language];
    for (var i = 0; i < list.length; i++) {
      var code = normalize(list[i]);
      if (code) return code;
      var base = normalize(String(list[i] || "").split("-")[0]);
      if (base) return base;
    }
    return "";
  }

  /* conteúdo original (português) do HTML, usado quando falta a chave */
  var fallback = {};
  function capture() {
    document.querySelectorAll("[data-i18n]").forEach(function (node) {
      var key = node.getAttribute("data-i18n");
      if (!key || key in fallback) return;
      if (node.tagName === "META") {
        fallback[key] = node.getAttribute("content") || "";
        return;
      }
      var attrs = (node.getAttribute("data-i18n-attr") || "").split(",");
      if (attrs.length && attrs[0].trim()) {
        attrs.forEach(function (attr) {
          attr = attr.trim();
          if (attr) fallback[key + "." + attr] = node.getAttribute(attr) || "";
        });
        if (!node.hasAttribute("data-i18n-text")) return;
      }
      fallback[key] = node.innerHTML;
    });
  }

  function value(key) {
    if (Object.prototype.hasOwnProperty.call(dict, key) && typeof dict[key] === "string") return dict[key];
    return Object.prototype.hasOwnProperty.call(fallback, key) ? fallback[key] : null;
  }

  function apply() {
    document.documentElement.lang = lang;
    document.querySelectorAll("[data-i18n]").forEach(function (node) {
      var key = node.getAttribute("data-i18n");
      if (!key) return;
      var attrs = (node.getAttribute("data-i18n-attr") || "").split(",").filter(function (a) { return a.trim(); });
      if (attrs.length) {
        attrs.forEach(function (attr) {
          attr = attr.trim();
          var text = value(key + "." + attr);
          if (text === null) text = value(key);
          if (text !== null) node.setAttribute(attr, text);
        });
        if (!node.hasAttribute("data-i18n-text")) return;
      }
      var html = value(key);
      if (html !== null && node.innerHTML !== html) node.innerHTML = html;
    });
    document.querySelectorAll("[data-lang-select]").forEach(function (select) {
      if (select.value !== lang) select.value = lang;
    });
    document.dispatchEvent(new CustomEvent("er-lang", { detail: { lang: lang } }));
  }

  function load(code) {
    lang = code;
    var url = "i18n/" + encodeURIComponent(code) + ".json";
    return fetch(url, { cache: "no-cache" })
      .then(function (response) { return response.ok ? response.json() : {}; })
      .catch(function () { return {}; })
      .then(function (data) {
        dict = data && typeof data === "object" && !Array.isArray(data) ? data : {};
        apply();
      });
  }

  function choose(code) {
    if (SUPPORTED.indexOf(code) < 0) code = DEFAULT;
    try {
      if (code === DEFAULT) window.localStorage.removeItem(STORAGE_KEY);
      else window.localStorage.setItem(STORAGE_KEY, code);
    } catch (e) { /* sem persistência: vale só para esta página */ }
    try {
      var url = new URL(window.location.href);
      if (code === DEFAULT) url.searchParams.delete("lang");
      else url.searchParams.set("lang", code);
      window.history.replaceState(null, "", url.toString());
    } catch (e) { /* navegador antigo: ignora */ }
    load(code);
  }

  window.ER_I18N = {
    t: function (key, text) {
      if (Object.prototype.hasOwnProperty.call(dict, key) && typeof dict[key] === "string") return dict[key];
      return text;
    },
    get lang() { return lang; },
    choose: choose,
    languages: SUPPORTED.slice()
  };

  document.addEventListener("change", function (event) {
    var select = event.target.closest && event.target.closest("[data-lang-select]");
    if (select) choose(normalize(select.value) || DEFAULT);
  });

  capture();
  var initial = fromUrl() || fromStorage() || fromNavigator() || DEFAULT;
  load(SUPPORTED.indexOf(initial) >= 0 ? initial : DEFAULT);
})();
