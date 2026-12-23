/**
 * Agent Utilities Module
 * The Agents list: hierarchy, filtering, clone, import, and the instruction editor
 * dialog. The agent editor itself is the agent page (agent-page.js).
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('filterAgents', 'hideCloneAgentModal', 'hideCopyWorkspaceModal', 'hideImportModal',
                  'hideMoveWorkspaceModal', 'loadMovePreview', 'openInstructionModal', 'showImportModal',
                  'showMoveProjectModal',
                  'submitCloneAgent', 'submitCopyWorkspace', 'submitMoveWorkspace', 'updateClonePreview',
                  'updateCloneSuffix', 'updateCopyPreview', 'updateCopyProjects', 'updateCopySuffix',
                  'updateMoveProjects');

// --- Clone agent tree to another project (#19) -------------------------

let cloneAgentRootName = null;

// Mirrors TemplateService.slugify_project_name so the pre-filled suffix matches
// what a template import would have produced for the same project.
function slugifyProjectName(name) {
    let text = String(name || '').toLowerCase().trim();
    text = text.replace(/[^\w\s-]/g, '');
    text = text.replace(/[-\s]+/g, '_');
    return text.replace(/^_+|_+$/g, '') || 'project';
}

function showCloneAgentModal(rootName) {
    cloneAgentRootName = rootName;
    const select = document.getElementById('cloneTargetProject');
    select.replaceChildren(...(window.projects || []).map(p => new Option(p.name, p.id)));
    document.getElementById('cloneAgentRootLabel').textContent = rootName;
    updateCloneSuffix();
    mateDialog.open('cloneAgentModal', { onClose: () => { cloneAgentRootName = null; } });
}

function hideCloneAgentModal() {
    mateDialog.close('cloneAgentModal');
}

function updateCloneSuffix() {
    const select = document.getElementById('cloneTargetProject');
    const project = (window.projects || []).find(p => String(p.id) === select.value);
    document.getElementById('cloneSuffix').value = '_' + slugifyProjectName(project ? project.name : '');
    updateClonePreview();
}

function updateClonePreview() {
    const suffix = document.getElementById('cloneSuffix').value;
    document.getElementById('clonePreview').textContent =
        cloneAgentRootName ? `${cloneAgentRootName}${suffix}` : '';
}

async function submitCloneAgent() {
    const targetId = document.getElementById('cloneTargetProject').value;
    const suffix = document.getElementById('cloneSuffix').value.trim();
    if (!cloneAgentRootName || !targetId || !suffix) {
        showNotification('Target project and suffix are required', 'error');
        return;
    }
    try {
        const resp = await fetch(`/dashboard/api/agents/${encodeURIComponent(cloneAgentRootName)}/clone`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                target_project_id: parseInt(targetId, 10),
                suffix: suffix,
                include_memory_blocks: document.getElementById('cloneMemoryBlocks').checked,
                include_file_search: document.getElementById('cloneFileSearch').checked,
            }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            showNotification(data.detail || 'Clone failed', 'error');
            return;
        }
        hideCloneAgentModal();
        const sources = data.knowledge_sources_copied || [];
        showNotification(`Cloned ${data.cloned.length} agent(s) — new root: ${data.new_root}`
            + (sources.length ? `, with ${sources.length} knowledge source(s)` : ''));
        if (typeof refreshAgentsPage === 'function') refreshAgentsPage();
    } catch (e) {
        showNotification('Clone failed', 'error');
    }
}

// --- Copy agent tree to another workspace (#495) -----------------------

let copyAgentRootName = null;

// The other workspaces the caller is an owner or admin of, with their projects
function copyTargets() {
    const el = document.getElementById('copy-targets-json');
    try {
        return el ? JSON.parse(el.textContent || '[]') : [];
    } catch (e) {
        return [];
    }
}

function showCopyWorkspaceModal(rootName) {
    copyAgentRootName = rootName;
    const select = document.getElementById('copyTargetWorkspace');
    select.replaceChildren(...copyTargets().map(w => new Option(w.name, w.id)));
    document.getElementById('copyWorkspaceRootLabel').textContent = rootName;
    document.getElementById('copyWorkspaceForm').hidden = false;
    document.getElementById('copyWorkspaceResult').hidden = true;
    document.getElementById('copyWorkspaceSubmit').hidden = false;
    document.getElementById('copyWorkspaceCancel').textContent = 'Cancel';
    updateCopyProjects();
    mateDialog.open('copyWorkspaceModal', { onClose: () => { copyAgentRootName = null; } });
}

function hideCopyWorkspaceModal() {
    mateDialog.close('copyWorkspaceModal');
}

function updateCopyProjects() {
    const workspaceId = document.getElementById('copyTargetWorkspace').value;
    const workspace = copyTargets().find(w => String(w.id) === workspaceId);
    document.getElementById('copyTargetProject').replaceChildren(
        ...(workspace ? workspace.projects : []).map(p => new Option(p.name, p.id)));
    updateCopySuffix();
}

function updateCopySuffix() {
    const select = document.getElementById('copyTargetProject');
    const option = select.options[select.selectedIndex];
    document.getElementById('copySuffix').value = '_' + slugifyProjectName(option ? option.text : '');
    updateCopyPreview();
}

function updateCopyPreview() {
    const suffix = document.getElementById('copySuffix').value;
    document.getElementById('copyPreview').textContent =
        copyAgentRootName ? `${copyAgentRootName}${suffix}` : '';
}

// One titled list of the result, left out when it has no items
function copyResultSection(title, items) {
    if (!items.length) return null;
    const section = document.createElement('div');
    const heading = document.createElement('p');
    heading.className = 'm-label';
    heading.textContent = title;
    const list = document.createElement('ul');
    list.className = 'm-list';
    items.forEach(text => {
        const li = document.createElement('li');
        li.textContent = text;
        list.appendChild(li);
    });
    section.append(heading, list);
    return section;
}

function showCopyResult(data) {
    const toEnter = Object.entries(data.to_enter || {}).flatMap(
        ([agent, fields]) => fields.map(f => `${agent}: ${f}`));
    const triggers = Object.entries(data.triggers_to_enter || {}).flatMap(
        ([trigger, fields]) => fields.map(f => `Trigger ${trigger}: ${f}`));
    const summary = document.createElement('p');
    summary.textContent = `Copied ${data.cloned.length} agent(s), new root ${data.new_root}: `
        + `${data.test_cases_copied} test case(s), ${data.triggers_copied} trigger(s) (disabled), `
        + `${data.memory_blocks_copied} memory block(s).`;
    const result = document.getElementById('copyWorkspaceResult');
    result.replaceChildren(...[
        summary,
        copyResultSection('Enter in the target workspace', toEnter.concat(triggers,
            (data.knowledge_to_enter || []).map(n => `Knowledge source ${n}: its key`),
            (data.integrations_to_enter || []).map(n => `Channel integration ${n}: its token`))),
        copyResultSection('File-search stores left out',
            (data.file_search_left_out || []).map(s => `${s.agent}: ${s.store}`)),
        copyResultSection('Knowledge sources copied, with their documents', data.knowledge_sources_copied || []),
        copyResultSection('Skills added to the target workspace', (data.skills && data.skills.added) || []),
        copyResultSection('Before it runs there', data.notes || []),
    ].filter(Boolean));
    document.getElementById('copyWorkspaceForm').hidden = true;
    result.hidden = false;
    document.getElementById('copyWorkspaceSubmit').hidden = true;
    document.getElementById('copyWorkspaceCancel').textContent = 'Close';
}

async function submitCopyWorkspace() {
    const targetId = document.getElementById('copyTargetProject').value;
    const suffix = document.getElementById('copySuffix').value.trim();
    if (!copyAgentRootName || !targetId || !suffix) {
        showNotification('Workspace, project and suffix are required', 'error');
        return;
    }
    try {
        const resp = await fetch(
            `/dashboard/api/agents/${encodeURIComponent(copyAgentRootName)}/copy-to-workspace`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                target_project_id: parseInt(targetId, 10),
                suffix: suffix,
                include_memory_blocks: document.getElementById('copyMemoryBlocks').checked,
            }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            showNotification(data.detail || 'Copy failed', 'error');
            return;
        }
        showCopyResult(data);
    } catch (e) {
        showNotification('Copy failed', 'error');
    }
}

// --- Move to another workspace: an agent tree (#495) or a project (#498) ---

// What the dialog moves: {kind: 'agent', name} or {kind: 'project', id, name}
let moveSubject = null;
let moveDone = false;

// The other workspaces the caller is an owner or admin of, with or without projects
function workspaceTargets() {
    const el = document.getElementById('workspace-targets-json');
    try {
        return el ? JSON.parse(el.textContent || '[]') : [];
    } catch (e) {
        return [];
    }
}

function showMoveWorkspaceModal(rootName) {
    openMoveDialog({ kind: 'agent', name: rootName });
}

function showMoveProjectModal(projectId) {
    const project = (window.projects || []).find(p => p.id === projectId);
    if (!project) {
        showNotification('Project not found', 'error');
        return;
    }
    mateDialog.close('projectModal');
    openMoveDialog({ kind: 'project', id: project.id, name: project.name });
}

function openMoveDialog(subject) {
    moveSubject = subject;
    moveDone = false;
    const project = subject.kind === 'project';
    document.getElementById('moveWorkspaceTitle').textContent =
        project ? 'Move project to workspace' : 'Move to workspace';
    document.getElementById('moveWorkspaceHintAgent').hidden = project;
    document.getElementById('moveWorkspaceHintProject').hidden = !project;
    document.getElementById(project ? 'moveWorkspaceProjectLabel' : 'moveWorkspaceRootLabel')
        .textContent = subject.name;
    document.getElementById('moveTargetProjectField').hidden = project;
    document.getElementById('moveMemoryBlocksField').hidden = project;
    document.getElementById('moveTargetWorkspace').replaceChildren(
        ...(project ? workspaceTargets() : copyTargets()).map(w => new Option(w.name, w.id)));
    document.getElementById('moveWorkspaceForm').hidden = false;
    document.getElementById('moveWorkspaceResult').hidden = true;
    document.getElementById('moveWorkspaceSubmit').hidden = false;
    document.getElementById('moveWorkspaceCancel').textContent = 'Cancel';
    updateMoveProjects();
    mateDialog.open('moveWorkspaceModal', { onClose: () => {
        moveSubject = null;
        // What moved has left this workspace's list
        if (moveDone) window.location.reload();
    } });
}

function hideMoveWorkspaceModal() {
    mateDialog.close('moveWorkspaceModal');
}

function updateMoveProjects() {
    if (moveSubject && moveSubject.kind === 'agent') {
        const workspaceId = document.getElementById('moveTargetWorkspace').value;
        const workspace = copyTargets().find(w => String(w.id) === workspaceId);
        document.getElementById('moveTargetProject').replaceChildren(
            ...(workspace ? workspace.projects : []).map(p => new Option(p.name, p.id)));
    }
    loadMovePreview();
}

// Where the move goes, as the routes take it: {url, field, value}
function moveRequest() {
    if (!moveSubject) return null;
    if (moveSubject.kind === 'project') {
        return { url: `/dashboard/api/projects/${encodeURIComponent(moveSubject.id)}/move-to-workspace`,
                 field: 'target_workspace_id', value: document.getElementById('moveTargetWorkspace').value };
    }
    return { url: `/dashboard/api/agents/${encodeURIComponent(moveSubject.name)}/move-to-workspace`,
             field: 'target_project_id', value: document.getElementById('moveTargetProject').value };
}

// What a move does, as the preview and the result both list it
function moveSections(data) {
    const toEnter = Object.entries(data.to_enter || {}).flatMap(
        ([agent, fields]) => fields.map(f => `${agent}: ${f}`));
    const triggers = Object.entries(data.triggers_to_enter || {}).flatMap(
        ([trigger, fields]) => fields.map(f => `Trigger ${trigger}: ${f}`));
    const stays = [
        ...(data.widget_keys_disabled || []).map(k => `Widget key ${k} (disabled)`),
        ...(data.client_apps_left || []).map(a => `App ${a.app}, which can no longer call ${a.agent}`),
        ...(data.integrations_disabled || []).map(i => `Channel integration ${i} (disabled)`),
        ...(data.file_search_left_out || []).map(s => `File-search store ${s.store}, linked to ${s.agent}`),
        ...(data.rate_limits_left || []).map(n => `Budget of ${n}`),
        ...(data.alert_rules_left || []).map(n => `Alert rule ${n}`),
    ];
    if (data.project) {
        stays.unshift(`The project ${data.project.name} itself, without its agents and memory blocks`);
        if (data.template_unlinked) {
            stays[0] += `, no longer linked to the template ${data.template_unlinked}`;
        }
        stays.push(
            ...(data.deleted_memory_blocks_left
                ? [`${data.deleted_memory_blocks_left} deleted memory block(s), with their history`] : []),
            ...(data.file_search_stores_left || []).map(s => `File-search store ${s}`),
            ...(data.project_budget_left ? [`The project's budget`] : []),
            ...(data.project_alert_rules_left || []).map(n => `Alert rule ${n}`));
    }
    if (data.conversations_kept) {
        stays.unshift(`${data.conversations_kept} conversation(s), with the files saved in them`);
    }
    const knowledgeKeys = (data.knowledge_to_enter || []).map(n => `Knowledge source ${n}: its key`);
    const integrationTokens = (data.integrations_to_enter || []).map(
        n => `Channel integration ${n}: its token (the copy is switched off until then)`);
    return [
        copyResultSection('Keys removed: enter them in the target workspace',
            toEnter.concat(triggers, knowledgeKeys, integrationTokens)),
        copyResultSection('Knowledge sources that go, with their documents',
            data.knowledge_sources_moved || data.knowledge_sources_copied || []),
        copyResultSection('Stays in this workspace', stays),
        copyResultSection('Skills added to the target workspace', (data.skills && data.skills.added) || []),
        copyResultSection('Before it runs there', data.notes || []),
    ];
}

function moveSummary(data, done) {
    const p = document.createElement('p');
    const agents = data.agents.length ? `: ${data.agents.join(', ')}` : '';
    const memories = data.person_memories_moved ? `, ${data.person_memories_moved} memories of people` : '';
    const along = `${data.test_cases_moved} test case(s)${memories} and ${data.triggers_moved} trigger(s) (disabled)`;
    if (data.project) {
        p.textContent = `${done ? 'Moved' : 'Moves'} ${data.agents.length} agent(s)${agents}, `
            + `${data.memory_blocks_moved} memory block(s), ${along} to a new project `
            + `${data.project.name} there.`;
    } else {
        p.textContent = `${done ? 'Moved' : 'Moves'} ${data.agents.length} agent(s)${agents}, with ${along}`
            + (done ? `, ${data.memory_blocks_copied} memory block(s) copied.` : '.');
    }
    return p;
}

function renderMovePreview(data) {
    const preview = document.getElementById('moveWorkspacePreview');
    const blocked = data.blocked || [];
    const parts = [];
    if (blocked.length) {
        const notice = document.createElement('div');
        notice.className = 'm-notice m-notice-warning';
        const icon = document.createElement('i');
        icon.className = 'fas fa-ban';
        icon.setAttribute('aria-hidden', 'true');
        const body = document.createElement('div');
        body.append(copyResultSection('In the way of the move', blocked));
        notice.append(icon, body);
        parts.push(notice);
    }
    parts.push(moveSummary(data, false), ...moveSections(data));
    preview.replaceChildren(...parts.filter(Boolean));
    document.getElementById('moveWorkspaceSubmit').disabled = blocked.length > 0;
}

async function loadMovePreview() {
    const preview = document.getElementById('moveWorkspacePreview');
    const submit = document.getElementById('moveWorkspaceSubmit');
    submit.disabled = true;
    preview.replaceChildren();
    const request = moveRequest();
    if (!request || !request.value) return;
    const subject = moveSubject;
    try {
        const resp = await fetch(`${request.url}?${request.field}=${encodeURIComponent(request.value)}`,
                                 { credentials: 'same-origin' });
        const data = await resp.json();
        // A later choice has asked again in the meantime
        const now = moveRequest();
        if (subject !== moveSubject || !now || now.value !== request.value) return;
        if (!resp.ok) {
            showNotification(data.detail || 'Could not check the move', 'error');
            return;
        }
        renderMovePreview(data);
    } catch (e) {
        showNotification('Could not check the move', 'error');
    }
}

async function submitMoveWorkspace() {
    const request = moveRequest();
    if (!request || !request.value) {
        showNotification(moveSubject && moveSubject.kind === 'project'
            ? 'A workspace is required' : 'Workspace and project are required', 'error');
        return;
    }
    const submit = document.getElementById('moveWorkspaceSubmit');
    submit.disabled = true;
    const body = { [request.field]: parseInt(request.value, 10) };
    if (moveSubject.kind === 'agent') {
        body.include_memory_blocks = document.getElementById('moveMemoryBlocks').checked;
    }
    try {
        const resp = await fetch(request.url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const data = await resp.json();
        if (resp.status === 409) {
            renderMovePreview(data);
            showNotification('Something is in the way of the move', 'error');
            return;
        }
        if (!resp.ok) {
            submit.disabled = false;
            showNotification(data.detail || 'Move failed', 'error');
            return;
        }
        moveDone = true;
        const attention = [];
        if (data.reloaded === false) {
            attention.push('The agent server did not reload the agents. Restart it: until it does, '
                + 'it may run them as they were in this workspace.');
        }
        if (data.memory_blocks_error) attention.push(data.memory_blocks_error);
        const result = document.getElementById('moveWorkspaceResult');
        result.replaceChildren(moveSummary(data, true),
            ...[copyResultSection('Needs attention', attention), ...moveSections(data)].filter(Boolean));
        document.getElementById('moveWorkspaceForm').hidden = true;
        result.hidden = false;
        submit.hidden = true;
        document.getElementById('moveWorkspaceCancel').textContent = 'Close';
    } catch (e) {
        submit.disabled = false;
        showNotification('Move failed', 'error');
    }
}

// ============================================================================
// Instruction Modal Handling
// ============================================================================

let instructionModalTargetId = '';

function initializeInstructionModalHandlers() {
    const modal = document.getElementById('editInstructionModal');
    if (!modal || modal.dataset.handlersAttached) {
        return;
    }

    const textarea = document.getElementById('editInstructionModalTextarea');
    const monacoContainer = document.getElementById('editInstructionModalMonacoContainer');
    const toggle = document.getElementById('editInstructionMarkdownToggle');
    const saveBtn = document.getElementById('editInstructionModalSaveBtn');
    const cancelBtn = document.getElementById('editInstructionModalCancelBtn');
    const closeBtn = document.getElementById('editInstructionModalCloseBtn');

    if (toggle) {
        toggle.addEventListener('change', () => {
            const editorId = 'editInstructionModalMonaco';
            if (toggle.checked) {
                // Switch to Monaco Markdown Editor
                const currentText = textarea.value || '';
                textarea.hidden = true;
                monacoContainer.hidden = false;

                if (!monacoEditors[editorId]) {
                    initMonacoEditor(editorId, currentText, 'markdown').then(editor => {
                        monacoEditors[editorId] = editor;
                        editor.focus();
                    });
                } else {
                    setJsonInEditor(monacoEditors[editorId], currentText);
                    setTimeout(() => {
                        monacoEditors[editorId].focus();
                    }, 50);
                }
            } else {
                // Switch to plain Textarea
                if (monacoEditors[editorId]) {
                    textarea.value = monacoEditors[editorId].getValue() || '';
                }
                monacoContainer.hidden = true;
                textarea.hidden = false;
                textarea.focus();
            }
        });
    }

    if (saveBtn) {
        saveBtn.addEventListener('click', () => closeInstructionModal(true));
    }
    if (cancelBtn) {
        cancelBtn.addEventListener('click', () => closeInstructionModal(false));
    }
    if (closeBtn) {
        closeBtn.addEventListener('click', () => closeInstructionModal(false));
    }
    // Escape and a click beside it close it without saving (dialogs.js)

    modal.dataset.handlersAttached = 'true';
}

function openInstructionModal(fieldId) {
    initializeInstructionModalHandlers();

    const field = document.getElementById(fieldId);
    const modal = document.getElementById('editInstructionModal');
    const textarea = document.getElementById('editInstructionModalTextarea');
    const monacoContainer = document.getElementById('editInstructionModalMonacoContainer');
    const toggle = document.getElementById('editInstructionMarkdownToggle');

    if (!field || !modal || !textarea) {
        return;
    }

    instructionModalTargetId = fieldId;
    textarea.value = field.value || '';

    // Reset toggle to false (plain textarea mode)
    if (toggle) {
        toggle.checked = false;
    }

    // Reset elements visibility
    textarea.hidden = false;
    if (monacoContainer) {
        monacoContainer.hidden = true;
    }

    mateDialog.open(modal, { focus: textarea, onClose: finishInstructionModal });

    setTimeout(() => {
        textarea.focus();
        textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    }, 0);
}

// Save closes it with true, the other ways without
function closeInstructionModal(saveChanges) {
    mateDialog.close('editInstructionModal', !!saveChanges);
}

function finishInstructionModal(saveChanges) {
    const modal = document.getElementById('editInstructionModal');
    const textarea = document.getElementById('editInstructionModalTextarea');
    const targetField = document.getElementById(instructionModalTargetId);
    const toggle = document.getElementById('editInstructionMarkdownToggle');
    const editorId = 'editInstructionModalMonaco';

    if (!modal || !textarea) {
        return;
    }

    if (saveChanges && targetField) {
        let newValue = '';
        if (toggle && toggle.checked && monacoEditors[editorId]) {
            newValue = monacoEditors[editorId].getValue() || '';
        } else {
            newValue = textarea.value || '';
        }

        if (targetField.value !== newValue) {
            targetField.value = newValue;
            targetField.dispatchEvent(new Event('input', { bubbles: true }));
        }

        if (window.onInstructionModalSave) {
            window.onInstructionModalSave(instructionModalTargetId, newValue);
        }
    }

    instructionModalTargetId = '';

    if (targetField) {
        setTimeout(() => {
            targetField.focus({ preventScroll: true });
        }, 0);
    }
}

function showImportModal() {
    mateDialog.open('importAgentsModal', { onClose: resetImportModal });
}

function hideImportModal() {
    mateDialog.close('importAgentsModal');
}

function resetImportModal() {
    const fileInput = document.getElementById('importFile');
    const preview = document.getElementById('importPreview');
    const submitBtn = document.getElementById('importSubmitBtn');
    if (fileInput) fileInput.value = '';
    if (preview) preview.hidden = true;
    if (submitBtn) submitBtn.disabled = true;
}

// ============================================================================
// Agent Hierarchy Management
// ============================================================================

/**
 * Build agent hierarchy map
 * NOTE: This function needs access to the configs variable from the template
 */
