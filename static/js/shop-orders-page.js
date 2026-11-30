/**
 * Shop Orders page — MATE Dashboard (GET /dashboard/api/shop/orders): the newest 200
 * orders of the search, partner and status chosen, new ones first, a card for each
 * partner. An order's status is changed in its row.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('ShopOrdersPage.remove', 'ShopOrdersPage.load', 'ShopOrdersPage.updateStatus');
const ShopOrdersPage = (function () {
    'use strict';

    const esc = MateTable.esc;
    const STATUSES = ['new', 'contacted', 'fulfilled', 'cancelled'];
    const BADGES = { new: 'm-badge-accent', contacted: 'm-badge-warning', fulfilled: 'm-badge-success', cancelled: '' };
    const partnerNames = {};
    let searchTimer = null;

    function el(id) { return document.getElementById(id); }

    function _loadPartners() {
        return fetch('/dashboard/api/wizard/partners').then((r) => r.json()).then((d) => {
            (d.partners || []).forEach((p) => {
                partnerNames[p.partner_key] = p.name || p.partner_key;
                el('filterPartner').add(new Option(p.name || p.partner_key, p.partner_key));
            });
        }).catch(() => {});
    }

    function load() {
        const params = new URLSearchParams();
        if (el('filterStatus').value) params.set('status', el('filterStatus').value);
        if (el('filterPartner').value) params.set('partner', el('filterPartner').value);
        if (el('searchInput').value.trim()) params.set('search', el('searchInput').value.trim());
        fetch(`/dashboard/api/shop/orders?${params}`)
            .then((r) => r.json())
            .then((d) => _render(d.orders || []))
            .catch(() => { el('ordersContainer').innerHTML = '<p class="m-tone-danger">Failed to load orders.</p>'; });
    }

    function _items(items) {
        if (!items || !items.length) return '—';
        return items.map((it) => `${esc(it.name)} × ${esc(it.quantity)}`).join(', ');
    }

    function _row(o) {
        const options = STATUSES.map((s) => `<option value="${s}"${s === o.status ? ' selected' : ''}>${s}</option>`).join('');
        return `<tr>
            <td class="m-cell-nowrap">${esc(formatDateTime(o.created_at))}</td>
            <td class="m-mono m-cell-nowrap">${esc(o.order_id)}</td>
            <td><span class="m-cell-strong">${esc(o.customer_name || '—')}</span>
                <span class="m-cell-sub"><a class="m-link" href="mailto:${esc(o.customer_email)}">${esc(o.customer_email)}</a></span></td>
            <td>${_items(o.items)}${o.note ? `<span class="m-cell-sub">${esc(o.note)}</span>` : ''}</td>
            <td class="m-cell-strong is-right">${o.total == null ? '—' : esc(`${o.total} ${o.currency || ''}`)}</td>
            <td><span class="m-badge ${BADGES[o.status] || ''}">${esc(o.status)}</span></td>
            <td><select aria-label="${esc(`Status of order ${o.order_id}`)}" data-change="ShopOrdersPage.updateStatus"
                data-args="${mateActions.attr([o.id, '$value'])}" class="m-input m-input-sm">${options}</select></td>
            <td class="is-right"><button type="button" data-click="ShopOrdersPage.remove" data-args="[${Number(o.id)}]"
                class="m-btn m-btn-ghost m-btn-icon m-btn-danger" title="Delete order" aria-label="${esc(`Delete order ${o.order_id}`)}">
                <i class="fas fa-trash" aria-hidden="true"></i></button></td>
        </tr>`;
    }

    function _render(orders) {
        const container = el('ordersContainer');
        if (!orders.length) {
            container.innerHTML = '<div class="m-card m-card-body m-hint">No orders yet.</div>';
            return;
        }
        const groups = {};
        orders.forEach((o) => { (groups[o.partner_key || '__none__'] = groups[o.partner_key || '__none__'] || []).push(o); });
        const keys = Object.keys(groups).sort((a, b) => (a === '__none__' ? 1 : b === '__none__' ? -1 : a.localeCompare(b)));
        container.innerHTML = keys.map((key) => {
            const list = groups[key];
            const label = key === '__none__' ? 'No partner' : (partnerNames[key] || key);
            const total = list.reduce((sum, o) => sum + (o.total || 0), 0);
            const currency = (list[0] && list[0].currency) || '';
            return `<section class="m-card">
                <div class="m-card-body m-row">
                    <h3 class="m-section-title"><i class="fas fa-store m-muted" aria-hidden="true"></i> ${esc(label)}
                        <span class="m-muted">${list.length} order${list.length === 1 ? '' : 's'}</span></h3>
                    <span class="m-spacer"></span>
                    <span class="m-hint">Total: <strong>${esc(Math.round(total * 100) / 100)} ${esc(currency)}</strong></span>
                </div>
                <div class="m-table-wrap"><table class="m-table" aria-label="${esc(`Orders of ${label}`)}">
                    <thead><tr><th scope="col">Created</th><th scope="col">Order #</th><th scope="col">Customer</th>
                        <th scope="col">Items</th><th scope="col" class="is-right">Total</th><th scope="col">Status</th>
                        <th scope="col"><span class="m-sr-only">Change status</span></th><th scope="col"><span class="m-sr-only">Actions</span></th></tr></thead>
                    <tbody>${list.map(_row).join('')}</tbody>
                </table></div>
            </section>`;
        }).join('');
    }

    function updateStatus(id, status) {
        fetch(`/dashboard/api/shop/orders/${id}`, {
            method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status }),
        })
            .then((r) => { if (!r.ok) throw new Error(); return r.json(); })
            .then(() => load())
            .catch(() => showNotification('Could not update status', 'error'));
    }

    async function remove(id) {
        if (!await showConfirm('Delete this order? This cannot be undone.', 'Delete order', 'Delete', 'Cancel', 'danger')) return;
        fetch(`/dashboard/api/shop/orders/${id}`, { method: 'DELETE' })
            .then((r) => r.json().then((d) => { if (!r.ok) throw new Error(d.detail || 'Failed'); return d; }))
            .then(() => load())
            .catch((e) => showNotification(`Delete failed: ${e.message}`, 'error'));
    }

    document.addEventListener('DOMContentLoaded', () => {
        el('searchInput').addEventListener('input', () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(load, 300);
        });
        _loadPartners().then(load);
    });
    return { remove, load, updateStatus };
})();

window.ShopOrdersPage = ShopOrdersPage;
