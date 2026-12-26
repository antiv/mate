/**
 * Agent Tools Module
 * Handles tool configuration including image tools, Google Drive, CV tools
 */

/**
 * Sync tool configuration form controls to JSON
 */
// Keys that the checkbox UI owns: these are rebuilt from checkbox state below (and removed
// when unchecked). Every OTHER key in the JSON (e.g. shop, google_search, file_search,
// supabase_storage, custom_functions) is preserved as-is.
const CHECKBOX_MANAGED_TOOL_KEYS = [
    'google_drive', 'google_calendar', 'browser', 'cv_tools', 'image_tools', 'image_editing',
    'memory_blocks', 'create_agent', 'code_executor', 'image_data_extraction', 'shop',
    'subagent_delegation', 'client_tools', 'knowledge', 'user_profile', 'handoff',
];

/** Whether tool_config.user_profile turns the profile tools on (shared/utils/tools/user_profile_tools.py) */
function _userProfileOn(value) {
    return value === true || (!!value && typeof value === 'object' && value.enabled !== false);
}

/** Where an agent's code runs (run_in in shared/utils/sandbox.py) */
function _codeRunsIn(value) {
    return value && value.run_in === 'server' ? 'server' : 'sandbox';
}

function syncToolConfigToJson(prefix = '') {
    // Start from the existing JSON so keys without a checkbox survive; only the
    // checkbox-managed keys are reset and re-derived from the checkboxes below.
    let config = {};
    const existingTextarea = document.getElementById(prefix + 'ToolConfig');
    if (existingTextarea && existingTextarea.value.trim()) {
        try {
            const parsed = JSON.parse(existingTextarea.value);
            if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                config = parsed;
            }
        } catch (e) { /* malformed JSON — fall back to rebuilding from checkboxes only */ }
    }
    // Preserve the shop object (catalog etc.) across a checkbox re-sync — the checkbox only
    // toggles presence, the catalog is authored in the JSON editor.
    const existingShop = (config.shop && typeof config.shop === 'object') ? config.shop : null;
    const existingSubagentDelegation = (config.subagent_delegation && typeof config.subagent_delegation === 'object') ? config.subagent_delegation : null;
    const existingKnowledge = config.knowledge;
    const existingUserProfile = config.user_profile;
    const existingHandoff = config.handoff;
    const existingImageEditing = config.image_editing;
    const existingCodeExecutor = config.code_executor;
    CHECKBOX_MANAGED_TOOL_KEYS.forEach(function (k) { delete config[k]; });

    // Check each tool checkbox
    const googleDrive = document.getElementById(prefix + 'GoogleDrive');
    const googleCalendar = document.getElementById(prefix + 'GoogleCalendar');
    const browser = document.getElementById(prefix + 'Browser');
    const cvTools = document.getElementById(prefix + 'CvTools');
    const imageTools = document.getElementById(prefix + 'ImageTools');
    const imageModel = document.getElementById(prefix + 'ImageModel');
    const memoryBlocks = document.getElementById(prefix + 'MemoryBlocks');
    const createAgent = document.getElementById(prefix + 'CreateAgent');
    const codeExecutor = document.getElementById(prefix + 'CodeExecutor');
    const imageDataExtraction = document.getElementById(prefix + 'ImageDataExtraction');
    const imageDataExtractionModel = document.getElementById(prefix + 'ImageDataExtractionModel');

    if (googleDrive && googleDrive.checked) {
        config.google_drive = true;
    }
    if (googleCalendar && googleCalendar.checked) {
        const calId = document.getElementById(prefix + 'GoogleCalendarId');
        const calTz = document.getElementById(prefix + 'GoogleCalendarTz');
        const calHours = document.getElementById(prefix + 'GoogleCalendarHours');
        const calSlot = document.getElementById(prefix + 'GoogleCalendarSlot');
        const gc = {};
        if (calId && calId.value.trim()) gc.calendar_id = calId.value.trim();
        if (calTz && calTz.value.trim()) gc.timezone = calTz.value.trim();
        if (calHours && calHours.value.trim()) gc.working_hours = calHours.value.trim();
        if (calSlot && calSlot.value.trim() && !isNaN(parseInt(calSlot.value, 10))) gc.slot_minutes = parseInt(calSlot.value, 10);
        config.google_calendar = Object.keys(gc).length ? gc : true;
    }
    if (browser && browser.checked) {
        config.browser = true;
    }
    if (cvTools && cvTools.checked) {
        config.cv_tools = true;
    }
    if (imageTools && imageTools.checked) {
        if (imageModel && imageModel.value.trim()) {
            config.image_tools = { model: imageModel.value.trim() };
        } else {
            config.image_tools = true;
        }
    }
    const imageEditing = document.getElementById(prefix + 'ImageEditing');
    if (imageEditing && imageEditing.checked) {
        // Keep the other parameters of an object form (size, quality...) as they were
        const editing = Object.assign({}, typeof existingImageEditing === 'object' ? existingImageEditing : null);
        const editingModel = document.getElementById(prefix + 'ImageEditingModel');
        delete editing.model;
        if (editingModel && editingModel.value.trim()) editing.model = editingModel.value.trim();
        config.image_editing = Object.keys(editing).length ? editing : true;
    }
    if (memoryBlocks && memoryBlocks.checked) {
        config.memory_blocks = true;
    }
    const userProfile = document.getElementById(prefix + 'UserProfile');
    if (userProfile && userProfile.checked) {
        // Keep an object form ({"enabled": true, ...}) as it was
        config.user_profile = _userProfileOn(existingUserProfile) && typeof existingUserProfile === 'object'
            ? existingUserProfile : true;
    }
    const handoff = document.getElementById(prefix + 'Handoff');
    if (handoff && handoff.checked) {
        // Keep the settings object (wait_minutes, team_name, words...) as it was
        config.handoff = _userProfileOn(existingHandoff) && typeof existingHandoff === 'object'
            ? existingHandoff : true;
    }
    
    if (createAgent && createAgent.checked) {
        config.create_agent = true;
    }
    if (codeExecutor && codeExecutor.checked) {
        // Keep its settings (timeout) as they were
        const runIn = document.getElementById(prefix + 'CodeExecutorRunIn');
        const where = runIn ? runIn.value : _codeRunsIn(existingCodeExecutor);
        config.code_executor = existingCodeExecutor && _codeRunsIn(existingCodeExecutor) === where
            ? existingCodeExecutor
            : Object.assign({}, typeof existingCodeExecutor === 'object' ? existingCodeExecutor : null, { run_in: where });
    }
    if (imageDataExtraction && imageDataExtraction.checked) {
        if (imageDataExtractionModel && imageDataExtractionModel.value) {
            config.image_data_extraction = { model: imageDataExtractionModel.value };
        } else {
            config.image_data_extraction = true;
        }
    }
    const shop = document.getElementById(prefix + 'Shop');
    if (shop && shop.checked) {
        // Keep the authored catalog/currency/partner_key; default to an empty catalog.
        config.shop = existingShop || { catalog: [] };
    }
    const subagentDelegation = document.getElementById(prefix + 'SubagentDelegation');
    if (subagentDelegation && subagentDelegation.checked) {
        config.subagent_delegation = existingSubagentDelegation || true;
    }
    const clientTools = document.getElementById(prefix + 'ClientTools');
    if (clientTools && clientTools.checked) {
        config.client_tools = true;
    }

    const knowledge = document.getElementById(prefix + 'Knowledge');
    if (knowledge && knowledge.checked) {
        config.knowledge = _knowledgeValue(prefix, existingKnowledge);
    }

    // Skills: only once their checkboxes are there, so names are not dropped before they load
    const skillsBox = document.getElementById(prefix + 'Skills');
    if (skillsBox && skillsBox.dataset.loaded === '1') {
        const names = Array.from(skillsBox.querySelectorAll('input[data-skill]:checked')).map((el) => el.dataset.skill);
        if (names.length) {
            config.skills = names;
        } else {
            delete config.skills;
        }
    }

    const textarea = document.getElementById(prefix + 'ToolConfig');
    if (textarea) {
        textarea.value = JSON.stringify(config, null, 2);
        if (typeof updateToolConfigSummary === 'function') {
            updateToolConfigSummary(prefix);
        }
    } else {
        console.warn('ToolConfig textarea not found for prefix:', prefix, 'Full ID:', prefix + 'ToolConfig');
    }
}