function buildAgentHierarchy(configs) {
    const hierarchy = {};

    // First pass: identify all agents and their direct children
    configs.forEach(config => {
        hierarchy[config.name] = {
            config: config,
            children: []
        };
    });

    // Second pass: build parent-child relationships
    configs.forEach(config => {
        if (config.parent_agents && Array.isArray(config.parent_agents)) {
            config.parent_agents.forEach(parentName => {
                if (hierarchy[parentName]) {
                    hierarchy[parentName].children.push(config.name);
                }
            });
        }
    });

    // Ensure children arrays are sorted for consistent ordering
    Object.keys(hierarchy).forEach(name => {
        hierarchy[name].children.sort((a, b) => a.localeCompare(b));
    });

    return hierarchy;
}

/**
 * Get all descendants of an agent (recursive)
 */
function getAllDescendants(agentName, hierarchy, descendants = new Set()) {
    if (!hierarchy[agentName]) return descendants;

    descendants.add(agentName);

    const children = hierarchy[agentName].children;
    children.forEach(childName => {
        getAllDescendants(childName, hierarchy, descendants);
    });

    return descendants;
}

// ============================================================================
// Search, Filter, and Hierarchical Rendering
// ============================================================================

const agentTableState = {
    configMap: new Map(),
    hierarchy: {},
    parentMap: new Map(),
    rowState: new Map(),
    agentRowKeys: new Map(),
    rootAgentNames: [],
    rootRowKeys: [],
    manualExpanded: new Set(),
    allowedAgents: new Set(),
    highlightAgents: new Set()
};

