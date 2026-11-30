/**
 * Migrations page — MATE Dashboard, for platform administrators. The schema
 * migrations come with the page (#migrationsData); the table searches, sorts and
 * pages them. A migration's row shows its details, and an applied one can be re-run
 * or its record deleted.
 */

// Handlers this page's markup calls through data-click (csp-actions.js)
mateActions.allow('MigrationsPage.closeDetails', 'MigrationsPage.details', 'MigrationsPage.refresh',
                  'MigrationsPage.remove', 'MigrationsPage.rerun', 'MigrationsPage.runAll');
const MigrationsPage = (function () {
    'use strict';

    const esc = MateTable.esc;
    let migrations = [];

    function init() {
        try {
            migrations = JSON.parse(document.getElementById('migrationsData').textContent) || [];
        } catch (e) {
            migrations = [];
        }
        const table = new MateTable(document.getElementById('migrationsTable'), {
            noun: ['migration', 'migrations'],
            label: 'Migration history',
            empty: 'No migrations found. The database may not have been initialized with migrations yet.',
            columns: [
                { key: 'version', label: 'Version', render: (m) => `<span class="m-badge">${esc(m.version)}</span>` },
                { key: 'name', label: 'Name', className: 'm-cell-strong' },
                { key: 'applied_at', label: 'Applied At', searchable: false, className: 'm-cell-nowrap', render: _applied },
                { key: 'checksum', label: 'Checksum', sortable: false,
                  render: (m) => (m.checksum ? `<code class="m-code" title="${esc(m.checksum)}">${esc(m.checksum.slice(0, 16))}…</code>` : '<span class="m-muted">No checksum</span>') },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        table.setRows(migrations);
    }

    function _applied(m) {
        return m.applied_at
            ? `<i class="fas fa-check-circle m-tone-success" aria-hidden="true"></i> ${esc(formatDateTime(m.applied_at))}`
            : '<span class="m-badge m-badge-warning"><i class="fas fa-clock" aria-hidden="true"></i>Not Applied</span>';
    }

    function _actions(m) {
        const args = mateActions.attr([m.version]);
        const button = (action, icon, label, danger) => `<button type="button" data-click="MigrationsPage.${action}" data-args="${args}"
            class="m-btn m-btn-ghost m-btn-icon${danger ? ' m-btn-danger' : ''}" title="${label}" aria-label="${esc(`${label} ${m.version}`)}">
            <i class="fas ${icon}" aria-hidden="true"></i></button>`;
        return `<span class="m-cell-actions">${button('details', 'fa-eye', 'View Details')}${
            m.applied_at ? button('rerun', 'fa-redo', 'Re-run Migration') + button('remove', 'fa-trash', 'Delete Migration Record', true) : ''}</span>`;
    }

    function _find(version) {
        return migrations.find((m) => m.version === version);
    }

    function refresh() {
        window.location.reload();
    }

    async function _post(url, method, failure) {
        try {
            const response = await fetch(url, { method, headers: { 'Content-Type': 'application/json' } });
            const result = await response.json().catch(() => ({}));
            if (!response.ok) {
                showNotification(result.detail || failure, 'danger');
                return;
            }
            showNotification(result.message, 'success');
            refresh();
        } catch (error) {
            showNotification(`${failure}: ${error.message}`, 'danger');
        }
    }

    async function runAll() {
        if (!await showConfirm('Are you sure you want to run all pending migrations?', 'Run migrations', 'Run', 'Cancel', 'warning')) return;
        await _post('/dashboard/api/migrations/run', 'POST', 'Failed to run migrations');
    }

    function details(version) {
        const m = _find(version);
        if (!m) return;
        document.getElementById('modal-version').textContent = m.version;
        document.getElementById('modal-name').textContent = m.name;
        document.getElementById('modal-applied-at').textContent = m.applied_at ? formatDateTime(m.applied_at) : 'Not Applied';
        document.getElementById('modal-checksum').textContent = m.checksum || 'No checksum';
        mateDialog.open('migrationDetailsModal');
    }

    function closeDetails() {
        mateDialog.close('migrationDetailsModal');
    }

    async function rerun(version) {
        const m = _find(version);
        if (!m || !await showConfirm(`Re-run ${m.version} - ${m.name}? This deletes the migration record and then re-applies it. `
            + 'This is useful for testing migration changes or fixing failed migrations.', 'Re-run Migration', 'Re-run', 'Cancel', 'warning')) return;
        await _post(`/dashboard/api/migrations/${encodeURIComponent(version)}/rerun`, 'POST', 'Failed to re-run migration');
    }

    async function remove(version) {
        const m = _find(version);
        if (!m || !await showConfirm(`Delete the migration record for ${m.version} - ${m.name}? This removes it from the database, `
            + 'allowing it to be re-run. Make sure you understand the implications before proceeding.', 'Delete Migration', 'Delete', 'Cancel', 'danger')) return;
        await _post(`/dashboard/api/migrations/${encodeURIComponent(version)}`, 'DELETE', 'Failed to delete migration');
    }

    document.addEventListener('DOMContentLoaded', init);
    return { closeDetails, details, refresh, remove, rerun, runAll };
})();

window.MigrationsPage = MigrationsPage;
