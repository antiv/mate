/**
 * The agent page (templates/dashboard/agent_page.html): an agent's settings in the
 * agent editor, a new agent, or a copy of one (/dashboard/agents/new?from=<name>).
 *
 * The form's fields have the prefix "agent". The right-hand sections hold the fields
 * of the configuration dialogs (config_modals.html); the shared listeners of
 * agent-tools.js and agent-config.js keep their controls and JSON in step as you
 * type, and this file does the same for the guardrails, whose dialog did it on Save.
 *
 * Saving makes a version, as before: POST /dashboard/api/agents for a new agent,
 * PUT /dashboard/api/agents/<id> for this one. The save bar shows while something
 * changed; leaving the page then asks first.
 */
mateActions.allow('mateAgentPage.save', 'mateAgentPage.discard',
                  'mateAgentPage.remove', 'mateAgentPage.exportAgent', 'mateAgentPage.approvals',
                  'mateAgentPage.addParent', 'mateAgentPage.removeParent',
                  'mateAgentPage.roleKey', 'mateAgentPage.addRoleFromInput', 'mateAgentPage.removeRole',
                  'mateAgentPage.clearGuardrails', 'mateAgentPage.reloadSessions',
                  'mateAgentPage.reloadUsage', 'mateAgentPage.reloadTraces',
                  'mateAgentPage.manageWidgetKeys', 'mateAgentPage.memoryKind',
                  'mateAgentPage.memoryEveryone', 'mateAgentPage.openPerson', 'mateAgentPage.closePerson',
                  'mateAgentPage.deleteMemory', 'mateAgentPage.deletePersonMemories',
                  'mateAgentPage.deleteAllMemories',
                  'mateAgentPage.checkSignIn', 'mateAgentPage.copyCallback', 'mateAgentPage.disconnectAll');