/**
 * Handle image tools checkbox change
 */
function handleImageToolsChange(prefix) {
    const imageTools = document.getElementById(prefix + 'ImageTools');
    const imageModelContainer = document.getElementById(prefix + 'ImageModelContainer');
    
    if (imageTools && imageModelContainer) {
        if (imageTools.checked) {
            imageModelContainer.hidden = false;
        } else {
            imageModelContainer.hidden = true;
        }
    }
    
    syncToolConfigToJson(prefix);
}

/**
 * Handle image editing checkbox change
 */
function handleImageEditingChange(prefix) {
    const checkbox = document.getElementById(prefix + 'ImageEditing');
    const container = document.getElementById(prefix + 'ImageEditingModelContainer');
    if (checkbox && container) container.hidden = !checkbox.checked;
    syncToolConfigToJson(prefix);
}

/**
 * Handle Google Calendar checkbox change (show/hide the Calendar ID field + sync)
 */
function handleGoogleCalendarChange(prefix) {
    const cb = document.getElementById(prefix + 'GoogleCalendar');
    const container = document.getElementById(prefix + 'GoogleCalendarIdContainer');
    if (cb && container) {
        container.hidden = !cb.checked;
    }
    syncToolConfigToJson(prefix);
}

/**
 * Handle Shop checkbox change (show/hide the catalog hint + sync)
 */
