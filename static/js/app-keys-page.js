/**
 * App keys page — MATE Dashboard (server/client_app_routes.py). The workspace's client
 * apps, loaded whole with the agents they may be given, a dialog that adds or edits one,
 * and a dialog of an app's keys: create one, shown once, and revoke one.
 */

// Handlers this page's markup calls through data-click (csp-actions.js)
mateActions.allow('AppKeysPage.closeApp', 'AppKeysPage.closeKeys', 'AppKeysPage.copyKey',
                  'AppKeysPage.openEdit', 'AppKeysPage.openKeys', 'AppKeysPage.openNew',
                  'AppKeysPage.remove', 'AppKeysPage.revoke');
const AppKeysPage = (function () {
    'use strict';

    const API = '/dashboard/api/client-apps';
    const esc = MateTable.esc;
    let apps = [];
    let agents = [];
    let role = '';
    let table = null;
    let editing = null;   // the app in the app dialog, or null for a new one
    let shown = null;     // the id of the app in the keys dialog

    function el(id) { return document.getElementById(id); }

    async function call(url, method, body) {
        const resp = await fetch(url, {
            method: method || 'GET', credentials: 'same-origin',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
        });
        const res = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(typeof res.detail === 'string' ? res.detail : `Server returned ${resp.status}`);
        return res;
    }

    function when(iso) { return iso ? new Date(iso).toLocaleString() : 'never'; }

    function lastUsed(app) {
        return app.keys.map((k) => k.last_used_at).filter(Boolean).sort().pop() || '';
    }

    // Why an app's calls to the agent would fail, or ''
    function problem(name) {
        const agent = agents.find((a) => a.name === name);
        if (!agent) return 'not exposed as a model, or disabled';
        if (agent.runs_code.length) return `${agent.runs_code.join(', ')} can't run code while an app reaches it`;
        if (agent.closed_to_apps.length) return `add the role ${role} to ${agent.closed_to_apps.join(', ')}`;
        return '';
    }

    function init() {
        el('appKeysBaseUrl').textContent = `${window.location.origin}/v1`;
        el('appForm').addEventListener('submit', saveApp);
        el('keyForm').addEventListener('submit', createKey);
        table = new MateTable(el('appTable'), {
            noun: ['app', 'apps'],
            label: 'Apps',
            empty: 'No apps yet. Click New app to give one its agents and a key.',
            columns: [
                { key: 'name', label: 'App', className: 'm-cell-strong' },
                { label: 'Agents', key: 'agents', value: (a) => a.agents.join(' '), render: agentsCell },
                { label: 'Keys', key: 'keys', value: (a) => a.keys.length, searchable: false, align: 'center' },
                { label: 'Last used', key: 'last_used', value: lastUsed, searchable: false,
                  render: (a) => esc(when(lastUsed(a))), className: 'm-cell-nowrap' },
                { label: 'User ids start with', key: 'user_prefix', className: 'm-mono' },
                { label: 'Actions', align: 'right', render: actions },
            ],
        });
        load();
    }

    function agentsCell(app) {
        if (!app.agents.length) return '<span class="m-badge m-badge-warning">None</span>';
        return `<ul class="m-list-plain">${app.agents.map((name) => {
            const why = problem(name);
            return `<li><a class="m-link" href="/dashboard/agents/${encodeURIComponent(name)}">${esc(name)}</a>${
                why ? `<br><span class="m-tone-warning">${esc(why)}</span>` : ''}</li>`;
        }).join('')}</ul>`;
    }

    function actions(app) {
        const args = mateActions.attr([app.id]);
        return `<span class="m-cell-actions">
            <button type="button" data-click="AppKeysPage.openKeys" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon"
                title="Keys" aria-label="Keys of ${esc(app.name)}"><i class="fas fa-key" aria-hidden="true"></i></button>
            <button type="button" data-click="AppKeysPage.openEdit" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon"
                title="Edit" aria-label="Edit ${esc(app.name)}"><i class="fas fa-edit" aria-hidden="true"></i></button>
            <button type="button" data-click="AppKeysPage.remove" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon m-btn-danger"
                title="Delete" aria-label="Delete ${esc(app.name)}"><i class="fas fa-trash" aria-hidden="true"></i></button>
        </span>`;
    }

    async function load() {
        try {
            const res = await call(API);
            ({ apps, agents, role } = res);
            table.setRows(apps);
        } catch (err) {
            table.setError(err.message);
        }
    }

    // ── The app dialog ───────────────────────────────────────

    function openApp(app) {
        editing = app;
        el('appModalTitle').textContent = app ? 'Edit app' : 'New app';
        el('appName').value = app ? app.name : '';
        el('appError').hidden = true;
        const chosen = new Set(app ? app.agents : []);
        el('appAgents').innerHTML = agents.length ? agents.map((a) => {
            const barred = a.runs_code.length > 0;
            const hint = [a.project, problem(a.name)].filter(Boolean).join(' · ');
            return `<label class="m-check"><input type="checkbox" value="${esc(a.name)}"${chosen.has(a.name) && !barred ? ' checked' : ''}${barred ? ' disabled' : ''}>
                <span>${esc(a.name)}<span class="m-hint">${esc(hint)}</span></span></label>`;
        }).join('') : '<p class="m-hint">No agent of this workspace is exposed as a model yet.</p>';
        mateDialog.open('appModal', { focus: 'appName' });
    }

    function openNew() { openApp(null); }

    function openEdit(id) {
        const app = apps.find((a) => a.id === id);
        if (app) openApp(app);
    }

    function closeApp() { mateDialog.close('appModal'); }

    async function saveApp(event) {
        event.preventDefault();
        const body = {
            name: el('appName').value.trim(),
            agents: Array.from(el('appAgents').querySelectorAll('input:checked')).map((i) => i.value),
        };
        el('appSubmit').disabled = true;
        try {
            const isNew = !editing;
            const res = await call(isNew ? API : `${API}/${editing.id}`, isNew ? 'POST' : 'PUT', body);
            closeApp();
            await load();
            // A new app needs a key next
            if (isNew) openKeys(res.app.id);
            else showNotification('App saved');
        } catch (err) {
            el('appError').textContent = err.message;
            el('appError').hidden = false;
        } finally {
            el('appSubmit').disabled = false;
        }
    }

    async function remove(id) {
        const app = apps.find((a) => a.id === id);
        if (!app) return;
        if (!await showConfirm(`Delete ${app.name} with its ${app.keys.length} key(s)? Every installed version stops working at once.`,
                               'Delete app', 'Delete', 'Cancel', 'danger')) return;
        try {
            await call(`${API}/${id}`, 'DELETE');
            showNotification('App deleted');
            load();
        } catch (err) {
            showNotification(err.message, 'error');
        }
    }

    // ── The keys dialog ──────────────────────────────────────

    function drawKeys() {
        const app = apps.find((a) => a.id === shown);
        const keys = app ? app.keys : [];
        el('keysModalTitle').textContent = app ? `Keys of ${app.name}` : 'Keys';
        el('keysEmpty').hidden = keys.length > 0;
        el('keyList').hidden = !keys.length;
        el('keyList').innerHTML = keys.map((k) => `<li>
            <div class="m-list-main">
                <span class="m-list-title">${esc(k.name)}</span>
                <span class="m-hint"><span class="m-mono">${esc(k.key_prefix)}…</span> · created ${esc(when(k.created_at))} · last used ${esc(when(k.last_used_at))}</span>
            </div>
            <button type="button" data-click="AppKeysPage.revoke" data-args="${mateActions.attr([k.id])}"
                class="m-btn m-btn-ghost m-btn-danger m-btn-sm" aria-label="Revoke ${esc(k.name)}">Revoke</button>
        </li>`).join('');
    }

    function openKeys(id) {
        shown = id;
        el('keyName').value = '';
        hideKey();
        drawKeys();
        mateDialog.open('keysModal', { focus: 'keyName', onClose: hideKey });
    }

    function hideKey() {
        el('newKey').hidden = true;
        el('newKeyText').textContent = '';
    }

    function closeKeys() { mateDialog.close('keysModal'); }

    async function createKey(event) {
        event.preventDefault();
        el('keySubmit').disabled = true;
        try {
            const res = await call(`${API}/${shown}/keys`, 'POST', { name: el('keyName').value.trim() });
            el('newKeyText').textContent = res.secret;
            el('newKey').hidden = false;
            el('keyName').value = '';
            await load();
            drawKeys();
        } catch (err) {
            showNotification(err.message, 'error');
        } finally {
            el('keySubmit').disabled = false;
        }
    }

    function copyKey() {
        navigator.clipboard.writeText(el('newKeyText').textContent).then(() => showNotification('Key copied'));
    }

    async function revoke(keyId) {
        const app = apps.find((a) => a.id === shown);
        const key = app && app.keys.find((k) => k.id === keyId);
        if (!key) return;
        if (!await showConfirm(`Revoke ${key.name}? Versions of the app that send it stop working at once. Last used: ${when(key.last_used_at)}.`,
                               'Revoke key', 'Revoke', 'Cancel', 'danger')) return;
        try {
            await call(`${API}/${shown}/keys/${keyId}`, 'DELETE');
            showNotification('Key revoked');
            await load();
            drawKeys();
        } catch (err) {
            showNotification(err.message, 'error');
        }
    }

    document.addEventListener('DOMContentLoaded', init);
    return { closeApp, closeKeys, copyKey, openEdit, openKeys, openNew, remove, revoke };
})();

window.AppKeysPage = AppKeysPage;