function getParentList(config) {
    if (!config) return [];
    const rawParents = config.parent_agents;
    if (Array.isArray(rawParents)) {
        return rawParents.filter(Boolean);
    }
    if (typeof rawParents === 'string') {
        const trimmed = rawParents.trim();
        if (!trimmed) {
            return [];
        }
        try {
            const parsed = JSON.parse(trimmed);
            if (Array.isArray(parsed)) {
                return parsed.filter(Boolean);
            }
        } catch (error) {
            // Not valid JSON; fall through
        }
        return trimmed.split(',').map(p => p.trim()).filter(Boolean);
    }
    return [];
}

function buildParentMap(configs) {
    const map = new Map();
    configs.forEach(config => {
        map.set(config.name, getParentList(config));
    });
    return map;
}

function computeFilterResult(agentConfigs, searchTerm, rootAgent) {
    const parentMap = buildParentMap(agentConfigs);

    const parentChildrenMap = new Map();
    parentMap.forEach((parents, childName) => {
        parents.forEach(parentName => {
            if (!parentChildrenMap.has(parentName)) {
                parentChildrenMap.set(parentName, []);
            }
            parentChildrenMap.get(parentName).push(childName);
        });
    });
    parentChildrenMap.forEach(children => children.sort((a, b) => a.localeCompare(b)));

    const hierarchy = {};
    agentConfigs.forEach(config => {
        const children = parentChildrenMap.get(config.name) || [];
        hierarchy[config.name] = { children };
    });

    let allowedByRoot = new Set();
    if (rootAgent) {
        allowedByRoot = getAllDescendants(rootAgent, hierarchy);
    } else {
        agentConfigs.forEach(config => allowedByRoot.add(config.name));
    }

    const highlightAgents = new Set();
    const autoExpandAgents = new Set();
    let searchMatches = null;

    if (searchTerm) {
        const searchLower = searchTerm.toLowerCase();
        searchMatches = new Set();
        const initialMatches = [];

        agentConfigs.forEach(config => {
            const name = (config.name || '').toLowerCase();
            const type = (config.type || '').toLowerCase();
            const model = (config.model_name || '').toLowerCase();
            const description = (config.description || '').toLowerCase();

            const matches = name.includes(searchLower) ||
                type.includes(searchLower) ||
                model.includes(searchLower) ||
                description.includes(searchLower);

            if (matches) {
                searchMatches.add(config.name);
                initialMatches.push(config.name);
                highlightAgents.add(config.name);
            }
        });

        const addAncestors = (agentName) => {
            const parents = parentMap.get(agentName) || [];
            parents.forEach(parent => {
                if (!searchMatches.has(parent)) {
                    searchMatches.add(parent);
                    addAncestors(parent);
                }
            });
        };

        initialMatches.forEach(name => {
            addAncestors(name);
            const descendants = getAllDescendants(name, hierarchy);
            descendants.forEach(descendant => searchMatches.add(descendant));
        });

        initialMatches.forEach(name => {
            const parents = parentMap.get(name) || [];
            parents.forEach(parent => autoExpandAgents.add(parent));
        });
    }

    const allowedAgents = new Set();
    allowedByRoot.forEach(name => {
        if (!searchMatches || searchMatches.has(name)) {
            allowedAgents.add(name);
        }
    });

    if (rootAgent) {
        allowedAgents.add(rootAgent);
        autoExpandAgents.add(rootAgent);
    }

    return {
        hierarchy,
        parentMap,
        parentChildrenMap,
        allowedAgents,
        highlightAgents,
        autoExpandAgents
    };
}

