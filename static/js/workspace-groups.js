/**
 * Models and keys → Model groups (server/workspace_model_routes.py).
 *
 * Each group with the list its agents go by: the group's, or one the workspace keeps for
 * itself. The dialog edits the workspace's own list and sends it whole on Save; the
 * server checks it as the group's list is checked. "Use the group's" drops it.
 */

// Handlers this file's markup calls through data-click (csp-actions.js)
mateActions.allow('WorkspaceGroups.edit', 'WorkspaceGroups.useGroups', 'WorkspaceGroups.save',
                  'WorkspaceGroups.close');
const WorkspaceGroups = (function () {
    'use strict';

    const API = '/dashboard/api/workspace-models';
    const NEEDS = { tools: 'calls tools', images: 'reads images' };
    const el = (id) => document.getElementById(id);
    const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

    let groups = [];
    let editing = null;   // the group in the dialog
    let models = [];      // [{model, confirmed, known, ownRefusal}]

    async function call(url, method, body) {
        const r = await fetch(url, {
            method, credentials: 'same-origin',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${r.status})`);
        return data;
    }

    async function load() {
        try {
            groups = (await call(`${API}/groups`, 'GET')).groups;
            render();
        } catch (e) {
            el('groupsBody').innerHTML = `<tr><td colspan="4" class="px-3 py-4 text-xs text-center text-red-600">${esc(e.message)}</td></tr>`;
        }
    }

    function _list(names) {
        return names.length ? names.map((m) => `<span class="font-mono">${esc(m)}</span>`).join(', ') : '—';
    }

    function render() {
        el('groupsBody').innerHTML = groups.map((g) => {
            const own = Array.isArray(g.own_models);
            const list = own
                ? `<span class="font-medium">This workspace's:</span> ${_list(g.own_models.map((m) => m.model))}`
                : `<span class="text-gray-500 dark:text-gray-400">The group's:</span> ${_list(g.platform_models.map((m) => m.model))}`;
            const answers = g.answers
                ? `<span class="font-mono">${esc(g.answers)}</span>`
                : `<span class="text-red-600 dark:text-red-400">${esc(g.reason || 'none')}</span>`;
            const args = mateActions.attr([g.name]);
            return `<tr>
                <td class="px-3 py-1.5 text-xs text-gray-900 dark:text-white" data-label="Group">${esc(g.label)}
                    <div class="font-mono text-gray-500 dark:text-gray-400">${esc(g.model_name)}</div></td>
                <td class="px-3 py-1.5 text-xs text-gray-700 dark:text-gray-300" data-label="List in use">${list}</td>
                <td class="px-3 py-1.5 text-xs text-gray-700 dark:text-gray-300" data-label="Answers now">${answers}</td>
                <td class="px-3 py-1.5 text-xs font-medium whitespace-nowrap" data-label="Actions">
                    <button type="button" data-click="WorkspaceGroups.edit" data-args="${args}" class="text-blue-600 dark:text-blue-400 hover:underline px-2 min-h-[44px]" aria-label="Edit this workspace's list for ${esc(g.label)}"><i class="fas fa-edit" aria-hidden="true"></i> Edit</button>
                    ${own ? `<button type="button" data-click="WorkspaceGroups.useGroups" data-args="${args}" class="text-gray-600 dark:text-gray-300 hover:underline px-2 min-h-[44px]">Use the group's</button>` : ''}
                </td>
            </tr>`;
        }).join('') || '<tr><td colspan="4" class="px-3 py-4 text-xs text-center text-gray-500 dark:text-gray-400">No model groups on this installation.</td></tr>';
    }

    function _needed() {
        return Object.keys(NEEDS).filter((need) => editing && editing[`needs_${need}`]);
    }

    async function _check(model) {
        const found = await call(`${API}/check?${new URLSearchParams({ model })}`, 'GET');
        return { model: found.model, known: found.known, ownRefusal: found.own_server_refusal };
    }

    async function edit(name) {
        editing = groups.find((g) => g.name === name);
        // A copy of the group's list keeps what its administrator confirmed
        const start = Array.isArray(editing.own_models) ? editing.own_models : editing.platform_models;
        el('wsGroupTitle').textContent = `This workspace's list for ${editing.label}`;
        el('wsGroupNote').textContent = editing.own_servers_only
            ? 'Own servers only: every model has to run on an endpoint of this server\'s own network.' : '';
        _error('');
        el('wsGroupAdd').value = '';
        models = [];
        showModels();
        mateDialog.open('wsGroupDialog', { focus: 'wsGroupAdd' });
        try {
            const checked = await Promise.all(start.map((m) => _check(m.model)));
            models = checked.map((c, i) => ({ ...c, confirmed: (start[i].confirmed || []).slice() }));
            showModels();
        } catch (e) { _error(e.message); }
    }

    function showModels() {
        const last = models.length - 1;
        el('wsGroupEmpty').hidden = models.length > 0;
        el('wsGroupModels').innerHTML = models.map((m, i) => {
            const button = (action, label, icon, off) =>
                `<button type="button" class="m-btn m-btn-ghost m-btn-icon" data-row="${i}" data-action="${action}" ` +
                `aria-label="${label} ${esc(m.model)}" title="${label}"${off ? ' disabled' : ''}><i class="fas ${icon}" aria-hidden="true"></i></button>`;
            const abilities = _needed().map((need) => {
                if (m.known && m.known[need] === true) return `<span class="m-badge m-badge-success">${NEEDS[need]}</span>`;
                if (m.known && m.known[need] === false) return `<span class="m-badge m-badge-danger">not: ${NEEDS[need]}</span>`;
                const said = m.confirmed.includes(need) ? ' checked' : '';
                return `<label class="m-check"><input type="checkbox" data-row="${i}" data-need="${need}"${said}>It ${NEEDS[need]} (LiteLLM doesn't say)</label>`;
            });
            if (editing.own_servers_only && m.ownRefusal) {
                abilities.push(`<span class="m-badge m-badge-danger" title="${esc(m.ownRefusal)}">not on your own servers</span>`);
            }
            return `<li><div class="m-list-main"><span class="m-mono">${esc(m.model)}</span><div class="m-row">${abilities.join('')}</div></div>` +
                button('up', 'Move up', 'fa-arrow-up', i === 0) + button('down', 'Move down', 'fa-arrow-down', i === last) +
                button('remove', 'Remove', 'fa-times', false) + '</li>';
        }).join('');
    }

    function _onRowClick(event) {
        const button = event.target.closest('button[data-action]');
        if (!button) return;
        const row = Number(button.dataset.row);
        const [model] = models.splice(row, 1);
        if (button.dataset.action !== 'remove') {
            models.splice(button.dataset.action === 'up' ? row - 1 : row + 1, 0, model);
        }
        showModels();
    }

    function _onConfirm(event) {
        const { row, need } = event.target.dataset;
        if (!need) return;
        const model = models[Number(row)];
        model.confirmed = model.confirmed.filter((n) => n !== need);
        if (event.target.checked) model.confirmed.push(need);
    }

    async function add(event) {
        if (event) event.preventDefault();
        const input = el('wsGroupAdd');
        const name = input.value.trim();
        if (!name) return true;
        _error('');
        try {
            const found = await _check(name);
            if (models.some((m) => m.model === found.model)) throw new Error(`${found.model} is in the list already`);
            models.push({ ...found, confirmed: [] });
            input.value = '';
            showModels();
            return true;
        } catch (e) {
            _error(e.message);
            return false;
        }
    }

    async function save() {
        if (!await add()) return;
        el('wsGroupSave').disabled = true;
        try {
            await call(`${API}/groups/${encodeURIComponent(editing.name)}`, 'PUT',
                       { models: models.map(({ model, confirmed }) => ({ model, confirmed })) });
            close();
            showNotification(`This workspace's list for ${editing.label} saved`, 'success');
            load();
        } catch (e) {
            _error(e.message);
        } finally {
            el('wsGroupSave').disabled = false;
        }
    }

    async function useGroups(name) {
        const group = groups.find((g) => g.name === name);
        const sure = await showConfirm(`Drop this workspace's list for ${group.label}? Its agents on ${group.model_name} go by the group's list again.`,
                                       "Use the group's list", "Use the group's", 'Cancel');
        if (!sure) return;
        try {
            await call(`${API}/groups/${encodeURIComponent(name)}`, 'PUT', { models: null });
            showNotification(`${group.label} uses the group's list again`, 'success');
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    function close() {
        mateDialog.close('wsGroupDialog');
    }

    function _error(message) {
        el('wsGroupError').textContent = message;
        el('wsGroupError').hidden = !message;
    }

    document.addEventListener('DOMContentLoaded', function () {
        el('wsGroupAddForm').addEventListener('submit', add);
        el('wsGroupModels').addEventListener('click', _onRowClick);
        el('wsGroupModels').addEventListener('change', _onConfirm);
        load();
    });

    return { edit, useGroups, save, close };
})();

// data-click handlers are looked up on window
window.WorkspaceGroups = WorkspaceGroups;
