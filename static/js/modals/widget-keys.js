/**
 * Widget Keys management for the MATE dashboard.
 *
 * Functions: showWidgetKeysModal, hideWidgetKeysModal, generateWidgetKey,
 *            toggleWidgetKey, deleteWidgetKey, showWidgetEmbedCode, copyEmbedCode
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('copyEmbedCode', 'deleteWidgetKey', 'generateWidgetKey',
                  'hideWidgetEmbedModal', 'hideWidgetKeysModal', 'showWidgetEmbedCode',
                  'toggleWidgetKey');

let _widgetKeysAgent = '';
let _widgetKeysProjectId = null;

function showWidgetKeysModal(agentName, projectId) {
    _widgetKeysAgent = agentName;
    _widgetKeysProjectId = projectId;
    document.getElementById('widgetKeysAgentName').textContent = agentName;
    mateDialog.open('widgetKeysModal', { focus: 'widgetKeyLabel' });
    document.getElementById('widgetKeyLabel').value = '';
    document.getElementById('widgetKeyOrigins').value = '';
    _loadWidgetKeys();
}

function hideWidgetKeysModal() {
    mateDialog.close('widgetKeysModal');
}

function hideWidgetEmbedModal() {
    mateDialog.close('widgetEmbedModal');
}

function _loadWidgetKeys() {
    const list = document.getElementById('widgetKeysList');
    list.innerHTML = '<p class="m-hint wk-state"><i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Loading...</p>';

    let url = '/dashboard/api/widget-keys';
    if (_widgetKeysProjectId) url += '?project_id=' + _widgetKeysProjectId;

    fetch(url, { headers: _authHeaders() })
        .then(r => r.json())
        .then(res => {
            const keys = (res.keys || []).filter(k => k.agent_name === _widgetKeysAgent);
            if (keys.length === 0) {
                list.innerHTML = '<p class="m-hint wk-state">No widget keys yet. Generate one below.</p>';
                return;
            }
            list.innerHTML = keys.map(k => _renderKeyCard(k)).join('');
        })
        .catch(() => {
            list.innerHTML = '<p class="m-error wk-state">Failed to load keys.</p>';
        });
}

function _renderKeyCard(k) {
    const origins = k.allowed_origins ? k.allowed_origins.join(', ') : 'All origins';
    const maskedKey = k.api_key.slice(0, 12) + '...' + k.api_key.slice(-6);
    const toggle = k.is_active ? 'Deactivate' : 'Activate';

    return `
        <div class="wk-card">
            <div class="m-row">
                <span class="m-list-title">${_esc(k.label || 'Unnamed')}</span>
                <span class="m-badge ${k.is_active ? 'm-badge-success' : 'm-badge-danger'}">${k.is_active ? 'Active' : 'Inactive'}</span>
                <span class="m-spacer"></span>
                <button type="button" data-click="showWidgetEmbedCode" data-args="${mateActions.attr([k.id])}" class="m-btn m-btn-ghost m-btn-icon" title="Embed code" aria-label="Embed code">
                    <i class="fas fa-code" aria-hidden="true"></i>
                </button>
                <button type="button" data-click="toggleWidgetKey" data-args="${mateActions.attr([k.id, !k.is_active])}" class="m-btn m-btn-ghost m-btn-icon" title="${toggle}" aria-label="${toggle}">
                    <i class="fas fa-${k.is_active ? 'pause' : 'play'}" aria-hidden="true"></i>
                </button>
                <button type="button" data-click="deleteWidgetKey" data-args="${mateActions.attr([k.id])}" class="m-btn m-btn-ghost m-btn-danger m-btn-icon" title="Delete" aria-label="Delete">
                    <i class="fas fa-trash" aria-hidden="true"></i>
                </button>
            </div>
            <div class="m-hint m-mono">${_esc(maskedKey)}</div>
            <div class="m-hint">Origins: ${_esc(origins)}</div>
        </div>
    `;
}

function generateWidgetKey() {
    const label = document.getElementById('widgetKeyLabel').value.trim();
    const originsRaw = document.getElementById('widgetKeyOrigins').value.trim();
    const allowed_origins = originsRaw ? originsRaw.split(',').map(s => s.trim()).filter(Boolean) : null;

    fetch('/dashboard/api/widget-keys', {
        method: 'POST',
        headers: { ..._authHeaders(), 'Content-Type': 'application/json' },
        body: JSON.stringify({
            project_id: _widgetKeysProjectId,
            agent_name: _widgetKeysAgent,
            label: label || _widgetKeysAgent + ' widget',
            allowed_origins,
        }),
    })
    .then(r => r.json())
    .then(res => {
        if (res.success) {
            showNotification('Widget key generated', 'success');
            document.getElementById('widgetKeyLabel').value = '';
            document.getElementById('widgetKeyOrigins').value = '';
            _loadWidgetKeys();
        } else {
            showNotification(res.detail || 'Failed to generate key', 'error');
        }
    })
    .catch(() => showNotification('Network error', 'error'));
}

function toggleWidgetKey(keyId, activate) {
    fetch('/dashboard/api/widget-keys/' + keyId, {
        method: 'PUT',
        headers: { ..._authHeaders(), 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_active: activate }),
    })
    .then(r => r.json())
    .then(res => {
        if (res.success) {
            showNotification(activate ? 'Key activated' : 'Key deactivated', 'success');
            _loadWidgetKeys();
        }
    });
}

async function deleteWidgetKey(keyId) {
    if (!await showConfirm('Delete this widget key? Any sites using it will stop working.', 'Delete widget key', 'Delete', 'Cancel', 'danger')) return;
    fetch('/dashboard/api/widget-keys/' + keyId, {
        method: 'DELETE',
        headers: _authHeaders(),
    })
    .then(r => r.json())
    .then(res => {
        if (res.success) {
            showNotification('Widget key deleted', 'success');
            _loadWidgetKeys();
        }
    });
}

function showWidgetEmbedCode(keyId) {
    fetch('/dashboard/api/widget-keys/' + keyId + '/embed-code', { headers: _authHeaders() })
        .then(r => r.json())
        .then(res => {
            if (res.success) {
                document.getElementById('widgetEmbedCode').textContent = res.embed_code;
                const baseUrl = window.location.origin;
                // The admin panel takes the private admin key, never the embedded public one.
                const adminUrl = baseUrl + '/widget/admin?key=' + encodeURIComponent(res.admin_key || res.api_key);
                const adminLink = document.getElementById('widgetAdminLink');
                adminLink.href = adminUrl;
                adminLink.textContent = adminUrl;
                document.getElementById('widgetFeedbackKey').textContent = res.feedback_key || '—';
                mateDialog.open('widgetEmbedModal');
            }
        });
}

function copyEmbedCode() {
    const code = document.getElementById('widgetEmbedCode').textContent;
    navigator.clipboard.writeText(code).then(() => {
        showNotification('Embed code copied to clipboard', 'success');
    });
}

function _authHeaders() {
    // Try cookie first
    var cookies = document.cookie.split(';');
    for (var i = 0; i < cookies.length; i++) {
        var c = cookies[i].trim();
        if (c.indexOf('auth_token=') === 0) {
            return { 'Authorization': 'Bearer ' + c.substring('auth_token='.length) };
        }
    }
    // Fall back to whatever the dashboard already uses (basic auth from browser cache)
    return {};
}

// Text for HTML, inside an attribute's quotes too
function _esc(text) {
    return String(text || '')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
