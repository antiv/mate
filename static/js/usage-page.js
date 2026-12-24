/**
 * Usage page — MATE Dashboard. Analytics: the figures come with the page (#usageData),
 * drawn as charts in the theme's colours and a table of the agents. Raw Data: the API
 * pages the token usage logs of the period (GET /dashboard/api/usage/logs), newest first,
 * and Export CSV downloads them (GET /dashboard/api/usage/logs/export).
 * The period and the page size are remembered in the browser.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('UsagePage.closeDetails', 'UsagePage.refresh', 'UsagePage.showLog', 'UsagePage.updateOrigin',
                  'UsagePage.updatePageSize', 'UsagePage.updateTimeRange');
const UsagePage = (function () {
    'use strict';

    const esc = MateTable.esc;
    const STATUS_BADGES = { SUCCESS: 'm-badge-success', ERROR: 'm-badge-danger' };
    let data = { view: 'analytics', stats: null };
    let logsTable = null;
    const logs = new Map();   // id -> the log, of the page shown

    function el(id) { return document.getElementById(id); }

    function _store(key, value) {
        try { localStorage.setItem(key, value); } catch (e) { /* storage blocked */ }
    }

    function _stored(key) {
        try { return localStorage.getItem(key); } catch (e) { return null; }
    }

    function formatUsd(value) {
        const num = Number(value);
        if (num >= 1 || num === 0) return `$${num.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
        return `$${num.toFixed(4)}`;
    }

    function init() {
        try {
            data = JSON.parse(el('usageData').textContent) || data;
        } catch (e) { /* the page shows what the server wrote */ }
        if (data.view === 'analytics') {
            _charts(data.stats || {});
            _agentTable(data.stats || {});
        } else {
            _logsTable();
        }
    }

    // ── Analytics ────────────────────────────────────────────

    function _charts(stats) {
        const colors = getChartColors();
        const scale = { ticks: { color: colors.text }, grid: { color: colors.grid } };
        const legend = { labels: { color: colors.text } };
        const fill = (hex) => `${hex}22`;
        const daily = stats.daily_usage || [];
        new Chart(el('dailyUsageChart'), {
            type: 'line',
            data: {
                labels: daily.map((d) => new Date(d.date).toLocaleDateString()),
                datasets: [
                    { label: 'Requests', data: daily.map((d) => d.requests), borderColor: colors.primary,
                      backgroundColor: fill(colors.primary), tension: 0.4, fill: true },
                    { label: 'Tokens', data: daily.map((d) => d.tokens || 0), borderColor: colors.secondary,
                      backgroundColor: fill(colors.secondary), tension: 0.4, fill: true, yAxisID: 'y1' },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                // Tokens outrun requests by three orders of magnitude: each series gets
                // its own axis, so the requests don't flatten onto zero
                scales: {
                    x: scale,
                    y: { ...scale, beginAtZero: true, position: 'left', title: { display: true, text: 'Requests', color: colors.text } },
                    y1: { ...scale, beginAtZero: true, position: 'right', title: { display: true, text: 'Tokens', color: colors.text },
                          grid: { drawOnChartArea: false } },
                },
                plugins: { legend: { ...legend, position: 'top' } },
            },
        });
        new Chart(el('tokenDistributionChart'), {
            type: 'doughnut',
            data: {
                labels: ['Prompt Tokens', 'Response Tokens'],
                datasets: [{ data: [stats.total_prompt_tokens || 0, stats.total_response_tokens || 0],
                             backgroundColor: [colors.primary, colors.secondary], borderWidth: 2, borderColor: colors.background }],
            },
            options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { ...legend, position: 'bottom' } } },
        });
        const agents = stats.top_agents || [];
        new Chart(el('topAgentsChart'), {
            type: 'bar',
            data: { labels: agents.map((a) => a.agent || 'Unknown'),
                    datasets: [{ label: 'Requests', data: agents.map((a) => a.requests), backgroundColor: colors.primary }] },
            options: { responsive: true, maintainAspectRatio: false, scales: { x: scale, y: { ...scale, beginAtZero: true } },
                       plugins: { legend: { display: false } } },
        });
        new Chart(el('hourlyActivityChart'), {
            type: 'bar',
            data: { labels: Array.from({ length: 24 }, (_, i) => `${i}:00`),
                    datasets: [{ label: 'Requests', data: stats.hourly_usage || Array.from({ length: 24 }, () => 0),
                                 backgroundColor: colors.tertiary }] },
            options: { responsive: true, maintainAspectRatio: false, scales: { x: scale, y: { ...scale, beginAtZero: true } },
                       plugins: { legend: { display: false } } },
        });
    }

    function _successBadge(a) {
        if (a.success_rate_pct == null) return '<span class="m-badge" title="no invocations recorded in this period">—</span>';
        const tone = a.success_rate_pct >= 95 ? 'm-badge-success' : a.success_rate_pct >= 80 ? 'm-badge-warning' : 'm-badge-danger';
        return `<span class="m-badge ${tone}">${esc(a.success_rate_pct)}%</span>`;
    }

    function _agentTable(stats) {
        const table = new MateTable(el('agentTable'), {
            noun: ['agent', 'agents'],
            label: 'Agent performance',
            empty: 'No agent was used in this period.',
            columns: [
                { key: 'agent', label: 'Agent Name', className: 'm-cell-strong', value: (a) => a.agent || 'Unknown' },
                { key: 'requests', label: 'Requests', align: 'right', searchable: false },
                // Sorted by the raw value; shown as text ("1.2s", "3h ago")
                { key: 'avg_response_ms', label: 'Avg. Response Time', align: 'right', searchable: false,
                  render: (a) => `<span title="${a.invocations ? `mean over ${esc(a.invocations)} invocation(s)` : 'no invocations recorded in this period'}">${esc(a.avg_response_label || '—')}</span>` },
                { key: 'success_rate_pct', label: 'Success Rate', searchable: false, render: _successBadge },
                { key: 'last_used', label: 'Last Used', searchable: false,
                  render: (a) => `<span title="${esc(a.last_used || '')}">${esc(a.last_used_label || '—')}</span>` },
            ],
        });
        table.setRows(stats.top_agents || []);
    }

    function updateOrigin() {
        const url = new URL(window.location);
        url.searchParams.set('origin', el('originSelect').value);
        window.location.href = url.toString();
    }

    // ── Raw Data ─────────────────────────────────────────────

    function _hours() {
        const value = el('timeRangeSelect').value;
        return value.endsWith('h') ? parseInt(value, 10) : parseInt(value, 10) * 24 || 24;
    }

    function _logsTable() {
        const savedRange = _stored('usageLogTimeFilter');
        const savedSize = _stored('usageLogPageSize');
        if (savedRange && el('timeRangeSelect').querySelector(`option[value="${CSS.escape(savedRange)}"]`)) el('timeRangeSelect').value = savedRange;
        if (savedSize && el('logPageSize').querySelector(`option[value="${CSS.escape(savedSize)}"]`)) el('logPageSize').value = savedSize;
        logsTable = new MateTable(el('logsTable'), {
            noun: ['log', 'logs'],
            label: 'Token usage logs',
            empty: 'No token usage data available for the selected time period.',
            search: false,
            pageSize: parseInt(el('logPageSize').value, 10),
            filters: el('logFilters'),
            fetch: _fetchLogs,
            // The API pages them newest first; the columns don't sort
            columns: [
                { key: 'timestamp', label: 'Timestamp', sortable: false, className: 'm-cell-nowrap', render: (l) => esc(formatDateTime(l.timestamp)) },
                { key: 'request_id', label: 'Request ID', sortable: false, className: 'm-cell-nowrap', render: (l) => `<button type="button" class="m-link m-mono"
                    data-click="UsagePage.showLog" data-args="${mateActions.attr([String(l.id)])}">${esc(String(l.request_id || '').substring(0, 8))}…</button>` },
                { key: 'user_id', label: 'User ID', sortable: false,
                  render: (l) => esc(l.user_id || EMPTY_VALUE) + (l.origin ? `<span class="m-cell-sub">${esc(l.origin)}</span>` : '') },
                { key: 'agent_name', label: 'Agent', sortable: false,
                  render: (l) => esc(l.agent_name || EMPTY_VALUE) + (mateScope.label(l) ? `<span class="m-cell-sub">${esc(mateScope.label(l))}</span>` : '') },
                { key: 'model_name', label: 'Model', sortable: false,
                  render: (l) => esc(l.model_name || EMPTY_VALUE) + (l.model_group ? `<span class="m-cell-sub">group/${esc(l.model_group)}</span>` : '') },
                { key: 'prompt_tokens', label: 'Prompt Tokens', sortable: false, align: 'right', render: (l) => esc(l.prompt_tokens || 0) },
                { key: 'response_tokens', label: 'Response Tokens', sortable: false, align: 'right', render: (l) => esc(l.response_tokens || 0) },
                { key: 'cost_usd', label: 'Cost', sortable: false, align: 'right',
                  render: (l) => (l.cost_usd == null ? `<span title="Model has no price">${esc(EMPTY_VALUE)}</span>` : esc(formatUsd(l.cost_usd))) },
                { key: 'status', label: 'Status', sortable: false,
                  render: (l) => `<span class="m-badge ${STATUS_BADGES[l.status] || ''}">${esc(l.status || 'UNKNOWN')}</span>` },
            ],
        });
    }

    /** Says when the period has more calls than the export holds. */
    function _showExportLimit(total) {
        const max = Number(el('exportCsvLink').dataset.maxRows);
        el('exportLimit').textContent = total > max
            ? `The export has the newest ${max.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} logs` : '';
    }

    async function _fetchLogs({ page, limit }) {
        el('exportCsvLink').href = mateScope.url(`/dashboard/api/usage/logs/export?hours=${_hours()}`);
        const resp = await fetch(mateScope.url(`/dashboard/api/usage/logs?hours=${_hours()}&limit=${limit}&page=${page}`));
        if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
        const result = await resp.json();
        if (result.error) throw new Error(result.error);
        _showExportLimit(result.total_records || 0);
        logs.clear();
        (result.logs || []).forEach((l) => logs.set(String(l.id), l));
        return { rows: result.logs || [], total: result.total_records || 0 };
    }

    function updatePageSize() {
        _store('usageLogPageSize', el('logPageSize').value);
        logsTable.pageSize = parseInt(el('logPageSize').value, 10);
        logsTable.reload({ firstPage: true });
    }

    function updateTimeRange() {
        const value = el('timeRangeSelect').value;
        if (data.view === 'analytics') {
            _store('selectedTimeRange', value);
            const url = new URL(window.location);
            url.searchParams.set('days', value);
            url.searchParams.set('view', 'analytics');
            window.location.href = url.toString();
            return;
        }
        _store('usageLogTimeFilter', value);
        logsTable.reload({ firstPage: true });
    }

    function refresh() {
        window.location.reload();
    }

    function showLog(id) {
        const l = logs.get(String(id));
        if (!l) return;
        const total = (l.prompt_tokens || 0) + (l.response_tokens || 0) + (l.thoughts_tokens || 0) + (l.tool_use_tokens || 0);
        const tokens = [['Prompt Tokens', l.prompt_tokens, 'm-tone-accent'], ['Response Tokens', l.response_tokens, 'm-tone-success'],
                        ['Thoughts Tokens', l.thoughts_tokens, 'm-tone-accent'], ['Tool Use Tokens', l.tool_use_tokens, 'm-tone-warning']];
        el('logDetailsContent').innerHTML = `
            <dl class="m-details">
                <dt>Request ID</dt><dd class="m-mono">${esc(l.request_id)}</dd>
                <dt>Session ID</dt><dd class="m-mono">${esc(l.session_id || EMPTY_VALUE)}</dd>
                <dt>User ID</dt><dd>${esc(l.user_id || EMPTY_VALUE)}</dd>
                <dt>Origin</dt><dd>${esc(l.origin || EMPTY_VALUE)}</dd>
                <dt>Agent Name</dt><dd>${esc(l.agent_name || EMPTY_VALUE)}</dd>
                <dt>Model Name</dt><dd>${esc(l.model_name || EMPTY_VALUE)}${l.model_group ? ` (group/${esc(l.model_group)})` : ''}</dd>
                <dt>Status</dt><dd>${esc(l.status || EMPTY_VALUE)}</dd>
                <dt>Timestamp</dt><dd>${esc(formatDateTime(l.timestamp))}</dd>
                <dt>Total Tokens</dt><dd>${esc(total)}</dd>
                <dt>Cost</dt><dd>${l.cost_usd == null ? `<span title="Model has no price">${esc(EMPTY_VALUE)}</span>` : esc(formatUsd(l.cost_usd))}</dd>
            </dl>
            <div class="m-stats">${tokens.map(([label, value, tone]) => `<div class="m-card m-stat">
                <i class="fas fa-coins ${tone}" aria-hidden="true"></i><strong>${esc(value || 0)}</strong><span>${label}</span></div>`).join('')}</div>
            ${l.error_description ? `<div class="m-notice m-notice-warning"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i>
                <p><strong>Error Description:</strong> ${esc(l.error_description)}</p></div>` : ''}`;
        mateDialog.open('logDetailsModal');
    }

    function closeDetails() {
        mateDialog.close('logDetailsModal');
    }

    document.addEventListener('DOMContentLoaded', init);
    return { closeDetails, refresh, showLog, updateOrigin, updatePageSize, updateTimeRange };
})();

window.UsagePage = UsagePage;
