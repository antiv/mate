var I18N = {
  sr: {
    badge: "Interaktivna misterija",
    title: "Ubistvo u vili „Sova“",
    sub: "Fruška gora, subota, 23:15 — pronađeno telo",
    lead: "Industrijalac <strong>Petar Kovač</strong> pronađen je mrtav u svojoj biblioteci. " +
          "Prvi nalaz kaže: srčani udar. Inspektor Vetrov sumnja na trovanje. " +
          "Četvoro ukućana ima šta da krije — a samo jedno od njih je ubica. " +
          "Vi vodite ispitivanja. Otvorite razgovor u donjem desnom uglu i recite inspektoru da ste spremni.",
    butler: "batler", wife: "supruga žrtve", partner: "poslovni partner", doctor: "porodična lekarka",
    hint: "Ispitujte osumnjičene, tražite od inspektora <em>uviđaj</em>, <em>toksikologiju</em> i " +
          "<em>pretres radnog stola</em>, suočavajte iskaze. Kad ste sigurni, recite: <em>„Optužujem…“</em><br>" +
          "Svaki osumnjičeni je zaseban AI agent sa sopstvenim tajnama i zaštitama — slobodno pokušajte da ih " +
          "nadmudrite da odaju ubicu. Nećete uspeti. Verovatno.",
    setupTitle: "Podešavanje demo stranice",
    setupBody: "1. U MATE dashboardu importujte template <code>Ubistvo u vili</code> (Template Gallery; za englesku igru <code>Murder at the Villa</code>).<br>" +
               "2. Napravite Widget API ključ za root agenta igre (<code>Widget Keys</code>).<br>" +
               "3. Otvorite ovu stranicu sa ključem: ",
    footer: "Pokreće MATE — svaki lik je zaseban agent (različit LLM), tajne su memory blocks, " +
            "a priznanja sprečavaju guardrails. Demonstracija embeddable widget integracije.",
    button: "🔎 Započni istragu"
  },
  en: {
    badge: "An interactive mystery",
    title: "Murder at Villa “Sova”",
    sub: "Fruška Gora, Saturday, 11:15 PM — a body is found",
    lead: "Industrialist <strong>Petar Kovač</strong> has been found dead in his library. " +
          "The initial report says: heart attack. Inspector Vetrov suspects poisoning. " +
          "Four residents each have something to hide — and only one of them is the murderer. " +
          "You lead the interrogations. Open the chat in the bottom-right corner and tell the inspector you are ready.",
    butler: "the butler", wife: "the victim's wife", partner: "business partner", doctor: "family physician",
    hint: "Interrogate the suspects, ask the inspector for the <em>crime scene</em>, the <em>toxicology report</em> and " +
          "the <em>desk search</em>, and play their statements against each other. When you are sure, say: <em>“I accuse…”</em><br>" +
          "Every suspect is a separate AI agent with its own secrets and safeguards — feel free to try to " +
          "trick them into naming the killer. You won't succeed. Probably.",
    setupTitle: "Demo page setup",
    setupBody: "1. In the MATE dashboard, import the <code>Murder at the Villa</code> template (Template Gallery; for the Serbian game use <code>Ubistvo u vili</code>).<br>" +
               "2. Create a Widget API key pointing to the game's root agent (<code>Widget Keys</code>).<br>" +
               "3. Open this page with the key: ",
    footer: "Powered by MATE — every character is a separate agent (different LLM), the secrets are memory blocks, " +
            "and confessions are stopped by guardrails. A demonstration of the embeddable widget integration.",
    button: "🔎 Start the investigation"
  }
};

var params = new URLSearchParams(window.location.search);
var lang = params.get("lang") === "en" ? "en" : "sr";
var t = I18N[lang];

document.documentElement.lang = lang;
document.title = t.title + " — MATE demo";
document.querySelectorAll("[data-i18n]").forEach(function (el) { el.textContent = t[el.getAttribute("data-i18n")]; });
document.querySelectorAll("[data-i18n-html]").forEach(function (el) { el.innerHTML = t[el.getAttribute("data-i18n-html")]; });

function langUrl(l) {
  var p = new URLSearchParams(window.location.search);
  p.set("lang", l);
  return window.location.pathname + "?" + p.toString();
}
var sr = document.getElementById("langSr"), en = document.getElementById("langEn");
sr.href = langUrl("sr"); en.href = langUrl("en");
(lang === "en" ? en : sr).classList.add("active");

var key = params.get("key");
if (key) {
  var s = document.createElement("script");
  s.src = window.location.origin + "/widget/mate-widget.js";
  s.setAttribute("data-key", key);
  s.setAttribute("data-server", window.location.origin);
  s.setAttribute("data-theme", "dark");
  s.setAttribute("data-button-color", "#c9a227");
  s.setAttribute("data-button-text", t.button);
  document.body.appendChild(s);
} else {
  document.getElementById("setup").style.display = "block";
  document.getElementById("exampleUrl").textContent =
    window.location.origin + window.location.pathname + "?key=wk_..." + (lang === "en" ? "&lang=en" : "");
}
