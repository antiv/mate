/**
 * Integrations page — MATE Dashboard (server/slack_routes.py). The workspace's chat
 * integrations, loaded whole, a dialog that connects a root agent to Slack, Telegram or
 * WhatsApp, and a row's Setup: what to enter on the platform's side. The projects and
 * agents for the dialog come with the page (#integrationsData).
 */

// Handlers this page's markup calls through data-click and data-change (csp-actions.js)
mateActions.allow('IntegrationsPage.closeModal', 'IntegrationsPage.copyRequestUrl',
                  'IntegrationsPage.deleteIntegration', 'IntegrationsPage.onProjectChange',
                  'IntegrationsPage.onPlatformChange', 'IntegrationsPage.openSetup',
                  'IntegrationsPage.closeSetup', 'IntegrationsPage.reconnect',
                  'IntegrationsPage.openCreateModal', 'IntegrationsPage.openEditModal',
                  'IntegrationsPage.submitForm');
const IntegrationsPage = (function () {
    'use strict';

    const API = '/dashboard/api/channel-integrations';
    const esc = MateTable.esc;
    let data = { projects: [], agents: [] };
    let rows = [];
    let table = null;
    let setupId = null;

    // What the dialog asks for, per platform. Telegram's secret token is made by MATE when
    // none is given; WhatsApp names its number by an id, and Meta's app secret signs.
    const PLATFORMS = {
        slack: {
            name: 'Slack', team: 'Slack Workspace / Team ID', token: 'Bot User OAuth Token *',
            tokenPlaceholder: 'xoxb-…', tokenHint: 'Used to post replies. Needs <code class="m-code">chat:write</code> scope.',
            secret: 'Signing Secret *', secretPlaceholder: 'Slack app signing secret', secretRequired: true,
            secretHint: 'From Basic Information in your Slack app. Verifies inbound requests.',
        },
        telegram: {
            name: 'Telegram', team: 'Telegram bot', token: 'Bot token *',
            tokenPlaceholder: '123456789:AA…', tokenHint: 'From @BotFather. MATE points the bot at itself when you save.',
            secret: 'Secret token', secretPlaceholder: 'Leave empty: MATE makes one', secretRequired: false,
            secretHint: 'Telegram sends it back on every update. Leave it empty and MATE makes one.',
        },
        whatsapp: {
            name: 'WhatsApp', team: 'WhatsApp number', token: 'Access token *',
            tokenPlaceholder: 'EAAG…', tokenHint: 'A system user\'s token with the whatsapp_business_messaging permission.',
            secret: 'App secret *', secretPlaceholder: 'Meta app secret', secretRequired: true,
            secretHint: 'From App settings → Basic in your Meta app. Verifies inbound requests.',
        },
    };

    function _platform(name) { return PLATFORMS[name] || PLATFORMS.slack; }

    function _requestUrl() {
        return `${window.location.origin}/integrations/slack/events`;
    }

    function init() {
        try {
            data = JSON.parse(document.getElementById('integrationsData').textContent) || data;
        } catch (e) { /* the dialog's menus stay empty */ }
        document.getElementById('slackRequestUrl').textContent = _requestUrl();
        table = new MateTable(document.getElementById('integrationTable'), {
            noun: ['integration', 'integrations'],
            label: 'Integrations',
            empty: 'No integrations yet. Click New Integration to connect a chat platform.',
            columns: [
                { key: 'platform', label: 'Platform', className: 'm-cell-strong',
                  render: (r) => esc(_platform(r.platform).name) },
                { key: 'label', label: 'Label', render: (r) => (r.label ? esc(r.label) : '—') },
                { key: 'agent_name', label: 'Agent', className: 'm-mono' },
                { key: 'team_id', label: 'Connected to', search: (r) => `${r.team_name || ''} ${r.team_id || ''}`,
                  render: _team },
                { key: 'is_active', label: 'Active', align: 'center', searchable: false,
                  render: (r) => (r.is_active ? '<span class="m-badge m-badge-success">Yes</span>'
                      : r.has_token ? '<span class="m-badge">No</span>'
                          : '<span class="m-badge m-badge-warning" title="Carried here without its token: edit it and enter one">Needs its token</span>') },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        loadIntegrations();
    }

    function _team(r) {
        if (!r.team_id) return '—';
        return `${r.team_name ? `${esc(r.team_name)} · ` : ''}<span class="m-mono">${esc(r.team_id)}</span>`;
    }

    function _actions(r) {
        const args = mateActions.attr([r.id]);
        return `<span class="m-cell-actions">
            <button type="button" data-click="IntegrationsPage.openSetup" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon"
                title="Setup" aria-label="Setup of ${esc(r.label || r.agent_name)}"><i class="fas fa-plug" aria-hidden="true"></i></button>
            <button type="button" data-click="IntegrationsPage.openEditModal" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon"
                title="Edit" aria-label="Edit ${esc(r.label || r.agent_name)}"><i class="fas fa-edit" aria-hidden="true"></i></button>
            <button type="button" data-click="IntegrationsPage.deleteIntegration" data-args="${args}" class="m-btn m-btn-ghost m-btn-icon m-btn-danger"
                title="Delete" aria-label="Delete ${esc(r.label || r.agent_name)}"><i class="fas fa-trash" aria-hidden="true"></i></button>
        </span>`;
    }

    function copyRequestUrl() {
        navigator.clipboard.writeText(_requestUrl()).then(() => showNotification('Request URL copied'));
    }

    async function loadIntegrations() {
        try {
            const resp = await fetch(API, { credentials: 'same-origin' });
            if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
            rows = (await resp.json()).integrations || [];
            table.setRows(rows);
        } catch (err) {
            table.setError(err.message);
        }
    }

    // ── The dialog ───────────────────────────────────────────

    function _populateProjects() {
        const sel = document.getElementById('integrationProject');
        sel.innerHTML = '<option value="">— select project —</option>'
            + data.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
    }

    function onProjectChange() {
        const projectId = document.getElementById('integrationProject').value;
        const sel = document.getElementById('integrationAgent');
        if (!projectId) {
            sel.innerHTML = '<option value="">— select project first —</option>';
            return;
        }
        // Root agents only (no parents), of the chosen project
        const agents = data.agents.filter((a) => String(a.project_id) === String(projectId)
            && (!a.parent_agents || a.parent_agents.length === 0));
        sel.innerHTML = agents.length
            ? agents.map((a) => `<option value="${esc(a.name)}">${esc(a.name)}</option>`).join('')
            : '<option value="">— no root agents in project —</option>';
    }

    // Only shown: the server reads the team, bot or number from the token
    function _showTeam(row) {
        document.getElementById('integrationTeam').textContent =
            row ? [row.team_name, row.team_id].filter(Boolean).join(' · ') || '—' : '—';
        document.getElementById('integrationTeamNote').textContent =
            !row ? 'Read with the token when you create the integration.'
                : row.team_name ? 'Read with the token. A new token may change it.'
                    : 'Not checked yet. Saving an active integration reads it with the token.';
    }

    function _open(row) {
        _populateProjects();
        document.getElementById('integrationModalTitle').textContent = row ? 'Edit Integration' : 'New Integration';
        document.getElementById('integrationSubmitBtn').textContent = row ? 'Save' : 'Create';
        document.getElementById('integrationFormId').value = row ? row.id : '';
        document.getElementById('integrationLabel').value = row ? row.label || '' : '';
        document.getElementById('integrationPlatform').value = row ? row.platform || 'slack' : 'slack';
        document.getElementById('integrationProject').value = row ? row.project_id || '' : '';
        onProjectChange();
        if (row) document.getElementById('integrationAgent').value = row.agent_name || '';
        _showTeam(row);
        const token = document.getElementById('integrationBotToken');
        const secret = document.getElementById('integrationSigningSecret');
        token.value = '';
        secret.value = '';
        current = row;
        document.getElementById('integrationActive').checked = row ? !!row.is_active : true;
        document.getElementById('integrationNumberId').value = row && row.config ? row.config.phone_number_id || '' : '';
        onPlatformChange();
        mateDialog.open('integrationModal', { focus: 'integrationLabel' });
    }

    let current = null;

    function onPlatformChange() {
        const name = document.getElementById('integrationPlatform').value;
        const p = _platform(name);
        document.getElementById('integrationNumberField').hidden = name !== 'whatsapp';
        document.getElementById('integrationTokenLabel').textContent = p.token;
        document.getElementById('integrationTokenHint').innerHTML = p.tokenHint;
        document.getElementById('integrationTeamLabel').textContent = p.team;
        document.getElementById('integrationSecretLabel').textContent = p.secret;
        document.getElementById('integrationSecretHint').textContent =
            `${p.secretHint} Leave secret fields blank when editing to keep the current values.`;
        // A stored secret stays when the platform does
        const kept = current && current.platform === name;
        document.getElementById('integrationBotToken').placeholder = kept ? '•••••• (unchanged)' : p.tokenPlaceholder;
        document.getElementById('integrationSigningSecret').placeholder = kept ? '•••••• (unchanged)' : p.secretPlaceholder;
    }

    function openCreateModal() { _open(null); }

    function openEditModal(id) {
        const row = rows.find((r) => r.id === id);
        if (row) _open(row);
    }

    function closeModal() { mateDialog.close('integrationModal'); }

    async function submitForm() {
        const id = document.getElementById('integrationFormId').value;
        const isEdit = !!id;
        const projectId = document.getElementById('integrationProject').value;
        const agentName = document.getElementById('integrationAgent').value;
        const botToken = document.getElementById('integrationBotToken').value.trim();
        const signingSecret = document.getElementById('integrationSigningSecret').value.trim();

        if (!projectId || !agentName) { showNotification('Project and agent are required', 'error'); return; }
        // Telegram's secret token is made by MATE when none is given
        const platform = document.getElementById('integrationPlatform').value;
        const p = _platform(platform);
        if (!isEdit && !botToken) { showNotification(`${p.token.replace(' *', '')} is required`, 'error'); return; }
        if (!isEdit && p.secretRequired && !signingSecret) { showNotification(`${p.secret.replace(' *', '')} is required`, 'error'); return; }
        const numberId = document.getElementById('integrationNumberId').value.trim();
        if (platform === 'whatsapp' && !numberId) { showNotification('The WhatsApp phone number ID is required', 'error'); return; }

        const payload = {
            platform,
            project_id: parseInt(projectId, 10),
            agent_name: agentName,
            label: document.getElementById('integrationLabel').value.trim(),
            is_active: document.getElementById('integrationActive').checked,
        };
        // Secrets only when given: blank on edit keeps the stored ones
        if (botToken) payload.bot_token = botToken;
        if (signingSecret) payload.signing_secret = signingSecret;
        if (platform === 'whatsapp') payload.config = { phone_number_id: numberId };

        const button = document.getElementById('integrationSubmitBtn');
        button.disabled = true;
        try {
            const resp = await fetch(isEdit ? `${API}/${id}` : API, {
                method: isEdit ? 'PUT' : 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'same-origin',
                body: JSON.stringify(payload),
            });
            const res = await resp.json();
            if (!resp.ok || res.success === false) throw new Error(res.detail || 'Save failed');
            showNotification(isEdit ? 'Integration updated' : 'Integration created');
            // A Telegram bot's webhook, set or why not
            if (typeof res.webhook === 'string' && res.webhook !== 'set') showNotification(`Telegram webhook ${res.webhook}`, 'error');
            // WhatsApp: what to enter under Webhooks in the Meta app
            if (res.webhook && typeof res.webhook === 'object') {
                await showConfirm(`In your Meta app, under WhatsApp → Configuration → Webhook, enter:\n\nCallback URL: ${res.webhook.callback_url || '(set MATE_PUBLIC_URL to an https address)'}\nVerify token: ${res.webhook.verify_token}\n\nThen subscribe to the "messages" field.`, 'Connect the Meta app', 'Done', 'Close');
            }
            closeModal();
            loadIntegrations();
        } catch (err) {
            showNotification(err.message, 'error');
        } finally {
            button.disabled = false;
        }
    }

    async function deleteIntegration(id) {
        const row = rows.find((r) => r.id === id);
        const name = _platform(row && row.platform).name;
        if (!await showConfirm(`Delete this integration? ${name} messages will no longer reach the agent.`, 'Delete integration', 'Delete', 'Cancel', 'danger')) return;
        try {
            const resp = await fetch(`${API}/${id}`, { method: 'DELETE', credentials: 'same-origin' });
            const res = await resp.json();
            if (!resp.ok || res.success === false) throw new Error(res.detail || 'Delete failed');
            showNotification('Integration deleted');
            loadIntegrations();
        } catch (err) {
            showNotification(err.message, 'error');
        }
    }

    // ── A row's setup ────────────────────────────────────────

    function _copyable(label, value) {
        return `<div class="m-field"><span class="m-label">${esc(label)}</span>
            <code class="m-code">${esc(value || '—')}</code></div>`;
    }

    async function openSetup(id) {
        const row = rows.find((r) => r.id === id);
        if (!row) return;
        setupId = id;
        const body = document.getElementById('integrationSetupBody');
        document.getElementById('integrationSetupTitle').textContent = `Setup: ${row.label || row.agent_name}`;
        document.getElementById('integrationReconnectBtn').hidden = row.platform !== 'telegram';
        body.innerHTML = '<p class="m-muted"><i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Loading…</p>';
        mateDialog.open('integrationSetupModal');
        try {
            const resp = await fetch(`${API}/${id}/setup`, { credentials: 'same-origin' });
            const res = await resp.json();
            if (!resp.ok) throw new Error(res.detail || `Server returned ${resp.status}`);
            body.innerHTML = _setupHtml(res);
        } catch (err) {
            body.innerHTML = `<p class="m-error">${esc(err.message)}</p>`;
        }
    }

    function _setupHtml(res) {
        if (res.platform === 'slack') {
            return '<p>In your Slack app, enter these addresses.</p>'
                + _copyable('Event Subscriptions → Request URL', res.urls.events)
                + _copyable('Interactivity & Shortcuts → Request URL', res.urls.interactions)
                + _copyable('Slash Commands (/memories, /forget) → Request URL', res.urls.commands);
        }
        if (res.platform === 'telegram') {
            const hook = res.webhook;
            const pointed = hook && res.expected_url && hook.url === res.expected_url;
            return _copyable('MATE expects Telegram to send to', res.expected_url || 'Set MATE_PUBLIC_URL to an https address')
                + _copyable('Telegram sends to', hook ? hook.url : res.error)
                + (hook ? `<p class="${pointed ? 'm-tone-success' : 'm-error'}">${pointed
                    ? `The bot is pointed at MATE.${hook.pending ? ` ${esc(hook.pending)} update(s) waiting.` : ''}`
                    : 'The bot is not pointed at MATE. Point it at MATE again below.'}</p>` : '')
                + (hook && hook.last_error ? `<p class="m-hint">Telegram's last error: ${esc(hook.last_error)}</p>` : '');
        }
        if (res.platform === 'whatsapp') {
            return '<p>In your Meta app, under WhatsApp → Configuration → Webhook, enter these, then subscribe to the <code class="m-code">messages</code> field.</p>'
                + _copyable('Callback URL', res.callback_url || 'Set MATE_PUBLIC_URL to an https address')
                + _copyable('Verify token', res.verify_token);
        }
        return '<p>Nothing to set up for this platform.</p>';
    }

    function closeSetup() { mateDialog.close('integrationSetupModal'); }

    async function reconnect() {
        if (setupId === null) return;
        const button = document.getElementById('integrationReconnectBtn');
        button.disabled = true;
        try {
            const resp = await fetch(`${API}/${setupId}/webhook`, { method: 'POST', credentials: 'same-origin' });
            const res = await resp.json();
            if (!resp.ok) throw new Error(res.detail || `Server returned ${resp.status}`);
            showNotification(res.webhook === 'set' ? 'The bot is pointed at MATE' : `Telegram webhook ${res.webhook}`,
                             res.webhook === 'set' ? 'success' : 'error');
        } catch (err) {
            showNotification(err.message, 'error');
        } finally {
            button.disabled = false;
        }
        await openSetup(setupId);
    }

    document.addEventListener('DOMContentLoaded', init);
    return { closeModal, closeSetup, copyRequestUrl, deleteIntegration, onPlatformChange, onProjectChange,
             openCreateModal, openEditModal, openSetup, reconnect, submitForm };
})();

window.IntegrationsPage = IntegrationsPage;
