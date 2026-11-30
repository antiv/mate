/**
 * Memory Blocks Modal Handler
 * Handles visualization and editing of memory blocks for agents with memory tools
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('addFilterCondition', 'copyToClipboard', 'createMemoryBlock',
                  'deleteMemoryBlock', 'editMemoryBlock', 'hideCreateMemoryBlockModal',
                  'hideEditMemoryBlockModal', 'hideMemoryBlockHistory',
                  'hideMemoryBlocksModal', 'removeFilterCondition',
                  'restoreMemoryBlockVersion', 'searchMemoryBlocks',
                  'showCreateMemoryBlockModal', 'showDeletedMemoryBlocks',
                  'showMemoryBlockHistory', 'updateFilterCondition', 'updateMemoryBlock');

let currentAgentName = null;
let currentBlocks = [];
let filterConditions = [];
let currentLabelSearch = null;
let currentValueSearch = null;

// One filter condition's row: field, operator, value and a remove button
function filterConditionRow(index, condition) {
    const row = document.createElement('div');
    row.className = 'm-row';
    const option = (value, current) => `<option value="${escapeHtml(value)}"${value === current ? ' selected' : ''}>${escapeHtml(value)}</option>`;
    row.innerHTML = `
        <select data-change="updateFilterCondition" data-args="${mateActions.attr([index, 'field', '$value'])}" aria-label="Field" class="m-input m-input-sm">
            ${['Block Name', 'Content'].map(v => option(v, condition.field)).join('')}
        </select>
        <select data-change="updateFilterCondition" data-args="${mateActions.attr([index, 'operator', '$value'])}" aria-label="Operator" class="m-input m-input-sm">
            ${['contains', 'equals', 'starts with'].map(v => option(v, condition.operator)).join('')}
        </select>
        <input type="text" value="${escapeHtml(condition.value)}" data-change="updateFilterCondition" data-args="${mateActions.attr([index, 'value', '$value'])}" placeholder="Search..." aria-label="Value" class="m-input m-input-sm mb-filter-value">
        <button type="button" data-click="removeFilterCondition" data-args="${mateActions.attr([index])}" aria-label="Remove condition" class="m-btn m-btn-ghost m-btn-danger m-btn-icon">
            <i class="fas fa-times" aria-hidden="true"></i>
        </button>`;
    return row;
}

function renderFilterConditions() {
    const conditionsEl = document.getElementById('filterConditions');
    conditionsEl.textContent = '';
    filterConditions.forEach((condition, index) => conditionsEl.appendChild(filterConditionRow(index, condition)));
}

// Show memory blocks modal for an agent
function showMemoryBlocksModal(agentName) {
    currentAgentName = agentName;
    document.getElementById('createBlockAgentName').value = agentName;

    // Add default filter condition: Block Name contains 'system_instruction_'
    filterConditions = [{
        field: 'Block Name',
        operator: 'contains',
        value: 'system_instruction_'
    }];
    renderFilterConditions();

    // Escape and a click beside it close it too (dialogs.js)
    mateDialog.open('memoryBlocksModal', { onClose: resetMemoryBlocksModal });

    // Load blocks with the default filter
    currentLabelSearch = 'system_instruction_';
    currentValueSearch = null;
    loadMemoryBlocks('system_instruction_', null);
}

// Hide memory blocks modal
function hideMemoryBlocksModal() {
    mateDialog.close('memoryBlocksModal');
}

function resetMemoryBlocksModal() {
    currentAgentName = null;
    currentBlocks = [];
    filterConditions = [];
    currentLabelSearch = null;
    currentValueSearch = null;
    document.getElementById('filterConditions').textContent = '';
}

// Load memory blocks for current agent
async function loadMemoryBlocks(labelSearch = null, valueSearch = null) {
    const listEl = document.getElementById('memoryBlocksList');
    const loadingEl = document.getElementById('memoryBlocksLoading');
    const emptyEl = document.getElementById('memoryBlocksEmpty');
    
    listEl.hidden = true;
    emptyEl.hidden = true;
    loadingEl.hidden = false;
    
    try {
        const url = `/dashboard/api/agents/${encodeURIComponent(currentAgentName)}/memory-blocks${labelSearch || valueSearch ? '?' + new URLSearchParams({ label_search: labelSearch || '', value_search: valueSearch || '' }).toString() : ''}`;
        const response = await fetch(url, {
            credentials: 'same-origin'
        });
        
        const data = await response.json();
        
        if (data.success) {
            currentBlocks = data.blocks || [];
            renderMemoryBlocks(currentBlocks);
        } else {
            showNotification(data.error || 'Failed to load memory blocks', 'error');
            emptyEl.hidden = false;
        }
    } catch (error) {
        console.error('Error loading memory blocks:', error);
        showNotification('Error loading memory blocks', 'error');
        emptyEl.hidden = false;
    } finally {
        loadingEl.hidden = true;
    }
}

// Render memory blocks list
function renderMemoryBlocks(blocks) {
    const listEl = document.getElementById('memoryBlocksList');
    const emptyEl = document.getElementById('memoryBlocksEmpty');
    
    if (blocks.length === 0) {
        listEl.hidden = true;
        emptyEl.hidden = false;
        return;
    }

    listEl.hidden = false;
    emptyEl.hidden = true;
    
    listEl.innerHTML = blocks.map((block, index) => {
        // Always prefer block_id (UUID) over label for API calls
        // For agent memory blocks, label can be used as block_id, but for shared blocks, must use UUID
        // Check explicitly for null/undefined, not just falsy values
        const blockId = (block.block_id !== null && block.block_id !== undefined) ? block.block_id : 
                       (block.id !== null && block.id !== undefined) ? block.id : null;
        const label = block.label || block.block_label || 'Unnamed';
        const value = block.value || '';
        const description = block.description || '';
        const limit = block.limit || '';
        
        // Determine identifier for API calls:
        // - If block_id exists (not null/undefined), always use it (required for shared blocks, works for agent blocks)
        // - If block_id is missing, fall back to label (only valid for agent blocks)
        // This handles both shared blocks (require UUID) and agent blocks (can use label)
        const identifier = (blockId !== null && blockId !== undefined && blockId !== '') ? blockId : label;
        const displayId = (blockId !== null && blockId !== undefined && blockId !== '') ? blockId : label;
        const shortId = displayId.length > 20 ? displayId.substring(0, 20) + '...' : displayId;
        
        // Format value preview (first 200 chars)
        const valuePreview = value.length > 200 ? value.substring(0, 200) + '...' : value;
        const isJson = value.trim().startsWith('{') || value.trim().startsWith('[');
        
        return `
            <div class="mb-card">
                <div class="m-row">
                    <i class="fas fa-database m-muted" aria-hidden="true"></i>
                    <span class="m-list-title">${escapeHtml(label)}</span>
                    <span class="m-hint">block...${escapeHtml(shortId.substring(Math.max(0, shortId.length - 12)))}</span>
                    <button type="button" data-click="copyToClipboard" data-args="${mateActions.attr([identifier])}" class="m-btn m-btn-ghost m-btn-icon" title="Copy block ID" aria-label="Copy block ID">
                        <i class="fas fa-copy" aria-hidden="true"></i>
                    </button>
                    <span class="m-spacer"></span>
                    <button type="button" data-click="showMemoryBlockHistory" data-args="${mateActions.attr([identifier, label, false])}" class="m-btn m-btn-ghost m-btn-sm">History</button>
                    <button type="button" data-click="editMemoryBlock" data-args="${mateActions.attr([identifier, label])}" class="m-btn m-btn-secondary m-btn-sm">Edit</button>
                </div>
                ${description ? `<p class="m-hint">${escapeHtml(description)}</p>` : ''}
                <pre class="m-pre mb-value">${escapeHtml(valuePreview)}</pre>
            </div>
        `;
    }).join('');
}

// Add filter condition
function addFilterCondition() {
    const condition = {
        field: 'Block Name',
        operator: 'contains',
        value: ''
    };
    filterConditions.push(condition);
    document.getElementById('filterConditions').appendChild(filterConditionRow(filterConditions.length - 1, condition));
}

// Update filter condition
function updateFilterCondition(index, key, value) {
    if (filterConditions[index]) {
        filterConditions[index][key] = value;
    }
}

// Remove filter condition
function removeFilterCondition(index) {
    filterConditions.splice(index, 1);
    renderFilterConditions();
}

// Search memory blocks
function searchMemoryBlocks() {
    let labelSearch = null;
    let valueSearch = null;
    
    filterConditions.forEach(condition => {
        if (condition.field === 'Block Name' && condition.value) {
            labelSearch = condition.value;
        } else if (condition.field === 'Content' && condition.value) {
            valueSearch = condition.value;
        }
    });
    
    // Store current search conditions
    currentLabelSearch = labelSearch;
    currentValueSearch = valueSearch;
    
    loadMemoryBlocks(labelSearch, valueSearch);
}

// Edit memory block
async function editMemoryBlock(blockId, label) {
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(currentAgentName)}/memory-blocks/${encodeURIComponent(blockId)}`, {
            credentials: 'same-origin'
        });
        
        const data = await response.json();
        
        if (data.success && data.block) {
            const block = data.block;
            // Store the identifier to use for updates
            // For shared blocks: must use block_id (UUID format)
            // For agent blocks: can use label or block_id
            // Priority: block_id > block_label > original blockId parameter
            const identifier = block.block_id || block.id || block.block_label || blockId;
            document.getElementById('editBlockId').value = identifier;
            document.getElementById('editBlockAgentName').value = currentAgentName;
            document.getElementById('editBlockLabel').value = block.label || block.block_label || label || '';
            document.getElementById('editBlockValue').value = block.value || '';
            document.getElementById('editBlockDescription').value = block.description || '';
            document.getElementById('editBlockLimit').value = block.limit || block.metadata?.limit || '';
            document.getElementById('editBlockReadOnly').checked = block.metadata?.read_only || false;
            document.getElementById('editBlockPreserveOnMigration').checked = block.metadata?.preserve_on_migration || false;
            
            showCharCount('editBlockValue', 'editBlockValueCharCount');

            mateDialog.open('editMemoryBlockModal', {
                onClose: () => document.getElementById('editMemoryBlockForm').reset(),
            });
        } else {
            showNotification(data.error || 'Failed to load memory block', 'error');
        }
    } catch (error) {
        console.error('Error loading memory block:', error);
        showNotification('Error loading memory block', 'error');
    }
}

// Hide edit memory block modal
function hideEditMemoryBlockModal() {
    mateDialog.close('editMemoryBlockModal');
}

// Update memory block
async function updateMemoryBlock(event) {
    if (event) {
        event.preventDefault();
    }
    
    const blockId = document.getElementById('editBlockId').value;
    const agentName = document.getElementById('editBlockAgentName').value;
    const label = document.getElementById('editBlockLabel').value;
    const value = document.getElementById('editBlockValue').value;
    const description = document.getElementById('editBlockDescription').value;
    const limit = document.getElementById('editBlockLimit').value;
    const readOnly = document.getElementById('editBlockReadOnly').checked;
    const preserveOnMigration = document.getElementById('editBlockPreserveOnMigration').checked;
    
    const formData = new FormData();
    formData.append('value', value);
    if (description) formData.append('description', description);
    if (limit) formData.append('character_limit', limit);
    formData.append('read_only', readOnly);
    formData.append('preserve_on_migration', preserveOnMigration);
    
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/memory-blocks/${encodeURIComponent(blockId)}`, {
            method: 'PUT',
            credentials: 'same-origin',
            body: formData
        });
        
        const data = await response.json();
        
        if (data.success) {
            showNotification('Memory block updated successfully');
            hideEditMemoryBlockModal();
            // Reload with the same search conditions that were active before editing
            loadMemoryBlocks(currentLabelSearch, currentValueSearch);
        } else {
            showNotification(data.error || 'Failed to update memory block', 'error');
        }
    } catch (error) {
        console.error('Error updating memory block:', error);
        showNotification('Error updating memory block', 'error');
    }
}

// Delete memory block
async function deleteMemoryBlock() {
    const blockId = document.getElementById('editBlockId').value;
    const agentName = document.getElementById('editBlockAgentName').value;
    
    if (!await showConfirm('Are you sure you want to delete this memory block?', 'Delete memory block', 'Delete', 'Cancel', 'danger')) {
        return;
    }
    
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/memory-blocks/${encodeURIComponent(blockId)}`, {
            method: 'DELETE',
            credentials: 'same-origin'
        });
        
        const data = await response.json();
        
        if (data.success) {
            showNotification('Memory block deleted successfully');
            hideEditMemoryBlockModal();
            // Reload with the same search conditions that were active before editing
            loadMemoryBlocks(currentLabelSearch, currentValueSearch);
        } else {
            showNotification(data.error || 'Failed to delete memory block', 'error');
        }
    } catch (error) {
        console.error('Error deleting memory block:', error);
        showNotification('Error deleting memory block', 'error');
    }
}

// Show create memory block modal
function showCreateMemoryBlockModal() {
    document.getElementById('createBlockAgentName').value = currentAgentName;
    mateDialog.open('createMemoryBlockModal', {
        onClose: () => {
            document.getElementById('createMemoryBlockForm').reset();
            document.getElementById('createBlockValueCharCount').textContent = '0 Chars';
        },
    });
}

// Hide create memory block modal
function hideCreateMemoryBlockModal() {
    mateDialog.close('createMemoryBlockModal');
}

// Create memory block
async function createMemoryBlock() {
    const agentName = document.getElementById('createBlockAgentName').value;
    const label = document.getElementById('createBlockLabel').value;
    const value = document.getElementById('createBlockValue').value;
    const description = document.getElementById('createBlockDescription').value;
    const limit = document.getElementById('createBlockLimit').value;
    const readOnly = document.getElementById('createBlockReadOnly').checked;
    const preserveOnMigration = document.getElementById('createBlockPreserveOnMigration').checked;
    
    if (!label || !value) {
        showNotification('Label and value are required', 'error');
        return;
    }
    
    const formData = new FormData();
    formData.append('label', label);
    formData.append('value', value);
    if (description) formData.append('description', description);
    if (limit) formData.append('character_limit', limit);
    formData.append('read_only', readOnly);
    formData.append('preserve_on_migration', preserveOnMigration);
    
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/memory-blocks`, {
            method: 'POST',
            credentials: 'same-origin',
            body: formData
        });
        
        const data = await response.json();
        
        if (data.success) {
            showNotification('Memory block created successfully');
            hideCreateMemoryBlockModal();
            // Reload with the same search conditions that were active before creating
            loadMemoryBlocks(currentLabelSearch, currentValueSearch);
        } else {
            showNotification(data.error || 'Failed to create memory block', 'error');
        }
    } catch (error) {
        console.error('Error creating memory block:', error);
        showNotification('Error creating memory block', 'error');
    }
}

// History and restore. Every write to a block (dashboard, widget admin API,
// agents, triggers) records a version; the last 20 are kept per block.

const CHANGE_LABELS = {
    create: 'Created', update: 'Updated', delete: 'Deleted',
    restore: 'Restored', baseline: 'Before versioning',
};

function hideMemoryBlockHistory() {
    mateDialog.close('memoryBlockHistoryModal');
}

function _openHistoryModal(title, note) {
    document.getElementById('memoryBlockHistoryTitle').textContent = title;
    document.getElementById('memoryBlockHistoryNote').textContent = note;
    document.getElementById('memoryBlockHistoryList').innerHTML =
        '<p class="mb-state"><i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Loading…</p>';
    mateDialog.open('memoryBlockHistoryModal');
}

function _versionCard(v, actions) {
    const when = v.created_at ? new Date(v.created_at).toLocaleString() : '';
    const who = v.changed_by ? ` &middot; ${escapeHtml(v.changed_by)}` : '';
    const description = v.description
        ? `<p class="m-hint">${escapeHtml(v.description)}</p>` : '';
    return `
        <div class="mb-card">
            <div class="m-row">
                <span class="m-list-title">${escapeHtml(v.label)}</span>
                <span class="m-hint">v${escapeHtml(v.version_number)} &middot; ${escapeHtml(CHANGE_LABELS[v.change_type] || v.change_type)}${who} &middot; ${escapeHtml(when)}</span>
                <span class="m-spacer"></span>
                ${actions}
            </div>
            ${description}
            <pre class="m-pre mb-value mb-value-short">${escapeHtml(v.value || '')}</pre>
        </div>`;
}

function _restoreButton(v) {
    return `<button type="button" data-click="restoreMemoryBlockVersion" data-args="${mateActions.attr([v.id, v.label, v.version_number])}" class="m-btn m-btn-secondary m-btn-sm">Restore</button>`;
}

// History of one block. `deleted` is true when the block no longer exists, in
// which case its newest version can be restored too.
async function showMemoryBlockHistory(blockId, label, deleted) {
    _openHistoryModal(`History: ${label}`, 'Restoring a version saves it as a new version; nothing is lost.');
    const listEl = document.getElementById('memoryBlockHistoryList');
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(currentAgentName)}/memory-blocks/${encodeURIComponent(blockId)}/versions`, {
            credentials: 'same-origin'
        });
        const data = await response.json();
        if (!data.success) {
            listEl.innerHTML = `<p class="m-error">${escapeHtml(data.error || 'Failed to load history')}</p>`;
            return;
        }
        if (!data.versions.length) {
            listEl.innerHTML = '<p class="m-hint">No history yet. The next change to this block starts it.</p>';
            return;
        }
        listEl.innerHTML = data.versions.map((v, i) =>
            _versionCard(v, (i === 0 && !deleted) ? '<span class="m-badge m-badge-success">Current</span>' : _restoreButton(v))
        ).join('');
    } catch (error) {
        console.error('Error loading block history:', error);
        listEl.innerHTML = '<p class="m-error">Error loading history</p>';
    }
}

async function showDeletedMemoryBlocks() {
    _openHistoryModal('Deleted blocks', 'Restore brings a block back as it was when deleted, under its old ID.');
    const listEl = document.getElementById('memoryBlockHistoryList');
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(currentAgentName)}/memory-blocks-deleted`, {
            credentials: 'same-origin'
        });
        const data = await response.json();
        if (!data.success) {
            listEl.innerHTML = `<p class="m-error">${escapeHtml(data.error || 'Failed to load deleted blocks')}</p>`;
            return;
        }
        if (!data.blocks.length) {
            listEl.innerHTML = '<p class="m-hint">No deleted blocks.</p>';
            return;
        }
        listEl.innerHTML = data.blocks.map(v => _versionCard(v,
            `<button type="button" data-click="showMemoryBlockHistory" data-args="${mateActions.attr([v.block_id, v.label, true])}" class="m-btn m-btn-ghost m-btn-sm">History</button>` + _restoreButton(v)
        )).join('');
    } catch (error) {
        console.error('Error loading deleted blocks:', error);
        listEl.innerHTML = '<p class="m-error">Error loading deleted blocks</p>';
    }
}

async function restoreMemoryBlockVersion(versionId, label, versionNumber) {
    if (!await showConfirm(`Restore "${label}" to version ${versionNumber}?`, 'Restore version', 'Restore', 'Cancel', 'warning')) {
        return;
    }
    try {
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(currentAgentName)}/memory-block-versions/${versionId}/restore`, {
            method: 'POST',
            credentials: 'same-origin'
        });
        const data = await response.json();
        if (data.success) {
            showNotification(data.block && data.block.unchanged ? 'The block already matches this version' : 'Memory block restored');
            hideMemoryBlockHistory();
            loadMemoryBlocks(currentLabelSearch, currentValueSearch);
        } else {
            showNotification(data.error || 'Failed to restore memory block', 'error');
        }
    } catch (error) {
        console.error('Error restoring memory block:', error);
        showNotification('Error restoring memory block', 'error');
    }
}

// Character count: updateCharCount listens once, at load; showCharCount shows the count now
function showCharCount(textareaId, countId) {
    const textarea = document.getElementById(textareaId);
    const countEl = document.getElementById(countId);
    if (textarea && countEl) countEl.textContent = `${textarea.value.length} Chars`;
}

function updateCharCount(textareaId, countId) {
    const textarea = document.getElementById(textareaId);
    if (!textarea) return;
    textarea.addEventListener('input', () => showCharCount(textareaId, countId));
    showCharCount(textareaId, countId);
}

// Copy to clipboard
function copyToClipboard(text) {
    navigator.clipboard.writeText(text).then(() => {
        showNotification('Copied to clipboard');
    }).catch(err => {
        console.error('Failed to copy:', err);
    });
}

// Escape HTML
// A value as a JavaScript argument inside a double-quoted onclick attribute.
// JSON quotes and escapes it for JS; the entity escaping keeps it inside the
// attribute. Hand-quoting with '...' let a quote in the value end the string.
function jsArg(value) {
    return JSON.stringify(value == null ? '' : String(value))
        .replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// Text for HTML, inside an attribute's quotes too
function escapeHtml(text) {
    return String(text == null ? '' : text)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Initialize character count listeners on page load
document.addEventListener('DOMContentLoaded', function() {
    updateCharCount('editBlockValue', 'editBlockValueCharCount');
    updateCharCount('createBlockValue', 'createBlockValueCharCount');
});
