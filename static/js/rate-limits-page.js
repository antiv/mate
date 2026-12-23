/**
 * Rate Limits page — MATE Dashboard (GET /dashboard/api/rate-limits): the workspace's
 * configs, a dialog that adds or edits one, and the usage of a scope beside its limits.
 * An integration's config is picked from the workspace's channel integrations, an app's
 * from its client apps (App keys).
 */

// Handlers this page's markup calls through data-click (csp-actions.js)
mateActions.allow('RateLimitsPage.closeModal', 'RateLimitsPage.remove', 'RateLimitsPage.edit',
                  'RateLimitsPage.loadUsage', 'RateLimitsPage.loadUsageFor', 'RateLimitsPage.loadWorkspaceUsage',
                  'RateLimitsPage.openAdd');
const RateLimitsPage = (function () {
    'use strict';

    const esc = MateTable.esc;
    let editingId = null;
    let configs = [];
    // The config whose usage is shown, for its sub-agent switch and dollar budget
    let usageConfig = null;
    // The workspace's channel integrations, by id, for the integration scope
    let integrations = {};
    // Its client apps' names, by id, for the app scope
    let apps = {};
    const PLATFORM_NAMES = { slack: 'Slack', telegram: 'Telegram', whatsapp: 'WhatsApp' };

    function el(id) { return document.getElementById(id); }

    function _limits(c) {
        return [
            c.requests_per_minute ? `${c.requests_per_minute}/min` : '',
            c.tokens_per_day ? `${c.tokens_per_day} tokens/day` : '',
            c.usd_per_day != null ? `$${c.usd_per_day.toFixed(2)}/day` : '',
            c.usd_per_month != null ? `$${c.usd_per_month.toFixed(2)}/month` : '',
            c.block_unpriced ? 'unpriced = over' : '',
            c.include_sub_agents ? 'incl. sub-agents' : '',
            c.action_on_limit || '',
        ].filter(Boolean).join(' · ');
    }

    function _integrationName(id) {
        const i = integrations[id];
        if (!i) return `integration ${id}`;
        return `${PLATFORM_NAMES[i.platform] || i.platform}: ${i.label || i.team_name || i.agent_name}`;
    }

    function _scopeName(c) {
        if (c.scope === 'workspace') return 'Whole workspace';
        if (c.scope === 'integration') return _integrationName(c.scope_id);
        if (c.scope === 'app') return `App: ${apps[c.scope_id] || c.scope_id}`;
        return `${c.scope}:${c.scope_id}`;
    }

    async function _loadIntegrations() {
        try {
            const res = await apiCall('/dashboard/api/channel-integrations');
            integrations = Object.fromEntries((res.integrations || []).map((i) => [String(i.id), i]));
        } catch (e) {
            integrations = {};
        }
        el('formIntegrationId').innerHTML = Object.keys(integrations).length
            ? Object.keys(integrations).map((id) => `<option value="${esc(id)}">${esc(_integrationName(id))}</option>`).join('')
            : '<option value="">No integrations in this workspace</option>';
    }

    async function _loadApps() {
        try {
            const res = await apiCall('/dashboard/api/client-apps');
            apps = Object.fromEntries((res.apps || []).map((a) => [String(a.id), a.name]));
        } catch (e) {
            apps = {};
        }
        el('formAppId').innerHTML = Object.keys(apps).length
            ? Object.keys(apps).map((id) => `<option value="${esc(id)}">${esc(apps[id])}</option>`).join('')
            : '<option value="">No apps in this workspace</option>';
    }

    async function loadConfigs() {
        const res = await apiCall('/dashboard/api/rate-limits');
        configs = res.configs || [];
        el('configsEmpty').textContent = configs.length ? '' : 'No configs. Click Add Config to create one.';
        el('configsEmpty').hidden = configs.length > 0;
        el('configList').innerHTML = configs.map((c, i) => {
            const args = mateActions.attr([c.scope, c.scope_id]);
            return `<li>
                <div class="m-list-main">
                    <span class="m-list-title">${esc(_scopeName(c))}</span>
                    <span class="m-hint">${esc(_limits(c))}</span>
                </div>
                <button type="button" data-click="RateLimitsPage.loadUsageFor" data-args="${args}" class="m-btn m-btn-ghost m-btn-sm">Usage</button>
                <button type="button" data-click="RateLimitsPage.edit" data-args="[${i}]" class="m-btn m-btn-ghost m-btn-sm">Edit</button>
                <button type="button" data-click="RateLimitsPage.remove" data-args="${args}" class="m-btn m-btn-ghost m-btn-danger m-btn-sm">Delete</button>
            </li>`;
        }).join('');
    }

    function loadUsageFor(scope, scopeId) {
        usageConfig = configs.find((c) => c.scope === scope && c.scope_id === scopeId) || null;
        if (scope === 'workspace') {
            loadWorkspaceUsage(true);
            return;
        }
        if (scope === 'integration' || scope === 'app') {
            apiCall(`/dashboard/api/rate-limits/usage?${scope}_id=${encodeURIComponent(scopeId)}`)
                .then((res) => _showUsage(res, false));
            return;
        }
        el('usageUserId').value = scope === 'user' ? scopeId : '';
        el('usageAgentName').value = scope === 'agent' ? scopeId : '';
        el('usageProjectId').value = scope === 'project' ? scopeId : '';
        loadUsage(true);
    }

    function loadWorkspaceUsage(fromConfig) {
        if (fromConfig !== true) usageConfig = configs.find((c) => c.scope === 'workspace') || null;
        loadUsage(true, true);
    }

    async function loadUsage(fromConfig, wholeWorkspace) {
        if (fromConfig !== true) usageConfig = null;
        if (wholeWorkspace === true) {
            _showUsage(await apiCall('/dashboard/api/rate-limits/usage?workspace=true'), true);
            return;
        }
        const userId = el('usageUserId').value.trim() || null;
        const agentName = el('usageAgentName').value.trim() || null;
        const projectId = el('usageProjectId').value ? parseInt(el('usageProjectId').value, 10) : null;
        if (!userId && !agentName && !projectId) {
            el('usagePanel').textContent = 'Enter user_id, agent_name, or project_id and click Load';
            return;
        }
        const params = new URLSearchParams();
        if (userId) params.set('user_id', userId);
        if (agentName) params.set('agent_name', agentName);
        if (projectId) params.set('project_id', projectId);
        if (usageConfig && usageConfig.include_sub_agents) params.set('include_sub_agents', 'true');
        _showUsage(await apiCall(`/dashboard/api/rate-limits/usage?${params}`), false);
    }

    function _showUsage(res, wholeWorkspace) {
        // Calls without a price add nothing to the spend, so a dollar budget can't see them
        const unpriced = Math.max(res.unpriced_calls_day ?? 0, res.unpriced_calls_month ?? 0);
        let unpricedNote = '';
        if (unpriced > 0) {
            const hasUsdBudget = usageConfig && (usageConfig.usd_per_day != null || usageConfig.usd_per_month != null);
            const effect = !hasUsdBudget ? 'they are not in the spend above.'
                : usageConfig.block_unpriced ? 'this budget treats them as over budget.'
                : 'they do not count toward this dollar budget.';
            unpricedNote = `<div class="m-notice m-notice-warning"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i>
                <p>${esc(res.unpriced_calls_day ?? 0)} calls in the last day and ${esc(res.unpriced_calls_month ?? 0)} in 30 days have no price; ${effect}
                Set a price under <a href="/dashboard/settings#model-prices" class="m-link">model prices</a>.</p></div>`;
        }
        const subAgents = usageConfig && usageConfig.include_sub_agents ? ' (with sub-agents)' : '';
        el('usagePanel').className = 'm-stack';
        el('usagePanel').innerHTML = `
            <dl class="m-details">
                ${wholeWorkspace ? '<dt>Scope</dt><dd>Whole workspace</dd>'
                                 : `<dt>Requests (last min)</dt><dd>${esc(res.requests_last_min ?? 0)}</dd>`}
                <dt>Tokens (last hour)</dt><dd>${esc((res.tokens_last_hour ?? 0).toLocaleString())}</dd>
                <dt>Tokens (last day)</dt><dd>${esc((res.tokens_last_day ?? 0).toLocaleString())}</dd>
                <dt>Tokens (last 30 days)</dt><dd>${esc((res.tokens_last_month ?? 0).toLocaleString())}</dd>
                <dt>Spent (last day / 30 days)</dt><dd>$${esc((res.usd_last_day ?? 0).toFixed(2))} / $${esc((res.usd_last_month ?? 0).toFixed(2))}${subAgents}</dd>
            </dl>
            ${unpricedNote}`;
    }

    // A workspace budget names no scope id, and has no per-caller limits; an
    // integration's or an app's is picked from the list, and counts requests and tokens only
    function _syncScope() {
        const workspace = el('formScope').value === 'workspace';
        const integration = el('formScope').value === 'integration';
        const app = el('formScope').value === 'app';
        const group = integration || app;
        el('formScopeIdRow').hidden = workspace || group;
        el('formScopeId').required = !workspace && !group;
        el('formAppRow').hidden = !app;
        el('formAppId').required = app;
        el('formWorkspaceNote').hidden = !workspace;
        el('formIntegrationNote').hidden = !integration;
        el('formIntegrationRow').hidden = !integration;
        el('formIntegrationId').required = integration;
        const off = new Set(workspace ? ['formRequestsPerMin', 'formMaxTokensPerRequest']
            : group ? ['formMaxTokensPerRequest', 'formUsdPerDay', 'formUsdPerMonth'] : []);
        for (const id of ['formRequestsPerMin', 'formMaxTokensPerRequest', 'formUsdPerDay', 'formUsdPerMonth']) {
            el(id).disabled = off.has(id);
            if (off.has(id)) el(id).value = '';
        }
        for (const id of ['formBlockUnpriced', 'formIncludeSubAgents']) {
            el(id).disabled = group;
            if (group) el(id).checked = false;
        }
    }

    function openAdd() {
        editingId = null;
        el('modalTitle').textContent = 'Add Rate Limit Config';
        el('configForm').reset();
        el('formScope').disabled = false;
        el('formScopeId').disabled = false;
        el('formIntegrationId').disabled = false;
        el('formAppId').disabled = false;
        _syncScope();
        mateDialog.open('configModal', { focus: 'formScope' });
    }

    function edit(i) {
        const c = configs[i];
        if (!c) return;
        editingId = c.id;
        el('modalTitle').textContent = 'Edit Rate Limit Config';
        el('formScope').value = c.scope;
        el('formScope').disabled = true;
        el('formScopeId').value = c.scope_id;
        el('formScopeId').disabled = true;
        el('formIntegrationId').value = c.scope === 'integration' ? c.scope_id : '';
        el('formIntegrationId').disabled = true;
        el('formAppId').value = c.scope === 'app' ? c.scope_id : '';
        el('formAppId').disabled = true;
        el('formRequestsPerMin').value = c.requests_per_minute || '';
        el('formTokensPerHour').value = c.tokens_per_hour || '';
        el('formTokensPerDay').value = c.tokens_per_day || '';
        el('formTokensPerMonth').value = c.tokens_per_month || '';
        el('formMaxTokensPerRequest').value = c.max_tokens_per_request || '';
        // 0 is a real dollar budget (spend nothing), so only null leaves the field empty
        el('formUsdPerDay').value = c.usd_per_day ?? '';
        el('formUsdPerMonth').value = c.usd_per_month ?? '';
        el('formBlockUnpriced').checked = !!c.block_unpriced;
        el('formIncludeSubAgents').checked = !!c.include_sub_agents;
        el('formActionOnLimit').value = c.action_on_limit || 'block';
        _syncScope();
        mateDialog.open('configModal', { focus: 'formRequestsPerMin' });
    }

    function closeModal() {
        mateDialog.close('configModal');
    }

    function _number(id, parse) {
        return el(id).value !== '' ? parse(el(id).value) : null;
    }

    async function _save(event) {
        event.preventDefault();
        const int = (v) => parseInt(v, 10);
        const scope = el('formScope').value;
        const body = {
            scope,
            scope_id: scope === 'integration' ? el('formIntegrationId').value
                : scope === 'app' ? el('formAppId').value : el('formScopeId').value,
            // As before: an empty or 0 count is no limit
            requests_per_minute: el('formRequestsPerMin').value ? int(el('formRequestsPerMin').value) : null,
            tokens_per_hour: el('formTokensPerHour').value ? int(el('formTokensPerHour').value) : null,
            tokens_per_day: el('formTokensPerDay').value ? int(el('formTokensPerDay').value) : null,
            tokens_per_month: el('formTokensPerMonth').value ? int(el('formTokensPerMonth').value) : null,
            max_tokens_per_request: el('formMaxTokensPerRequest').value ? int(el('formMaxTokensPerRequest').value) : null,
            usd_per_day: _number('formUsdPerDay', parseFloat),
            usd_per_month: _number('formUsdPerMonth', parseFloat),
            block_unpriced: el('formBlockUnpriced').checked,
            include_sub_agents: el('formIncludeSubAgents').checked,
            action_on_limit: el('formActionOnLimit').value,
            alert_thresholds: [80, 90, 100],
        };
        await apiCall('/dashboard/api/rate-limits', 'POST', body);
        showNotification('Config saved');
        closeModal();
        loadConfigs();
    }

    async function remove(scope, scopeId) {
        const name = _scopeName({ scope, scope_id: scopeId });
        if (!await showConfirm(`Delete rate limit config for ${name}?`, 'Delete Config', 'Delete', 'Cancel', 'danger')) return;
        await apiCall(`/dashboard/api/rate-limits/${scope}/${encodeURIComponent(scopeId)}`, 'DELETE');
        showNotification('Config deleted');
        loadConfigs();
    }

    document.addEventListener('DOMContentLoaded', () => {
        el('formScope').addEventListener('change', _syncScope);
        el('configForm').addEventListener('submit', _save);
        Promise.all([_loadIntegrations(), _loadApps()]).then(loadConfigs);
    });

    return { closeModal, remove, edit, loadUsage, loadUsageFor, loadWorkspaceUsage, openAdd };
})();

window.RateLimitsPage = RateLimitsPage;