function handleShopChange(prefix) {
    const cb = document.getElementById(prefix + 'Shop');
    const hint = document.getElementById(prefix + 'ShopHint');
    if (cb && hint) {
        hint.hidden = !cb.checked;
    }
    syncToolConfigToJson(prefix);
}

/**
 * Handle code executor checkbox change.
 *
 * The executor is refused at load time for any agent that has a widget key, so
 * warn here rather than let someone save a config that silently won't take effect.
 */
function handleCodeExecutorChange(prefix) {
    syncToolConfigToJson(prefix);
    updateCodeExecutorRunIn(prefix);
    updateCodeExecutorWidgetWarning(prefix);
}

/** Shows where the code runs, and what is wrong with that */
function updateCodeExecutorRunIn(prefix) {
    const container = document.getElementById(prefix + 'CodeExecutorRunInContainer');
    if (!container) return;
    container.hidden = !document.getElementById(prefix + 'CodeExecutor').checked;
    const onServer = document.getElementById(prefix + 'CodeExecutorRunIn').value === 'server';
    const state = container.dataset.sandbox;
    document.getElementById(prefix + 'CodeExecutorSandboxHint').hidden = onServer;
    document.getElementById(prefix + 'CodeExecutorServerWarning').hidden = !onServer;
    const warning = document.getElementById(prefix + 'CodeExecutorSandboxWarning');
    warning.hidden = onServer || state === 'running';
    warning.querySelectorAll('[data-sandbox-state]').forEach(el => { el.hidden = el.dataset.sandboxState !== state; });
}

let _widgetKeyAgentsPromise = null;

function updateCodeExecutorWidgetWarning(prefix) {
    const warning = document.getElementById(prefix + 'CodeExecutorWidgetWarning');
    const checkbox = document.getElementById(prefix + 'CodeExecutor');
    if (!warning || !checkbox) return;
    if (!checkbox.checked) {
        warning.hidden = true;
        return;
    }
    const nameField = document.getElementById(prefix + 'Name');
    const agentName = nameField ? (nameField.value || '').trim() : '';
    if (!agentName) {
        warning.hidden = true;
        return;
    }
    if (!_widgetKeyAgentsPromise) {
        _widgetKeyAgentsPromise = fetch('/dashboard/api/widget-keys', { credentials: 'same-origin' })
            .then(r => r.ok ? r.json() : { keys: [] })
            .then(res => new Set((res.keys || []).map(k => k.agent_name)))
            // A failed lookup must not block the form; the server still refuses the tool.
            .catch(() => new Set());
    }
    _widgetKeyAgentsPromise.then(agentsWithKeys => {
        const stillChecked = checkbox.checked;
        warning.hidden = !(stillChecked && agentsWithKeys.has(agentName));
    });
}

/**
 * Handle memory blocks checkbox change (sync + update section visibility)
 */
function handleMemoryBlocksChange(prefix) {
    syncToolConfigToJson(prefix);
    if (typeof updateMemoryBlocksSectionVisibility === 'function') {
        const textarea = document.getElementById(prefix + 'ToolConfig');
        const toolConfig = textarea ? (function() { try { return JSON.parse(textarea.value || '{}'); } catch (e) { return {}; } })() : {};
        updateMemoryBlocksSectionVisibility(prefix, toolConfig);
    }
}

/**
 * Sync JSON textarea to tool form controls
 */
