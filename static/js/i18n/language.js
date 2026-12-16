(() => {
  const rows = window.FOODB_TRANSLATIONS || {};
  const languages = ["en", "kn", "hi", "te"];
  const localeTags = { en: "en-IN", kn: "kn-IN", hi: "hi-IN", te: "te-IN" };
  const languageIndexes = Object.fromEntries(languages.map((language, index) => [language, index]));
  const phraseKeys = new Map();
  const longPhrases = [];

  Object.entries(rows).forEach(([key, values]) => {
    values.forEach(value => phraseKeys.set(value.trim().toLocaleLowerCase(), key));
    if (values[0].length >= 45) longPhrases.push([values[0], key]);
  });
  longPhrases.sort((left, right) => right[0].length - left[0].length);

  let language = languages.includes(localStorage.getItem("foodbridge-language"))
    ? localStorage.getItem("foodbridge-language")
    : "en";
  const sourceText = new WeakMap();
  const appliedText = new WeakMap();
  const sourceAttributes = new WeakMap();
  const appliedAttributes = new WeakMap();

  function resolveKey(keyOrPhrase) {
    if (Object.prototype.hasOwnProperty.call(rows, keyOrPhrase)) return keyOrPhrase;
    return phraseKeys.get(String(keyOrPhrase).trim().toLocaleLowerCase());
  }

  function t(keyOrPhrase, values = {}) {
    const key = resolveKey(keyOrPhrase);
    if (!key) return String(keyOrPhrase);
    const template = rows[key][languageIndexes[language]] || rows[key][0];
    return template.replace(/\{(\w+)\}/g, (_match, name) => String(values[name] ?? `{${name}}`));
  }

  function translateText(value) {
    const exact = t(value);
    if (exact !== String(value)) return exact;
    const distance = String(value).match(/^About ([\d,.]+) km away$/i);
    if (distance) return t("match.reason_distance_dynamic", { distance: distance[1] });
    if (language === "en") return String(value);
    return longPhrases.reduce((result, [phrase, key]) => result.replaceAll(phrase, t(key)), String(value));
  }

  function translatedNodeValue(node) {
    const current = node.nodeValue;
    const previousTranslation = appliedText.get(node);
    let source = sourceText.get(node);
    if (source === undefined || (previousTranslation !== undefined && current !== previousTranslation)) {
      source = current;
      sourceText.set(node, source);
    }
    const translated = translateText(source);
    appliedText.set(node, translated);
    if (current !== translated) node.nodeValue = translated;
  }

  function translatedAttribute(element, attribute) {
    const value = element.getAttribute(attribute);
    if (value === null) return;
    let sources = sourceAttributes.get(element);
    let applied = appliedAttributes.get(element);
    if (!sources) {
      sources = new Map();
      applied = new Map();
      sourceAttributes.set(element, sources);
      appliedAttributes.set(element, applied);
    }
    if (!sources.has(attribute) || (applied.has(attribute) && value !== applied.get(attribute))) {
      sources.set(attribute, value);
    }
    const translated = translateText(sources.get(attribute));
    applied.set(attribute, translated);
    if (value !== translated) element.setAttribute(attribute, translated);
  }

  function skipped(node) {
    const parent = node.parentElement;
    return !parent || Boolean(parent.closest("script,style,[data-no-translate]"));
  }

  function translateSubtree(root) {
    if (root.nodeType === Node.TEXT_NODE) {
      if (!skipped(root)) translatedNodeValue(root);
      return;
    }
    if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_NODE) return;
    if (root.nodeType === Node.ELEMENT_NODE && root.closest("[data-no-translate]")) return;
    if (root.nodeType === Node.ELEMENT_NODE) {
      ["aria-label", "placeholder", "title", "alt"].forEach(attribute => translatedAttribute(root, attribute));
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let textNode;
    while ((textNode = walker.nextNode())) {
      if (!skipped(textNode)) translatedNodeValue(textNode);
    }
    if (root.querySelectorAll) {
      root.querySelectorAll("[aria-label],[placeholder],[title],[alt]").forEach(element => {
        if (!element.closest("[data-no-translate]")) {
          ["aria-label", "placeholder", "title", "alt"].forEach(attribute => translatedAttribute(element, attribute));
        }
      });
    }
  }

  function setLanguage(nextLanguage) {
    if (!languages.includes(nextLanguage)) return;
    language = nextLanguage;
    localStorage.setItem("foodbridge-language", language);
    document.documentElement.lang = language;
    document.body.dataset.language = language;
    const selector = document.querySelector("#language-select");
    if (selector) selector.value = language;
    translateSubtree(document.documentElement);
    window.dispatchEvent(new CustomEvent("foodbridge:languagechange", { detail: { language } }));
  }

  window.t = t;
  window.translateFoodbridgeText = translateText;
  window.getFoodbridgeLanguage = () => language;
  window.setFoodbridgeLanguage = setLanguage;

  const selector = document.querySelector("#language-select");
  if (selector) {
    selector.value = language;
    selector.addEventListener("change", () => setLanguage(selector.value));
  }
  setLanguage(language);
  const observer = new MutationObserver(records => {
    records.forEach(record => {
      if (record.type === "characterData") {
        if (!skipped(record.target)) translatedNodeValue(record.target);
      } else {
        record.addedNodes.forEach(node => translateSubtree(node));
        if (record.type === "attributes") translateSubtree(record.target);
      }
    });
  });
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["aria-label", "placeholder", "title", "alt"],
    characterData: true,
    childList: true,
    subtree: true
  });

  document.addEventListener("invalid", event => {
    const field = event.target;
    if (!(field instanceof HTMLInputElement || field instanceof HTMLSelectElement || field instanceof HTMLTextAreaElement)) return;
    const validity = field.validity;
    const key = validity.valueMissing ? "validation.required"
      : validity.typeMismatch ? "validation.invalid_email"
        : validity.tooShort ? "validation.password_length"
          : validity.rangeUnderflow ? "validation.minimum_value" : null;
    if (key) field.setCustomValidity(t(key));
  }, true);
  document.addEventListener("input", event => {
    if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) {
      event.target.setCustomValidity("");
    }
  }, true);
})();
