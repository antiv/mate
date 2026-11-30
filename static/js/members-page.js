/**
 * Members page — MATE Dashboard (server/member_routes.py, server/invitation_routes.py).
 *
 * The workspace's members, loaded whole: an owner changes a member's role and agent
 * roles in the row and saves it, or removes the member. Below, the open invitations,
 * and the form that makes one.
 */

// Handlers this page's markup calls through data-click (csp-actions.js)
mateActions.allow('MembersPage.save', 'MembersPage.remove', 'MembersPage.revoke');
const MembersPage = (function () {
    'use strict';

    const API = '/dashboard/api/members';
    const INVITATIONS = '/dashboard/api/invitations';
    const esc = MateTable.esc;

    let state = { members: [], me: null, roles: [], can_manage: false };
    let invitations = { invitations: [], roles: [], can_manage: false, emails: false };
    let members = null;
    let invites = null;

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
        members = new MateTable(document.getElementById('membersTable'), {
            noun: ['member', 'members'],
            label: 'Members',
            empty: 'No members.',
            sort: { key: 'user_id', dir: 'asc' },
            columns: [
                { key: 'user_id', label: 'Member', render: _who,
                  search: (m) => [m.user_id, m.display_name, m.email].filter(Boolean).join(' ') },
                { key: 'role', label: 'Role', render: _role },
                { key: 'agent_roles', label: 'Agent roles', value: (m) => m.agent_roles.join(', '), render: _agentRoles },
                { key: 'joined_at', label: 'Joined', className: 'm-cell-nowrap', value: (m) => (m.joined_at || '').slice(0, 10) },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        invites = new MateTable(document.getElementById('invitationsTable'), {
            noun: ['invitation', 'invitations'],
            label: 'Open invitations',
            empty: 'No open invitations.',
            search: false,
            columns: [
                { key: 'email', label: 'Email', className: 'm-cell-strong' },
                { key: 'role', label: 'Role' },
                { key: 'invited_by', label: 'Invited by' },
                { key: 'expires_at', label: 'Expires', className: 'm-cell-nowrap', render: _expires },
                { label: 'Actions', align: 'right', render: _revokeButton },
            ],
        });
        document.getElementById('inviteForm').addEventListener('submit', _invite);
        document.getElementById('inviteLinkCopy').addEventListener('click', _copyLink);
        load();
        loadInvitations();
    }

    // ── Members ──────────────────────────────────────────────

    // A row's controls are named by the member's place in state.members, which holds
    // while the table is searched and sorted; a user id can hold characters an id can't
    function _index(m) {
        return state.members.indexOf(m);
    }

    function _who(m) {
        const you = m.user_id === state.me ? ' <span class="m-muted">(you)</span>' : '';
        const other = m.display_name || (m.email && m.email !== m.user_id ? m.email : '');
        return `<span class="m-cell-strong">${esc(m.user_id)}</span>${you}`
            + (other ? `<span class="m-cell-sub">${esc(other)}</span>` : '');
    }

    function _role(m) {
        if (!state.can_manage) return esc(m.role);
        const i = _index(m);
        return `<select id="role-${i}" class="m-input m-input-sm" aria-label="Role of ${esc(m.user_id)}">${
            state.roles.map((r) => `<option value="${esc(r)}"${r === m.role ? ' selected' : ''}>${esc(r)}</option>`).join('')
        }</select>`;
    }

    function _agentRoles(m) {
        if (!state.can_manage) return esc(m.agent_roles.join(', ')) || '—';
        const i = _index(m);
        return `<input id="roles-${i}" type="text" value="${esc(m.agent_roles.join(', '))}" class="m-input m-input-sm"
            placeholder="user, support" aria-label="Agent roles of ${esc(m.user_id)}">`;
    }

    function _actions(m) {
        if (!state.can_manage) return '';
        const args = mateActions.attr([_index(m)]);
        return `<span class="m-cell-actions">
            <button type="button" data-click="MembersPage.save" data-args="${args}" class="m-btn m-btn-ghost m-btn-sm">
                <i class="fas fa-save" aria-hidden="true"></i>Save</button>
            <button type="button" data-click="MembersPage.remove" data-args="${args}" class="m-btn m-btn-ghost m-btn-danger m-btn-sm">
                <i class="fas fa-user-minus" aria-hidden="true"></i>Remove</button>
        </span>`;
    }

    async function load() {
        try {
            state = await call(API, 'GET');
            members.setRows(state.members);
            document.getElementById('leaveButton').hidden = !state.members.some((m) => m.user_id === state.me);
            if (!state.can_manage) {
                document.getElementById('membersHint').textContent = 'Only an owner of the workspace changes its members.';
            }
        } catch (e) {
            members.setError(e.message);
        }
    }

    async function save(i) {
        const m = state.members[i];
        const agentRoles = document.getElementById(`roles-${i}`).value
            .split(',').map((r) => r.trim()).filter(Boolean);
        try {
            const result = await call(`${API}/${encodeURIComponent(m.user_id)}`, 'PUT',
                                      { role: document.getElementById(`role-${i}`).value, agent_roles: agentRoles });
            showNotification(result.changed.length ? `${m.user_id} updated` : 'Nothing changed');
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    async function remove(i) {
        const m = state.members[i];
        if (!await showConfirm(`Remove ${m.user_id} from this workspace? Their account stays, and their tokens for this workspace stop working.`,
                               'Remove member', 'Remove', 'Cancel', 'danger')) return;
        try {
            await call(`${API}/${encodeURIComponent(m.user_id)}`, 'DELETE');
            showNotification(`${m.user_id} removed`);
            load();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    // ── Invitations ──────────────────────────────────────────

    function _expires(inv) {
        return inv.status === 'expired' ? '<span class="m-badge m-badge-danger">expired</span>'
            : esc((inv.expires_at || '').slice(0, 10));
    }

    function _revokeButton(inv) {
        if (!invitations.can_manage) return '';
        return `<button type="button" data-click="MembersPage.revoke" data-args="${mateActions.attr([inv.id])}"
            class="m-btn m-btn-ghost m-btn-danger m-btn-sm"><i class="fas fa-ban" aria-hidden="true"></i>Revoke</button>`;
    }

    async function loadInvitations() {
        try {
            invitations = await call(INVITATIONS, 'GET');
        } catch (e) {
            invites.setError(e.message);
            return;
        }
        document.getElementById('inviteForm').hidden = !invitations.can_manage;
        const select = document.getElementById('inviteRole');
        if (!select.options.length) {
            select.innerHTML = invitations.roles.map((r) =>
                `<option value="${esc(r)}"${r === 'member' ? ' selected' : ''}>${esc(r)}</option>`).join('');
        }
        document.getElementById('invitationsHint').textContent = invitations.can_manage
            ? `An invitation link works once, for the address it names, for ${invitations.days} days.`
              + (invitations.emails ? ' It is emailed to that address.' : ' Send it yourself: this server has no SMTP set.')
            : 'Only an owner of the workspace invites people.';
        invites.setRows(invitations.invitations);
    }

    async function _invite(event) {
        event.preventDefault();
        const email = document.getElementById('inviteEmail').value.trim();
        try {
            const result = await call(INVITATIONS, 'POST', { email, role: document.getElementById('inviteRole').value });
            document.getElementById('inviteEmail').value = '';
            document.getElementById('inviteLinkNote').textContent = result.emailed
                ? `Emailed to ${email}. The link, in case it doesn't arrive:`
                : `Send this link to ${email}. It is shown once:`;
            document.getElementById('inviteLinkValue').value = result.link;
            document.getElementById('inviteLink').hidden = false;
            loadInvitations();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    async function _copyLink() {
        const input = document.getElementById('inviteLinkValue');
        try {
            await navigator.clipboard.writeText(input.value);
            showNotification('Link copied');
        } catch (e) { input.select(); }
    }

    async function revoke(id) {
        const inv = invitations.invitations.find((i) => i.id === id);
        if (!inv || !await showConfirm(`Revoke the invitation of ${inv.email}? Its link stops working.`,
                                       'Revoke invitation', 'Revoke', 'Cancel', 'danger')) return;
        try {
            await call(`${INVITATIONS}/${id}`, 'DELETE');
            showNotification(`Invitation of ${inv.email} revoked`);
            loadInvitations();
        } catch (e) { showNotification(e.message, 'error'); }
    }

    document.addEventListener('DOMContentLoaded', init);
    return { save, remove, revoke };
})();

window.MembersPage = MembersPage;
