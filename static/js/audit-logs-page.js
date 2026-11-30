/**
 * Audit Logs page — MATE Dashboard. The API pages the log (GET /dashboard/api/audit-logs):
 * the table sends its search and sort, and the dates in its toolbar. The export links
 * carry the same search and dates.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('AuditLogsPage.reload', 'AuditLogsPage.runRetention');
const AuditLogsPage = (function () {
    'use strict';

    const API = '/dashboard/api/audit-logs';
    const esc = MateTable.esc;
    let table = null;
    let query = '';

    function init() {
        table = new MateTable(document.getElementById('auditTable'), {
            noun: ['entry', 'entries'],
            label: 'Audit log',
            empty: 'No audit log entries yet.',
            pageSize: 50,
            search: { placeholder: 'Search actor, action, resource, details' },
            filters: document.getElementById('auditFilters'),
            sort: { key: 'timestamp', dir: 'desc' },
            fetch: _fetch,
            filtered: () => Boolean(document.getElementById('filterDateFrom').value
                                    || document.getElementById('filterDateTo').value),
            columns: [
                { key: 'timestamp', label: 'Time', className: 'm-mono m-cell-nowrap', render: (r) => esc(formatDateTime(r.timestamp)) },
                { key: 'actor', label: 'Actor', render: _actor },
                { key: 'action', label: 'Action', className: 'm-cell-strong' },
                { key: 'resource_type', label: 'Resource' },
                { key: 'resource_id', label: 'ID', render: (r) => _clipped(r.resource_id) },
                { key: 'ip_address', label: 'IP', className: 'm-mono' },
                { key: 'details', label: 'Details', sortable: false, render: (r) => _clipped(_details(r.details)) },
            ],
        });
        _updateExportLinks();
        if (document.getElementById('retentionInfo')) _loadRetention();
    }

    /** The dates and the search, as the list and the export take them. */
    function _params() {
        const params = new URLSearchParams();
        const from = document.getElementById('filterDateFrom').value;
        const to = document.getElementById('filterDateTo').value;
        if (from) params.set('date_from', `${from}T00:00:00`);
        if (to) params.set('date_to', `${to}T23:59:59`);
        if (query) params.set('q', query);
        return params;
    }

    async function _fetch({ offset, limit, q, sort, dir }) {
        query = q || '';
        _updateExportLinks();
        const params = _params();
        params.set('offset', String(offset));
        params.set('limit', String(limit));
        if (sort) {
            params.set('sort', sort);
            params.set('dir', dir);
        }
        const data = await apiCall(`${API}?${mateScope.params(params)}`);
        if (data.error) throw new Error(data.error);
        return { rows: data.logs || [], total: data.total || 0 };
    }

    function _updateExportLinks() {
        ['csv', 'json'].forEach((format) => {
            const params = _params();
            params.set('format', format);
            document.getElementById(`export${format === 'csv' ? 'Csv' : 'Json'}Link`).href =
                `${API}/export?${mateScope.params(params)}`;
        });
    }

    // Every field is someone's input: actor names, resource ids, and the IP, which can
    // come from X-Forwarded-For. Each is escaped.
    function _actor(r) {
        const scope = mateScope.label(r);
        return `${esc(r.actor || '—')}${scope ? `<span class="m-cell-sub">${esc(scope)}</span>` : ''}`;
    }

    function _details(details) {
        if (details === null || details === undefined || details === '') return '';
        return typeof details === 'object' ? JSON.stringify(details) : String(details);
    }

    function _clipped(text) {
        if (text === null || text === undefined || text === '') return '—';
        return `<span class="m-cell-clip" title="${esc(text)}">${esc(text)}</span>`;
    }

    async function _loadRetention() {
        const info = document.getElementById('retentionInfo');
        try {
            const r = await apiCall(`${API}/retention-config`);
            const days = r.retention_days || 0;
            info.textContent = days === 0 ? 'Keep forever (set AUDIT_RETENTION_DAYS to auto-delete)'
                : `${days} days (auto-delete older)`;
        } catch (e) {
            info.textContent = 'Unable to load';
        }
    }

    function reload() {
        _updateExportLinks();
        table.reload({ firstPage: true });
    }

    async function runRetention() {
        try {
            const r = await apiCall(`${API}/retention`, 'POST');
            if (r.error) {
                showNotification(r.error, 'error');
                return;
            }
            showNotification(`Retention run: deleted ${r.deleted_count || 0} row(s).`);
            reload();
            _loadRetention();
        } catch (e) {
            showNotification(`Failed to run retention: ${e.message || 'Unknown error'}`, 'error');
        }
    }

    document.addEventListener('DOMContentLoaded', init);
    return { reload, runRetention };
})();

window.AuditLogsPage = AuditLogsPage;
