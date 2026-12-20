/**
 * Users page — MATE Dashboard, for platform administrators. The users come with the
 * page (#usersData) and are searched, filtered, sorted and paged here. ?role=pending
 * (the link in a new sign-up's notification) opens it filtered to that role.
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('UsersPage.openCreate', 'UsersPage.closeCreate', 'UsersPage.edit', 'UsersPage.closeEdit',
                  'UsersPage.remove', 'UsersPage.cleanup', 'UsersPage.refilter');
const UsersPage = (function () {
    'use strict';

    const esc = MateTable.esc;
    const PROVIDERS = {
        google: '<span class="m-badge m-badge-accent"><i class="fab fa-google" aria-hidden="true"></i>Google</span>',
        github: '<span class="m-badge"><i class="fab fa-github" aria-hidden="true"></i>GitHub</span>',
        local: '<span class="m-badge m-badge-violet"><i class="fas fa-key" aria-hidden="true"></i>Local</span>',
    };

    let users = [];
    let table = null;

    function init() {
        try {
            users = JSON.parse(document.getElementById('usersData').textContent) || [];
        } catch (e) {
            users = [];
        }
        _fillRoles();
        table = new MateTable(document.getElementById('usersTable'), {
            noun: ['user', 'users'],
            label: 'Users',
            empty: 'No users yet.',
            search: { placeholder: 'Search user ID, name or email' },
            filters: document.getElementById('userFilters'),
            filter: _matches,
            columns: [
                { key: 'user_id', label: 'User ID', render: _userId },
                { key: 'display_name', label: 'Name / Email', value: (u) => u.display_name || u.email || '',
                  search: (u) => [u.display_name, u.email].filter(Boolean).join(' '), render: _nameEmail },
                { key: 'oauth_provider', label: 'Provider', searchable: false, value: _provider,
                  render: (u) => PROVIDERS[_provider(u)] || PROVIDERS.local },
                { key: 'roles', label: 'Platform roles', searchable: false, value: (u) => u.roles.join(', '),
                  render: (u) => u.roles.map((r) => `<span class="m-badge m-badge-accent">${esc(r)}</span>`).join(' ') },
                { key: 'profile_data', label: 'Profile', searchable: false, value: (u) => (u.profile_data ? 1 : 0),
                  render: (u) => (u.profile_data ? '<span class="m-badge m-badge-success"><i class="fas fa-check" aria-hidden="true"></i>Set</span>' : '—') },
                { key: 'created_at', label: 'Created', searchable: false, className: 'm-cell-nowrap',
                  render: (u) => esc(formatDateTime(u.created_at)) },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        table.setRows(users);
        document.getElementById('createUserForm').addEventListener('submit', _create);
        document.getElementById('editUserForm').addEventListener('submit', _update);
        document.getElementById('editUserFacts').addEventListener('click', (event) => {
            const button = event.target.closest('[data-delete-fact]');
            if (button) _deleteFact(button);
        });
    }

    function _provider(u) {
        return u.oauth_provider || 'local';
    }

    // The roles the users have, and the one in ?role= even when nobody has it yet
    function _fillRoles() {
        const wanted = new URLSearchParams(window.location.search).get('role') || '';
        const roles = new Set(users.flatMap((u) => u.roles));
        if (wanted) roles.add(wanted);
        const select = document.getElementById('filterRole');
        [...roles].sort().forEach((r) => select.add(new Option(r, r)));
        select.value = wanted;
    }

    function _matches(u) {
        const provider = document.getElementById('filterProvider').value;
        const role = document.getElementById('filterRole').value;
        return (!provider || _provider(u) === provider) && (!role || u.roles.includes(role));
    }

    function _userId(u) {
        return `<button type="button" class="m-link m-cell-strong" data-click="UsersPage.edit"
            data-args="${mateActions.attr([u.user_id])}">${esc(u.user_id)}</button>`;
    }

    function _nameEmail(u) {
        if (!u.display_name && !u.email) return '—';
        const email = u.email && u.email !== u.user_id ? u.email : '';
        return (u.display_name ? esc(u.display_name) : '') + (email ? `<span class="m-cell-sub">${esc(email)}</span>` : '');
    }

    function _actions(u) {
        const args = mateActions.attr([u.user_id]);
        return `<span class="m-cell-actions">
            <button type="button" data-click="UsersPage.edit" data-args="${args}" class="m-btn m-btn-ghost m-btn-sm">
                <i class="fas fa-edit" aria-hidden="true"></i>Edit</button>
            <button type="button" data-click="UsersPage.remove" data-args="${args}" class="m-btn m-btn-ghost m-btn-danger m-btn-sm">
                <i class="fas fa-trash" aria-hidden="true"></i>Delete</button>
        </span>`;
    }

    function refilter() {
        table.reload();
    }

    // ── Dialogs ──────────────────────────────────────────────

    function openCreate() {
        document.getElementById('createUserForm').reset();
        mateDialog.open('createUserModal', { focus: 'userId' });
    }

    function closeCreate() { mateDialog.close('createUserModal'); }

    function edit(userId) {
        const user = users.find((u) => u.user_id === userId);
        if (!user) { showNotification('User not found', 'error'); return; }
        document.getElementById('editUserId').value = userId;
        document.getElementById('editUserIdDisplay').value = userId;
        document.getElementById('editUserDisplayName').value = user.display_name || '';
        document.getElementById('editUserEmail').value = user.email || '';
        document.getElementById('editUserRoles').value = user.roles.join(', ');
        document.getElementById('editUserProfile').value = user.profile_data || '';
        _loadFacts(userId);
        document.getElementById('editUserProviderBadge').innerHTML = PROVIDERS[_provider(user)] || PROVIDERS.local;
        mateDialog.open('editUserModal', { focus: 'editUserRoles' });
    }

    function closeEdit() { mateDialog.close('editUserModal'); }

    // The user's profile facts, of every root agent in every workspace (server/memory_routes.py, profile_router)
    const factsUrl = (userId, suffix) => `/dashboard/api/users/${encodeURIComponent(userId)}/profile-facts${suffix || ''}`;

    async function _loadFacts(userId) {
        const list = document.getElementById('editUserFacts');
        list.textContent = 'Loading…';
        try {
            const res = await fetch(factsUrl(userId), { credentials: 'same-origin' });
            if (!res.ok) { list.textContent = res.status === 404 ? 'None.' : 'Could not load the facts.'; return; }
            const facts = (await res.json()).facts || [];
            if (!facts.length) { list.textContent = 'None.'; return; }
            list.innerHTML = facts.map((f) => `<li class="m-row" data-fact="${esc(f.id)}">
                <span class="m-badge">${esc(f.workspace || `Workspace ${f.workspace_id}`)} · ${esc(f.agent)}</span>
                <span>${esc(f.content)}</span>
                <button type="button" class="m-btn m-btn-secondary m-btn-sm" data-delete-fact="${esc(f.id)}"
                        aria-label="Delete this fact">Delete</button></li>`).join('');
        } catch (e) { list.textContent = 'Could not load the facts.'; }
    }

    async function _deleteFact(button) {
        const userId = document.getElementById('editUserId').value;
        button.disabled = true;
        try {
            const res = await fetch(factsUrl(userId, `/${encodeURIComponent(button.dataset.deleteFact)}`),
                                    { method: 'DELETE', credentials: 'same-origin' });
            if (res.ok) { showNotification('Fact deleted'); _loadFacts(userId); }
            else { showNotification('Failed to delete the fact', 'error'); button.disabled = false; }
        } catch (e) { showNotification('Failed to delete the fact', 'error'); button.disabled = false; }
    }

    async function _submit(button, busyText, request) {
        const text = button.textContent;
        button.disabled = true;
        button.textContent = busyText;
        try {
            await request();
        } finally {
            button.disabled = false;
            button.textContent = text;
        }
    }

    async function _create(event) {
        event.preventDefault();
        const fd = new FormData();
        fd.append('user_id', document.getElementById('userId').value);
        const roles = document.getElementById('userRoles').value;
        fd.append('roles', JSON.stringify(roles ? roles.split(',').map((r) => r.trim()) : ['user']));
        await _submit(document.getElementById('createUserSubmitBtn'), 'Creating…', async () => {
            try {
                const res = await (await fetch('/dashboard/api/users', { method: 'POST', credentials: 'same-origin', body: fd })).json();
                if (res.success) { showNotification('User created successfully'); closeCreate(); location.reload(); }
                else showNotification(res.message || 'Failed to create user', 'error');
            } catch (e) { showNotification('Error creating user', 'error'); }
        });
    }

    async function _update(event) {
        event.preventDefault();
        const userId = document.getElementById('editUserId').value;
        const fd = new FormData();
        const roles = document.getElementById('editUserRoles').value;
        fd.append('roles', JSON.stringify(roles ? roles.split(',').map((r) => r.trim()).filter(Boolean) : []));
        const profile = document.getElementById('editUserProfile').value;
        if (profile.trim()) fd.append('profile_data', profile);
        else fd.append('clear_profile', '1');
        await _submit(document.getElementById('editUserSubmitBtn'), 'Updating…', async () => {
            try {
                const res = await (await fetch(`/dashboard/api/users/${encodeURIComponent(userId)}`,
                                               { method: 'PUT', credentials: 'same-origin', body: fd })).json();
                if (res.success) { showNotification('User updated successfully'); closeEdit(); location.reload(); }
                else showNotification(res.message || 'Failed to update user', 'error');
            } catch (e) { showNotification('Error updating user', 'error'); }
        });
    }

    async function remove(userId) {
        if (!await showConfirm(`Are you sure you want to delete user "${userId}"?`, 'Delete user', 'Delete', 'Cancel', 'danger')) return;
        try {
            const res = await (await fetch(`/dashboard/api/users/${encodeURIComponent(userId)}`,
                                           { method: 'DELETE', credentials: 'same-origin' })).json();
            if (res.success) { showNotification('User deleted successfully'); location.reload(); }
            else showNotification(res.message || 'Failed to delete user', 'error');
        } catch (e) { showNotification('Error deleting user', 'error'); }
    }

    async function cleanup() {
        const ttlDays = prompt('Enter TTL in days for temporary users (empty to use system default, e.g. 5):', '5');
        if (ttlDays === null) return;
        let url = '/dashboard/api/users/cleanup';
        if (ttlDays.trim()) {
            const parsed = parseInt(ttlDays.trim(), 10);
            if (isNaN(parsed) || parsed < 0) {
                showNotification('Invalid number of days', 'error');
                return;
            }
            url += `?ttl_days=${parsed}`;
        }
        if (!await showConfirm('Are you sure you want to clean up inactive temporary users?', 'Clean up users', 'Clean up', 'Cancel', 'danger')) return;
        try {
            showNotification('Running user cleanup...', 'info');
            const res = await (await fetch(url, { method: 'POST', credentials: 'same-origin' })).json();
            if (res.success) {
                showNotification(`Cleanup successful. Removed ${res.removed_users} inactive users.`);
                setTimeout(() => location.reload(), 1500);
            } else {
                showNotification(res.error || 'Failed to run cleanup', 'error');
            }
        } catch (e) { showNotification('Error triggering cleanup', 'error'); }
    }

    document.addEventListener('DOMContentLoaded', init);
    return { openCreate, closeCreate, edit, closeEdit, remove, cleanup, refilter };
})();

window.UsersPage = UsersPage;
