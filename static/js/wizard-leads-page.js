/**
 * Wizard Leads page — MATE Dashboard (GET /dashboard/api/wizard/leads): the newest 200
 * leads of the partner and status chosen, new ones first; the table searches, sorts
 * and pages them. A lead's status is changed in its row; an archived one can be deleted,
 * and a live trial converted into a permanent agent.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('WizardLeadsPage.convert', 'WizardLeadsPage.remove', 'WizardLeadsPage.load',
                  'WizardLeadsPage.updateStatus', 'WizardLeadsPage.viewRequest');
const WizardLeadsPage = (function () {
    'use strict';

    const esc = MateTable.esc;
    const STATUSES = ['new', 'contacted', 'converted', 'archived'];
    let leads = [];
    let table = null;

    function el(id) { return document.getElementById(id); }

    function init() {
        table = new MateTable(el('leadsTable'), {
            noun: ['lead', 'leads'],
            label: 'Wizard leads',
            empty: 'No leads yet.',
            search: { placeholder: 'Search name, email, company' },
            filters: el('leadFilters'),
            filtered: () => Boolean(el('filterPartner').value || el('filterStatus').value),
            columns: [
                { key: 'created_at', label: 'Created', searchable: false, className: 'm-cell-nowrap',
                  render: (l) => esc(formatDateTime(l.created_at)) },
                { key: 'name', label: 'Contact', render: _contact,
                  search: (l) => [l.name, l.email, l.phone].filter(Boolean).join(' ') },
                { key: 'company', label: 'Company', render: (l) => esc(l.company || '—') },
                { key: 'partner_key', label: 'Partner', render: (l) => esc(l.partner_key || '—') },
                { key: 'tier', label: 'Tier / Template', render: _tier, search: (l) => `${l.tier || ''} ${l.trial_agent_name || ''}` },
                { key: 'estimated_price', label: 'Estimate', searchable: false, render: (l) => esc(l.estimated_price || '—') },
                { label: 'Trial', render: _trial },
                { key: 'status', label: 'Status', searchable: false, render: _status },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        _loadPartners();
        load();
    }

    function _loadPartners() {
        fetch('/dashboard/api/wizard/partners').then((r) => r.json()).then((d) => {
            (d.partners || []).forEach((p) => el('filterPartner').add(new Option(p.name || p.partner_key, p.partner_key)));
        }).catch(() => {});
    }

    async function load() {
        const params = new URLSearchParams();
        if (el('filterStatus').value) params.set('status', el('filterStatus').value);
        if (el('filterPartner').value) params.set('partner', el('filterPartner').value);
        try {
            const resp = await fetch(`/dashboard/api/wizard/leads?${params}`);
            if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
            leads = (await resp.json()).leads || [];
            table.setRows(leads);
        } catch (e) {
            table.setError(e.message);
        }
    }

    function _contact(l) {
        const hasRequest = !!(l.message || (l.requirements && l.requirements.capabilities && l.requirements.capabilities.length));
        return `<span class="m-cell-strong">${esc(l.name || '—')}</span>`
            + `<span class="m-cell-sub"><a class="m-link" href="mailto:${esc(l.email)}">${esc(l.email)}</a></span>`
            + (l.phone ? `<span class="m-cell-sub">${esc(l.phone)}</span>` : '')
            + (hasRequest ? `<button type="button" class="m-link" data-click="WizardLeadsPage.viewRequest" data-args="[${Number(l.id)}]">
                <i class="fas fa-clipboard-list" aria-hidden="true"></i> view request</button>` : '');
    }

    function _tier(l) {
        return esc(l.tier || '—') + (l.trial_agent_name ? `<span class="m-cell-sub m-mono">${esc(l.trial_agent_name)}</span>` : '');
    }

    function _trial(l) {
        const parts = [];
        if (l.trial_alive) {
            parts.push(`<a class="m-link" target="_blank" rel="noopener" href="/widget/chat?key=${encodeURIComponent(l.trial_widget_key)}">Open chat</a>`);
        } else if (l.trial_widget_key) {
            parts.push('<span class="m-muted" title="Trial expired and was cleaned up">expired</span>');
        }
        if (l.has_snapshot) {
            parts.push(`<a class="m-link" href="/dashboard/api/wizard/leads/${Number(l.id)}/snapshot"><i class="fas fa-download" aria-hidden="true"></i> JSON</a>`);
        }
        if (l.trial_alive && l.status !== 'converted') {
            parts.push(`<button type="button" class="m-link" data-click="WizardLeadsPage.convert" data-args="${mateActions.attr([l.id, l.company || ''])}">
                <i class="fas fa-circle-check" aria-hidden="true"></i> Convert</button>`);
        }
        return parts.length ? parts.join(' · ') : '—';
    }

    function _status(l) {
        const options = STATUSES.map((s) => `<option value="${s}"${s === l.status ? ' selected' : ''}>${s}</option>`).join('');
        return `<select aria-label="${esc(`Status of the lead from ${l.name || l.email || `#${l.id}`}`)}" data-change="WizardLeadsPage.updateStatus"
                data-args="${mateActions.attr([l.id, '$value'])}" class="m-input m-input-sm">${options}</select>`;
    }

    function _actions(l) {
        if (l.status !== 'archived') return '';
        return `<button type="button" data-click="WizardLeadsPage.remove" data-args="[${Number(l.id)}]" class="m-btn m-btn-ghost m-btn-icon m-btn-danger"
            title="Delete lead" aria-label="Delete the lead from ${esc(l.name || l.email || `#${l.id}`)}"><i class="fas fa-trash" aria-hidden="true"></i></button>`;
    }

    function viewRequest(id) {
        const l = leads.find((x) => x.id === id);
        if (!l) return;
        const caps = (l.requirements && l.requirements.capabilities) || [];
        let text = '';
        if (caps.length) text += `Interested in:\n- ${caps.join('\n- ')}\n\n`;
        if (l.message) text += `Message:\n${l.message}`;
        showConfirm(text || '(no details)', 'Request', 'Close', null, 'info');
    }

    function convert(id, company) {
        const name = prompt('Convert this trial into a permanent agent.\nProject name:', company || '');
        if (name === null) return;
        fetch(`/dashboard/api/wizard/leads/${id}/convert`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_name: name }),
        })
            .then((r) => r.json().then((d) => { if (!r.ok) throw new Error(d.detail || 'Failed'); return d; }))
            .then((d) => {
                showConfirm(`Converted to project "${d.project_name}".\nThe agent is now permanent and the widget keeps working.\nWidget key: ${d.widget_api_key || '—'}`,
                            'Lead converted', 'OK', null, 'info');
                load();
            })
            .catch((e) => showNotification(`Convert failed: ${e.message}`, 'error'));
    }

    function updateStatus(id, status) {
        fetch(`/dashboard/api/wizard/leads/${id}`, {
            method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status }),
        })
            .then((r) => { if (!r.ok) throw new Error(); return r.json(); })
            .then(() => load())  // the order changes, and archiving frees the trial
            .catch(() => showNotification('Could not update status', 'error'));
    }

    async function remove(id) {
        if (!await showConfirm('Delete this archived lead?\nThis will also permanently delete any remaining trial agent, project, and memory blocks.',
                               'Delete lead', 'Delete', 'Cancel', 'danger')) return;
        fetch(`/dashboard/api/wizard/leads/${id}`, { method: 'DELETE' })
            .then((r) => r.json().then((d) => { if (!r.ok) throw new Error(d.detail || 'Failed'); return d; }))
            .then(() => load())
            .catch((e) => showNotification(`Delete failed: ${e.message}`, 'error'));
    }

    document.addEventListener('DOMContentLoaded', init);
    return { convert, remove, load, updateStatus, viewRequest };
})();

window.WizardLeadsPage = WizardLeadsPage;
