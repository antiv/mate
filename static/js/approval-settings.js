/**
 * The editor of an agent's approval settings: require_confirmation in its tool_config
 * (shared/utils/approval_config.py), in the dialog of
 * templates/dashboard/modals/approval_settings_modal.html.
 *
 *   mateApprovalSettings.open(agent, async (toolConfigJson) => saved)
 *
 * The callback saves the agent with the new tool_config and resolves to true when it
 * was saved; the dialog stays open otherwise. The settings are written as the list of
 * tools when nothing else is set, else as the object. The rules on arguments ("rules",
 * shared/utils/approval_rules.py) are edited as rows (ruleRows, rulesOf), and Try asks
 * the server what a call would do with the settings as they are in the dialog. An agent
 * with client tools is offered MATE Workroom's by name (clientTools).
 */
if (typeof mateActions !== 'undefined') {
    mateActions.allow('mateApprovalSettings.close', 'mateApprovalSettings.save',
                      'mateApprovalSettings.showTarget', 'mateApprovalSettings.addRule',
                      'mateApprovalSettings.removeRule', 'mateApprovalSettings.tryRules',
                      'mateApprovalSettings.addTool');
}
(function (root) {
    'use strict';

    const KEY = 'require_confirmation';
    const APPROVERS = ['chat', 'inbox', 'either'];
    const NOTIFY_TYPES = ['http', 'email', 'slack', 'discord', 'telegram'];
    const MAX_MINUTES = 60 * 24 * 90;
    const PLATFORM_ROLES = ['admin', 'pending', 'widget', 'client_app'];

    // The tools MATE Workroom declares to an agent with "client_tools": true. Rules match
    // the name the app declares, so these are the names to write.
    const CLIENT_TOOLS = [
        { name: 'local_run_code', what: 'runs code on the person\'s computer' },
        { name: 'local_write_file', what: 'writes a file in a folder the person allowed' },
        { name: 'local_read_file', what: 'reads a file in a folder the person allowed' },
        { name: 'local_list_directory', what: 'lists a folder the person allowed' },
        { name: 'get_local_time', what: 'reads the computer\'s date and time' },
    ];

    /** The client tools to offer for a tool_config: MATE Workroom's when it takes client tools. */
    function clientTools(toolConfig) {
        return toolConfig && toolConfig.client_tools === true ? CLIENT_TOOLS.map((t) => Object.assign({}, t)) : [];
    }

    /** The settings in a tool_config object, as approval_config.parse reads them. */
    function read(toolConfig) {
        const raw = (toolConfig || {})[KEY];
        const settings = { tools: [], rules: null, approver: 'chat', notify: null, expires: null, approverRole: '' };
        if (!raw) return settings;
        if (typeof raw === 'string') return Object.assign(settings, { tools: [raw] });
        if (Array.isArray(raw)) return Object.assign(settings, { tools: raw.filter((t) => typeof t === 'string' && t) });
        if (typeof raw !== 'object') return settings;
        const tools = typeof raw.tools === 'string' ? [raw.tools] : (Array.isArray(raw.tools) ? raw.tools : []);
        settings.tools = tools.filter((t) => typeof t === 'string' && t);
        if (raw.rules && typeof raw.rules === 'object' && !Array.isArray(raw.rules)
            && Object.keys(raw.rules).length) settings.rules = raw.rules;
        if (APPROVERS.includes(raw.approver)) settings.approver = raw.approver;
        if (raw.notify && typeof raw.notify === 'object' && NOTIFY_TYPES.includes(raw.notify.type)) settings.notify = raw.notify;
        if (Number.isInteger(raw.expires_after_minutes) && raw.expires_after_minutes > 0
            && raw.expires_after_minutes <= MAX_MINUTES) settings.expires = raw.expires_after_minutes;
        if (typeof raw.approver_role === 'string' && raw.approver_role.trim()) settings.approverRole = raw.approver_role.trim();
        return settings;
    }

    /** The rules object as the editor's rows, [{tool, when, then, reason}], in its order. */
    function ruleRows(rules) {
        const rows = [];
        Object.keys(rules || {}).forEach((tool) => {
            (Array.isArray(rules[tool]) ? rules[tool] : [rules[tool]]).forEach((rule) => {
                if (!rule || typeof rule !== 'object') return;
                rows.push({ tool, when: typeof rule.when === 'string' ? rule.when : '',
                    then: rule.then === 'refuse' ? 'refuse' : 'ask',
                    reason: typeof rule.reason === 'string' ? rule.reason : '' });
            });
        });
        return rows;
    }

    /** The editor's rows as the rules object ({rules}, null for none), or {error}. An empty row is left out. */
    function rulesOf(rows) {
        const rules = {};
        for (let i = 0; i < rows.length; i++) {
            const tool = String(rows[i].tool || '').trim();
            const when = String(rows[i].when || '').trim();
            const reason = String(rows[i].reason || '').trim();
            if (!tool && !when && !reason) continue;
            if (!tool) return { error: `Rule ${i + 1}: name the tool.` };
            if (!when) return { error: `Rule ${i + 1}: write its condition.` };
            const rule = { when, then: rows[i].then === 'refuse' ? 'refuse' : 'ask' };
            if (reason) rule.reason = reason;
            (rules[tool] = rules[tool] || []).push(rule);
        }
        return { rules: Object.keys(rules).length ? rules : null };
    }

    /** The tool names in what was typed: split on commas and white space, without repeats. */
    function toolNames(text) {
        const seen = [];
        String(text || '').split(/[\s,]+/).forEach((t) => { if (t && !seen.includes(t)) seen.push(t); });
        return seen;
    }

    /** The tools typed, with name added at the end unless it is there. */
    function withTool(text, name) {
        const names = toolNames(text);
        if (name && !names.includes(name)) names.push(name);
        return names.join(', ');
    }

    /**
     * A copy of toolConfig with the settings written in, or {error} when they don't validate.
     * No tools turns approvals off and drops the entry, if nothing else was set.
     */
    function write(toolConfig, settings) {
        const out = Object.assign({}, toolConfig || {});
        const tools = settings.tools || [];
        const approver = settings.approver || 'chat';
        const notify = settings.notify || null;
        const expires = settings.expires;
        const role = String(settings.approverRole || '').trim();
        const rules = settings.rules || null;
        const extras = approver !== 'chat' || notify || role || rules || expires !== null && expires !== undefined && expires !== '';
        if (!tools.length && !rules) {
            if (extras) return { error: 'Name at least one tool, or clear the other settings.' };
            delete out[KEY];
            return { toolConfig: out };
        }
        if (!APPROVERS.includes(approver)) return { error: 'Choose who decides.' };
        let minutes = null;
        if (expires !== null && expires !== undefined && expires !== '') {
            minutes = Number(expires);
            if (!Number.isInteger(minutes) || minutes < 1 || minutes > MAX_MINUTES) {
                return { error: `The wait must be a whole number of minutes, from 1 to ${MAX_MINUTES}.` };
            }
        }
        // As approval_config: an agent role, not a platform one
        if (role && (role.length > 100 || PLATFORM_ROLES.includes(role))) {
            return { error: 'The deciding role must be an agent role of the workspace, not admin, pending or widget.' };
        }
        if (notify) {
            if (!NOTIFY_TYPES.includes(notify.type)) return { error: 'Choose where to send the message.' };
            const target = notify.type === 'email' ? notify.to : (notify.url || notify.channel);
            if (!String(target || '').trim()) {
                return { error: notify.type === 'email' ? 'Enter the email address.'
                    : 'channel' in notify ? 'Enter the channel.' : 'Enter the webhook URL.' };
            }
        }
        if (!extras) {
            out[KEY] = tools.slice();
        } else {
            const value = { tools: tools.slice(), approver };
            if (rules) value.rules = rules;
            if (notify) value.notify = notify;
            if (minutes !== null) value.expires_after_minutes = minutes;
            if (role) value.approver_role = role;
            out[KEY] = value;
        }
        return { toolConfig: out };
    }

    /** One line for the agent's panel: "Off", or "2 tools · inbox · notifies". */
    function summary(toolConfig) {
        const s = read(toolConfig);
        const ruled = Object.keys(s.rules || {}).filter((t) => !s.tools.includes(t));
        const count = s.tools.length + ruled.length;
        if (!count) return 'Off';
        const parts = [count === 1 ? '1 tool' : `${count} tools`];
        if (s.rules) parts.push('with rules');
        parts.push({ chat: 'the chat decides', inbox: 'an administrator decides', either: 'chat or administrator' }[s.approver]);
        if (s.approverRole) parts.push(`${s.approverRole} decides too`);
        if (s.notify) parts.push(`tells ${s.notify.type}`);
        return parts.join(' · ');
    }

    // ── The dialog ───────────────────────────────────────────

    let current = null;   // {toolConfig, onSave, notify}

    function el(id) { return document.getElementById(id); }

    function esc(text) {
        return String(text == null ? '' : text).replace(/[&<>"']/g, (c) => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }

    function _renderRules(rows) {
        el('approvalSettingsRules').innerHTML = rows.map((r, i) => `
            <div class="m-card m-card-body m-stack" data-rule-row>
                <div class="m-row">
                    <input type="text" class="m-input m-input-sm m-input-mono" data-rule="tool" value="${esc(r.tool)}"
                           placeholder="issue_refund" autocomplete="off" list="approvalSettingsToolNames"
                           aria-label="Rule ${i + 1}: tool">
                    <input type="text" class="m-input m-input-sm m-input-mono m-grow" data-rule="when" value="${esc(r.when)}"
                           placeholder="amount > 100" autocomplete="off" maxlength="500" aria-label="Rule ${i + 1}: condition">
                    <select class="m-input m-input-sm" data-rule="then" aria-label="Rule ${i + 1}: outcome">
                        <option value="ask">asks</option>
                        <option value="refuse"${r.then === 'refuse' ? ' selected' : ''}>refuses</option>
                    </select>
                </div>
                <div class="m-row">
                    <input type="text" class="m-input m-input-sm m-grow" data-rule="reason" value="${esc(r.reason)}"
                           placeholder="Reason the agent and the approver see (optional)" autocomplete="off" maxlength="300"
                           aria-label="Rule ${i + 1}: reason">
                    <button type="button" class="m-btn m-btn-ghost m-btn-icon" data-click="mateApprovalSettings.removeRule"
                            data-args="[${i}]" aria-label="Remove rule ${i + 1}"><i class="fas fa-trash" aria-hidden="true"></i></button>
                </div>
            </div>`).join('');
    }

    function _rowsFromDialog() {
        return Array.from(el('approvalSettingsRules').querySelectorAll('[data-rule-row]')).map((row) => ({
            tool: row.querySelector('[data-rule="tool"]').value,
            when: row.querySelector('[data-rule="when"]').value,
            then: row.querySelector('[data-rule="then"]').value,
            reason: row.querySelector('[data-rule="reason"]').value,
        }));
    }

    function addRule() {
        const rows = _rowsFromDialog();
        rows.push({ tool: '', when: '', then: 'ask', reason: '' });
        _renderRules(rows);
        const tools = el('approvalSettingsRules').querySelectorAll('[data-rule="tool"]');
        tools[tools.length - 1].focus();
    }

    function removeRule(index) {
        const rows = _rowsFromDialog();
        rows.splice(index, 1);
        _renderRules(rows);
    }

    function _renderClientTools(tools) {
        el('approvalSettingsClientField').hidden = !tools.length;
        el('approvalSettingsClientTools').innerHTML = tools.map((t) => `
            <button type="button" class="m-btn m-btn-secondary m-btn-sm" data-click="mateApprovalSettings.addTool"
                    data-args="${esc(JSON.stringify([t.name]))}" title="Ask before every call: ${esc(t.what)}">
                <code class="m-code">${esc(t.name)}</code></button>`).join('');
        el('approvalSettingsToolNames').innerHTML = tools.map((t) => `<option value="${esc(t.name)}"></option>`).join('');
    }

    /** Add a client tool to the tools that ask first. */
    function addTool(name) {
        const input = el('approvalSettingsTools');
        input.value = withTool(input.value, name);
        input.focus();
    }

    const OUTCOMES = { run: 'Runs without asking', ask: 'Asks for approval', refuse: 'Refused: it does not run' };

    /** Ask the server what the call typed in Try would do, with the rules as they are in the dialog. */
    async function tryRules() {
        const result = el('approvalSettingsTryResult');
        const show = (text, failed) => { result.textContent = text; result.className = failed ? 'm-error' : 'm-hint'; };
        const ruled = rulesOf(_rowsFromDialog());
        if (ruled.error) return show(ruled.error, true);
        const tool = el('approvalSettingsTryTool').value.trim();
        if (!tool) return show('Name the tool to try.', true);
        let args;
        try {
            args = JSON.parse(el('approvalSettingsTryArgs').value.trim() || '{}');
        } catch (e) {
            args = null;
        }
        if (!args || typeof args !== 'object' || Array.isArray(args)) {
            return show('Write the arguments as a JSON object, such as {"amount": 150}.', true);
        }
        const value = { tools: toolNames(el('approvalSettingsTools').value) };
        if (ruled.rules) value.rules = ruled.rules;
        show('Trying…', false);
        try {
            const resp = await fetch('/dashboard/api/approval-rules/try', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ require_confirmation: value, tool, arguments: args }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) return show(typeof data.detail === 'string' ? data.detail : `Try failed (${resp.status}).`, true);
            show(tried(data), false);
        } catch (err) {
            show(err && err.message ? err.message : String(err), true);
        }
    }

    /** The line Try shows for the server's answer. */
    function tried(data) {
        const parts = [OUTCOMES[data.outcome] || data.outcome];
        if (data.rule) parts.push(`rule: ${data.rule.when}`);
        if (data.why) parts.push(`it can't be checked: ${data.why}`);
        if (data.message && data.outcome === 'refuse') parts.push(`the agent is told: "${data.message}"`);
        return parts.join(' · ');
    }

    // "slack_app" is a Slack destination with a channel: the workspace's Slack app posts
    // it, with Approve and Reject (shared/utils/slack_approvals.py)
    function _choice(notify) {
        if (!notify) return '';
        return notify.type === 'slack' && notify.channel && !notify.url ? 'slack_app' : notify.type;
    }

    function showTarget() {
        const type = el('approvalSettingsNotifyType').value;
        el('approvalSettingsTargetField').hidden = !type;
        el('approvalSettingsTargetLabel').textContent = type === 'email' ? 'Email address'
            : type === 'slack_app' ? 'Channel (its ID, or #name)'
            : type === 'telegram' ? 'Chat ID' : 'Webhook URL';
        el('approvalSettingsTarget').type = type === 'email' ? 'email'
            : type === 'slack_app' || type === 'telegram' ? 'text' : 'url';
        el('approvalSettingsSlackAppHint').hidden = type !== 'slack_app';
        el('approvalSettingsTelegramHint').hidden = type !== 'telegram';
    }

    function open(agent, onSave) {
        let toolConfig = {};
        try { toolConfig = JSON.parse((agent && agent.tool_config) || '{}') || {}; } catch (e) { toolConfig = {}; }
        const s = read(toolConfig);
        current = { toolConfig, onSave, notify: s.notify };
        el('approvalSettingsTitle').textContent = `Approvals: ${agent ? agent.name : ''}`;
        el('approvalSettingsTools').value = s.tools.join(', ');
        el('approvalSettingsApprover').value = s.approver;
        el('approvalSettingsRole').value = s.approverRole;
        el('approvalSettingsNotifyType').value = _choice(s.notify);
        el('approvalSettingsTarget').value = !s.notify ? ''
            : (s.notify.type === 'email' ? s.notify.to
                : ['slack_app', 'telegram'].includes(_choice(s.notify)) ? s.notify.channel : s.notify.url) || '';
        el('approvalSettingsExpires').value = s.expires === null ? '' : String(s.expires);
        _renderRules(ruleRows(s.rules));
        _renderClientTools(clientTools(toolConfig));
        el('approvalSettingsTryTool').value = '';
        el('approvalSettingsTryArgs').value = '';
        el('approvalSettingsTryResult').textContent = '';
        el('approvalSettingsError').hidden = true;
        el('approvalSettingsSave').disabled = false;
        showTarget();
        mateDialog.open('approvalSettingsDialog', { focus: 'approvalSettingsTools', onClose: () => { current = null; } });
    }

    function close() {
        mateDialog.close('approvalSettingsDialog');
    }

    function _fail(message) {
        const error = el('approvalSettingsError');
        error.textContent = message;
        error.hidden = false;
    }

    async function save() {
        if (!current) return;
        const choice = el('approvalSettingsNotifyType').value;
        const type = choice === 'slack_app' ? 'slack' : choice;
        let notify = null;
        if (type) {
            // Keep what the dialog doesn't show (headers, timeout, subject) while the choice stays
            notify = current.notify && _choice(current.notify) === choice ? Object.assign({}, current.notify) : { type };
            const target = el('approvalSettingsTarget').value.trim();
            delete notify.url;
            delete notify.to;
            delete notify.channel;
            notify[type === 'email' ? 'to' : ['slack_app', 'telegram'].includes(choice) ? 'channel' : 'url'] = target;
        }
        const ruled = rulesOf(_rowsFromDialog());
        if (ruled.error) {
            _fail(ruled.error);
            return;
        }
        const result = write(current.toolConfig, {
            tools: toolNames(el('approvalSettingsTools').value),
            rules: ruled.rules,
            approver: el('approvalSettingsApprover').value,
            approverRole: el('approvalSettingsRole').value,
            notify,
            expires: el('approvalSettingsExpires').value.trim(),
        });
        if (result.error) {
            _fail(result.error);
            return;
        }
        const button = el('approvalSettingsSave');
        button.disabled = true;
        el('approvalSettingsError').hidden = true;
        let saved = false;
        try {
            saved = await current.onSave(JSON.stringify(result.toolConfig));
        } catch (err) {
            _fail(err && err.message ? err.message : String(err));
        }
        button.disabled = false;
        if (saved) close();
    }

    const api = { open, close, save, showTarget, addRule, removeRule, tryRules, addTool,
                  read, write, summary, toolNames, withTool, clientTools, ruleRows, rulesOf, tried };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.mateApprovalSettings = api;
})(typeof window !== 'undefined' ? window : globalThis);
