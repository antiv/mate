/**
 * Alerts Page — MATE Dashboard
 * CRUD for alert rules plus a non-destructive test fire. The workspace's rules are
 * loaded whole; the table searches, filters, sorts and pages them here.
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('AlertPage.closeModal', 'AlertPage.deleteRule', 'AlertPage.loadRules', 'AlertPage.refilter',
                  'AlertPage.onBudgetUnitChange',
                  'AlertPage.onConditionChange', 'AlertPage.onDestinationChange',
                  'AlertPage.openCreateModal', 'AlertPage.openEditModal', 'AlertPage.saveRule',
                  'AlertPage.testRule', 'AlertPage.toggleRule');
const AlertPage = (function () {
    'use strict';

    let _rules = [];
    let _editId = null;
    let _table = null;

    const CONDITION_LABELS = {
        agent_error_count: 'Agent errors',
        budget_threshold: 'Budget threshold',
        guardrail_count: 'Guardrail hits',
        model_fallback_count: 'Fallback model used',
        online_eval_score: 'Online eval score drops',
        token_expiring: 'Personal access token expiring',
        token_refused: 'Expired personal access token used',
    };
    // Tokens are a user's, of the workspace: no agent or project scope
    const TOKEN_CONDITIONS = ['token_expiring', 'token_refused'];

    const esc = MateTable.esc;

    function init() {
        // The form saves on Save and on Enter, without leaving the page
        document.getElementById('ruleForm').addEventListener('submit', (e) => {
            e.preventDefault();
            saveRule();
        });
        _table = new MateTable(document.getElementById('ruleTable'), {
            noun: ['rule', 'rules'],
            label: 'Alert rules',
            empty: 'No alert rules yet.',
            filters: document.getElementById('ruleFilters'),
            filter: _matches,
            columns: [
                { key: 'name', label: 'Name', className: 'm-cell-strong' },
                { key: 'condition_type', label: 'Condition', value: (r) => CONDITION_LABELS[r.condition_type] || r.condition_type,
                  render: (r) => `${esc(CONDITION_LABELS[r.condition_type] || r.condition_type)}<span class="m-cell-sub">${_describeCondition(r)}</span>` },
                { key: 'scope', label: 'Scope', value: _scope },
                { key: 'destination_type', label: 'Destination', render: (r) => `<span class="m-cell-clip">${_describeDestination(r)}</span>` },
                { key: 'cooldown_seconds', label: 'Cooldown', align: 'right', searchable: false, render: (r) => `${esc(r.cooldown_seconds)}s` },
                { key: 'last_fired_at', label: 'Last fired', searchable: false, render: _lastFired },
                { key: 'is_enabled', label: 'Status', searchable: false, render: (r) => (r.is_enabled
                    ? '<span class="m-badge m-badge-success">enabled</span>' : '<span class="m-badge">disabled</span>') },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        loadRules();
    }

    function _matches(rule) {
        const condition = document.getElementById('filterCondition').value;
        const scope = document.getElementById('filterScope').value;
        return (!condition || rule.condition_type === condition) && (!scope || rule.scope === scope);
    }

    function refilter() {
        _table.reload();
    }

    async function loadRules() {
        try {
            const resp = await fetch('/dashboard/api/alert-rules', { credentials: 'same-origin' });
            if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
            _rules = (await resp.json()).alert_rules || [];
            _table.setRows(_rules);
        } catch (e) {
            _table.setError(e.message);
        }
    }

    function _describeCondition(rule) {
        const c = rule.condition_config || {};
        if (rule.condition_type === 'budget_threshold') {
            return `${esc(c.threshold_pct ?? 90)}% of ${esc(c.period || 'day')} ${c.unit === 'usd' ? 'dollar' : 'token'} budget`;
        }
        if (rule.condition_type === 'token_expiring') {
            return `${esc(c.threshold ?? 1)} token(s) in use expiring within ${esc(c.days ?? 7)} days`;
        }
        if (rule.condition_type === 'online_eval_score') {
            return `average below ${esc(c.threshold_pct ?? 70)}% over ${esc(c.window_minutes ?? 1440)} min`;
        }
        if (rule.condition_type === 'token_refused') {
            return `${esc(c.threshold ?? 1)} expired token(s) sent in ${esc(c.window_minutes ?? 60)} min`;
        }
        return `${esc(c.threshold ?? '?')} in ${esc(c.window_minutes ?? '?')} min`;
    }

    function _describeDestination(rule) {
        const d = rule.destination_config || {};
        if (rule.destination_type === 'email') return esc(d.to || '—');
        // A chat webhook URL is the credential to post in the channel; keep it off the table
        if (rule.destination_type === 'slack') return 'Slack webhook';
        if (rule.destination_type === 'discord') return 'Discord webhook';
        return esc(d.url || '—');
    }

    function _scope(rule) {
        if (rule.scope === 'global') return 'Whole workspace';
        return rule.scope_id ? `${rule.scope}: ${rule.scope_id}` : rule.scope;
    }

    function _lastFired(rule) {
        const when = rule.last_fired_at ? new Date(rule.last_fired_at).toLocaleString() : 'never';
        const error = rule.last_error
            ? `<span class="m-cell-sub m-tone-danger" title="${esc(rule.last_error)}">delivery failed</span>` : '';
        return `${esc(when)}<span class="m-cell-sub">${esc(rule.fire_count)} fired</span>${error}`;
    }

    function _actions(rule) {
        const button = (action, icon, label, danger) => `<button type="button" data-click="AlertPage.${action}"
            data-args="${mateActions.attr([rule.id])}" class="m-btn m-btn-ghost m-btn-icon${danger ? ' m-btn-danger' : ''}"
            title="${label}" aria-label="${esc(`${label} ${rule.name}`)}"><i class="fas ${icon}" aria-hidden="true"></i></button>`;
        return `<span class="m-cell-actions">${button('testRule', 'fa-vial', 'Test')}${
            button('toggleRule', 'fa-power-off', rule.is_enabled ? 'Disable' : 'Enable')}${
            button('openEditModal', 'fa-pen', 'Edit')}${button('deleteRule', 'fa-trash', 'Delete', true)}</span>`;
    }

    function onConditionChange() {
        const condition = document.getElementById('formCondition').value;
        const isBudget = condition === 'budget_threshold';
        document.getElementById('budgetFields').hidden = !isBudget;
        document.getElementById('countFields').hidden = isBudget;
        const isToken = TOKEN_CONDITIONS.includes(condition);
        const isScore = condition === 'online_eval_score';
        document.getElementById('formThresholdLabel').textContent =
            isScore ? 'Average score below (%)' : isToken ? 'Threshold (tokens)' : 'Threshold (count)';
        document.getElementById('formThreshold').max = isScore ? '100' : '';
        document.getElementById('formWindowLabel').textContent =
            condition === 'token_expiring' ? 'Expiring within (days)' : 'Window (minutes)';
        const scope = document.getElementById('formScope');
        for (const value of ['agent', 'project']) {
            scope.querySelector(`option[value="${value}"]`).disabled = isToken;
        }
        if (isToken && !['global', 'user'].includes(scope.value)) scope.value = 'global';
    }

    // Dollar budgets exist per day and per month only, as on the Rate Limits page
    function onBudgetUnitChange() {
        const usd = document.getElementById('formBudgetUnit').value === 'usd';
        const period = document.getElementById('formPeriod');
        period.querySelector('option[value="hour"]').disabled = usd;
        if (usd && period.value === 'hour') period.value = 'day';
        const limit = document.getElementById('formTokenLimit');
        document.getElementById('formLimitLabel').textContent = usd
            ? 'Limit in USD (blank = use the Rate Limits budget)'
            : 'Token limit (blank = use the Rate Limits budget)';
        limit.step = usd ? '0.01' : '1';
        limit.min = usd ? '0.01' : '1';
    }

    function onDestinationChange() {
        const destination = document.getElementById('formDestination').value;
        const isEmail = destination === 'email';
        document.getElementById('emailFields').hidden = !isEmail;
        document.getElementById('httpFields').hidden = isEmail;
        document.getElementById('chatHint').hidden = destination !== 'slack' && destination !== 'discord';
    }

    function openCreateModal() {
        _editId = null;
        document.getElementById('ruleModalTitle').textContent = 'New Alert Rule';
        document.getElementById('ruleForm').reset();
        onConditionChange();
        onBudgetUnitChange();
        onDestinationChange();
        mateDialog.open('ruleModal', { focus: 'formName' });
    }

    function openEditModal(id) {
        const rule = _rules.find(r => r.id === id);
        if (!rule) return;
        _editId = id;
        document.getElementById('ruleModalTitle').textContent = 'Edit Alert Rule';
        document.getElementById('formName').value = rule.name || '';
        document.getElementById('formCondition').value = rule.condition_type;
        document.getElementById('formScope').value = rule.scope;
        document.getElementById('formScopeId').value = rule.scope_id || '';
        document.getElementById('formCooldown').value = rule.cooldown_seconds;
        document.getElementById('formDestination').value = rule.destination_type;

        const c = rule.condition_config || {};
        const isToken = TOKEN_CONDITIONS.includes(rule.condition_type);
        const isScore = rule.condition_type === 'online_eval_score';
        document.getElementById('formThreshold').value = isScore ? (c.threshold_pct ?? 70) : (c.threshold ?? (isToken ? 1 : 5));
        document.getElementById('formWindow').value = rule.condition_type === 'token_expiring'
            ? (c.days ?? 7) : (c.window_minutes ?? (isToken ? 60 : isScore ? 1440 : 15));
        document.getElementById('formThresholdPct').value = c.threshold_pct ?? 90;
        document.getElementById('formBudgetUnit').value = c.unit === 'usd' ? 'usd' : 'tokens';
        onBudgetUnitChange();
        document.getElementById('formPeriod').value = c.period || 'day';
        document.getElementById('formTokenLimit').value = (c.unit === 'usd' ? c.usd_limit : c.token_limit) ?? '';

        const d = rule.destination_config || {};
        // Secrets come back as __stored__, and saving them so keeps the stored ones
        document.getElementById('formUrl').value = d.url || '';
        document.getElementById('formTo').value = d.to || '';

        onConditionChange();
        onDestinationChange();
        mateDialog.open('ruleModal', { focus: 'formName' });
    }

    function closeModal() {
        mateDialog.close('ruleModal');
        _editId = null;
    }

    function _collectForm() {
        const conditionType = document.getElementById('formCondition').value;
        const destinationType = document.getElementById('formDestination').value;

        let conditionConfig;
        if (conditionType === 'budget_threshold') {
            conditionConfig = {
                threshold_pct: parseInt(document.getElementById('formThresholdPct').value, 10),
                period: document.getElementById('formPeriod').value,
            };
            const limit = document.getElementById('formTokenLimit').value;
            if (document.getElementById('formBudgetUnit').value === 'usd') {
                conditionConfig.unit = 'usd';
                if (limit) conditionConfig.usd_limit = parseFloat(limit);
            } else if (limit) {
                conditionConfig.token_limit = parseInt(limit, 10);
            }
        } else if (conditionType === 'online_eval_score') {
            conditionConfig = {
                threshold_pct: parseFloat(document.getElementById('formThreshold').value),
                window_minutes: parseInt(document.getElementById('formWindow').value, 10),
            };
        } else if (conditionType === 'token_expiring') {
            conditionConfig = {
                threshold: parseInt(document.getElementById('formThreshold').value, 10),
                days: parseInt(document.getElementById('formWindow').value, 10),
            };
        } else {
            conditionConfig = {
                threshold: parseInt(document.getElementById('formThreshold').value, 10),
                window_minutes: parseInt(document.getElementById('formWindow').value, 10),
            };
        }

        // What the form doesn't show (headers, timeout, subject) stays while the type does
        const edited = _editId && _rules.find(r => r.id === _editId);
        const destinationConfig = edited && edited.destination_type === destinationType
            ? { ...edited.destination_config } : {};
        if (destinationType === 'email') destinationConfig.to = document.getElementById('formTo').value.trim();
        else destinationConfig.url = document.getElementById('formUrl').value.trim();

        return {
            name: document.getElementById('formName').value.trim(),
            scope: document.getElementById('formScope').value,
            scope_id: document.getElementById('formScopeId').value.trim(),
            condition_type: conditionType,
            condition_config: conditionConfig,
            destination_type: destinationType,
            destination_config: destinationConfig,
            cooldown_seconds: parseInt(document.getElementById('formCooldown').value, 10),
        };
    }

    async function saveRule() {
        const payload = _collectForm();
        const url = _editId
            ? `/dashboard/api/alert-rules/${_editId}`
            : '/dashboard/api/alert-rules';
        try {
            const resp = await fetch(url, {
                method: _editId ? 'PUT' : 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (!resp.ok) {
                const err = await resp.json().catch(() => ({}));
                showNotification(err.detail || 'Failed to save rule', 'error');
                return;
            }
            closeModal();
            showNotification('Alert rule saved');
            loadRules();
        } catch (e) {
            showNotification('Failed to save rule', 'error');
        }
    }

    async function toggleRule(id) {
        const rule = _rules.find(r => r.id === id);
        if (!rule) return;
        try {
            await fetch(`/dashboard/api/alert-rules/${id}`, {
                method: 'PUT',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_enabled: !rule.is_enabled }),
            });
            loadRules();
        } catch (e) {
            showNotification('Failed to toggle rule', 'error');
        }
    }

    async function deleteRule(id) {
        const confirmed = await showConfirm('Delete this alert rule?');
        if (!confirmed) return;
        try {
            await fetch(`/dashboard/api/alert-rules/${id}`, {
                method: 'DELETE', credentials: 'same-origin',
            });
            loadRules();
        } catch (e) {
            showNotification('Failed to delete rule', 'error');
        }
    }

    async function testRule(id) {
        try {
            const resp = await fetch(`/dashboard/api/alert-rules/${id}/test`, {
                method: 'POST', credentials: 'same-origin',
            });
            const data = await resp.json();
            if (!resp.ok) {
                showNotification(data.detail || 'Test failed', 'error');
                return;
            }
            const r = data.result || {};
            const delivery = r.delivery || {};
            showNotification(
                `Measured ${r.value} against threshold ${r.threshold}. ` +
                `Would fire: ${r.would_fire ? 'yes' : 'no'}. ` +
                `Delivery: ${delivery.ok ? 'ok' : (delivery.detail || 'failed')}`,
                delivery.ok ? 'success' : 'error');
            loadRules();
        } catch (e) {
            showNotification('Test failed', 'error');
        }
    }

    document.addEventListener('DOMContentLoaded', init);

    return {
        loadRules,
        refilter,
        openCreateModal,
        openEditModal,
        closeModal,
        onConditionChange,
        onBudgetUnitChange,
        onDestinationChange,
        saveRule,
        toggleRule,
        deleteRule,
        testRule,
    };
})();
// A top-level const is not on window, where csp-actions.js looks names up
window.AlertPage = AlertPage;