function createTypeBadgeClass(agentType) {
    const tone = { llm: 'm-badge-accent', graph: 'm-badge-violet', loop: 'm-badge-warning' }[(agentType || '').toLowerCase()];
    return 'm-badge' + (tone ? ' ' + tone : '');
}

function createStatusBadge(config) {
    const wrappers = [];

    const statusSpan = document.createElement('span');
    statusSpan.className = config.disabled ? 'm-badge m-badge-danger' : 'm-badge m-badge-success';
    statusSpan.textContent = config.disabled ? 'Disabled' : 'Active';
    wrappers.push(statusSpan);

    if (config.hardcoded) {
        const hardcodedSpan = document.createElement('span');
        hardcodedSpan.className = 'm-badge m-badge-violet';
        hardcodedSpan.title = 'Hardcoded';
        hardcodedSpan.innerHTML = '<i class="fas fa-code" aria-hidden="true"></i>HC';
        wrappers.push(hardcodedSpan);
    }

    return wrappers;
}

function createActionButton({ title, icon, className, onClick }) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'm-btn m-btn-ghost m-btn-icon touch-target' + (className ? ' ' + className : '');
    button.title = title;
    button.setAttribute('aria-label', title);
    button.innerHTML = `<i class="${icon}" aria-hidden="true"></i>`;
    button.addEventListener('click', onClick);
    return button;
}

