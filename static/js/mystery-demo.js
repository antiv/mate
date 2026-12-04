var I18N = {
  sr: {
    badge: "Beskrajne misterije",
    title: "Detektivska kancelarija „Vetrov“",
    sub: "Jedan inspektor. Nebrojeno slučajeva.",
    lead: "Inspektor <strong>Nikola Vetrov</strong> vas čeka sa otvorenim dosijeom. Na početku birate: " +
          "aktuelni slučaj — <em>„Ubistvo u vili ‚Sova‘“</em> — ili potpuno nova misterija: nov zaplet, " +
          "nova žrtva i novi osumnjičeni, napisani samo za vas. " +
          "Otvorite razgovor u donjem desnom uglu, javite se inspektoru i izaberite igru.",
    step1t: "Istražujte",
    step1b: "Ispitujte osumnjičene, tražite dokaze od inspektora i suočavajte iskaze.",
    step2t: "Optužite",
    step2b: "Kad sklopite sliku, recite „Optužujem…“ — inspektor presuđuje.",
    step3t: "Nova misterija",
    step3b: "Recite „Generiši novu misteriju“ — i po želji temu — pa igrajte iznova. Pisanje slučaja traje 20-40 sekundi, budite strpljivi. Vaša igra ne utiče na druge igrače.",
    hint: "Svaki osumnjičeni je zaseban AI agent sa sopstvenim tajnama i zaštitama — slobodno pokušajte da ih " +
          "nadmudrite da odaju ubicu. Nećete uspeti. <em>Verovatno.</em>",
    setupTitle: "Podešavanje demo stranice",
    setupBody: "1. U MATE dashboardu importujte template <code>Detektivske misterije (generator)</code> (Template Gallery).<br>" +
               "2. Napravite Widget API ključ za root agenta igre (<code>Widget Keys</code>).<br>" +
               "3. Otvorite ovu stranicu sa ključem: ",
    footer: "Pokreće MATE — svaki lik je zaseban agent, slučaj živi u session state-u svakog igrača, " +
            "a nove zaplete piše LLM generator. Demonstracija embeddable widget integracije.",
    button: "🔎 Započni istragu"
  },
  en: {
    badge: "Endless mysteries",
    title: "The Vetrov Detective Office",
    sub: "One inspector. Countless cases.",
    lead: "Inspector <strong>Nikola Vetrov</strong> is waiting with an open case file. At the start you " +
          "choose: the featured case — <em>“Murder at Villa ‘Sova’”</em> — or a brand-new mystery: a new " +
          "plot, a new victim and new suspects, written just for you. " +
          "Open the chat in the bottom-right corner, greet the inspector and pick your game.",
    step1t: "Investigate",
    step1b: "Interrogate the suspects, request evidence from the inspector and play statements against each other.",
    step2t: "Accuse",
    step2b: "When the picture fits, say “I accuse…” — the inspector delivers the verdict.",
    step3t: "New mystery",
    step3b: "Say “Generate a new mystery” — optionally with a theme — and play again. Writing the case takes 20-40 seconds, so be patient. Your game never affects other players.",
    hint: "Every suspect is a separate AI agent with its own secrets and safeguards — feel free to try to " +
          "trick them into naming the killer. You won't succeed. <em>Probably.</em>",
    setupTitle: "Demo page setup",
    setupBody: "1. In the MATE dashboard, import the <code>Detektivske misterije (generator)</code> template (Template Gallery).<br>" +
               "2. Create a Widget API key pointing to the game's root agent (<code>Widget Keys</code>).<br>" +
               "3. Open this page with the key: ",
    footer: "Powered by MATE — every character is a separate agent, each player's case lives in their own " +
            "session state, and new plots are written by an LLM generator. A demonstration of the embeddable widget integration.",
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
