/**
 * Handed over page — MATE Dashboard (documents/design/operator-handoff.md, §4).
 *
 * With the team: the waiting and taken conversations, oldest first, refreshed every
 * 15 seconds. History: every hand-over, paged by the API. A row opens the conversation:
 * Take a waiting one, answer the person in one you took, or hand it back to the agent.
 */

mateActions.allow('HandoffsPage.closeDialog', 'HandoffsPage.open', 'HandoffsPage.take',
                  'HandoffsPage.send', 'HandoffsPage.handBack');
const HandoffsPage = (function () {
    'use strict';

    const API = '/dashboard/api/handoffs';
    const REFRESH_MS = 15000;
    const esc = MateTable.esc;

    let openList = null;
    let history = null;
    const rows = new Map();     // id -> the hand-over, from whichever list showed it last
    let current = null;         // the hand-over open in the dialog
    let busy = false;
    let me = null;              // the signed-in user, from the page

    function init() {
        me = document.getElementById('handoffsPage').dataset.me || null;
        openList = new MateTable(document.getElementById('openTable'), {
            noun: ['conversation', 'conversations'],
            label: 'Conversations with the team',
            empty: 'No conversation is waiting for the team.',
            sort: { key: 'started_at', dir: 'asc' },
            columns: [
                { key: 'started_at', label: 'Waiting', render: (r) => `<span title="${esc(_when(r.started_at))}">${esc(_ago(r.started_at))}</span>` },
                { key: 'agent_name', label: 'Agent', className: 'm-cell-strong', render: _agentLink },
                { key: 'status', label: 'State', render: _statusBadge },
                { key: 'reason', label: 'Why', render: _reason },
                { key: 'new_messages', label: 'New messages', searchable: false },
                { key: 'operator', label: 'Operator', render: (r) => r.operator ? esc(r.operator) : '<span class="m-muted">—</span>' },
                { label: 'Actions', align: 'right', render: (r) => _openButton(r, 'Open') },
            ],
        });
        history = new MateTable(document.getElementById('historyTable'), {
            noun: ['hand-over', 'hand-overs'],
            label: 'Hand-over history',
            empty: 'No conversation was handed over yet.',
            fetch: _fetchHistory,
            columns: [
                { key: 'started_at', label: 'Handed over', sortable: false, render: (r) => esc(_when(r.started_at)) },
                { key: 'agent_name', label: 'Agent', sortable: false, className: 'm-cell-strong', render: _agentLink },
                { key: 'status', label: 'State', sortable: false, render: _statusBadge },
                { key: 'reason', label: 'Why', sortable: false, render: _reason },
                { key: 'operator', label: 'Operator', sortable: false, render: (r) => r.operator ? esc(r.operator) : '<span class="m-muted">—</span>' },
                { label: 'Actions', align: 'right', render: (r) => _openButton(r, 'View') },
            ],
        });

        document.querySelector('[data-m-tabs]').addEventListener('m-tab-change', (event) => {
            if (event.detail.id === 'tab-history') history.reload();
            else loadOpen();
        });
        loadOpen();
        _openLinked();
        setInterval(() => {
            if (document.hidden) return;
            if (current) { _refreshDialog(); return; }
            if (!document.getElementById('panel-open').hidden) loadOpen();
        }, REFRESH_MS);
    }

    async function loadOpen() {
        try {
            const resp = await fetch(`${API}?open=true&limit=500`, { credentials: 'same-origin' });
            if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
            const data = await resp.json();
            const list = data.handoffs || [];
            list.forEach((r) => rows.set(r.id, r));
            openList.setRows(list);
            const count = document.getElementById('openCount');
            count.textContent = String(data.total || 0);
            count.hidden = !data.total;
            if (typeof refreshHandoffsCount === 'function') refreshHandoffsCount();
        } catch (err) {
            openList.setError(err.message);
        }
    }

    async function _fetchHistory({ offset, limit }) {
        const params = new URLSearchParams({ open: 'false', offset: String(offset), limit: String(limit) });
        const resp = await fetch(`${API}?${params}`, { credentials: 'same-origin' });
        if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
        const data = await resp.json();
        (data.handoffs || []).forEach((r) => rows.set(r.id, r));
        return { rows: data.handoffs || [], total: data.total || 0 };
    }

    // A link to /dashboard/handoffs?id=<id> opens that conversation
    function _openLinked() {
        const id = Number(new URLSearchParams(window.location.search).get('id'));
        if (Number.isInteger(id) && id > 0) open(id);
    }

    // ── The dialog ───────────────────────────────────────────

    async function open(id) {
        current = rows.get(id) || { id };
        _render(current, null);
        mateDialog.open('handoffDialog', { onClose: () => { current = null; } });
        await _refreshDialog();
    }

    async function _refreshDialog() {
        if (!current) return;
        const id = current.id;
        try {
            const resp = await fetch(`${API}/${id}`, { credentials: 'same-origin' });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.detail || `Server returned ${resp.status}`);
            if (!current || current.id !== id) return;
            current = data.handoff;
            rows.set(id, current);
            _render(current, data.events);
        } catch (err) {
            _notify(`Could not open the conversation: ${err.message}`, 'error');
        }
    }

    function _render(r, events) {
        document.getElementById('handoffDialogTitle').textContent =
            r.agent_name ? `${r.agent_name}: ${_statusLabel(r)}` : 'Conversation';
        const details = [];
        if (r.agent_name) {
            details.push(['State', _statusBadge(r)], ['Why', _reason(r)]);
            if (r.note) details.push(['Agent\'s note', esc(r.note)]);
            if (r.summary) details.push(['Summary', esc(r.summary)]);
            details.push(['Handed over', esc(_when(r.started_at))]);
            if (r.status === 'waiting' && r.expires_at) details.push(['Goes back to the agent', esc(_until(r.expires_at))]);
            if (r.operator) details.push(['Operator', esc(r.operator)]);
            if (r.channel) details.push(['Channel', esc(r.channel)]);
        }
        document.getElementById('handoffDetails').innerHTML =
            details.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('');

        const box = document.getElementById('handoffHistory');
        if (events === null) {
            box.innerHTML = '<p class="m-muted">Loading…</p>';
        } else {
            const said = (events || []).map((e) => _message(e, (r.undelivered || {})[e.id])).filter(Boolean);
            box.innerHTML = said.length ? said.join('') : '<p class="m-muted">No messages.</p>';
            box.scrollTop = box.scrollHeight;
        }

        const open = r.status === 'waiting' || r.status === 'taken';
        const mine = r.status === 'taken' && r.operator && r.operator === me;
        document.getElementById('handoffTake').hidden = r.status !== 'waiting';
        document.getElementById('handoffSend').hidden = !mine;
        document.getElementById('handoffAnswerField').hidden = !mine;
        document.getElementById('handoffHandBack').hidden = !open;
        _setBusy(busy);
    }

    // One event as a message: the person's, the agent's or an operator's text
    // with why it didn't reach their chat platform, if it didn't
    function _message(e, refused) {
        const text = ((e.content || {}).parts || []).map((p) => p.text || '').join('').trim();
        if (!text) return '';
        const meta = e.customMetadata || e.custom_metadata || {};
        let who = e.author;
        let kind = 'is-agent';
        if (e.author === 'user') { who = 'Person'; kind = 'is-person'; }
        else if (e.author === 'operator') { who = `Operator (${meta.mate_operator || 'team'})`; kind = 'is-operator'; }
        else if (meta.mate_handoff) { who = 'MATE notice'; }
        return `<div class="handoff-msg ${kind}"><strong>${esc(who)}</strong><p>${esc(text)}</p>${
            refused ? `<p class="handoff-msg-refused">Not delivered: ${esc(refused)}</p>` : ''}</div>`;
    }

    function closeDialog() {
        mateDialog.close('handoffDialog');
    }

    async function _post(path, body, done) {
        if (!current || busy) return;
        const id = current.id;
        _setBusy(true);
        try {
            const resp = await fetch(`${API}/${id}/${path}`, {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body || {}),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.detail || `Server returned ${resp.status}`);
            done(data);
        } catch (err) {
            _notify(err.message, 'error');
        } finally {
            _setBusy(false);
        }
        await _refreshDialog();
        loadOpen();
    }

    function take() {
        return _post('take', null, () => _notify('You took the conversation. Answer the person here.', 'success'));
    }

    function send() {
        const field = document.getElementById('handoffAnswer');
        const text = field.value.trim();
        if (!text) { field.focus(); return; }
        return _post('answer', { text }, (data) => {
            field.value = '';
            // In the conversation, but the person's channel refused it (WhatsApp's 24-hour window)
            if (data.not_delivered) _notify(`Your answer is in the conversation, but the person didn't get it: ${data.not_delivered}.`, 'error');
        });
    }

    function handBack() {
        return _post('hand-back', null, () => {
            _notify('The agent answers in this conversation again.', 'success');
            closeDialog();
        });
    }

    function _setBusy(value) {
        busy = value;
        ['handoffTake', 'handoffSend', 'handoffHandBack'].forEach((id) => {
            document.getElementById(id).disabled = value;
        });
    }

    // ── Cells ────────────────────────────────────────────────

    function _openButton(r, label) {
        return `<button type="button" class="m-btn m-btn-secondary m-btn-sm" data-click="HandoffsPage.open"
            data-args="${mateActions.attr([r.id])}" aria-label="${esc(label)} the conversation with ${esc(r.agent_name)}">${esc(label)}</button>`;
    }

    // The agent's name opens the conversation too: on a phone the Actions column is off screen
    function _agentLink(r) {
        return `<button type="button" class="m-link" data-click="HandoffsPage.open"
            data-args="${mateActions.attr([r.id])}">${esc(r.agent_name)}</button>`;
    }

    function _reason(r) {
        const label = { tool: 'the agent', rule: 'the person asked', operator: 'an operator' }[r.reason] || r.reason;
        return esc(label);
    }

    function _statusLabel(r) {
        return { waiting: 'waiting', taken: 'with an operator', closed: 'handed back',
                 expired: 'no one came', cancelled: 'cancelled' }[r.status] || r.status;
    }

    function _statusBadge(r) {
        const tone = { waiting: 'm-badge-warning', taken: 'm-badge-accent', closed: 'm-badge-success',
                       expired: '', cancelled: '' }[r.status];
        const refused = Object.keys(r.undelivered || {}).length
            ? ' <span class="m-badge m-badge-danger" title="The person didn\'t get an answer">not delivered</span>' : '';
        return `<span class="m-badge ${tone || ''}">${esc(_statusLabel(r))}</span>${refused}`;
    }

    // The API's times are UTC; one without a zone is read as UTC
    function _date(iso) {
        if (!iso) return null;
        return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z');
    }

    function _when(iso) {
        const d = _date(iso);
        return d ? d.toLocaleString() : '';
    }

    function _span(ms) {
        const m = Math.round(Math.abs(ms) / 60000);
        if (m < 1) return 'less than a minute';
        if (m < 60) return `${m} min`;
        const h = Math.round(m / 60);
        if (h < 48) return `${h} h`;
        return `${Math.round(h / 24)} days`;
    }

    function _ago(iso) {
        const d = _date(iso);
        return d ? _span(Date.now() - d.getTime()) : '';
    }

    function _until(iso) {
        const d = _date(iso);
        if (!d) return 'never';
        const ms = d.getTime() - Date.now();
        return ms <= 0 ? 'due now' : `in ${_span(ms)}`;
    }

    function _notify(message, type) {
        if (typeof showNotification === 'function') showNotification(message, type);
    }

    document.addEventListener('DOMContentLoaded', init);

    return { open, closeDialog, take, send, handBack };
})();
window.HandoffsPage = HandoffsPage;