function syncJsonToToolConfig(prefix = '') {
    const textarea = document.getElementById(prefix + 'ToolConfig');
    try {
        const config = JSON.parse(textarea.value || '{}');
        
        // Update checkboxes based on config
        const googleDrive = document.getElementById(prefix + 'GoogleDrive');
        const googleCalendar = document.getElementById(prefix + 'GoogleCalendar');
        const browser = document.getElementById(prefix + 'Browser');
        const cvTools = document.getElementById(prefix + 'CvTools');
        const imageTools = document.getElementById(prefix + 'ImageTools');
        const imageModel = document.getElementById(prefix + 'ImageModel');
        const imageModelContainer = document.getElementById(prefix + 'ImageModelContainer');
        const memoryBlocks = document.getElementById(prefix + 'MemoryBlocks');
        const createAgent = document.getElementById(prefix + 'CreateAgent');
        const codeExecutor = document.getElementById(prefix + 'CodeExecutor');
        const imageDataExtraction = document.getElementById(prefix + 'ImageDataExtraction');
        const imageDataExtractionModel = document.getElementById(prefix + 'ImageDataExtractionModel');
        const imageDataExtractionModelContainer = document.getElementById(prefix + 'ImageDataExtractionModelContainer');

        if (googleDrive) googleDrive.checked = !!config.google_drive;
        if (googleCalendar) {
            googleCalendar.checked = !!config.google_calendar;
            const calContainer = document.getElementById(prefix + 'GoogleCalendarIdContainer');
            if (calContainer) calContainer.hidden = !config.google_calendar;
            const gc = (config.google_calendar && typeof config.google_calendar === 'object') ? config.google_calendar : {};
            const calId = document.getElementById(prefix + 'GoogleCalendarId');
            const calTz = document.getElementById(prefix + 'GoogleCalendarTz');
            const calHours = document.getElementById(prefix + 'GoogleCalendarHours');
            const calSlot = document.getElementById(prefix + 'GoogleCalendarSlot');
            if (calId) calId.value = gc.calendar_id || '';
            if (calTz) calTz.value = gc.timezone || '';
            if (calHours) calHours.value = gc.working_hours || '';
            if (calSlot) calSlot.value = (gc.slot_minutes != null ? gc.slot_minutes : '');
        }
        if (browser) browser.checked = !!config.browser;
        if (cvTools) cvTools.checked = !!config.cv_tools;
        if (createAgent) createAgent.checked = !!config.create_agent;
        if (codeExecutor) {
            codeExecutor.checked = !!config.code_executor;
            const runIn = document.getElementById(prefix + 'CodeExecutorRunIn');
            if (runIn) runIn.value = _codeRunsIn(config.code_executor);
            updateCodeExecutorRunIn(prefix);
            updateCodeExecutorWidgetWarning(prefix);
        }
        const shop = document.getElementById(prefix + 'Shop');
        if (shop) {
            shop.checked = !!config.shop;
            const shopHint = document.getElementById(prefix + 'ShopHint');
            if (shopHint) shopHint.hidden = !config.shop;
        }
        const subagentDelegation = document.getElementById(prefix + 'SubagentDelegation');
        if (subagentDelegation) {
            subagentDelegation.checked = !!config.subagent_delegation;
            const saHint = document.getElementById(prefix + 'SubagentDelegationHint');
            if (saHint) saHint.hidden = !config.subagent_delegation;
        }
        const clientTools = document.getElementById(prefix + 'ClientTools');
        if (clientTools) {
            // Only true allows them (server/client_tools.py)
            clientTools.checked = config.client_tools === true;
            const ctHint = document.getElementById(prefix + 'ClientToolsHint');
            if (ctHint) ctHint.hidden = !clientTools.checked;
        }
        applySkillChoices(prefix, config);
        const knowledge = document.getElementById(prefix + 'Knowledge');
        if (knowledge) {
            knowledge.checked = !!config.knowledge;
            const fields = document.getElementById(prefix + 'KnowledgeFields');
            if (fields) fields.hidden = !knowledge.checked;
            const results = document.getElementById(prefix + 'KnowledgeResults');
            const max = config.knowledge && typeof config.knowledge === 'object' ? config.knowledge.max_results : null;
            if (results) results.value = Number.isInteger(max) ? max : '';
            loadKnowledgeChoices(prefix);
        }
        const userProfile = document.getElementById(prefix + 'UserProfile');
        if (userProfile) userProfile.checked = _userProfileOn(config.user_profile);
        const handoff = document.getElementById(prefix + 'Handoff');
        if (handoff) handoff.checked = _userProfileOn(config.handoff);
        if (memoryBlocks) {
            memoryBlocks.checked = config.memory_blocks === true ||
                (config.memory_blocks && typeof config.memory_blocks === 'object' && config.memory_blocks.enabled !== false);
        }
        
        // Handle image tools
        if (imageTools) {
            imageTools.checked = !!config.image_tools;
            
            // Show/hide image model container
            if (imageModelContainer) {
                if (config.image_tools) {
                    imageModelContainer.hidden = false;
                    
                    // Set the model if it's an object with model property
                    if (imageModel && typeof config.image_tools === 'object' && config.image_tools.model) {
                        imageModel.value = config.image_tools.model;
                    }
                } else {
                    imageModelContainer.hidden = true;
                }
            }
        }
        
        const imageEditing = document.getElementById(prefix + 'ImageEditing');
        if (imageEditing) {
            imageEditing.checked = !!config.image_editing;
            document.getElementById(prefix + 'ImageEditingModelContainer').hidden = !config.image_editing;
            document.getElementById(prefix + 'ImageEditingModel').value =
                (config.image_editing && config.image_editing.model) || '';
        }

        // Handle image data extraction
        if (imageDataExtraction) {
            imageDataExtraction.checked = !!config.image_data_extraction;
            
            if (imageDataExtractionModelContainer) {
                if (config.image_data_extraction) {
                    imageDataExtractionModelContainer.hidden = false;
                    
                    if (imageDataExtractionModel && typeof config.image_data_extraction === 'object' && config.image_data_extraction.model) {
                        imageDataExtractionModel.value = config.image_data_extraction.model;
                    }
                } else {
                    imageDataExtractionModelContainer.hidden = true;
                }
            }
        }
        
    } catch (e) {
        // Invalid JSON, ignore
    }
    if (typeof updateToolConfigSummary === 'function') {
        updateToolConfigSummary(prefix);
    }
}

