/**
 * Guardrail Logs page — MATE Dashboard. The API pages the log
 * (GET /dashboard/api/guardrail-logs): the table sends its search and sort, and the
 * phase and action chosen in its toolbar.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('GuardrailLogsPage.reload');
const GuardrailLogsPage = (function () {
    'use strict';

    const API = '/dashboard/api/guardrail-logs';
    const esc = MateTable.esc;
    const ACTION_BADGES = { block: 'm-badge-danger', redact: 'm-badge-accent', warn: 'm-badge-warning', log: '' };
    let table = null;

    function init() {
        table = new MateTable(document.getElementById('guardrailTable'), {
            noun: ['trigger', 'triggers'],
            label: 'Guardrail triggers',
            empty: 'No guardrail has triggered yet.',
            pageSize: 50,
            search: { placeholder: 'Search agent, user, guardrail, match' },
            filters: document.getElementById('guardrailFilters'),
            sort: { key: 'timestamp', dir: 'desc' },
            fetch: _fetch,
            filtered: () => Boolean(document.getElementById('filterPhase').value
                                    || document.getElementById('filterAction').value),
            columns: [
                { key: 'timestamp', label: 'Time', className: 'm-mono m-cell-nowrap', render: (r) => esc(formatDateTime(r.timestamp)) },
                { key: 'agent_name', label: 'Agent', render: _agent },
                { key: 'user_id', label: 'User', render: (r) => _clipped(r.user_id) },
                { key: 'guardrail_type', label: 'Type' },
                { key: 'phase', label: 'Phase' },
                { key: 'action_taken', label: 'Action', render: _action },
                { key: 'matched_content', label: 'Matched', sortable: false, render: (r) => _clipped(r.matched_content) },
                { key: 'details', label: 'Details', sortable: false, render: (r) => _clipped(r.details) },
            ],
        });
    }

    async function _fetch({ offset, limit, q, sort, dir }) {
        const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
        const phase = document.getElementById('filterPhase').value;
        const action = document.getElementById('filterAction').value;
        if (phase) params.set('phase', phase);
        if (action) params.set('action_taken', action);
        if (q) params.set('q', q);
        if (sort) {
            params.set('sort', sort);
            params.set('dir', dir);
        }
        const data = await apiCall(`${API}?${mateScope.params(params)}`);
        if (data.error) throw new Error(data.error);
        return { rows: data.logs || [], total: data.total || 0 };
    }

    // What a guardrail matched is someone's input; every field is escaped
    function _agent(r) {
        const scope = mateScope.label(r);
        return `<span class="m-cell-strong">${esc(r.agent_name || '—')}</span>`
            + (scope ? `<span class="m-cell-sub">${esc(scope)}</span>` : '');
    }

    function _action(r) {
        const action = r.action_taken || '—';
        return `<span class="m-badge ${ACTION_BADGES[action] || ''}">${esc(action)}</span>`;
    }

    function _clipped(text) {
        if (text === null || text === undefined || text === '') return '—';
        return `<span class="m-cell-clip" title="${esc(text)}">${esc(text)}</span>`;
    }

    function reload() {
        table.reload({ firstPage: true });
    }

    document.addEventListener('DOMContentLoaded', init);
    return { reload };
})();

window.GuardrailLogsPage = GuardrailLogsPage;
