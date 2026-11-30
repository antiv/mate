/**
 * Dashboard traces page - OpenTelemetry trace viewer. The API gives the latest 50
 * traces of the period (GET /dashboard/api/traces); the table searches, sorts and
 * pages them here. ?trace_id=<id>&hours=<n> (the agent page's Traces tab links so)
 * opens one trace.
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('TracesPage.close', 'TracesPage.load', 'TracesPage.show');
const TracesPage = (function () {
    'use strict';

    const esc = MateTable.esc;
    let table = null;

    function _hours() {
        return parseInt(document.getElementById('timeRangeSelect').value, 10) || 24;
    }

    function init() {
        table = new MateTable(document.getElementById('tracesTable'), {
            noun: ['trace', 'traces'],
            label: 'Traces',
            empty: 'No traces found. Enable OTEL_TRACING_ENABLED and OTEL_TRACES_DB_EXPORT, then run some agent requests.',
            filters: document.getElementById('traceFilters'),
            columns: [
                { key: 'trace_id', label: 'Trace ID', render: (t) => `<span class="m-cell-clip m-mono" title="${esc(t.trace_id)}">${esc(t.trace_id)}</span>` },
                { key: 'root_name', label: 'Root Span', className: 'm-cell-strong' },
                { key: 'total_duration_ms', label: 'Duration', align: 'right', searchable: false,
                  render: (t) => (t.total_duration_ms != null ? `${esc(t.total_duration_ms)} ms` : '—') },
                { key: 'span_count', label: 'Spans', align: 'right', searchable: false },
                { label: 'Actions', align: 'right', render: (t) => `<button type="button" data-click="TracesPage.show"
                    data-args="${mateActions.attr([t.trace_id, _hours()])}" class="m-btn m-btn-ghost m-btn-sm">
                    <i class="fas fa-expand-alt" aria-hidden="true"></i>View</button>` },
            ],
        });
        load();
        const linked = new URLSearchParams(window.location.search);
        if (linked.get('trace_id')) show(linked.get('trace_id'), parseInt(linked.get('hours'), 10) || 24);
    }

    function _error(message) {
        document.getElementById('tracesErrorText').textContent = message || '';
        document.getElementById('tracesError').hidden = !message;
    }

    async function load() {
        _error('');
        try {
            const resp = await fetch(mateScope.url(`/dashboard/api/traces?hours=${_hours()}&limit=50`), { credentials: 'same-origin' });
            const data = await resp.json();
            if (data.error && !data.traces) _error(data.error);
            table.setRows(data.traces || []);
        } catch (e) {
            table.setError(String(e));
        }
    }

    // The spans as a tree, by parent_span_id, each level in start order
    function _tree(spans) {
        const byParent = {};
        spans.forEach((s) => {
            const pid = s.parent_span_id || '__root__';
            (byParent[pid] = byParent[pid] || []).push(s);
        });
        Object.values(byParent).forEach((list) => list.sort((a, b) => (a.start_time || '').localeCompare(b.start_time || '')));
        const level = (parentId) => (byParent[parentId] || []).map((span) => {
            const attrs = span.attributes && Object.keys(span.attributes).length ? JSON.stringify(span.attributes) : '';
            const children = level(span.span_id);
            return `<div class="m-span${span.status === 'ERROR' ? ' is-error' : ''}">
                <strong>${esc(span.name)}</strong>
                ${span.duration_ms != null ? `<span class="m-muted">${esc(span.duration_ms)} ms</span>` : ''}
                ${span.status ? `<span class="m-badge${span.status === 'ERROR' ? ' m-badge-danger' : ''}">${esc(span.status)}</span>` : ''}
                ${attrs ? `<span class="m-span-attrs m-mono" title="${esc(attrs)}">${esc(attrs.slice(0, 80))}${attrs.length > 80 ? '…' : ''}</span>` : ''}
            </div>${children ? `<div class="m-span-children">${children}</div>` : ''}`;
        }).join('');
        return level('__root__');
    }

    async function show(traceId, hours) {
        const contentEl = document.getElementById('traceDetailContent');
        contentEl.innerHTML = '<p class="m-muted">Loading…</p>';
        mateDialog.open('traceDetailModal');
        try {
            const resp = await fetch(mateScope.url(`/dashboard/api/traces?hours=${hours || 24}&trace_id=${encodeURIComponent(traceId)}`),
                                     { credentials: 'same-origin' });
            const traces = (await resp.json()).traces || [];
            const trace = traces.find((t) => t.trace_id === traceId) || traces[0];
            if (!trace) {
                contentEl.innerHTML = '<p class="m-muted">Trace not found</p>';
                return;
            }
            // A span recorded for a chat session can be replayed on the Visual Builder canvas
            const withSession = trace.spans.find((s) => s.attributes && s.attributes['gen_ai.conversation.id']);
            const sessionId = withSession ? String(withSession.attributes['gen_ai.conversation.id']) : '';
            const replay = sessionId
                ? ` <a class="m-link" href="/dashboard/agents/visual?replay=${encodeURIComponent(sessionId)}"><i class="fas fa-film" aria-hidden="true"></i> Replay on canvas</a>`
                : '';
            contentEl.innerHTML = `<p class="m-hint">Trace ID: <span class="m-mono">${esc(trace.trace_id)}</span>${replay}</p>
                <div>${_tree(trace.spans)}</div>`;
        } catch (e) {
            contentEl.innerHTML = '<p class="m-tone-danger">Failed to load trace</p>';
        }
    }

    function close() {
        mateDialog.close('traceDetailModal');
    }

    document.addEventListener('DOMContentLoaded', init);
    return { load, show, close };
})();

window.TracesPage = TracesPage;