// ── Skills (#498): the workspace's skills, one checkbox each ──

let skillChoices = null;   // the promise of the workspace's skills, fetched once a page

function _skillNames(config) {
    const raw = config && Array.isArray(config.skills) ? config.skills : [];
    return raw.filter((name) => typeof name === 'string' && name.trim()).map((name) => name.trim());
}

/** Checks the boxes of the skills the config names; a name the workspace lacks gets a box too, so it is kept. */
function applySkillChoices(prefix, config) {
    const box = document.getElementById(prefix + 'Skills');
    if (!box || box.dataset.loaded !== '1') return;
    const names = _skillNames(config);
    box.querySelectorAll('[data-missing]').forEach((el) => el.remove());
    names.forEach((name) => {
        if (!box.querySelector(`input[data-skill="${CSS.escape(name)}"]`)) {
            box.insertAdjacentHTML('beforeend', _skillCheck(name, 'Not a skill of this workspace: uncheck it to save', true));
        }
    });
    box.querySelectorAll('input[data-skill]').forEach((el) => { el.checked = names.includes(el.dataset.skill); });
    const empty = box.querySelector('[data-empty]');
    if (empty) empty.hidden = box.querySelectorAll('input[data-skill]').length > 0;
}

function _skillCheck(name, description, missing) {
    const esc = (v) => String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    return `<label class="m-check"${missing ? ' data-missing' : ''} title="${esc(description)}">`
        + `<input type="checkbox" data-skill="${esc(name)}"><span class="m-mono">${esc(name)}</span>`
        + `${missing ? ' <span class="m-tone-danger">(missing)</span>' : ''}</label>`;
}

/** Fills the Skills box with the workspace's skills, then checks the config's. */
function loadSkillChoices(prefix) {
    const box = document.getElementById(prefix + 'Skills');
    if (!box) return Promise.resolve();
    if (!skillChoices) {
        skillChoices = fetch('/dashboard/api/skills', { credentials: 'same-origin' })
            .then((resp) => (resp.ok ? resp.json() : Promise.reject(new Error(`Server returned ${resp.status}`))))
            .then((data) => data.skills || []);
    }
    return skillChoices.then((list) => {
        box.innerHTML = list.map((s) => _skillCheck(s.name, s.description, false)).join('')
            + '<p class="m-hint" data-empty>No skills in this workspace yet.</p>';
        box.dataset.loaded = '1';
        let config = {};
        try { config = JSON.parse(document.getElementById(prefix + 'ToolConfig').value || '{}'); } catch (e) { /* kept as is */ }
        applySkillChoices(prefix, config);
    }).catch((err) => {
        // Not loaded: the JSON keeps its skills untouched
        box.innerHTML = `<p class="m-hint">The skills could not be loaded: ${String(err.message).replace(/</g, '&lt;')}</p>`;
    });
}