// The agent page: where an agent of the list is edited
function agentPageUrl(name) {
    return '/dashboard/agents/' + encodeURIComponent(name);
}

function createAgentRow(config, depth, parentName, hasChildren, isHighlighted, rowKey, parentKey) {
    const row = document.createElement('tr');
    row.className = 'agent-row';
    const parents = getParentList(config);
    const isRootAgent = parents.length === 0;

    row.addEventListener('click', () => { window.location.href = agentPageUrl(config.name); });

    const nameCell = document.createElement('td');
    nameCell.setAttribute('data-label', 'Name');
    nameCell.className = 'm-cell-strong';
    const nameContainer = document.createElement('div');
    // Indented by its depth in the tree (agents.css: ag-depth-1 to ag-depth-8)
    nameContainer.className = 'ag-name' + (depth ? ` ag-depth-${Math.min(depth, 8)}` : '');

    let toggleButton = null;
    let toggleIcon = null;

    if (hasChildren) {
        toggleButton = document.createElement('button');
        toggleButton.type = 'button';
        toggleButton.className = 'toggle-children ag-toggle';
        toggleButton.setAttribute('aria-label', 'Show or hide sub-agents');
        toggleButton.innerHTML = '<i class="fas fa-chevron-right" aria-hidden="true"></i>';
        toggleIcon = toggleButton.querySelector('i');
        toggleButton.addEventListener('click', (event) => {
            event.stopPropagation();
            toggleAgentChildren(rowKey);
        });
        nameContainer.appendChild(toggleButton);
    } else {
        const spacer = document.createElement('span');
        spacer.className = 'ag-toggle-space';
        nameContainer.appendChild(spacer);
    }

    const nameLabel = document.createElement('span');
    nameLabel.textContent = config.name || '';
    if (isHighlighted) {
        nameLabel.className = 'ag-match';
    }
    nameContainer.appendChild(nameLabel);
    nameCell.appendChild(nameContainer);
    row.appendChild(nameCell);

    const typeCell = document.createElement('td');
    typeCell.setAttribute('data-label', 'Type');
    const typeBadge = document.createElement('span');
    typeBadge.className = createTypeBadgeClass(config.type);
    typeBadge.textContent = config.type || '';
    typeCell.appendChild(typeBadge);
    row.appendChild(typeCell);

    const modelCell = document.createElement('td');
    modelCell.setAttribute('data-label', 'Model');
    modelCell.className = 'm-muted ag-truncate';
    modelCell.textContent = config.model_name || 'N/A';
    row.appendChild(modelCell);

    const parentsCell = document.createElement('td');
    parentsCell.setAttribute('data-label', 'Parents');
    parentsCell.className = 'm-muted ag-truncate';
    parentsCell.textContent = parents.length ? parents.join(', ') : 'None';
    row.appendChild(parentsCell);

    const statusCell = document.createElement('td');
    statusCell.setAttribute('data-label', 'Status');
    statusCell.className = 'ag-badges';
    const statusBadges = createStatusBadge(config);
    statusBadges.forEach(badge => statusCell.appendChild(badge));
    row.appendChild(statusCell);

    const actionsCell = document.createElement('td');
    actionsCell.setAttribute('data-label', 'Actions');
    actionsCell.className = 'm-cell-nowrap';
    const actionsWrap = document.createElement('div');
    actionsWrap.className = 'table-card-actions ag-actions';

    actionsWrap.appendChild(createActionButton({
        title: 'Edit',
        icon: 'fas fa-edit',
        className: '',
        onClick: (event) => {
            event.stopPropagation();
            window.location.href = agentPageUrl(config.name);
        }
    }));

    actionsWrap.appendChild(createActionButton({
        title: 'Copy',
        icon: 'fas fa-copy',
        className: '',
        onClick: (event) => {
            event.stopPropagation();
            window.location.href = '/dashboard/agents/new?from=' + encodeURIComponent(config.name);
        }
    }));

    if (getParentList(config).length === 0) {
        actionsWrap.appendChild(createActionButton({
            title: 'Clone to project',
            icon: 'fas fa-clone',
            className: '',
            onClick: (event) => {
                event.stopPropagation();
                showCloneAgentModal(config.name);
            }
        }));
        if (copyTargets().length) {
            actionsWrap.appendChild(createActionButton({
                title: 'Copy to workspace',
                icon: 'fas fa-share-square',
                className: '',
                onClick: (event) => {
                    event.stopPropagation();
                    showCopyWorkspaceModal(config.name);
                }
            }));
            actionsWrap.appendChild(createActionButton({
                title: 'Move to workspace',
                icon: 'fas fa-truck-moving',
                className: '',
                onClick: (event) => {
                    event.stopPropagation();
                    showMoveWorkspaceModal(config.name);
                }
            }));
        }
    }

    actionsWrap.appendChild(createActionButton({
        title: 'Reload',
        icon: 'fas fa-redo',
        className: '',
        onClick: (event) => {
            event.stopPropagation();
            reinitializeAgent(config.name);
        }
    }));

    actionsWrap.appendChild(createActionButton({
        title: 'Delete',
        icon: 'fas fa-trash',
        className: 'm-btn-danger',
        onClick: (event) => {
            event.stopPropagation();
            deleteAgent(config.id, config.name, !!config.hardcoded);
        }
    }));

    // Chat and Widget Keys buttons are now in the table header (next to root agent filter)

    // Check if agent has memory tools configured
    const toolConfig = config.tool_config;
    let hasMemoryTools = false;
    if (toolConfig) {
        try {
            const toolConfigObj = typeof toolConfig === 'string' ? JSON.parse(toolConfig) : toolConfig;
            if (toolConfigObj.memory_blocks) {
                if (toolConfigObj.memory_blocks === true) {
                    hasMemoryTools = true;
                } else if (typeof toolConfigObj.memory_blocks === 'object') {
                    hasMemoryTools = toolConfigObj.memory_blocks.enabled !== false;
                }
            }
        } catch (e) {
            // Invalid JSON, skip
            console.warn('Failed to parse tool_config for memory tools check:', e);
        }
    }

    if (hasMemoryTools) {
        actionsWrap.appendChild(createActionButton({
            title: 'Memory Blocks',
            icon: 'fas fa-database',
            className: '',
            onClick: (event) => {
                event.stopPropagation();
                if (typeof showMemoryBlocksModal === 'function') {
                    showMemoryBlocksModal(config.name);
                } else {
                    console.error('showMemoryBlocksModal function not available');
                }
            }
        }));
    }

    actionsCell.appendChild(actionsWrap);
    row.appendChild(actionsCell);

    return {
        row,
        parent: parentName,
        depth,
        children: [],
        childRowKeys: [],
        agentName: config.name,
        key: rowKey,
        parentKey,
        toggleButton,
        toggleIcon,
        expanded: false
    };
}

