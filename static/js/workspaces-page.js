/**
 * Workspaces page — MATE Dashboard, for platform administrators
 * (GET /dashboard/api/platform/workspaces). Every workspace, loaded whole, with its
 * owners, size, usage and what it may use; a dialog creates or edits one, and a row
 * suspends, resumes or closes it.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('WorkspacesPage.create', 'WorkspacesPage.edit', 'WorkspacesPage.close',
                  'WorkspacesPage.suspend', 'WorkspacesPage.resume', 'WorkspacesPage.closeWorkspace');
const WorkspacesPage = (function () {
    'use strict';

    const API = '/dashboard/api/platform/workspaces';
    const esc = MateTable.esc;
    const FEATURE_LABELS = { code: 'Code', server_credentials: 'Server credentials', email: 'Email' };
    const STATUS_BADGES = { open: 'm-badge-success', suspended: 'm-badge-warning', closed: '' };

    let workspaces = [];
    let table = null;
    let ownersLoaded = false;
    let knownUsers = new Set();

    async function call(url, method, body) {
        const r = await fetch(url, {
            method, credentials: 'same-origin',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `Request failed (${r.status})`);
        return data;
    }

    function init() {
        table = new MateTable(document.getElementById('workspacesTable'), {
            noun: ['workspace', 'workspaces'],
            label: 'Workspaces',
            empty: 'No workspaces.',
            sort: { key: 'name', dir: 'asc' },
            columns: [
                { key: 'name', label: 'Name', render: _name, search: (w) => `${w.name} ${w.slug}` },
                { key: 'status', label: 'Status', render: (w) => `<span class="m-badge ${STATUS_BADGES[w.status] || ''}">${esc(w.status)}</span>` },
                { key: 'owners', label: 'Owners', value: (w) => w.owners.concat(w.invited_owners).join(', '), render: _owners },
                { key: 'members', label: 'Members', align: 'right', searchable: false },
                { key: 'projects', label: 'Projects', align: 'right', searchable: false },
                { key: 'usage', label: 'Usage (30 days)', align: 'right', searchable: false,
                  value: (w) => w.usage.tokens, render: _usage },
                { key: 'allow_platform_keys', label: 'Platform keys', render: _keys,
                  search: (w) => (w.provider_keys || []).join(' ') },
                { key: 'platform_features', label: 'Features', sortable: false,
                  value: (w) => w.platform_features.map((f) => FEATURE_LABELS[f] || f).join(' '), render: _features },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        document.getElementById('workspaceForm').addEventListener('submit', _save);
        document.getElementById('wsName').addEventListener('input', _suggestSlug);
        document.getElementById('wsSlug').addEventListener('input', function () { this.dataset.edited = '1'; });
        load();
    }

    function _name(w) {
        return `<span class="m-cell-strong">${esc(w.name)}</span>`
            + (w.is_default ? ' <span class="m-badge m-badge-accent">default</span>' : '')
            + `<span class="m-cell-sub m-mono">${esc(w.slug)}</span>`;
    }

    function _owners(w) {
        const all = w.owners.map((o) => esc(o))
            .concat(w.invited_owners.map((e) => `${esc(e)} <span class="m-muted">(invited)</span>`));
        return all.join('<br>') || '—';
    }

    function _usage(w) {
        return `${esc(w.usage.tokens.toLocaleString())} tokens<span class="m-cell-sub">$${esc(w.usage.cost_usd.toFixed(2))}</span>`;
    }

    function _keys(w) {
        const own = (w.provider_keys || []).length ? `<span class="m-cell-sub">own: ${esc(w.provider_keys.join(', '))}</span>` : '';
        return `${w.allow_platform_keys ? 'Yes' : 'No'}${own}`;
    }

    function _features(w) {
        return w.platform_features.map((f) => `<span class="m-badge m-badge-violet">${esc(FEATURE_LABELS[f] || f)}</span>`).join(' ') || '—';
    }

    // Icons alone: a row has up to three, beside eight columns
    function _button(action, w, icon, label, danger) {
        return `<button type="button" data-click="WorkspacesPage.${action}" data-args="${mateActions.attr([w.id])}"
            class="m-btn m-btn-ghost m-btn-icon${danger ? ' m-btn-danger' : ''}" title="${label}"
            aria-label="${esc(`${label} ${w.name}`)}"><i class="fas ${icon}" aria-hidden="true"></i></button>`;
    }

    function _actions(w) {
        const buttons = [];
        if (w.status !== 'closed') buttons.push(_button('edit', w, 'fa-edit', 'Edit'));
        if (w.status === 'open' && !w.is_default) buttons.push(_button('suspend', w, 'fa-pause', 'Suspend'));
        if (w.status === 'suspended') buttons.push(_button('resume', w, 'fa-play', 'Resume'));
        if (w.status !== 'closed' && !w.is_default) buttons.push(_button('closeWorkspace', w, 'fa-ban', 'Close', true));
        return `<span class="m-cell-actions">${buttons.join('')}</span>`;
    }

    async function load() {
        try {
            workspaces = (await call(API, 'GET')).workspaces;
            table.setRows(workspaces);
        } catch (e) {
            table.setError(e.message);
        }
    }

    async function _loadOwners() {
        if (ownersLoaded) return;
        try {
            const users = (await call('/dashboard/api/users', 'GET')).users;
            knownUsers = new Set(users.map((u) => u.user_id));
            document.getElementById('wsOwnerOptions').innerHTML = users
                .filter((u) => !u.user_id.startsWith('widget_') && !u.roles.includes('widget') && !u.roles.includes('pending'))
                .map((u) => `<option value="${esc(u.user_id)}">${esc(u.display_name || u.email || '')}</option>`).join('');
            ownersLoaded = true;
        } catch (e) { /* the owner can still be typed */ }
    }

    function _open(w) {
        document.getElementById('workspaceForm').reset();
        delete document.getElementById('wsSlug').dataset.edited;
        document.getElementById('wsId').value = w ? w.id : '';
        document.getElementById('workspaceModalTitle').textContent = w ? `Edit ${w.name}` : 'New Workspace';
        document.getElementById('wsCreateOnly').hidden = !!w;
        document.getElementById('wsSlug').required = !w;
        document.getElementById('wsOwner').required = !w;
        document.getElementById('wsName').value = w ? w.name : '';
        // The default workspace always may use platform keys and keeps every feature (the route refuses a change)
        document.getElementById('wsPlatformKeys').checked = w ? w.allow_platform_keys : true;
        document.getElementById('wsPlatformKeys').disabled = !!(w && w.is_default);
        const features = w ? w.platform_features : [];
        document.querySelectorAll('.ws-feature').forEach((box) => {
            box.checked = features.includes(box.value);
            box.disabled = !!(w && w.is_default);
        });
        mateDialog.open('workspaceModal', { focus: 'wsName' });
    }

    function create() { _loadOwners(); _open(null); }
    function edit(id) { _open(workspaces.find((w) => w.id === id)); }
    function close() { mateDialog.close('workspaceModal'); }

    async function _changeState(id, verb, message, type) {
        const w = workspaces.find((x) => x.id === id);
        const label = verb.charAt(0).toUpperCase() + verb.slice(1);
        if (!await showConfirm(message.replace('{name}', w.name), `${label} workspace`, label, 'Cancel', type)) return;
        try {
            await call(`${API}/${id}/${verb}`, 'POST');
            showNotification(`Workspace ${w.name}: ${verb} done`);
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    const suspend = (id) => _changeState(id, 'suspend',
        'Suspend "{name}"? Its dashboard, tokens, agents, widgets, Slack, triggers and alert rules stop until you resume it.', 'warning');
    const resume = (id) => _changeState(id, 'resume', 'Resume "{name}"?', 'warning');
    const closeWorkspace = (id) => _changeState(id, 'close',
        'Close "{name}" for good? It stops like a suspended workspace and can\'t be reopened.', 'danger');

    async function _save(event) {
        event.preventDefault();
        const id = document.getElementById('wsId').value;
        const body = { name: document.getElementById('wsName').value.trim() };
        if (!workspaces.some((w) => String(w.id) === id && w.is_default)) {
            body.allow_platform_keys = document.getElementById('wsPlatformKeys').checked;
            body.platform_features = [...document.querySelectorAll('.ws-feature:checked')].map((b) => b.value);
        }
        if (!id) {
            body.slug = document.getElementById('wsSlug').value.trim();
            // An address that is no user's id is invited as the owner
            const owner = document.getElementById('wsOwner').value.trim();
            if (owner.includes('@') && !knownUsers.has(owner)) body.owner_email = owner;
            else body.owner = owner;
        }
        const button = document.getElementById('wsSubmit');
        button.disabled = true;
        try {
            const result = await call(id ? `${API}/${id}` : API, id ? 'PUT' : 'POST', body);
            showNotification(id ? 'Workspace updated' : 'Workspace created');
            if (result.invitation) {
                document.getElementById('ownerInviteNote').textContent = result.invitation.emailed
                    ? `${body.name}: the owner invitation was emailed to ${body.owner_email}. The link, in case it doesn't arrive:`
                    : `${body.name}: send this owner invitation to ${body.owner_email}. It is shown once:`;
                document.getElementById('ownerInviteLink').value = result.invitation.link;
                document.getElementById('ownerInvite').hidden = false;
            }
            close();
            load();
        } catch (err) { showNotification(err.message, 'error'); }
        finally { button.disabled = false; }
    }

    // Suggest a slug from the name while creating
    function _suggestSlug() {
        if (document.getElementById('wsId').value) return;
        const slug = document.getElementById('wsSlug');
        if (slug.dataset.edited) return;
        slug.value = this.value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40).replace(/-+$/, '');
    }

    document.addEventListener('DOMContentLoaded', init);
    return { create, edit, close, suspend, resume, closeWorkspace };
})();

window.WorkspacesPage = WorkspacesPage;
