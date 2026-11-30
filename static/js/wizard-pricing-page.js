/**
 * Wizard Pricing page — MATE Dashboard: the wizard's display-only price estimates, the
 * global default's or a partner site's, and a partner's settings (name, contact,
 * language, allowed origins) with its embed snippet.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('WizardPricingPage.addCurrency', 'WizardPricingPage.deletePartner', 'WizardPricingPage.newPartner',
                  'WizardPricingPage.onScopeChange', 'WizardPricingPage.savePartnerMeta', 'WizardPricingPage.savePricing');
const WizardPricingPage = (function () {
'use strict';

let STATE = { default_currency: "", currencies: [], prices: {}, show_from: {}, tiers: [] };
let PARTNERS = [];
let SCOPE = "";  // "" = global, else partner_key

const esc = MateTable.esc;

function loadPartners(thenSelect) {
    fetch("/dashboard/api/wizard/partners").then(r => r.json()).then(d => {
        PARTNERS = d.partners || [];
        const sel = document.getElementById("scopeSelect");
        let html = '<option value="">Global default</option>';
        PARTNERS.forEach(p => { html += '<option value="' + esc(p.partner_key) + '">' + esc(p.name || p.partner_key) + ' (' + esc(p.partner_key) + ')</option>'; });
        sel.innerHTML = html;
        if (thenSelect !== undefined) sel.value = thenSelect;
        SCOPE = sel.value;
        renderPartnerSettings();
        loadPricing();
    });
}

function partnerByKey(k) { return PARTNERS.filter(p => p.partner_key === k)[0] || null; }

function renderPartnerSettings() {
    const box = document.getElementById("partnerSettings");
    const delBtn = document.getElementById("deletePartnerBtn");
    box.hidden = !SCOPE;
    delBtn.hidden = !SCOPE;
    if (!SCOPE) return;
    const p = partnerByKey(SCOPE) || {};
    document.getElementById("pName").value = p.name || "";
    document.getElementById("pContact").value = p.contact_email || "";
    document.getElementById("pLang").value = p.default_lang || "";
    document.getElementById("pActive").checked = p.is_active !== false;
    document.getElementById("pOrigins").value = (p.allowed_origins || []).join("\n");
    const origin = window.location.origin;
    document.getElementById("embedSnippet").textContent =
        '<script src="' + origin + '/wizard/mate-wizard.js" data-server="' + origin + '" data-target="mate-wizard" data-partner="' + (p.partner_key || SCOPE) + '"></' + 'script>';
}

function onScopeChange() {
    SCOPE = document.getElementById("scopeSelect").value;
    renderPartnerSettings();
    loadPricing();
}

function newPartner() {
    const key = prompt("New partner key (letters, digits, - or _):", "");
    if (!key) return;
    fetch("/dashboard/api/wizard/partners", { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify({ partner_key: key, name: key }) })
        .then(r => r.json().then(d => { if (!r.ok) throw new Error(d.detail || "Failed"); return d; }))
        .then(() => loadPartners(key))
        .catch(e => showMsg(e.message, true));
}

function savePartnerMeta() {
    if (!SCOPE) return;
    const origins = document.getElementById("pOrigins").value.split("\n").map(s => s.trim()).filter(Boolean);
    fetch("/dashboard/api/wizard/partners", { method: "POST", headers: {"Content-Type":"application/json"},
        body: JSON.stringify({ partner_key: SCOPE, name: document.getElementById("pName").value, contact_email: document.getElementById("pContact").value, default_lang: document.getElementById("pLang").value, is_active: document.getElementById("pActive").checked, allowed_origins: origins }) })
        .then(r => r.json().then(d => { if (!r.ok) throw new Error(d.detail || "Failed"); return d; }))
        .then(() => { loadPartners(SCOPE); showMsg("Partner settings saved.", false); })
        .catch(e => showMsg(e.message, true));
}

async function deletePartner() {
    if (!SCOPE || !await showConfirm("Delete partner '" + SCOPE + "'? Its prices are removed (leads are kept).", "Delete partner", "Delete", "Cancel", "danger")) return;
    fetch("/dashboard/api/wizard/partners/" + encodeURIComponent(SCOPE), { method: "DELETE" })
        .then(r => r.json()).then(() => loadPartners("")).catch(e => showMsg(String(e), true));
}

function loadPricing() {
    const url = "/dashboard/api/wizard/pricing" + (SCOPE ? "?partner=" + encodeURIComponent(SCOPE) : "");
    fetch(url).then(r => r.json()).then(d => { STATE = d; render(); }).catch(() => showMsg("Failed to load pricing.", true));
}

function render() {
    const sel = document.getElementById("defaultCurrency");
    sel.innerHTML = STATE.currencies.map(c => '<option value="' + esc(c) + '"' + (c === STATE.default_currency ? " selected" : "") + '>' + esc(c) + '</option>').join("");
    document.getElementById("pricingHead").innerHTML = '<th scope="col">Tier</th>' +
        '<th scope="col" class="is-center">Show "from" / "od"</th>' +
        STATE.currencies.map(c => '<th scope="col">' + esc(c) + '</th>').join("");
    document.getElementById("pricingBody").innerHTML = STATE.tiers.filter(t => t.priced).map(function (t) {
        const isFromChecked = (STATE.show_from && STATE.show_from[t.id]) ? "checked" : "";
        const fromCell = '<td class="is-center"><input type="checkbox" aria-label="' + esc('Show "from" for ' + t.label) + '" data-from-tier="' + esc(t.id) + '" ' + isFromChecked + '></td>';
        const cells = STATE.currencies.map(function (c) {
            const val = (STATE.prices[t.id] && STATE.prices[t.id][c]) || "";
            return '<td><input type="text" aria-label="' + esc(t.label + ' price in ' + c) + '" data-tier="' + esc(t.id) + '" data-cur="' + esc(c) + '" value="' + esc(val) + '" class="m-input m-input-sm m-input-price"></td>';
        }).join("");
        return '<tr><td class="m-cell-strong">' + esc(t.label) + ' <span class="m-muted">(' + esc(t.id) + ')</span></td>' + fromCell + cells + '</tr>';
    }).join("");
}

function collect() {
    const prices = {};
    document.querySelectorAll("#pricingBody input[data-tier]").forEach(function (inp) {
        const v = inp.value.trim(); if (!v) return;
        const tier = inp.getAttribute("data-tier"), cur = inp.getAttribute("data-cur");
        prices[tier] = prices[tier] || {}; prices[tier][cur] = v;
    });
    return prices;
}

function collectShowFrom() {
    const show_from = {};
    document.querySelectorAll("#pricingBody input[data-from-tier]").forEach(function (cb) {
        const tier = cb.getAttribute("data-from-tier");
        show_from[tier] = cb.checked;
    });
    return show_from;
}

function addCurrency() {
    const input = document.getElementById("newCurrency");
    const code = (input.value || "").trim().toUpperCase();
    if (code && STATE.currencies.indexOf(code) === -1) {
        STATE.prices = collect();
        STATE.show_from = collectShowFrom();
        STATE.currencies.push(code);
        render();
    }
    input.value = "";
}

function savePricing() {
    fetch("/dashboard/api/wizard/pricing", { method: "PUT", headers: {"Content-Type":"application/json"},
        body: JSON.stringify({ partner: SCOPE || null, default_currency: document.getElementById("defaultCurrency").value, prices: collect(), show_from: collectShowFrom() }) })
        .then(r => { if (!r.ok) throw new Error(); return r.json(); })
        .then(d => { STATE = { default_currency: d.default_currency, currencies: d.currencies, prices: d.prices, show_from: d.show_from, tiers: d.tiers }; render(); showMsg("Prices saved" + (SCOPE ? " for " + SCOPE : "") + ".", false); })
        .catch(() => showMsg("Save failed.", true));
}

function showMsg(text, isErr) {
    const el = document.getElementById("saveMsg");
    el.textContent = text;
    el.className = isErr ? "m-tone-danger" : "m-tone-success";
    el.hidden = false;
    setTimeout(() => { el.hidden = true; }, 3500);
}

document.addEventListener("DOMContentLoaded", () => loadPartners());

return { addCurrency, deletePartner, newPartner, onScopeChange, savePartnerMeta, savePricing };
})();

window.WizardPricingPage = WizardPricingPage;
