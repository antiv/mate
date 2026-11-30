/**
 * Models and keys page — MATE Dashboard (GET /dashboard/api/workspace-models): the
 * workspace's own provider keys, the image model its agents use, and, with
 * workspace-groups.js, its own lists for model groups.
 */
(function () {
    mateActions.allow('deleteKey');

    const API = '/dashboard/api/workspace-models';
    let state = {keys: [], providers: [], image_model: {}, can_manage_keys: false};

    const esc = MateTable.esc;

    async function call(url, method, body) {
        const r = await fetch(url, {
            method, credentials: 'same-origin',
            headers: body ? {'Content-Type': 'application/json'} : {},
            body: body ? JSON.stringify(body) : undefined,
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `Request failed (${r.status})`);
        return data;
    }

    function render() {
        const manage = state.can_manage_keys && state.can_store_keys;
        document.getElementById('keyForm').hidden = !manage;
        const select = document.getElementById('keyProvider');
        if (!select.options.length) {
            select.innerHTML = state.providers.map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join('');
            select.addEventListener('change', placeholder);
            placeholder();
        }
        document.getElementById('platformKeysNote').textContent = state.may_use_platform_keys
            ? "A model this workspace has no key for uses the installation's key."
            : "This workspace doesn't use the installation's keys: a model it has no key for fails.";
        if (!state.can_manage_keys) {
            document.getElementById('keysHint').textContent = 'Only an owner of the workspace changes its keys.';
        } else if (!state.can_store_keys) {
            document.getElementById('keysHint').textContent = "This server can't store keys until MATE_SECRET_KEY is set.";
        }
        document.getElementById('keysBody').innerHTML = state.keys.map(k => `<tr>
                <td class="m-cell-strong">${esc(k.provider)}</td>
                <td class="m-mono">${k.readable ? esc(k.key) || '—' : '<span class="m-tone-danger">can\'t be read: enter it again</span>'}</td>
                <td class="m-cell-break">${esc(k.base_url || '')}</td>
                <td class="m-cell-nowrap">${esc((k.updated_at || '').slice(0, 10))} ${esc(k.updated_by || '')}</td>
                <td class="is-right">${state.can_manage_keys
                    ? `<button type="button" data-click="deleteKey" data-args="${mateActions.attr([k.provider])}" class="m-btn m-btn-ghost m-btn-danger m-btn-sm"><i class="fas fa-trash" aria-hidden="true"></i>Delete</button>` : ''}</td>
            </tr>`).join('') || '<tr class="m-table-empty"><td colspan="5">No keys of its own.</td></tr>';
        const image = state.image_model || {};
        document.getElementById('imageModel').value = image.own || '';
        const source = {workspace: 'this workspace', dashboard: "the installation's Settings page",
                        IMAGE_MODEL: 'the IMAGE_MODEL variable', 'default': 'the built-in default'}[image.source] || image.source;
        document.getElementById('imageInUse').textContent = image.effective ? `In use: ${image.effective}, from ${source}.` : '';
    }

    function placeholder() {
        const p = state.providers.find(x => x.name === document.getElementById('keyProvider').value);
        document.getElementById('keyBaseUrl').placeholder = p && p.base_url ? p.base_url : 'required, e.g. https://ollama.example.com';
    }

    async function load() {
        try {
            state = await call(API, 'GET');
            render();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    document.getElementById('keyForm').addEventListener('submit', async function (event) {
        event.preventDefault();
        const provider = document.getElementById('keyProvider').value;
        try {
            await call(`${API}/keys`, 'PUT', {provider, api_key: document.getElementById('keyValue').value,
                                              base_url: document.getElementById('keyBaseUrl').value});
            document.getElementById('keyValue').value = '';
            document.getElementById('keyBaseUrl').value = '';
            showNotification(`Key for ${provider} saved`);
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    });

    window.deleteKey = async function (provider) {
        if (!await showConfirm(`Delete this workspace's key for ${provider}? Its models then use the installation's key, or fail if this workspace may not use it.`,
                               'Delete key', 'Delete', 'Cancel', 'danger')) return;
        try {
            await call(`${API}/keys/${encodeURIComponent(provider)}`, 'DELETE');
            showNotification(`Key for ${provider} deleted`);
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    };

    document.getElementById('imageForm').addEventListener('submit', async function (event) {
        event.preventDefault();
        try {
            await call(`${API}/image-model`, 'PUT', {model: document.getElementById('imageModel').value});
            showNotification('Image model saved');
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    });

    load();
})();