function appendAgentRow(agentName, depth, parentKey, parentName, tableBody, highlightAgents, autoExpandSet, manualExpandedNext) {
    if (!agentTableState.allowedAgents.has(agentName)) {
        return null;
    }

    const config = agentTableState.configMap.get(agentName);
    if (!config) return null;

    const childNames = agentTableState.parentChildrenMap.get(config.name) || [];
    const hasChildren = childNames.length > 0;

    const rowKey = `${parentKey || 'ROOT'}>${agentName}`;
    const rowState = createAgentRow(config, depth, parentName, hasChildren, highlightAgents.has(agentName), rowKey, parentKey);
    tableBody.appendChild(rowState.row);

    const isManual = agentTableState.manualExpanded.has(rowKey);
    const shouldExpand = isManual || autoExpandSet.has(agentName);
    if (isManual) {
        manualExpandedNext.add(rowKey);
    }
    rowState.expanded = shouldExpand;

    agentTableState.rowState.set(rowKey, rowState);
    if (!agentTableState.agentRowKeys.has(agentName)) {
        agentTableState.agentRowKeys.set(agentName, []);
    }
    agentTableState.agentRowKeys.get(agentName).push(rowKey);

    childNames.forEach(childName => {
        const childKey = appendAgentRow(childName, depth + 1, rowKey, agentName, tableBody, highlightAgents, autoExpandSet, manualExpandedNext);
        if (childKey) {
            rowState.childRowKeys.push(childKey);
        }
    });

    return rowKey;
}