// ── Knowledge (#555): the project's sources, one checkbox each ──

const knowledgeChoices = {};   // project id → the promise of its sources, fetched once a page

function _knowledgeProject(prefix) {
    // The agent page's Project field; the visual builder sets the box's data-project
    const select = document.getElementById(prefix + 'Project');
    const box = document.getElementById(prefix + 'KnowledgeSources');
    return (select && select.value) || (box && box.dataset.project) || '';
}

function _knowledgeIds(value) {
    const raw = value && typeof value === 'object' && Array.isArray(value.source_ids) ? value.source_ids : [];
    return raw.filter((id) => Number.isInteger(id));
}

/** The knowledge entry from the form: true for every source and the default count. */
function _knowledgeValue(prefix, existing) {
    const box = document.getElementById(prefix + 'KnowledgeSources');
    // Before the boxes load, the JSON's sources stay as they are
    const ids = box && box.dataset.loaded
        ? Array.from(box.querySelectorAll('input[data-knowledge-source]:checked')).map((el) => parseInt(el.dataset.knowledgeSource, 10))
        : _knowledgeIds(existing);
    const results = document.getElementById(prefix + 'KnowledgeResults');
    const max = results ? parseInt(results.value, 10) : NaN;
    const value = {};
    if (ids.length) value.source_ids = ids;
    if (Number.isInteger(max)) value.max_results = max;
    return Object.keys(value).length ? value : true;
}

function _knowledgeCheck(id, label, missing) {
    const esc = (v) => String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    return `<label class="m-check"${missing ? ' data-missing' : ''}>`
        + `<input type="checkbox" data-knowledge-source="${esc(id)}"><span>${esc(label)}</span>`
        + `${missing ? ' <span class="m-tone-danger">(not a source of this project)</span>' : ''}</label>`;
}

/** Checks the boxes of the sources the config names; an id the project lacks gets a box too, so it is kept. */
function applyKnowledgeChoices(prefix, config) {
    const box = document.getElementById(prefix + 'KnowledgeSources');
    if (!box || !box.dataset.loaded) return;
    const ids = _knowledgeIds(config.knowledge);
    box.querySelectorAll('[data-missing]').forEach((el) => el.remove());
    ids.forEach((id) => {
        if (!box.querySelector(`input[data-knowledge-source="${id}"]`)) {
            box.insertAdjacentHTML('beforeend', _knowledgeCheck(id, `Source ${id}`, true));
        }
    });
    box.querySelectorAll('input[data-knowledge-source]').forEach((el) => {
        el.checked = ids.includes(parseInt(el.dataset.knowledgeSource, 10));
    });
    const empty = box.querySelector('[data-empty]');
    if (empty) empty.hidden = box.querySelectorAll('input[data-knowledge-source]').length > 0;
}

/** Fills the Knowledge box with the sources of the agent's project, then checks the config's. */
function loadKnowledgeChoices(prefix) {
    const box = document.getElementById(prefix + 'KnowledgeSources');
    if (!box) return Promise.resolve();
    const project = _knowledgeProject(prefix);
    const config = () => {
        try { return JSON.parse(document.getElementById(prefix + 'ToolConfig').value || '{}'); } catch (e) { return {}; }
    };
    if (box.dataset.loaded && box.dataset.loaded === project) {
        applyKnowledgeChoices(prefix, config());
        return Promise.resolve();
    }
    delete box.dataset.loaded;
    if (!project) {
        box.innerHTML = '<p class="m-hint">Choose the agent\'s project to list its sources.</p>';
        return Promise.resolve();
    }
    if (!knowledgeChoices[project]) {
        knowledgeChoices[project] = fetch(`/dashboard/api/knowledge/sources?${new URLSearchParams({ project_id: project })}`,
            { credentials: 'same-origin' })
            .then((resp) => (resp.ok ? resp.json() : Promise.reject(new Error(`Server returned ${resp.status}`))))
            .then((data) => data.sources || []);
    }
    return knowledgeChoices[project].then((list) => {
        if (_knowledgeProject(prefix) !== project) return;   // the project changed meanwhile
        box.innerHTML = list.map((s) => _knowledgeCheck(s.id, `${s.name} (${s.kind})`, false)).join('')
            + '<p class="m-hint" data-empty>This project has no knowledge sources yet.</p>';
        box.dataset.loaded = project;
        applyKnowledgeChoices(prefix, config());
    }).catch((err) => {
        delete knowledgeChoices[project];
        // Not loaded: the JSON keeps its sources untouched
        box.innerHTML = `<p class="m-hint">The sources could not be loaded: ${String(err.message).replace(/</g, '&lt;')}</p>`;
    });
}