(function () {
    'use strict';

    const P = 'agent';
    // Roles nobody holds as a member: what each chip says instead of a member count
    const SPECIAL_ROLES = { widget: 'widget visitors', admin: 'platform administrators' };
    // The rule the Members page checks (server/member_routes.py, AGENT_ROLE)
    const ROLE_NAME = /^[A-Za-z0-9_.-]{1,64}$/;
    const FLASH_KEY = 'mateAgentPageFlash';

    const data = JSON.parse(document.getElementById('agent-page-data').textContent || '{}');
    const mode = data.mode;                 // edit | new | copy
    const config = data.config || null;     // the agent edited, or the one copied
    const roleCounts = new Map((data.roles || []).map((r) => [r.name, r.members]));

    let parents = [];
    let roles = [];
    let baseline = null;
    let saving = false;
    let instructionEditor = null;

    const el = (id) => document.getElementById(id);
    const field = (suffix) => el(P + suffix);

    function notify(message, type) {
        if (typeof showNotification === 'function') showNotification(message, type || 'success');
    }

    // ── Values ────────────────────────────────────────────────────────────

    // A config value as its form field holds it: JSON pretty-printed, empty for {} and []
    function asField(value) {
        if (value === null || value === undefined || value === '') return '';
        let parsed = value;
        if (typeof value === 'string') {
            try { parsed = JSON.parse(value); } catch (e) { return value; }
        }
        if (parsed && typeof parsed === 'object') {
            if (Array.isArray(parsed) ? parsed.length === 0 : Object.keys(parsed).length === 0) return '';
            return JSON.stringify(parsed, null, 2);
        }
        return String(value);
    }

    function asList(value) {
        if (Array.isArray(value)) return value.filter((v) => typeof v === 'string' && v);
        if (typeof value === 'string' && value.trim()) {
            try { return asList(JSON.parse(value)); } catch (e) { return []; }
        }
        return [];
    }

    const truthy = (value) => value === true || value === 'true' || value === 1 || value === '1';

    // A JSON field: its Monaco editor's text while the JSON view is open
    function jsonValue(suffix) {
        const editor = (typeof monacoEditors !== 'undefined') && monacoEditors[P + suffix + 'Editor'];
        return editor ? getJsonFromEditor(editor) : (field(suffix) ? field(suffix).value : '');
    }

    function instructionValue() {
        return instructionEditor ? instructionEditor.getValue() : field('Instruction').value;
    }

    // ── Model or Group (model-choice.js) ──────────────────────────────────

    let modelGroups = null;      // of the workspace, once loaded
    let groupsLoaded = false;

    const onGroup = () => field('ModelKindGroup').checked;

    const modelName = () => (onGroup() ? field('ModelGroup').value : field('Model').value);

    function setModel(name) {
        const group = mateModelChoice.isGroup(name);
        field('ModelKindGroup').checked = group;
        field('ModelKindModel').checked = !group;
        field('Model').value = group || name == null ? '' : name;
        fillGroups(group ? name.trim() : mateModelChoice.PREFIX);
    }

    function fillGroups(chosen) {
        field('ModelGroup').replaceChildren(...mateModelChoice.options(chosen, modelGroups).map((o) => {
            const option = new Option(o.text, o.value);
            option.disabled = o.disabled && o.value !== chosen;
            return option;
        }));
        field('ModelGroup').value = chosen;
    }

    function showModel() {
        const group = onGroup();
        field('Model').hidden = group;
        field('ModelGroup').hidden = !group;
        // The group's next models take the fallback model's place
        field('FallbackModelField').hidden = group;
        const line = field('ModelHint');
        const hasEndpoint = !!(field('ModelBaseUrl').value.trim() || field('ModelApiKey').value.trim());
        const { text, error } = group && !groupsLoaded ? { text: '', error: false }
            : mateModelChoice.hint(modelName(), modelGroups, hasEndpoint);
        if (line.textContent !== text) line.textContent = text;
        line.className = error ? 'm-error' : 'm-hint';
        line.hidden = !text;
    }

    function startModelGroups() {
        mateModelChoice.load().then((found) => {
            modelGroups = found;
            groupsLoaded = true;
            fillGroups(field('ModelGroup').value);
            showModel();
        });
    }

    /** The form as the agents API takes it. */
    function collect() {
        const form = new FormData();
        const value = (suffix) => (field(suffix) ? field(suffix).value : '');
        form.append('name', value('Name').trim());
        form.append('project_id', value('Project'));
        form.append('type', value('Type'));
        form.append('model_name', modelName());
        form.append('model_base_url', value('ModelBaseUrl'));
        form.append('fallback_model', value('FallbackModel'));
        form.append('ai_disclosure', value('AiDisclosure'));
        form.append('ai_disclosure_waiver', value('AiDisclosureWaiver'));
        form.append('model_api_key', value('ModelApiKey'));
        form.append('description', value('Description').trim());
        form.append('instruction', instructionValue().trim());
        form.append('parent_agents', parents.length ? JSON.stringify(parents) : '');
        form.append('allowed_for_roles', roles.length ? JSON.stringify(roles) : '');
        form.append('tool_config', jsonValue('ToolConfig'));
        form.append('mcp_servers_config', jsonValue('McpServersConfig'));
        form.append('planner_config', jsonValue('PlannerConfig'));
        form.append('generate_content_config', jsonValue('GenerateContentConfig'));
        form.append('input_schema', jsonValue('InputSchema'));
        form.append('output_schema', jsonValue('OutputSchema'));
        form.append('include_contents', value('IncludeContents'));
        form.append('guardrail_config', jsonValue('GuardrailConfig'));
        form.append('max_iterations', value('MaxIterations'));
        form.append('disabled', field('Disabled').checked);
        form.append('hardcoded', field('Hardcoded').checked);
        form.append('expose_as_model', field('ExposeAsModel').checked);
        form.append('debug_mode', field('DebugMode').checked);
        return form;
    }

    const snapshot = () => JSON.stringify(Array.from(collect().entries()));

    // ── Filling the form ──────────────────────────────────────────────────

    function fill() {
        const c = config || {};
        const set = (suffix, value) => { if (field(suffix)) field(suffix).value = value == null ? '' : value; };
        set('Name', mode === 'copy' ? `${c.name}_copy` : (c.name || ''));
        set('Type', c.type || 'llm');
        const projectId = c.project_id != null ? c.project_id : data.defaultProjectId;
        set('Project', projectId != null ? String(projectId) : '');
        setModel(c.model_name);
        set('FallbackModel', c.fallback_model);
        set('Description', c.description);
        set('Instruction', c.instruction);
        set('ModelBaseUrl', c.model_base_url);
        // A copy never saw the original key: an empty field, not the stored sentinel
        set('ModelApiKey', mode === 'copy' && c.model_api_key === '__stored__' ? '' : c.model_api_key);
        set('AiDisclosure', c.ai_disclosure);
        set('AiDisclosureWaiver', c.ai_disclosure_waiver);
        set('IncludeContents', c.include_contents);
        set('MaxIterations', c.max_iterations);
        set('ToolConfig', asField(c.tool_config));
        set('McpServersConfig', asField(c.mcp_servers_config));
        set('PlannerConfig', asField(c.planner_config));
        set('GenerateContentConfig', asField(c.generate_content_config));
        set('InputSchema', asField(c.input_schema));
        set('OutputSchema', asField(c.output_schema));
        set('GuardrailConfig', asField(c.guardrail_config));
        field('Disabled').checked = truthy(c.disabled);
        field('Hardcoded').checked = truthy(c.hardcoded);
        field('ExposeAsModel').checked = truthy(c.expose_as_model);
        field('DebugMode').checked = truthy(c.debug_mode);
        parents = asList(c.parent_agents);
        roles = asList(c.allowed_for_roles);

        // The dialogs' presets from the JSON, and the summaries from both
        syncJsonToToolConfig(P);
        syncJsonToPlannerConfig(P);
        syncJsonToContentConfig(P);
        syncJsonToGuardrailConfig(P);
        setupToolListeners(P);
        setupPlannerListeners(P);
        setupContentGenerationListeners(P);
        initializeConfigSummaryHandling([P]);
        renderParents();
        renderRoles();
        showMaxIterations();
        updateInstructionInfo();
    }

    // ── Section states ────────────────────────────────────────────────────

    function parsed(suffix) {
        try { return JSON.parse(jsonValue(suffix) || 'null'); } catch (e) { return null; }
    }

    function setState(key, text) {
        const state = el('agentState-' + key);
        if (!state) return;
        state.textContent = text || '—';
        state.classList.toggle('is-set', !!text);
    }

    // ── Servers people sign in to ─────────────────────────────────────────

    let connected = {};      // server address: how many people
    const checked = {};      // a server's settings as JSON: what Check said

    async function loadConnected() {
        if (mode !== 'edit') return;
        try {
            const res = await apiCall(`/dashboard/api/connections/agents/${config.id}`);
            connected = (res && res.people) || {};
        } catch (e) { connected = {}; }
        updateStates();
    }

    const IDENTIFIES = {
        client: 'MATE signs in as the app you registered there.',
        metadata_document: 'MATE needs no registration there: the service reads its description.',
        dynamic: 'MATE registers itself there with the first person.',
    };

    function checkedText(answer) {
        if (!answer) return '';
        const lines = [];
        if (answer.issuer) lines.push(`People sign in at ${answer.issuer}. ${IDENTIFIES[answer.identifies] || ''}`);
        if (answer.scopes && answer.scopes.length) lines.push(`Rights asked for: ${answer.scopes.join(', ')}.`);
        const esc = MateTable.esc;
        return (answer.problem ? `<p class="m-hint m-tone-danger">${esc(answer.problem)}</p>` : '')
            + lines.map((l) => `<p class="m-hint">${esc(l)}</p>`).join('')
            + (answer.redirect_uri ? `<p class="m-hint">Callback address to register:</p>
                <div class="m-row agent-callback"><code class="m-code">${esc(answer.redirect_uri)}</code>
                    <button type="button" class="m-btn m-btn-ghost m-btn-sm" data-click="mateAgentPage.copyCallback" data-args="${mateActions.attr([answer.redirect_uri])}">Copy</button>
                </div>` : '');
    }

    function showSignIns(servers) {
        const esc = MateTable.esc;
        const box = el('agentSignIns');
        const names = Object.keys(servers).filter((n) => servers[n] && servers[n].auth);
        const people = Object.values(connected).reduce((a, b) => a + b, 0);
        box.hidden = !names.length && !people;
        box.innerHTML = names.map((name) => `
            <div>
                <div class="m-row"><strong>${esc(name)}</strong>
                    <span class="m-hint">${connected[servers[name].url] || 0} connected</span><span class="m-spacer"></span>
                    <button type="button" class="m-btn m-btn-secondary m-btn-sm" data-click="mateAgentPage.checkSignIn" data-args="${mateActions.attr([name])}">Check</button>
                </div>
                ${checkedText(checked[JSON.stringify(servers[name])])}
            </div>`).join('') + (people ? `
            <div class="m-row"><span class="m-spacer"></span>
                <button type="button" class="m-btn m-btn-ghost m-btn-danger m-btn-sm" data-click="mateAgentPage.disconnectAll">Disconnect everyone</button>
            </div>` : '');
    }

    async function checkSignIn(name) {
        const server = ((parsed('McpServersConfig') || {}).mcpServers || {})[name];
        if (!server) return;
        const key = JSON.stringify(server);
        try {
            const res = await apiCall('/dashboard/api/connections/check', 'POST', { server });
            checked[key] = res && !res.detail ? res : { problem: (res && res.detail) || 'The check failed.' };
        } catch (e) {
            checked[key] = { problem: 'The check failed.' };
        }
        updateStates();
    }

    function copyCallback(address) {
        navigator.clipboard.writeText(address).then(() => notify('Callback address copied.'),
                                                    () => notify('Copying failed. Select the address and copy it.', 'warning'));
    }

    async function disconnectAll() {
        const sure = await showConfirm('Disconnect everyone\'s accounts from this agent?\nEach person has to connect again.',
                                       'Disconnect everyone', 'Disconnect', 'Cancel', 'danger');
        if (!sure) return;
        const res = await apiCall(`/dashboard/api/connections/agents/${config.id}`, 'DELETE');
        notify(res && res.success ? 'Accounts disconnected.' : (res && res.detail) || 'Failed to disconnect', res && res.success ? 'success' : 'error');
        await loadConnected();
    }

    function updateStates() {
        const tools = parsed('ToolConfig') || {};
        // Settings with sections of their own are not tools
        const on = Object.keys(tools).filter((k) => tools[k] && !['require_confirmation', 'memory', 'conversations'].includes(k)).length;
        setState('tools', on ? `${on} on` : '');
        const people = tools.memory && typeof tools.memory === 'object' ? tools.memory : null;
        const peopleOn = !!people && people.enabled !== false;
        const subAgent = parents.length > 0;
        setState('people', subAgent ? '' : (peopleOn ? `${people.retention_days || 180} days` : (people ? 'off' : '')));
        el('agentPeopleSubAgent').hidden = !subAgent;
        el('agentPeopleFields').hidden = subAgent;
        el('agentPeopleOff').hidden = peopleOn || !people;
        const days = (tools.conversations || {}).retention_days;
        setState('conversations', subAgent || !days ? '' : (days === 'keep' ? 'kept' : `${days} days`));
        el('agentKeepSubAgent').hidden = !subAgent;
        el('agentKeepFields').hidden = subAgent;
        const mcp = parsed('McpServersConfig') || {};
        const servers = Object.keys(mcp.mcpServers || mcp || {}).length;
        setState('mcp', servers ? String(servers) : '');
        showSignIns(mcp.mcpServers || {});
        const memory = tools.memory_blocks && tools.memory_blocks.enabled !== false;
        setState('memory', memory ? 'on' : '');
        if (el('agentMemoryHint')) el('agentMemoryHint').hidden = !!memory;
        if (typeof updateMemoryBlocksSectionVisibility === 'function') updateMemoryBlocksSectionVisibility(P, tools);
        const guardrails = ((parsed('GuardrailConfig') || {}).guardrails || []).filter((g) => g && g.enabled !== false);
        setState('guardrails', guardrails.length ? `${guardrails.length} on` : '');
        const planner = parsed('PlannerConfig');
        setState('planner', planner && planner.type ? String(planner.type).replace(/Planner$/, '') : '');
        setState('generation', parsed('GenerateContentConfig') ? 'set' : '');
        const io = [parsed('InputSchema') && 'in', parsed('OutputSchema') && 'out',
                    field('IncludeContents').value && 'contents'].filter(Boolean);
        setState('io', io.join(' · '));
        setState('endpoint', field('ModelBaseUrl').value.trim() ? 'set' : '');
        setState('disclosure', field('AiDisclosureWaiver').value.trim() ? 'hidden' : 'on');
        const advanced = [field('Type').value === 'loop' && field('MaxIterations').value && `${field('MaxIterations').value} iterations`,
                          field('Hardcoded').checked && 'hardcoded'].filter(Boolean);
        setState('advanced', advanced.join(' · '));
    }

    function showMaxIterations() {
        field('MaxIterationsField').hidden = field('Type').value !== 'loop';
    }

    function updateInstructionInfo() {
        const info = el('agentInstructionInfo');
        if (!info) return;
        const count = instructionValue().length;
        let text = `${count.toLocaleString()} character${count === 1 ? '' : 's'}`;
        if (mode === 'edit' && config && config.updated_at) {
            const when = new Date(config.updated_at);
            if (!isNaN(when)) text += ` · last saved ${when.toLocaleString()}`;
        }
        info.textContent = text;
    }

    // ── Pickers ───────────────────────────────────────────────────────────

    function chip(label, extra, onRemoveAction, value) {
        const span = document.createElement('span');
        span.className = 'm-chip';
        span.textContent = label;
        if (extra) {
            const small = document.createElement('small');
            small.textContent = extra;
            span.appendChild(small);
        }
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.setAttribute('aria-label', `Remove ${label}`);
        remove.dataset.click = onRemoveAction;
        remove.dataset.args = JSON.stringify([value]);
        remove.innerHTML = '<i class="fas fa-times" aria-hidden="true"></i>';
        span.appendChild(remove);
        return span;
    }

    function renderParents() {
        const box = el('agentParentChips');
        box.replaceChildren(...parents.map((name) => chip(name, '', 'mateAgentPage.removeParent', name)));
        field('Parents').value = parents.length ? JSON.stringify(parents) : '';
        Array.from(el('agentParentAdd').options).forEach((o) => { o.hidden = !!o.value && parents.includes(o.value); });
        el('agentParentAdd').value = '';
        el('agentParentsHint').textContent = parents.length
            ? 'A sub-agent: its parents hand it work.'
            : 'None: a root agent, with an app of its own.';
    }

    function renderRoles() {
        const box = el('agentRoleChips');
        box.replaceChildren(...roles.map((name) => {
            const held = roleCounts.get(name) || 0;
            const who = SPECIAL_ROLES[name] || `${held} member${held === 1 ? '' : 's'}`;
            return chip(name, who, 'mateAgentPage.removeRole', name);
        }));
        field('Roles').value = roles.length ? JSON.stringify(roles) : '';
        el('agentRolesHint').textContent = roles.length
            ? 'Members who hold one of these roles can run the agent, besides the workspace\'s owners and admins.'
            : 'No role: only the workspace\'s owners and admins, and platform administrators, can run this agent.';
    }

    function addParent(name) {
        if (name && !parents.includes(name)) parents.push(name);
        renderParents();
        changed();
    }

    function removeParent(name) {
        parents = parents.filter((p) => p !== name);
        renderParents();
        changed();
    }

    function addRole(name) {
        const error = el('agentRolesError');
        name = (name || '').trim();
        error.hidden = true;
        if (!name) return;
        if (!ROLE_NAME.test(name)) {
            error.textContent = 'A role is letters, digits, "_", "." and "-", at most 64 characters.';
            error.hidden = false;
            return;
        }
        if (!roles.includes(name)) roles.push(name);
        el('agentRoleAdd').value = '';
        renderRoles();
        changed();
    }

    function removeRole(name) {
        roles = roles.filter((r) => r !== name);
        renderRoles();
        changed();
    }

    // ── Dirty state ───────────────────────────────────────────────────────

    function isDirty() {
        return baseline !== null && snapshot() !== baseline;
    }

    function changed() {
        updateStates();
        showModel();
        updateInstructionInfo();
        if (mode !== 'edit') return;
        const dirty = isDirty();
        el('agentSaveBar').hidden = !dirty;
    }

    function markClean() {
        baseline = snapshot();
        changed();
    }

    // ── The instruction editor ────────────────────────────────────────────

    function startInstructionEditor() {
        if (typeof initMonacoEditor !== 'function' || typeof require === 'undefined') return;
        const container = el('agentInstructionEditor');
        container.hidden = false;
        initMonacoEditor('agentInstructionEditor', field('Instruction').value, 'markdown').then((editor) => {
            instructionEditor = editor;
            field('Instruction').hidden = true;
            editor.onDidChangeModelContent(() => {
                field('Instruction').value = editor.getValue();
                changed();
            });
        }).catch(() => { container.hidden = true; });
    }

    // ── Saving ────────────────────────────────────────────────────────────

    function flash(message) {
        try { sessionStorage.setItem(FLASH_KEY, message); } catch (e) { /* shown on no page then */ }
    }

    function pageUrl(name, hash) {
        const url = '/dashboard/agents/' + encodeURIComponent(name) + (data.backToVisual ? '?back=visual' : '');
        return hash ? url + hash : url;
    }

    function leave(url) {
        baseline = null;   // nothing to ask about
        window.location.href = url;
    }

    function invalid(message, suffix) {
        notify(message, 'error');
        if (suffix && field(suffix)) field(suffix).focus();
        return true;
    }

    function check(form) {
        if (!form.get('name')) return invalid('A name is required.', 'Name');
        if (!form.get('project_id')) return invalid('Select a project for this agent.', 'Project');
        if (!form.get('description')) return invalid('A description is required.', 'Description');
        if (form.get('model_name') === mateModelChoice.PREFIX) return invalid('Choose a model group, or a model.', 'ModelGroup');
        if (!form.get('instruction')) return invalid('An instruction is required.');
        return false;
    }

    async function folderStep(form) {
        // A root agent that is not hardcoded runs from a folder under agents/
        const name = form.get('name');
        const hardcoded = form.get('hardcoded') === 'true';
        const wasHardcoded = !!(config && mode === 'edit' && truthy(config.hardcoded));
        if (parents.length) return null;
        if (mode !== 'edit' && !hardcoded) {
            const yes = await showConfirm(`This is a root agent. Create a folder for it under agents/${name}/, from the template agent?`,
                'Create agent folder', 'Create folder', 'Skip', 'info');
            return yes ? 'create' : null;
        }
        if (mode === 'edit' && wasHardcoded && !hardcoded) {
            const yes = await showConfirm(`This agent is no longer hardcoded. Create a folder for it under agents/${name}/?`,
                'Create agent folder', 'Create folder', 'Skip', 'info');
            return yes ? 'create' : null;
        }
        if (mode === 'edit' && !wasHardcoded && hardcoded) {
            const yes = await showConfirm(`This agent is now hardcoded. Delete its folder agents/${name}/ if there is one?`,
                'Delete agent folder', 'Delete', 'Keep', 'warning');
            return yes ? 'delete' : null;
        }
        return null;
    }

    async function folderAction(action, name) {
        if (!action) return '';
        try {
            const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(name)}/${action}-folder`, {
                method: action === 'create' ? 'POST' : 'DELETE', credentials: 'same-origin' });
            const result = await response.json();
            if (!result.success) return ` The folder was not ${action}d: ${result.message || response.status}.`;
            if (action === 'create') return result.skipped ? ' Its folder was there already.' : ` Folder created at agents/${name}/.`;
            return result.folder_deleted ? ' Its folder was deleted.' : '';
        } catch (e) {
            return ` The folder was not ${action}d.`;
        }
    }

    async function save() {
        if (saving) return;
        const form = collect();
        if (check(form)) return;
        const folder = await folderStep(form);
        const button = el('agentSaveBtn');
        saving = true;
        button.disabled = true;
        try {
            const editing = mode === 'edit';
            const send = async (confirmed) => {
                form.set('confirm_retention', confirmed);
                const response = await fetch(editing ? `/dashboard/api/agents/${config.id}` : '/dashboard/api/agents', {
                    method: editing ? 'PUT' : 'POST', credentials: 'same-origin', body: form });
                let result = {};
                try { result = await response.json(); } catch (e) { result = {}; }
                return { response, result };
            };
            let { response, result } = await send(false);
            if (response.status === 409 && result.conversations_to_delete) {
                if (!await confirmDeletion(result.conversations_to_delete)) return;
                ({ response, result } = await send(true));
            }
            if (!response.ok || !result.success) {
                notify(result.message || result.detail || `Not saved (${response.status})`, 'error');
                return;
            }
            const name = form.get('name');
            const folderNote = await folderAction(folder, name);
            if (editing) {
                // The agent server builds it again from the saved configuration
                fetch(`/dashboard/api/agents/${encodeURIComponent(name)}/reinitialize`,
                      { method: 'POST', credentials: 'same-origin' }).catch(() => {});
            }
            flash((editing ? 'Saved.' : 'Agent created.') + folderNote);
            leave(pageUrl(name));
        } catch (e) {
            notify(`Not saved: ${e.message}`, 'error');
        } finally {
            saving = false;
            button.disabled = false;
        }
    }

    async function discard() {
        if (!isDirty()) return;
        const yes = await showConfirm('Discard the changes made since the last save?',
            'Discard changes', 'Discard', 'Keep editing', 'danger');
        if (yes) leave(window.location.href);
    }

    // ── The header's actions ──────────────────────────────────────────────

    function closeMenu() {
        const menu = el('agentMenu');
        if (menu) menu.open = false;
    }

    // ── Tabs: Versions and Sessions, loaded when first opened ─────────────

    const loaded = {};
    let sessionsTable = null;

    function sessionsApp() {
        const select = el('agentSessionsApp');
        return select ? select.value : (data.apps || [])[0];
    }

    function sessionLink(s) {
        const params = new URLSearchParams({ session_id: s.id, app_name: s.app_name, user_id: s.user_id });
        return `<a class="m-link" href="/dashboard/sessions?${params}">Open</a>`;
    }

    function startSessions() {
        const esc = MateTable.esc;
        sessionsTable = new MateTable(el('agentSessionsTable'), {
            noun: ['session', 'sessions'],
            label: 'Sessions',
            empty: 'No conversations yet.',
            columns: [
                { key: 'id', label: 'Session', sortable: false, className: 'm-mono',
                  render: (s) => `<span title="${esc(s.id)}">${esc(s.id.length > 20 ? s.id.slice(0, 18) + '…' : s.id)}</span>` },
                { key: 'user_id', label: 'User', sortable: false },
                { key: 'runtime', label: 'Runtime', sortable: false,
                  render: (s) => (s.runtime === 'langgraph' ? 'LangGraph' : 'ADK') },
                { key: 'event_count', label: 'Events', sortable: false, align: 'right' },
                { key: 'updated_at', label: 'Updated', sortable: false,
                  render: (s) => esc(typeof formatDateTime === 'function' ? formatDateTime(s.updated_at) : s.updated_at) },
                { label: 'Inspect', align: 'right', render: sessionLink },
            ],
            fetch: async ({ offset, limit, q }) => {
                const params = new URLSearchParams({ app_name: sessionsApp(), exact_app: 'true',
                                                     page: String(Math.floor(offset / limit) + 1), limit: String(limit) });
                if (q) params.set('search', q);
                const response = await fetch(`/dashboard/api/sessions?${params}`, { credentials: 'same-origin' });
                if (!response.ok) throw new Error(`The sessions did not load (${response.status})`);
                const result = await response.json();
                return { rows: result.sessions || [], total: result.total || 0 };
            },
        });
    }

    function reloadSessions() {
        if (sessionsTable) sessionsTable.reload({ firstPage: true });
    }

    const when = (value) => MateTable.esc(value ? (typeof formatDateTime === 'function' ? formatDateTime(value) : value) : '—');
    const percent = (value) => (value === null || value === undefined ? '—' : `${Math.round(value * 100)}%`);
    const number = (value) => (value === null || value === undefined ? '—' : Number(value).toLocaleString());
    const cost = (value) => (value === null || value === undefined ? '—' : `$${Number(value).toFixed(value < 0.01 ? 4 : 2)}`);

    async function getJson(url) {
        const response = await fetch(url, { credentials: 'same-origin' });
        if (!response.ok) throw new Error(`Not loaded (${response.status})`);
        return response.json();
    }

    function truncate(text, length) {
        text = String(text || '');
        return text.length > length ? `${text.slice(0, length - 1)}…` : text;
    }

    // The test cases with their latest result, and the score of each version
    async function startEvals() {
        const esc = MateTable.esc;
        const name = encodeURIComponent(config.name);
        const latest = (c) => c.latest_result || null;
        const cases = new MateTable(el('agentEvalsCases'), {
            noun: ['test case', 'test cases'],
            label: 'Test cases',
            empty: 'No test cases yet. Add them in Evals, or from a rated-down answer.',
            columns: [
                { key: 'input', label: 'Input', render: (c) => esc(truncate(c.input, 120)) },
                { key: 'expected_output', label: 'Expected', render: (c) => esc(truncate(c.expected_output, 120)) },
                { key: 'eval_method', label: 'Method' },
                { key: 'score', label: 'Latest score', align: 'right', searchable: false,
                  value: (c) => (latest(c) ? latest(c).score : null),
                  render: (c) => esc(latest(c) ? percent(latest(c).score) : 'Not run') },
                { key: 'passed', label: 'Result', searchable: false,
                  value: (c) => (latest(c) ? (latest(c).passed ? 'passed' : 'failed') : ''),
                  render: (c) => (!latest(c) ? '—' : latest(c).passed
                      ? '<span class="m-badge m-badge-success">Passed</span>'
                      : '<span class="m-badge m-badge-danger">Failed</span>') },
                { key: 'run_at', label: 'Run', searchable: false,
                  value: (c) => (latest(c) ? latest(c).run_at : null),
                  render: (c) => when(latest(c) && latest(c).run_at) },
            ],
        });
        const history = new MateTable(el('agentEvalsHistory'), {
            noun: ['version', 'versions'],
            label: 'Score by version',
            search: false,
            empty: 'No version has been evaluated yet.',
            columns: [
                { key: 'version_number', label: 'Version', render: (h) => `v${esc(h.version_number)}` },
                { key: 'avg_score', label: 'Average score', align: 'right', render: (h) => esc(percent(h.avg_score)) },
                { key: 'pass_rate', label: 'Pass rate', align: 'right', render: (h) => esc(percent(h.pass_rate)) },
                { key: 'run_at', label: 'Last run', render: (h) => when(h.run_at) },
            ],
        });
        try {
            const [found, scores] = await Promise.all([getJson(`/dashboard/api/evals/agent/${name}`),
                                                      getJson(`/dashboard/api/evals/agent/${name}/history`)]);
            cases.setRows(found.test_cases || []);
            history.setRows((scores.history || []).slice().reverse());
        } catch (e) {
            cases.setError(e.message);
        }
    }

    // Model calls of the agent: totals per model, the charts, and each call
    let usageTable = null;
    let usageCharts = null;

    function renderUsageModels(models, named) {
        el('agentUsageModels').replaceChildren(...(models || []).map((m) => {
            const card = document.createElement('div');
            card.className = 'm-card';
            // The cards are the charts' legend
            const color = usageCharts.colorOf(named.has(m.model_name || 'unknown model') ? (m.model_name || 'unknown model') : usageCharts.OTHER);
            card.innerHTML = `<div class="m-card-body agent-usage-model">
                <span class="m-section-title m-mono"><span class="agent-usage-swatch" aria-hidden="true"></span><span>${MateTable.esc(m.model_name || 'unknown model')}</span></span>
                <dl class="m-details">
                    <dt>Calls</dt><dd>${number(m.calls)}</dd>
                    <dt>Tokens in</dt><dd>${number(m.prompt_tokens)}</dd>
                    <dt>Tokens out</dt><dd>${number(m.response_tokens)}</dd>
                    <dt>Cost</dt><dd>${cost(m.cost_usd)}</dd>
                </dl></div>`;
            card.querySelector('.agent-usage-swatch').style.background = color;
            return card;
        }));
    }

    function drawUsage(byHour, hours) {
        const drawn = usageCharts.draw(byHour, hours);
        const any = drawn.models.length > 0;
        el('agentUsageCharts').hidden = !any;
        el('agentUsageNumbers').hidden = !any;
        el('agentUsageCostCard').hidden = !drawn.hasCost;
        el('agentUsageCostNote').hidden = !drawn.missingCost;
        // Once shown: a hidden canvas has no size
        usageCharts.paint();
        return drawn;
    }

    function startUsage() {
        const esc = MateTable.esc;
        usageCharts = mateUsageChart.create({ tokens: el('agentUsageTokens'), cost: el('agentUsageCost'), table: el('agentUsageNumbersTable') });
        usageTable = new MateTable(el('agentUsageTable'), {
            noun: ['call', 'calls'],
            label: 'Model calls',
            search: false,
            empty: 'No model calls in this period.',
            columns: [
                { key: 'timestamp', label: 'Time', sortable: false, render: (l) => when(l.timestamp) },
                { key: 'user_id', label: 'User', sortable: false },
                { key: 'model_name', label: 'Model', sortable: false, className: 'm-mono',
                  render: (l) => esc(l.model_name || '') + (l.model_group ? `<div class="m-muted">group/${esc(l.model_group)}</div>` : '') },
                { key: 'prompt_tokens', label: 'In', sortable: false, align: 'right', render: (l) => esc(number(l.prompt_tokens)) },
                { key: 'response_tokens', label: 'Out', sortable: false, align: 'right', render: (l) => esc(number(l.response_tokens)) },
                { key: 'cost_usd', label: 'Cost', sortable: false, align: 'right', render: (l) => esc(cost(l.cost_usd)) },
                { key: 'status', label: 'Status', sortable: false,
                  render: (l) => (l.status && String(l.status).toUpperCase() !== 'SUCCESS'
                      ? `<span class="m-badge m-badge-danger" title="${esc(l.error_description || '')}">${esc(l.status)}</span>`
                      : esc(l.status || '')) },
            ],
            fetch: async ({ offset, limit }) => {
                const params = new URLSearchParams({ agent_name: config.name, hours: el('agentUsageHours').value,
                                                     page: String(Math.floor(offset / limit) + 1), limit: String(limit) });
                const result = await getJson(`/dashboard/api/usage/logs?${params}`);
                if (result.error) throw new Error(result.error);
                // by_hour comes with the first page; the others only page the calls
                if (result.by_hour) renderUsageModels(result.by_model, new Set(drawUsage(result.by_hour, Number(el('agentUsageHours').value)).models));
                return { rows: result.logs || [], total: result.total_records || 0 };
            },
        });
    }

    function reloadUsage() {
        if (usageTable) usageTable.reload({ firstPage: true });
    }

    // The traces that ran the agent; Open shows one on the Traces page
    let tracesTable = null;

    function traceStart(t) {
        const starts = (t.spans || []).map((span) => span.start_time).filter(Boolean).sort();
        return starts[0] || null;
    }

    async function loadTraces() {
        const params = new URLSearchParams({ agent_name: config.name, hours: el('agentTracesHours').value, limit: '50' });
        try {
            const result = await getJson(`/dashboard/api/traces?${params}`);
            tracesTable.setRows((result.traces || []).map((t) => Object.assign({ started: traceStart(t) }, t)));
        } catch (e) {
            tracesTable.setError(e.message);
        }
    }

    function traceLink(t) {
        const params = new URLSearchParams({ trace_id: t.trace_id, hours: el('agentTracesHours').value });
        return `<a class="m-link" href="/dashboard/traces?${params}">Open</a>`;
    }

    function startTraces() {
        const esc = MateTable.esc;
        tracesTable = new MateTable(el('agentTracesTable'), {
            noun: ['trace', 'traces'],
            label: 'Traces',
            empty: 'No traces of this agent in this period.',
            columns: [
                { key: 'started', label: 'Started', searchable: false, render: (t) => when(t.started) },
                { key: 'root_name', label: 'Root span' },
                { key: 'total_duration_ms', label: 'Duration', align: 'right', searchable: false,
                  render: (t) => esc(t.total_duration_ms != null ? `${number(t.total_duration_ms)} ms` : '—') },
                { key: 'span_count', label: 'Spans', align: 'right', searchable: false },
                { label: 'Inspect', align: 'right', render: traceLink },
            ],
        });
        loadTraces();
    }

    function reloadTraces() {
        if (tracesTable) loadTraces();
    }

    // Channels: the triggers, widget keys and Slack integrations of the agent
    let channelTables = null;

    const activeBadge = (on) => (on
        ? '<span class="m-badge m-badge-success">On</span>'
        : '<span class="m-badge">Off</span>');

    function startChannels() {
        const esc = MateTable.esc;
        channelTables = {
            triggers: new MateTable(el('agentTriggersTable'), {
                noun: ['trigger', 'triggers'],
                label: 'Triggers',
                search: false,
                empty: 'No trigger runs this agent.',
                columns: [
                    { key: 'name', label: 'Name', className: 'm-cell-strong' },
                    { key: 'trigger_type', label: 'Type' },
                    { key: 'when', label: 'When', className: 'm-mono',
                      value: (t) => (t.trigger_type === 'cron' ? t.cron_expression : t.webhook_path) || '' },
                    { key: 'output_type', label: 'Output' },
                    { key: 'last_fired_at', label: 'Last run', render: (t) => when(t.last_fired_at) },
                    { key: 'is_enabled', label: 'Enabled', render: (t) => activeBadge(t.is_enabled) },
                ],
            }),
            slack: new MateTable(el('agentSlackTable'), {
                noun: ['integration', 'integrations'],
                label: 'Slack integrations',
                search: false,
                empty: 'Not connected to Slack.',
                columns: [
                    { key: 'label', label: 'Label', className: 'm-cell-strong' },
                    { key: 'platform', label: 'Platform' },
                    { key: 'team_id', label: 'Team', className: 'm-mono' },
                    { key: 'is_active', label: 'Active', render: (i) => activeBadge(i.is_active) },
                ],
            }),
        };
        if (el('agentWidgetKeysTable')) {
            channelTables.widget = new MateTable(el('agentWidgetKeysTable'), {
                noun: ['widget key', 'widget keys'],
                label: 'Widget keys',
                search: false,
                empty: 'No widget key: the agent is on no website.',
                columns: [
                    { key: 'label', label: 'Label', className: 'm-cell-strong' },
                    // The start of the key only: the dialog shows it whole
                    { key: 'api_key', label: 'Key', className: 'm-mono', sortable: false,
                      render: (k) => esc(`${String(k.api_key || '').slice(0, 10)}…`) },
                    { key: 'allowed_origins', label: 'Sites', sortable: false,
                      render: (k) => esc((k.allowed_origins || []).join(', ') || 'Any') },
                    { key: 'is_active', label: 'Active', render: (k) => activeBadge(k.is_active) },
                ],
            });
            // The dialog adds, turns off and deletes keys: list them again when it closes
            new MutationObserver(() => {
                if (el('widgetKeysModal').classList.contains('hidden')) loadChannels();
            }).observe(el('widgetKeysModal'), { attributes: true, attributeFilter: ['class'] });
        }
        loadChannels();
    }

    async function loadChannels() {
        const mine = (rows) => (rows || []).filter((row) => row.agent_name === config.name);
        const load = async (table, url, pick) => {
            if (!table) return;
            try {
                table.setRows(pick(await getJson(url)));
            } catch (e) {
                table.setError(e.message);
            }
        };
        await Promise.all([
            load(channelTables.triggers, `/dashboard/api/triggers?${new URLSearchParams({ agent_name: config.name })}`,
                 (r) => r.triggers || []),
            load(channelTables.widget, `/dashboard/api/widget-keys?${new URLSearchParams({ project_id: config.project_id })}`,
                 (r) => mine(r.keys)),
            load(channelTables.slack, '/dashboard/api/channel-integrations', (r) => mine(r.integrations)),
        ]);
    }

    function manageWidgetKeys() {
        showWidgetKeysModal(config.name, config.project_id);
    }

    // Memory: the people the agent remembers, and each one's memories (server/memory_routes.py)
    let peopleTable = null;
    let memoryTable = null;
    let memorySearch = null;     // the query that finds one person, or null for everyone
    let openPerson = null;

    const memoryUrl = (suffix) => `/dashboard/api/agents/${encodeURIComponent(config.name)}/memories${suffix || ''}`;

    function viaText(p) {
        if (p.via === 'widget') return `Widget visitor${p.widget_key_label ? ` (${p.widget_key_label})` : ''}`;
        if (p.via === 'app') return `A user an app names (token of ${p.via_id || '—'})`;
        return 'Signed-in user';
    }

    function showMemoryState(result) {
        let text = result.enabled
            ? `On: memories are kept ${result.retention_days} days after they were last said or confirmed.`
            : 'Off: nothing new is remembered and the agent is given nothing.';
        if (!result.enabled && result.total && !result.searched) text += ' What was kept stays until it expires.';
        el('agentMemoryState').textContent = text;
        if (!result.searched) el('agentMemoryDeleteAll').hidden = !result.total;
    }

    async function startMemory() {
        const esc = MateTable.esc;
        peopleTable = new MateTable(el('agentMemoryPeople'), {
            noun: ['person', 'people'],
            label: 'People',
            search: false,
            empty: 'The agent remembers nobody yet.',
            filtered: () => memorySearch !== null,
            columns: [
                { key: 'person', label: 'Person', render: (p) => `<code>${esc(p.person.slice(3, 15))}…</code>` },
                { key: 'via', label: 'Came as', render: (p) => esc(viaText(p)) + (p.busy
                    ? `<div class="agent-memory-busy"><i class="fas fa-triangle-exclamation" aria-hidden="true"></i> `
                      + `${esc(String(p.conversations_today))} conversations in the last day. If the app doesn't name `
                      + `its users, they are all this one person, and each is given the others' memories.</div>` : '') },
                { key: 'memories', label: 'Memories', align: 'right' },
                { key: 'updated_at', label: 'Last updated', render: (p) => when(p.updated_at) },
                { label: 'Open', align: 'right', render: (p) => `<button type="button" class="m-btn m-btn-ghost m-btn-sm" `
                    + `data-click="mateAgentPage.openPerson" data-args='${esc(JSON.stringify([p.person]))}'>Memories</button>` },
            ],
            fetch: async ({ offset, limit }) => {
                const params = new URLSearchParams(Object.assign({ offset, limit }, memorySearch || {}));
                const result = await getJson(`${memoryUrl()}?${params}`);
                showMemoryState(result);
                return { rows: result.people || [], total: result.total || 0 };
            },
        });
        memoryTable = new MateTable(el('agentMemoryList'), {
            noun: ['memory', 'memories'],
            label: 'Memories',
            search: false,
            empty: 'No memories of this person.',
            columns: [
                { key: 'content', label: 'Memory' },
                { key: 'updated_at', label: 'Last said or confirmed', render: (m) => when(m.updated_at) },
                { key: 'expires_at', label: 'Expires', render: (m) => when(m.expires_at) },
                { label: 'Delete', align: 'right', render: (m) => `<button type="button" class="m-btn m-btn-ghost m-btn-sm" `
                    + `data-click="mateAgentPage.deleteMemory" data-args='${esc(JSON.stringify([m.id]))}' `
                    + `aria-label="Delete this memory"><i class="fas fa-trash" aria-hidden="true"></i></button>` },
            ],
        });
        el('agentMemoryFind').addEventListener('submit', (event) => {
            event.preventDefault();
            findPerson();
        });
        try {
            const keys = ((await getJson(`/dashboard/api/widget-keys?${new URLSearchParams({ project_id: config.project_id })}`)).keys || [])
                .filter((key) => key.agent_name === config.name);
            el('agentMemoryWidgetKey').replaceChildren(...keys.map((key) => new Option(key.label || `Key ${key.id}`, key.id)));
        } catch (e) { /* no keys to pick */ }
    }

    function memoryKind() {
        const kind = el('agentMemoryKind').value;
        document.querySelectorAll('#agentMemoryFind [data-memory-kind]').forEach((f) => { f.hidden = f.dataset.memoryKind !== kind; });
    }

    function findPerson() {
        const value = (id) => el(id).value.trim();
        const kind = el('agentMemoryKind').value;
        let search = null;
        if (kind === 'user' && value('agentMemoryUserId')) search = { user_id: value('agentMemoryUserId') };
        if (kind === 'widget' && value('agentMemoryWidgetKey') && value('agentMemoryVisitor')) {
            search = { widget_key_id: value('agentMemoryWidgetKey'), visitor_id: value('agentMemoryVisitor') };
        }
        if (kind === 'app' && value('agentMemoryAppOwner') && value('agentMemoryEndUser')) {
            search = { app_user_id: value('agentMemoryAppOwner'), end_user: value('agentMemoryEndUser') };
        }
        if (!search) {
            notify('Fill in who to look for.', 'error');
            return;
        }
        memorySearch = search;
        el('agentMemoryEveryone').hidden = false;
        closePerson();
        peopleTable.reload({ firstPage: true });
    }

    function memoryEveryone() {
        memorySearch = null;
        el('agentMemoryEveryone').hidden = true;
        el('agentMemoryFind').reset();
        memoryKind();
        peopleTable.reload({ firstPage: true });
    }

    async function loadPerson() {
        try {
            memoryTable.setRows((await getJson(memoryUrl(`/${encodeURIComponent(openPerson)}`))).memories || []);
        } catch (e) {
            memoryTable.setError(e.message);
        }
    }

    function openPersonMemories(person) {
        openPerson = person;
        el('agentMemoryPersonTitle').textContent = `Memories of ${person.slice(3, 15)}…`;
        el('agentMemoryPerson').hidden = false;
        loadPerson();
    }

    function closePerson() {
        openPerson = null;
        el('agentMemoryPerson').hidden = true;
    }

    async function deleteMemories(suffix, question, title) {
        if (!await showConfirm(question, title, 'Delete', 'Cancel', 'danger')) return false;
        const response = await fetch(memoryUrl(suffix), { method: 'DELETE', credentials: 'same-origin' });
        if (!response.ok && response.status !== 404) {
            notify(`Not deleted (${response.status})`, 'error');
            return false;
        }
        const deleted = response.ok ? (await response.json()).deleted : 0;
        notify(`Deleted ${deleted} ${deleted === 1 ? 'memory' : 'memories'}.`);
        peopleTable.reload();
        return true;
    }

    async function deleteMemory(id) {
        if (await deleteMemories(`/${encodeURIComponent(openPerson)}/${id}`,
            'Delete this memory? This cannot be undone.', 'Delete memory')) loadPerson();
    }

    async function deletePersonMemories() {
        if (await deleteMemories(`/${encodeURIComponent(openPerson)}`,
            "Delete everything the agent remembers of this person? This cannot be undone.", "Delete this person's memories")) closePerson();
    }

    async function deleteAllMemories() {
        if (await deleteMemories('', `Delete everything ${config.name} remembers of everyone? This cannot be undone.`,
            'Delete all memories')) closePerson();
    }

    // Test: the Work Room framed, loaded when the tab first opens
    function startTest() {
        const frame = el('agentTestFrame');
        if (frame && !frame.src) frame.src = frame.dataset.src;
    }

    function openTab(id) {
        const name = id.replace(/^tab-/, '');
        if (name === 'versions' && !loaded.versions) loadVersionHistory(config.id, config.name);
        if (name === 'sessions' && !loaded.sessions) startSessions();
        if (name === 'evals' && !loaded.evals) startEvals();
        if (name === 'usage' && !loaded.usage) startUsage();
        if (name === 'traces' && !loaded.traces) startTraces();
        if (name === 'channels' && !loaded.channels) startChannels();
        if (name === 'memory' && !loaded.memory) startMemory();
        if (name === 'test') startTest();
        loaded[name] = true;
        // The tab is in the address, so a reload (after a rollback, say) comes back to it
        try { history.replaceState(null, '', name === 'settings' ? window.location.pathname + window.location.search : `#${name}`); } catch (e) { /* no address change */ }
    }

    function startTabs() {
        const list = document.querySelector('#agentPage [data-m-tabs]');
        if (!list || mode !== 'edit') return;
        list.addEventListener('m-tab-change', (event) => openTab(event.detail.id));
        const wanted = window.location.hash.replace('#', '');
        if (wanted && el(`tab-${wanted}`)) mateTabs.select(`tab-${wanted}`);
    }

    async function remove() {
        closeMenu();
        const back = el('agentBackLink').getAttribute('href');
        deleteAgent(config.id, config.name, truthy(config.hardcoded), () => leave(back));
    }

    async function exportAgent() {
        closeMenu();
        try {
            const params = new URLSearchParams({ root_agent: config.name, project_id: config.project_id });
            const response = await fetch(`/dashboard/api/agents/export?${params}`, { credentials: 'same-origin' });
            if (!response.ok) throw new Error(String(response.status));
            const exported = await response.json();
            const url = URL.createObjectURL(new Blob([JSON.stringify(exported, null, 2)], { type: 'application/json' }));
            const a = document.createElement('a');
            a.href = url;
            a.download = `${config.name}-${new Date().toISOString().split('T')[0]}.json`;
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
        } catch (e) {
            notify(`Export failed: ${e.message}`, 'error');
        }
    }

    function approvals() {
        // The dialog's settings go into the Tools field; Save stores them with the rest
        window.mateApprovalSettings.open({ name: field('Name').value, tool_config: jsonValue('ToolConfig') || '{}' },
            async (toolConfig) => {
                field('ToolConfig').value = asField(toolConfig);
                syncJsonToToolConfig(P);
                updateToolConfigSummary(P);
                changed();
                return true;
            });
    }

    // ── Long-term memory: tool_config.memory (shared/utils/person_memory.py) ──
    // The fields write the settings into the Tools JSON; Save stores them with the rest.

    function fillPeople() {
        const memory = (parsed('ToolConfig') || {}).memory;
        const settings = memory && typeof memory === 'object' ? memory : null;
        el('agentPeopleEnabled').checked = !!settings && settings.enabled !== false;
        el('agentPeopleRemember').value = (settings && settings.remember) || '';
        el('agentPeopleRetention').value = (settings && settings.retention_days) || '';
        el('agentPeopleModel').value = (settings && settings.model) || '';
    }

    function writePeople() {
        let tools = parsed('ToolConfig');
        if (!tools || typeof tools !== 'object' || Array.isArray(tools)) tools = {};
        const enabled = el('agentPeopleEnabled').checked;
        const remember = el('agentPeopleRemember').value;
        const days = parseInt(el('agentPeopleRetention').value, 10);
        const model = el('agentPeopleModel').value.trim();
        if (!enabled && !tools.memory && !remember.trim() && !days && !model) return;
        // Off keeps the settings, so the retention still applies to what was kept
        const settings = { enabled };
        if (remember.trim()) settings.remember = remember;
        if (days) settings.retention_days = days;
        if (model) settings.model = model;
        tools.memory = settings;
        field('ToolConfig').value = asField(tools);
        syncJsonToToolConfig(P);
        updateToolConfigSummary(P);
    }

    function watchPeople() {
        el('agentPeopleFields').addEventListener('input', writePeople);
        el('agentPeopleFields').addEventListener('change', writePeople);
        // The JSON edited by hand, or by a dialog: the fields follow it
        field('ToolConfig').addEventListener('change', fillPeople);
        document.querySelector('[data-section="people"]').addEventListener('toggle', fillPeople);
        // Tools' Clear and the dialogs change the JSON on a click
        document.addEventListener('click', (event) => {
            if (!el('agentPeopleFields').contains(event.target)) setTimeout(fillPeople, 0);
        });
        fillPeople();
    }

    // ── Conversations: tool_config.conversations (shared/utils/conversation_retention.py) ──

    function confirmDeletion(count) {
        const what = count === 1 ? '1 conversation is' : `${count} conversations are`;
        return showConfirm(`${what} older than the time you set. Saving deletes them for good, with their files, `
            + 'within a few hours. Usage and cost stay.', 'Delete older conversations', 'Save and delete', 'Cancel', 'danger');
    }

    function showKeepDays() {
        el('agentKeepDaysField').hidden = el('agentKeepChoice').value !== 'days';
    }

    function fillKeep() {
        const settings = (parsed('ToolConfig') || {}).conversations;
        const days = settings && typeof settings === 'object' ? settings.retention_days : null;
        el('agentKeepChoice').value = !days ? '' : (days === 'keep' ? 'keep' : 'days');
        el('agentKeepDays').value = Number.isInteger(days) ? days : '';
        showKeepDays();
    }

    function writeKeep(event) {
        showKeepDays();
        let tools = parsed('ToolConfig');
        if (!tools || typeof tools !== 'object' || Array.isArray(tools)) tools = {};
        const choice = el('agentKeepChoice').value;
        if (event.target === el('agentKeepChoice') && !el('agentKeepDays').value) el('agentKeepDays').value = 30;
        const days = choice === 'days' ? parseInt(el('agentKeepDays').value, 10) : choice;
        if (days) tools.conversations = { retention_days: days };
        else delete tools.conversations;
        field('ToolConfig').value = Object.keys(tools).length ? asField(tools) : '';
        syncJsonToToolConfig(P);
        updateToolConfigSummary(P);
    }

    async function startKeep() {
        el('agentKeepFields').addEventListener('input', writeKeep);
        el('agentKeepFields').addEventListener('change', writeKeep);
        field('ToolConfig').addEventListener('change', fillKeep);
        document.querySelector('[data-section="conversations"]').addEventListener('toggle', fillKeep);
        document.addEventListener('click', (event) => {
            if (!el('agentKeepFields').contains(event.target)) setTimeout(fillKeep, 0);
        });
        fillKeep();
        const query = mode === 'edit' ? `?agent_name=${encodeURIComponent(config.name)}` : '';
        try {
            const kept = await getJson(`/dashboard/api/conversation-retention${query}`);
            const days = kept.workspace_days;
            el('agentKeepDefault').textContent = `The workspace's default (${days ? `${days} days` : 'kept'})`;
            el('agentKeepWaits').hidden = !kept.waits_for_confirmation;
        } catch (e) { /* the option keeps its plain name */ }
    }

    // ── Guardrails: presets and JSON in step ──────────────────────────────

    function writeGuardrailJson(config) {
        const text = JSON.stringify(config, null, 2);
        field('GuardrailConfig').value = text;
        const editor = (typeof monacoEditors !== 'undefined') && monacoEditors[P + 'GuardrailConfigEditor'];
        if (editor) setJsonInEditor(editor, text);
    }

    function watchGuardrails() {
        const fields = el('agentGuardrailFields');
        if (!fields) return;
        const onEdit = (event) => {
            if (event.target === field('GuardrailConfig')) syncJsonToGuardrailConfig(P);
            else writeGuardrailJson(buildGuardrailConfigFromPresets(P));
        };
        fields.addEventListener('input', onEdit);
        fields.addEventListener('change', onEdit);
    }

    function clearGuardrails() {
        clearJsonField(P, 'GuardrailConfig');
        syncJsonToGuardrailConfig(P);
        changed();
    }

    function roleKey(event) {
        if (event.key === 'Enter') {
            event.preventDefault();
            addRole(el('agentRoleAdd').value);
        }
    }

    // ── Start ─────────────────────────────────────────────────────────────

    function start() {
        fill();
        field('Type').addEventListener('change', showMaxIterations);
        watchGuardrails();
        watchPeople();
        startKeep();
        // Enter in the role field adds the role rather than submitting the form
        el('agentRoleAdd').addEventListener('keydown', (event) => { if (event.key === 'Enter') event.preventDefault(); });
        el('agentForm').addEventListener('input', changed);
        el('agentForm').addEventListener('change', changed);
        // Clear, the dialogs (file search, memory blocks, approvals) and the pickers' chips
        document.addEventListener('click', () => setTimeout(changed, 0));
        startInstructionEditor();
        startModelGroups();
        startTabs();
        if (mode === 'edit' && typeof loadFileSearchData === 'function') loadFileSearchData(P);
        loadConnected();
        markClean();

        window.addEventListener('beforeunload', (event) => {
            if (isDirty()) {
                event.preventDefault();
                event.returnValue = '';
            }
        });
        try {
            const message = sessionStorage.getItem(FLASH_KEY);
            if (message) {
                sessionStorage.removeItem(FLASH_KEY);
                notify(message);
            }
        } catch (e) { /* no flash */ }
    }

    window.mateAgentPage = {
        save, discard, remove, exportAgent, approvals,
        addParent, removeParent, removeRole, roleKey, clearGuardrails,
        addRoleFromInput: () => addRole(el('agentRoleAdd').value),
        // After a rollback: the page of the version's name, on the tab shown
        reloadAs: (name) => leave(pageUrl(name, window.location.hash)),
        reloadSessions, reloadUsage, reloadTraces, manageWidgetKeys,
        memoryKind, memoryEveryone, openPerson: openPersonMemories, closePerson,
        deleteMemory, deletePersonMemories, deleteAllMemories,
        checkSignIn, copyCallback, disconnectAll,
        isDirty,
    };

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();