function updateToggleIcon(rowKey) {
    const state = agentTableState.rowState.get(rowKey);
    if (!state || !state.toggleIcon) return;
    state.toggleIcon.className = state.expanded ? 'fas fa-chevron-down' : 'fas fa-chevron-right';
    if (state.toggleButton) state.toggleButton.setAttribute('aria-expanded', String(state.expanded));
}

function applyRowVisibility() {
    const visited = new Set();
    const visit = (rowKey) => {
        if (visited.has(rowKey)) return;
        visited.add(rowKey);

        const state = agentTableState.rowState.get(rowKey);
        if (!state) return;

        const row = state.row;
        if (!state.parentKey) {
            row.hidden = false;
        } else {
            const parentState = agentTableState.rowState.get(state.parentKey);
            row.hidden = !(parentState && !parentState.row.hidden && parentState.expanded);
        }

        updateToggleIcon(rowKey);
        state.childRowKeys.forEach(childKey => visit(childKey));
    };

    agentTableState.rootRowKeys.forEach(rootKey => visit(rootKey));
}

function renderAgentTable(agentConfigs, filterResult) {
    const tableBody = document.getElementById('agentsTableBody');
    if (!tableBody) return;

    tableBody.innerHTML = '';
    agentTableState.configMap = new Map(agentConfigs.map(config => [config.name, config]));
    agentTableState.hierarchy = filterResult.hierarchy;
    agentTableState.parentMap = filterResult.parentMap;
    agentTableState.parentChildrenMap = filterResult.parentChildrenMap || new Map();
    agentTableState.allowedAgents = filterResult.allowedAgents;
    agentTableState.highlightAgents = filterResult.highlightAgents;
    agentTableState.rowState = new Map();
    agentTableState.agentRowKeys = new Map();

    const autoExpandSet = filterResult.autoExpandAgents || new Set();
    const manualExpandedNext = new Set();

    const rootAgents = agentConfigs.filter(config => {
        const parents = getParentList(config);
        return parents.length === 0 && agentTableState.allowedAgents.has(config.name);
    }).sort((a, b) => a.name.localeCompare(b.name));

    agentTableState.rootAgentNames = rootAgents.map(config => config.name);

    if (agentTableState.allowedAgents.size === 0) {
        const emptyRow = document.createElement('tr');
        emptyRow.className = 'm-table-empty';
        const emptyCell = document.createElement('td');
        emptyCell.colSpan = 6;
        emptyCell.textContent = 'No agents match the current filters.';
        emptyRow.appendChild(emptyCell);
        tableBody.appendChild(emptyRow);
        agentTableState.rootRowKeys = [];
        agentTableState.manualExpanded = manualExpandedNext;
        if (typeof updateGraphEditorButtonState === 'function') {
            updateGraphEditorButtonState();
        }
        return;
    }

    const rootRowKeys = [];
    rootAgents.forEach(config => {
        const rowKey = appendAgentRow(
            config.name,
            0,
            null,
            null,
            tableBody,
            agentTableState.highlightAgents,
            autoExpandSet,
            manualExpandedNext
        );
        if (rowKey) {
            rootRowKeys.push(rowKey);
        }
    });

    agentTableState.rootRowKeys = rootRowKeys;
    agentTableState.manualExpanded = manualExpandedNext;
    applyRowVisibility();

    if (typeof updateGraphEditorButtonState === 'function') {
        updateGraphEditorButtonState();
    }
}