function handleKnowledgeChange(prefix) {
    const cb = document.getElementById(prefix + 'Knowledge');
    const fields = document.getElementById(prefix + 'KnowledgeFields');
    if (cb && fields) fields.hidden = !cb.checked;
    syncToolConfigToJson(prefix);
    if (cb && cb.checked) loadKnowledgeChoices(prefix);
}

/**
 * Setup event listeners for tool configuration
 */
function setupToolListeners(prefix) {
    loadSkillChoices(prefix);
    
    // Find the parent container that holds all tool checkboxes
    // Look for the first tool checkbox to find its parent container
    const firstCheckbox = document.getElementById(prefix + 'GoogleDrive');
    if (!firstCheckbox) {
        console.warn('Parent container not found - checkboxes may not exist yet');
        return;
    }
    
    // The column of tool checkboxes (config_modals.html)
    let parentContainer = firstCheckbox.closest('.cfg-tools');
    if (!parentContainer) {
        // Fallback: use the parent of the first checkbox
        parentContainer = firstCheckbox.parentElement;
        while (parentContainer && parentContainer.tagName !== 'DIV') {
            parentContainer = parentContainer.parentElement;
        }
    }
    
    if (parentContainer) {
        // Use event delegation - listen for change events on the parent
        parentContainer.addEventListener('change', function(e) {
            const target = e.target;
            if (target.type === 'checkbox' && (target.dataset.skill || target.dataset.knowledgeSource)) {
                syncToolConfigToJson(prefix);
                return;
            }
            if (target.type === 'checkbox') {
                const checkboxId = target.id;
                // Check if it's one of our tool checkboxes
                const toolCheckboxIds = [
                    prefix + 'GoogleDrive',
                    prefix + 'GoogleCalendar',
                    prefix + 'Browser',
                    prefix + 'CvTools',
                    prefix + 'MemoryBlocks',
                    prefix + 'ImageTools',
                    prefix + 'ImageEditing',
                    prefix + 'CreateAgent',
                    prefix + 'CodeExecutor',
                    prefix + 'ImageDataExtraction',
                    prefix + 'Shop',
                    prefix + 'SubagentDelegation',
                    prefix + 'ClientTools',
                    prefix + 'Knowledge',
                    prefix + 'UserProfile',
                    prefix + 'Handoff'
                ];

                if (toolCheckboxIds.includes(checkboxId)) {
                    if (checkboxId === prefix + 'ImageTools') {
                        handleImageToolsChange(prefix);
                    } else if (checkboxId === prefix + 'ImageEditing') {
                        handleImageEditingChange(prefix);
                    } else if (checkboxId === prefix + 'ImageDataExtraction') {
                        handleImageDataExtractionChange(prefix);
                    } else if (checkboxId === prefix + 'MemoryBlocks') {
                        handleMemoryBlocksChange(prefix);
                    } else if (checkboxId === prefix + 'GoogleCalendar') {
                        handleGoogleCalendarChange(prefix);
                    } else if (checkboxId === prefix + 'Shop') {
                        handleShopChange(prefix);
                    } else if (checkboxId === prefix + 'CodeExecutor') {
                        handleCodeExecutorChange(prefix);
                    } else if (checkboxId === prefix + 'SubagentDelegation') {
                        handleSubagentDelegationChange(prefix);
                    } else if (checkboxId === prefix + 'ClientTools') {
                        handleClientToolsChange(prefix);
                    } else if (checkboxId === prefix + 'Knowledge') {
                        handleKnowledgeChange(prefix);
                    } else {
                        syncToolConfigToJson(prefix);
                    }
                }
            }
        });
    } else {
        console.warn('Parent container not found, falling back to individual listeners');
        // Fallback to individual listeners
        const toolCheckboxes = [
            prefix + 'GoogleDrive',
            prefix + 'GoogleCalendar',
            prefix + 'Browser',
            prefix + 'CvTools',
            prefix + 'MemoryBlocks',
            prefix + 'CreateAgent',
            prefix + 'CodeExecutor',
            prefix + 'ImageDataExtraction',
            prefix + 'Shop',
            prefix + 'SubagentDelegation',
            prefix + 'ClientTools',
            prefix + 'UserProfile',
            prefix + 'Handoff'
        ];

        toolCheckboxes.forEach(checkboxId => {
            const checkbox = document.getElementById(checkboxId);
            if (checkbox) {
                checkbox.addEventListener('change', function(e) {
                    if (checkboxId === prefix + 'MemoryBlocks') {
                        handleMemoryBlocksChange(prefix);
                    } else if (checkboxId === prefix + 'GoogleCalendar') {
                        handleGoogleCalendarChange(prefix);
                    } else if (checkboxId === prefix + 'Shop') {
                        handleShopChange(prefix);
                    } else if (checkboxId === prefix + 'CodeExecutor') {
                        handleCodeExecutorChange(prefix);
                    } else if (checkboxId === prefix + 'SubagentDelegation') {
                        handleSubagentDelegationChange(prefix);
                    } else if (checkboxId === prefix + 'ClientTools') {
                        handleClientToolsChange(prefix);
                    } else {
                        syncToolConfigToJson(prefix);
                    }
                });
            }
        });
    }
    
    const knowledgeResults = document.getElementById(prefix + 'KnowledgeResults');
    if (knowledgeResults) {
        knowledgeResults.addEventListener('input', function() {
            syncToolConfigToJson(prefix);
        });
    }
    const projectSelect = document.getElementById(prefix + 'Project');
    if (projectSelect) {
        projectSelect.addEventListener('change', function() {
            loadKnowledgeChoices(prefix);
        });
    }

    const runInSelect = document.getElementById(prefix + 'CodeExecutorRunIn');
    if (runInSelect) {
        runInSelect.addEventListener('change', function() {
            handleCodeExecutorChange(prefix);
        });
    }

    const imageModelInput = document.getElementById(prefix + 'ImageModel');
    if (imageModelInput) {
        imageModelInput.addEventListener('input', function() {
            syncToolConfigToJson(prefix);
        });
    }
    
    const imageEditingModelInput = document.getElementById(prefix + 'ImageEditingModel');
    if (imageEditingModelInput) {
        imageEditingModelInput.addEventListener('input', function() {
            syncToolConfigToJson(prefix);
        });
    }

    const ideModelInput = document.getElementById(prefix + 'ImageDataExtractionModel');
    if (ideModelInput) {
        ideModelInput.addEventListener('input', function() {
            syncToolConfigToJson(prefix);
        });
    }

    [prefix + 'GoogleCalendarId', prefix + 'GoogleCalendarTz', prefix + 'GoogleCalendarHours', prefix + 'GoogleCalendarSlot'].forEach(function(id) {
        const el = document.getElementById(id);
        if (el) el.addEventListener('input', function() { syncToolConfigToJson(prefix); });
    });

    // JSON textarea sync
    const toolTextarea = document.getElementById(prefix + 'ToolConfig');
    if (toolTextarea) {
        toolTextarea.addEventListener('input', function() {
            syncJsonToToolConfig(prefix);
        });
    }
}

/**
 * Handle image data extraction checkbox change
 */
function handleImageDataExtractionChange(prefix) {
    const checkbox = document.getElementById(prefix + 'ImageDataExtraction');
    const modelContainer = document.getElementById(prefix + 'ImageDataExtractionModelContainer');
    
    if (checkbox && modelContainer) {
        if (checkbox.checked) {
            modelContainer.hidden = false;
        } else {
            modelContainer.hidden = true;
        }
    }
    
    syncToolConfigToJson(prefix);
}

/**
 * Handle subagent delegation checkbox change
 */
function handleClientToolsChange(prefix) {
    const checkbox = document.getElementById(prefix + 'ClientTools');
    const hint = document.getElementById(prefix + 'ClientToolsHint');
    if (checkbox && hint) {
        hint.hidden = !checkbox.checked;
    }
    syncToolConfigToJson(prefix);
}

function handleSubagentDelegationChange(prefix) {
    const checkbox = document.getElementById(prefix + 'SubagentDelegation');
    const hint = document.getElementById(prefix + 'SubagentDelegationHint');
    if (checkbox && hint) {
        hint.hidden = !checkbox.checked;
    }
    syncToolConfigToJson(prefix);
}

