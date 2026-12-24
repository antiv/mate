/**
 * MATE Dashboard - Session Tracking (ADK & LangGraph)
 *
 * The API pages the sessions of both runtimes, newest first (GET /dashboard/api/sessions):
 * the table sends its search (the session id, the agent or the user) and the runtime
 * and agent chosen in its toolbar. A session opens in the inspector; ?session_id=&app_name=&user_id=
 * (the Approvals page and the agent page link so) opens one at once.
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('sessionsApp.closeDeleteOlder', 'sessionsApp.closeSessionInspector', 'sessionsApp.copySessionId',
                  'sessionsApp.deleteSelected', 'sessionsApp.deleteSession', 'sessionsApp.inspectSession',
                  'sessionsApp.openDeleteOlder', 'sessionsApp.reload', 'sessionsApp.takeOver');

(function () {
    const esc = MateTable.esc;
    let table = null;
    let deleting = false;   // several conversations, one request after another

    const RUNTIME_BADGES = {
        langgraph: '<span class="m-badge m-badge-success"><i class="fas fa-project-diagram" aria-hidden="true"></i>LangGraph</span>',
        adk: '<span class="m-badge m-badge-accent"><i class="fas fa-robot" aria-hidden="true"></i>ADK</span>',
    };

    function _runtimeBadge(runtime) {
        return RUNTIME_BADGES[runtime === 'langgraph' ? 'langgraph' : 'adk'];
    }

    function init() {
        table = new MateTable(document.getElementById('sessionTable'), {
            noun: ['session', 'sessions'],
            label: 'Sessions',
            empty: 'No sessions yet.',
            pageSize: 50,
            search: { placeholder: 'Search session ID, agent or user' },
            filters: document.getElementById('sessionFilters'),
            filtered: () => document.getElementById('filterRuntime').value !== 'all'
                || Boolean(document.getElementById('filterAgent').value),
            fetch: _fetch,
            // Newest first: the list merges two runtimes' tables
            columns: [
                { label: '', render: _checkbox },
                { key: 'id', label: 'Session ID', sortable: false, render: _sessionId },
                { key: 'app_name', label: 'App / Agent', sortable: false, className: 'm-cell-strong' },
                { key: 'user_id', label: 'User ID', sortable: false },
                { key: 'runtime', label: 'Runtime', sortable: false, render: (s) => _runtimeBadge(s.runtime) },
                { key: 'event_count', label: 'Turns', sortable: false, align: 'right',
                  render: (s) => `<span class="m-badge">${esc(s.event_count || 0)} events</span>` },
                { key: 'updated_at', label: 'Last Updated', sortable: false, className: 'm-cell-nowrap',
                  render: (s) => esc(formatDateTime(s.updated_at)) },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        // The first column's header chooses every session of the page
        table.headRow.firstElementChild.innerHTML = '<input type="checkbox" id="selectPage" aria-label="Select all sessions on this page">';
        table.container.addEventListener('change', (event) => {
            if (event.target.id === 'selectPage') {
                _boxes().forEach((box) => { box.checked = event.target.checked; });
            }
            if (event.target.id === 'selectPage' || event.target.matches('.session-select')) _showSelection();
        });
        loadAgents();
        document.getElementById('deleteOlderForm').addEventListener('submit', deleteOlder);
        window.addEventListener('beforeunload', (event) => { if (deleting) event.preventDefault(); });
        document.getElementById('retentionForm').addEventListener('submit', saveRetention);
        loadRetention();
        // A link to one session (from the Approvals page) opens it in the inspector
        const linked = new URLSearchParams(window.location.search);
        if (linked.get('session_id')) {
            inspectSession('auto', linked.get('app_name') || '', linked.get('user_id') || '', linked.get('session_id'));
        }
    }

    async function _fetch({ offset, limit, q }) {
        const params = new URLSearchParams({
            runtime: document.getElementById('filterRuntime').value || 'all',
            page: String(Math.floor(offset / limit) + 1),
            limit: String(limit),
        });
        if (q) params.set('search', q);
        const agent = document.getElementById('filterAgent').value;
        if (agent) {
            params.set('app_name', agent);
            params.set('exact_app', 'true');
        }
        const res = await fetch(`/dashboard/api/sessions?${mateScope.params(params).toString()}`);
        if (!res.ok) throw new Error(`Server returned status ${res.status}`);
        const data = await res.json();
        // The new rows are drawn unchecked, after this returns
        setTimeout(_showSelection);
        return { rows: data.sessions || [], total: data.total || 0 };
    }

    // ── Choosing sessions of the page ────────────────────────

    function _checkbox(s) {
        return `<input type="checkbox" class="session-select" aria-label="Select session ${esc(s.id)}"
            data-session="${mateActions.attr([s.runtime, s.app_name, s.user_id, s.id])}"${deleting ? ' disabled' : ''}>`;
    }

    function _boxes() {
        return Array.from(table.container.querySelectorAll('.session-select'));
    }

    function _selected() {
        return _boxes().filter((box) => box.checked).map((box) => JSON.parse(box.dataset.session));
    }

    function _showSelection() {
        const boxes = _boxes();
        const count = _selected().length;
        const all = document.getElementById('selectPage');
        all.checked = count > 0 && count === boxes.length;
        all.indeterminate = count > 0 && count < boxes.length;
        all.disabled = deleting || !boxes.length;
        const button = document.getElementById('deleteSelectedBtn');
        button.hidden = !count || deleting;
        button.innerHTML = `<i class="fas fa-trash-alt" aria-hidden="true"></i>Delete selected (${count})`;
    }

    async function loadAgents() {
        const res = await fetch(mateScope.url('/dashboard/api/sessions/agents'), { credentials: 'same-origin' });
        if (!res.ok) return;
        const { agents } = await res.json();
        const select = document.getElementById('filterAgent');
        const chosen = select.value;
        select.innerHTML = '<option value="">All agents</option>'
            + agents.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join('');
        // One whose last conversation was deleted is not in the list any more
        select.value = agents.includes(chosen) ? chosen : '';
    }

    function _sessionId(s) {
        const shortId = s.id.length > 20 ? `${s.id.substring(0, 18)}…` : s.id;
        return `<span class="m-mono" title="${esc(s.id)}">${esc(shortId)}</span>
            <button type="button" data-click="sessionsApp.copySessionId" data-args="${mateActions.attr([s.id])}"
                class="m-btn m-btn-ghost m-btn-icon" title="Copy Session ID" aria-label="Copy session ID">
                <i class="fas fa-copy" aria-hidden="true"></i></button>`;
    }

    function _actions(s) {
        const args = mateActions.attr([s.runtime, s.app_name, s.user_id, s.id]);
        return `<span class="m-cell-actions">
            <button type="button" data-click="sessionsApp.inspectSession" data-args="${args}" class="m-btn m-btn-secondary m-btn-sm">
                <i class="fas fa-eye" aria-hidden="true"></i>Inspect</button>
            <button type="button" data-click="sessionsApp.deleteSession" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon m-btn-danger"
                title="Delete" aria-label="Delete session"><i class="fas fa-trash-alt" aria-hidden="true"></i></button>
        </span>`;
    }

    function reload() {
        table.reload({ firstPage: true });
    }

    // ── The inspector ────────────────────────────────────────

    async function inspectSession(runtime, appName, userId, sessionId) {
        const content = document.getElementById('sessionInspectorContent');
        content.innerHTML = '<p class="m-muted"><i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i> Fetching session events and prompt details…</p>';
        mateDialog.open('sessionInspectorModal');
        try {
            const params = new URLSearchParams({ session_id: sessionId, app_name: appName, user_id: userId, runtime });
            const res = await fetch(`/dashboard/api/sessions/detail?${mateScope.params(params).toString()}`);
            if (!res.ok) throw new Error(`Status ${res.status}`);
            _renderInspector(await res.json());
        } catch (err) {
            content.innerHTML = `<div class="m-notice m-notice-warning"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i>
                <p><strong>Failed to Load Session.</strong> ${esc(err.message)}</p></div>`;
        }
    }

    function _renderInspector(session) {
        const content = document.getElementById('sessionInspectorContent');
        const events = session.events || [];
        content.innerHTML = `
        <dl class="m-details">
            <dt>Session ID</dt><dd class="m-mono">${esc(session.id)}</dd>
            <dt>App / Agent</dt><dd>${esc(session.app_name || session.appName || EMPTY_VALUE)}</dd>
            <dt>User ID</dt><dd>${esc(session.user_id || session.userId || EMPTY_VALUE)}</dd>
            <dt>Runtime</dt><dd>${_runtimeBadge(session.runtime)}</dd>
        </dl>
        <div class="m-row">
            <button type="button" data-click="sessionsApp.takeOver"
                data-args="${mateActions.attr([session.app_name || session.appName || '', session.user_id || session.userId || '', session.id])}"
                class="m-btn m-btn-secondary m-btn-sm" title="Stop the agent and answer the person yourself">
                <i class="fas fa-headset" aria-hidden="true"></i>Take over</button>
        </div>
        <div class="m-tabs" role="tablist" aria-label="Session" id="inspectorTabs">
            <button type="button" class="m-tab" role="tab" id="tabBtnTurns" aria-controls="inspectorTabTurns" aria-selected="true">
                <i class="fas fa-comments" aria-hidden="true"></i>Conversation View <span class="m-count">${events.length}</span></button>
            <button type="button" class="m-tab" role="tab" id="tabBtnState" aria-controls="inspectorTabState" aria-selected="false">
                <i class="fas fa-database" aria-hidden="true"></i>Session State</button>
            <button type="button" class="m-tab" role="tab" id="tabBtnJson" aria-controls="inspectorTabJson" aria-selected="false">
                <i class="fas fa-code" aria-hidden="true"></i>Raw JSON</button>
        </div>
        <div id="inspectorTabTurns" role="tabpanel" aria-labelledby="tabBtnTurns">
            ${events.length ? _renderTurns(events) : '<p class="m-muted">No event turns recorded for this session.</p>'}
        </div>
        <div id="inspectorTabState" role="tabpanel" aria-labelledby="tabBtnState" hidden>
            <pre class="m-pre">${esc(JSON.stringify(session.state || {}, null, 2))}</pre>
        </div>
        <div id="inspectorTabJson" role="tabpanel" aria-labelledby="tabBtnJson" hidden>
            <pre class="m-pre">${esc(JSON.stringify(session, null, 2))}</pre>
        </div>`;
        mateTabs.init(document.getElementById('inspectorTabs'));
    }

    function _renderTurns(events) {
        return `<div class="m-turns">${events.map(_renderTurn).join('')}</div>`;
    }

    function _renderTurn(evt) {
        const author = evt.author || 'system';
        const timestamp = esc(formatDateTime(evt.timestamp));
        const content = evt.content || {};
        const role = content.role || (author === 'user' ? 'user' : 'model');
        const usage = evt.usageMetadata || evt.usage_metadata || null;
        const textParts = [];
        const thoughtParts = [];
        const calls = [];
        const outputs = [];
        (content.parts || []).forEach((p) => {
            if (typeof p === 'string') {
                textParts.push(p);
            } else if (p.thought || p.is_thought) {
                textParts.push(p.text || '');
                thoughtParts.push(p.text || '');
            } else if (p.text) {
                textParts.push(p.text);
            }
            if (p.functionCall) calls.push(p.functionCall);
            if (p.function_call) calls.push(p.function_call);
            if (p.functionResponse) outputs.push(p.functionResponse);
            if (p.function_response) outputs.push(p.function_response);
        });
        const mainText = textParts.join('\n\n');
        const thoughts = thoughtParts.join('\n\n');

        // A tool's output comes back in an event of the user's role: it is drawn as the output
        if ((role === 'user' || author === 'user') && !outputs.length) {
            return `<div class="m-turn m-turn-user">
                <div class="m-turn-head"><span><i class="fas fa-user m-tone-accent" aria-hidden="true"></i>User Prompt</span>
                    <span class="m-mono m-muted">${timestamp}</span></div>
                <div class="m-turn-text">${esc(mainText || 'Empty prompt')}</div>
            </div>`;
        }
        let html = `<div class="m-turn">
            <div class="m-turn-head"><span><i class="fas fa-robot m-tone-accent" aria-hidden="true"></i>${esc(author)}</span>
                <span>${usage ? _usageBadge(usage) : ''}<span class="m-mono m-muted">${timestamp}</span></span></div>`;
        if (thoughts) {
            html += `<details class="m-section"><summary><i class="fas fa-brain" aria-hidden="true"></i>Agent Reasoning &amp; Thoughts</summary>
                <div class="m-section-body"><div class="m-turn-text">${esc(thoughts)}</div></div></details>`;
        }
        if (mainText && mainText !== thoughts) html += `<div class="m-turn-text">${esc(mainText)}</div>`;
        calls.forEach((call) => {
            html += `<div class="m-turn-tool"><span><i class="fas fa-wrench m-tone-warning" aria-hidden="true"></i> Tool Call:
                <code class="m-code">${esc(call.name)}</code></span>
                <pre class="m-pre">${esc(JSON.stringify(call.args || {}, null, 2))}</pre></div>`;
        });
        outputs.forEach((resp) => {
            html += `<div class="m-turn-tool"><span><i class="fas fa-check-circle m-tone-success" aria-hidden="true"></i> Tool Output:
                <code class="m-code">${esc(resp.name)}</code></span>
                <pre class="m-pre">${esc(JSON.stringify(resp.response || {}, null, 2))}</pre></div>`;
        });
        return `${html}</div>`;
    }

    function _usageBadge(usage) {
        const prompt = usage.promptTokenCount || usage.prompt_token_count || 0;
        const resp = usage.candidatesTokenCount || usage.candidates_token_count || 0;
        const total = usage.totalTokenCount || usage.total_token_count || (prompt + resp);
        return `<span class="m-badge" title="Tokens: ${esc(prompt)} prompt + ${esc(resp)} candidates = ${esc(total)} total">
            <i class="fas fa-bolt m-tone-warning" aria-hidden="true"></i>${esc(total)} tokens</span>`;
    }

    function closeSessionInspector() {
        mateDialog.close('sessionInspectorModal');
    }

    function copySessionId(sessionId) {
        navigator.clipboard.writeText(sessionId).then(() => showNotification('Session ID copied'));
    }

    async function deleteSession(runtime, appName, userId, sessionId) {
        if (!await showConfirm(`Are you sure you want to delete session "${sessionId}"?\nThis action cannot be undone.`,
                               'Delete session', 'Delete', 'Cancel', 'danger')) return;
        try {
            const res = await _delete(runtime, appName, userId, sessionId);
            if (!res.ok) throw new Error(await _why(res));
            table.reload();
        } catch (err) {
            showNotification(`Failed to delete session: ${err.message}`, 'error');
        }
    }

    function _delete(runtime, appName, userId, sessionId) {
        const params = new URLSearchParams({ session_id: sessionId, app_name: appName, user_id: userId, runtime });
        return fetch(`/dashboard/api/sessions?${mateScope.params(params).toString()}`, { method: 'DELETE' });
    }

    async function _why(res) {
        return (await res.json().catch(() => ({}))).detail || `Status ${res.status}`;
    }

    // ── Deleting several ─────────────────────────────────────

    function _conversations(count) {
        return count === 1 ? '1 conversation' : `${count} conversations`;
    }

    /** Runs work(say), which deletes and returns {deleted, failed, error}, and tells how it went. */
    async function _deleteSeveral(work) {
        const progress = document.getElementById('deleteProgress');
        const say = (text) => { progress.textContent = `${text} Keep this page open.`; };
        const busy = (on) => {
            deleting = on;
            progress.hidden = !on;
            document.getElementById('deleteOlderBtn').disabled = on;
            _boxes().forEach((box) => { box.disabled = on; });
            _showSelection();
        };
        busy(true);
        const { deleted, failed, error } = await work(say);
        busy(false);
        const done = deleted ? `Deleted ${_conversations(deleted)}.` : '';
        const left = failed ? `${_conversations(failed)} could not be deleted.` : '';
        const text = [done, left, error].filter(Boolean).join(' ');
        if (text) showNotification(text, failed || error ? 'error' : 'success');
        await loadAgents();
        table.reload();
    }

    async function deleteSelected() {
        const chosen = _selected();
        if (!chosen.length || deleting) return;
        if (!await showConfirm(`Delete ${_conversations(chosen.length)} for good, with their files and traces? `
            + 'A waiting approval is cancelled and an open hand-over ends. Usage and cost stay.',
            'Delete selected conversations', 'Delete', 'Cancel', 'danger')) return;
        await _deleteSeveral(async (say) => {
            let deleted = 0;
            let failed = 0;
            let error = '';
            for (const [i, session] of chosen.entries()) {
                say(`Deleting ${i + 1} of ${chosen.length}…`);
                try {
                    const res = await _delete(...session);
                    if (res.ok) deleted += 1;
                    else if (res.status !== 404) {   // 404: someone else deleted it meanwhile
                        failed += 1;
                        error = await _why(res);
                    }
                } catch (err) {
                    failed += 1;
                    error = err.message;
                }
            }
            return { deleted, failed, error };
        });
    }

    function openDeleteOlder() {
        const agents = document.getElementById('olderAgent');
        agents.innerHTML = document.getElementById('filterAgent').innerHTML;
        agents.value = document.getElementById('filterAgent').value;
        mateDialog.open('deleteOlderModal');
    }

    function closeDeleteOlder() {
        mateDialog.close('deleteOlderModal');
    }

    async function deleteOlder(event) {
        event.preventDefault();
        const days = parseInt(document.getElementById('olderDays').value, 10);
        const agent = document.getElementById('olderAgent').value;
        const send = (confirm) => fetch(mateScope.url('/dashboard/api/sessions/delete-older'), {
            method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ days, agent_name: agent || null, confirm }),
        });
        let count = 0;
        try {
            const res = await send(false);
            const data = await res.json().catch(() => ({}));
            count = data.conversations_to_delete || 0;
            if (!res.ok && !count) throw new Error(data.detail || `Status ${res.status}`);
        } catch (err) {
            showNotification(`Nothing deleted: ${err.message}`, 'error');
            return;
        }
        if (!count) {
            showNotification('No conversations are older than that', 'info');
            return;
        }
        closeDeleteOlder();
        const whose = agent ? ` of ${agent}` : (mateScope.all ? ' of every agent in all workspaces' : ' of every agent');
        if (!await showConfirm(`Delete ${_conversations(count)}${whose}, with no message in the last `
            + `${days === 1 ? 'day' : `${days} days`}, for good, with their files and traces? Usage and cost stay.`,
            'Delete older conversations', 'Delete', 'Cancel', 'danger')) return;
        await _deleteSeveral(async (say) => {
            let deleted = 0;
            say(`Deleting ${_conversations(count)}…`);
            try {
                // Each request deletes for some seconds
                for (;;) {
                    const res = await send(true);
                    if (!res.ok) return { deleted, failed: 0, error: await _why(res) };
                    const data = await res.json();
                    deleted += data.deleted;
                    // What is left after a request that deleted nothing can't be deleted now
                    if (!data.remaining || !data.deleted) return { deleted, failed: data.remaining };
                    say(`Deleted ${deleted}, ${data.remaining} to go…`);
                }
            } catch (err) {
                return { deleted, failed: 0, error: err.message };
            }
        });
    }

    // The agent stops answering the conversation; the operator answers it from the
    // Handed over page until they hand it back
    async function takeOver(appName, userId, sessionId) {
        if (!await showConfirm('The agent stops answering this conversation until you hand it back. '
                               + 'You answer the person from the Handed over page.',
                               'Take over the conversation', 'Take over', 'Cancel')) return;
        try {
            const res = await fetch('/dashboard/api/handoffs/take-over', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ app_name: appName, user_id: userId, session_id: sessionId }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || `Status ${res.status}`);
            window.location.href = `/dashboard/handoffs?id=${encodeURIComponent(data.handoff.id)}`;
        } catch (err) {
            showNotification(`Could not take over: ${err.message}`, 'error');
        }
    }

    // ── The workspace's default for how long conversations are kept ──

    const RETENTION = '/dashboard/api/conversation-retention';

    async function loadRetention() {
        const res = await fetch(RETENTION, { credentials: 'same-origin' });
        if (res.ok) document.getElementById('retentionDays').value = (await res.json()).workspace_days || '';
    }

    async function saveRetention(event) {
        event.preventDefault();
        const days = parseInt(document.getElementById('retentionDays').value, 10) || null;
        const send = async (confirm) => {
            const res = await fetch(RETENTION, {
                method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ days, confirm }),
            });
            return { res, data: await res.json().catch(() => ({})) };
        };
        try {
            let { res, data } = await send(false);
            if (res.status === 409 && data.conversations_to_delete) {
                const count = data.conversations_to_delete;
                if (!await showConfirm(`${count === 1 ? '1 conversation is' : `${count} conversations are`} older than `
                    + 'that. Saving deletes them for good, with their files, within a few hours. Usage and cost stay.',
                    'Delete older conversations', 'Save and delete', 'Cancel', 'danger')) {
                    loadRetention();
                    return;
                }
                ({ res, data } = await send(true));
            }
            if (!res.ok) throw new Error(data.detail || `Status ${res.status}`);
            showNotification(days ? `Conversations are deleted ${days} days after their last message`
                : 'Conversations are kept until someone deletes them');
        } catch (err) {
            showNotification(`Not saved: ${err.message}`, 'error');
        }
    }

    window.sessionsApp = { reload, inspectSession, closeSessionInspector, deleteSession, copySessionId, takeOver,
                           deleteSelected, openDeleteOlder, closeDeleteOlder };

    document.addEventListener('DOMContentLoaded', init);
})();