function toggleAgentChildren(rowKey) {
    const state = agentTableState.rowState.get(rowKey);
    if (!state || state.childRowKeys.length === 0) {
        return;
    }

    state.expanded = !state.expanded;
    if (state.expanded) {
        agentTableState.manualExpanded.add(rowKey);

        if (!state.parentKey) {
            const rootFilter = document.getElementById('rootAgentFilter');
            if (rootFilter && !rootFilter.disabled) {
                const hasOption = Array.from(rootFilter.options).some(option => option.value === state.agentName);
                if (hasOption && rootFilter.value !== state.agentName) {
                    rootFilter.value = state.agentName;
                    try {
                        localStorage.setItem('agentRootFilter', state.agentName);
                    } catch (error) {
                        // Ignore storage errors
                    }
                    filterAgents();
                    return;
                }
            }
        }
    } else {
        agentTableState.manualExpanded.delete(rowKey);
    }
    updateToggleIcon(rowKey);
    applyRowVisibility();
}

function populateRootAgentFilter(configs) {
    const filterSelect = document.getElementById('rootAgentFilter');
    if (!filterSelect || filterSelect.disabled) {
        updateRootAgentChatButton();
        return;
    }

    const savedFilter = localStorage.getItem('agentRootFilter') || '';
    while (filterSelect.options.length > 1) {
        filterSelect.remove(1);
    }

    const rootAgents = configs.filter(config => getParentList(config).length === 0)
        .sort((a, b) => a.name.localeCompare(b.name));

    rootAgents.forEach(config => {
        const option = document.createElement('option');
        option.value = config.name;
        option.textContent = config.name;
        if (config.name === savedFilter) {
            option.selected = true;
        }
        filterSelect.appendChild(option);
    });

    updateRootAgentChatButton();
}

function openAgentChat(agentName) {
    if (!agentName) {
        return;
    }
    // Navigate to the Work Room with this agent selected
    window.location.href = '/dashboard/workroom?agent=' + encodeURIComponent(agentName);
}

function openRootAgentChat() {
    const rootSelect = document.getElementById('rootAgentFilter');
    if (!rootSelect || rootSelect.disabled) {
        return;
    }

    const selectedAgent = rootSelect.value;
    openAgentChat(selectedAgent);
}

function updateRootAgentChatButton() {
    const rootSelect = document.getElementById('rootAgentFilter');
    const chatButton = document.getElementById('rootAgentChatBtn');
    const widgetKeysButton = document.getElementById('rootAgentWidgetKeysBtn');

    const isEnabled = rootSelect && !rootSelect.disabled && rootSelect.value;

    if (chatButton) {
        if (isEnabled) {
            chatButton.hidden = false;
            chatButton.disabled = false;
            chatButton.title = `Open ${rootSelect.value} chat`;
        } else {
            chatButton.hidden = true;
            chatButton.disabled = true;
            chatButton.removeAttribute('title');
        }
    }

    if (widgetKeysButton) {
        if (isEnabled) {
            widgetKeysButton.hidden = false;
            widgetKeysButton.disabled = false;
            widgetKeysButton.title = `Widget Keys · ${rootSelect.value}`;
        } else {
            widgetKeysButton.hidden = true;
            widgetKeysButton.disabled = true;
            widgetKeysButton.removeAttribute('title');
        }
    }
}

function applyFiltersAndRender(configsParam) {
    const agentConfigs = configsParam || (typeof configs !== 'undefined' ? configs : []);
    const searchInput = document.getElementById('agentSearch');
    const rootSelect = document.getElementById('rootAgentFilter');

    const searchValue = searchInput ? searchInput.value : '';
    const rootValue = rootSelect ? rootSelect.value : '';

    try {
        localStorage.setItem('agentSearchFilter', searchValue);
        localStorage.setItem('agentRootFilter', rootValue);
    } catch (error) {
        // Ignore storage errors
    }

    const filterResult = computeFilterResult(agentConfigs, searchValue.toLowerCase(), rootValue);
    renderAgentTable(agentConfigs, filterResult);
}

function filterAgents(configsParam) {
    updateRootAgentChatButton();
    applyFiltersAndRender(configsParam);
}

function initializeSearchAndFilter(configs) {
    const filterSelect = document.getElementById('rootAgentFilter');
    const searchInput = document.getElementById('agentSearch');
    const chatButton = document.getElementById('rootAgentChatBtn');
    const widgetKeysButton = document.getElementById('rootAgentWidgetKeysBtn');

    if (chatButton && !chatButton.dataset.chatListenerAttached) {
        chatButton.addEventListener('click', (event) => {
            event.preventDefault();
            openRootAgentChat();
        });
        chatButton.dataset.chatListenerAttached = 'true';
    }

    if (widgetKeysButton && !widgetKeysButton.dataset.listenerAttached) {
        widgetKeysButton.addEventListener('click', (event) => {
            event.preventDefault();
            const rootSelect = document.getElementById('rootAgentFilter');
            if (rootSelect && rootSelect.value && typeof showWidgetKeysModal === 'function') {
                showWidgetKeysModal(rootSelect.value, window.selectedProjectId);
            }
        });
        widgetKeysButton.dataset.listenerAttached = 'true';
    }

    if (!filterSelect || filterSelect.disabled) {
        if (searchInput) {
            searchInput.value = '';
        }
        updateRootAgentChatButton();
        return;
    }

    populateRootAgentFilter(configs);

    const savedSearch = localStorage.getItem('agentSearchFilter') || '';
    if (searchInput && savedSearch) {
        searchInput.value = savedSearch;
    }

    applyFiltersAndRender(configs);
    updateRootAgentChatButton();

    if (searchInput) {
        searchInput.addEventListener('input', () => filterAgents(configs));
    }
    filterSelect.addEventListener('change', () => filterAgents(configs));
}

// ============================================================================
// Field Visibility Toggles
// ============================================================================

function toggleMaxIterationsField(selectElement, fieldId) {
    const field = document.getElementById(fieldId);
    if (!field) return;
    if (selectElement.value === 'loop') {
        field.hidden = false;
    } else {
        field.hidden = true;
    }
}

// Export functions to window
window.openAgentChat = openAgentChat;
window.openInstructionModal = openInstructionModal;
window.closeInstructionModal = closeInstructionModal;

