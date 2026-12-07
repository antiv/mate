/**
 * Template Sync Modal Logic
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('hideTemplateSyncModal', 'performTemplateSync', 'showTemplateSyncModal');

function showTemplateSyncModal(projectId) {
    const modal = document.getElementById('templateSyncModal');
    if (!modal) return;

    document.getElementById('templateSyncProjectId').value = projectId;

    // Reset UI state
    document.getElementById('templateSyncLoading').hidden = false;
    document.getElementById('templateSyncUpToDate').hidden = true;
    document.getElementById('templateSyncChanges').hidden = true;
    document.getElementById('templateSyncError').hidden = true;

    document.getElementById('templateSyncActions').hidden = true;
    document.getElementById('templateSyncCloseActions').hidden = true;

    // Clear lists
    document.getElementById('templateSyncAddedAgents').innerHTML = '';
    document.getElementById('templateSyncUpdatedAgents').innerHTML = '';
    document.getElementById('templateSyncMemoryBlocks').innerHTML = '';

    document.getElementById('templateSyncAddedAgentsContainer').hidden = true;
    document.getElementById('templateSyncUpdatedAgentsContainer').hidden = true;
    document.getElementById('templateSyncMemoryBlocksContainer').hidden = true;

    mateDialog.open(modal);

    // Fetch status
    fetch(`/dashboard/api/templates/sync-status/${projectId}`)
        .then(response => {
            if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
            return response.json();
        })
        .then(data => {
            document.getElementById('templateSyncLoading').hidden = true;

            if (data.up_to_date) {
                document.getElementById('templateSyncUpToDate').hidden = false;
                document.getElementById('templateSyncCloseActions').hidden = false;
                const versionText = data.latest_version ? `You have the latest version (v${data.latest_version}).` : 'You have all the latest agents and configurations.';
                document.getElementById('templateSyncLatestVersion').textContent = versionText;
            } else {
                document.getElementById('templateSyncChanges').hidden = false;
                document.getElementById('templateSyncActions').hidden = false;

                let hasChanges = false;

                // Added Agents
                if (data.agents_to_add && data.agents_to_add.length > 0) {
                    hasChanges = true;
                    const container = document.getElementById('templateSyncAddedAgentsContainer');
                    const list = document.getElementById('templateSyncAddedAgents');
                    container.hidden = false;
                    data.agents_to_add.forEach(agent => {
                        const li = document.createElement('li');
                        li.textContent = agent;
                        list.appendChild(li);
                    });
                }

                // Updated Agents
                if (data.agents_to_update && data.agents_to_update.length > 0) {
                    hasChanges = true;
                    const container = document.getElementById('templateSyncUpdatedAgentsContainer');
                    const list = document.getElementById('templateSyncUpdatedAgents');
                    container.hidden = false;
                    data.agents_to_update.forEach(agent => {
                        const li = document.createElement('li');
                        li.textContent = agent;
                        list.appendChild(li);
                    });
                }

                // Memory Blocks
                const memBlocksCount = (data.memory_blocks_to_add?.length || 0) + (data.memory_blocks_to_update?.length || 0);
                if (memBlocksCount > 0) {
                    hasChanges = true;
                    const container = document.getElementById('templateSyncMemoryBlocksContainer');
                    const list = document.getElementById('templateSyncMemoryBlocks');
                    container.hidden = false;

                    if (data.memory_blocks_to_add && data.memory_blocks_to_add.length > 0) {
                        data.memory_blocks_to_add.forEach(block => {
                            const li = document.createElement('li');
                            li.append('New: ', Object.assign(document.createElement('strong'), { textContent: block }));
                            list.appendChild(li);
                        });
                    }
                    if (data.memory_blocks_to_update && data.memory_blocks_to_update.length > 0) {
                        data.memory_blocks_to_update.forEach(block => {
                            const li = document.createElement('li');
                            li.append('Update: ', Object.assign(document.createElement('strong'), { textContent: block }));
                            list.appendChild(li);
                        });
                    }
                }

                // Clear any existing version update message
                const oldMsg = document.getElementById('templateSyncVersionOnlyMsg');
                if (oldMsg) oldMsg.remove();

                if (!hasChanges) {
                    // It's just a version bump with no structural changes
                    const noChangesMsg = document.createElement('div');
                    noChangesMsg.id = "templateSyncVersionOnlyMsg";
                    noChangesMsg.className = "m-hint";
                    noChangesMsg.textContent = "Version update only. No agent or template changes required.";

                    document.getElementById('templateSyncChanges').insertBefore(
                        noChangesMsg,
                        document.getElementById('templateSyncChanges').firstChild
                    );
                }
            }
        })
        .catch(error => {
            console.error('Error fetching template sync status:', error);
            document.getElementById('templateSyncLoading').hidden = true;
            document.getElementById('templateSyncError').hidden = false;
            document.getElementById('templateSyncError').textContent = `Error checking template status: ${error.message || 'Unknown error'}`;
            document.getElementById('templateSyncCloseActions').hidden = false;
        });
}

function hideTemplateSyncModal() {
    mateDialog.close('templateSyncModal');
}

function performTemplateSync() {
    const projectId = document.getElementById('templateSyncProjectId').value;
    const btn = document.getElementById('templateSyncConfirmBtn');

    if (!projectId) return;

    // Set loading state
    btn.disabled = true;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Syncing...';

    fetch('/dashboard/api/templates/sync', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ project_id: parseInt(projectId) })
    })
        .then(response => {
            if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
            return response.json();
        })
        .then(data => {
            hideTemplateSyncModal();
            const skipped = data.memory_blocks_skipped || [];
            // Agents the template would give code on the server, for a workspace admin
            const skippedAgents = data.agents_skipped || [];
            // Knowledge sources it made that wait for a key or files, or that it refused
            const knowledgeNotes = data.knowledge_notes || [];
            if (typeof showNotification === 'function') {
                if (knowledgeNotes.length) {
                    showNotification(`Project synchronized. ${knowledgeNotes.join('. ')}.`, 'warning');
                } else if (skippedAgents.length) {
                    const names = skippedAgents.map(a => a.name).join(', ');
                    showNotification(`Project synchronized, but these agents were not updated: ${names}: ${skippedAgents[0].reason}.`, 'warning');
                } else if (skipped.length) {
                    // Read-only blocks, or values over a block's limit, are not overwritten.
                    const labels = skipped.map(b => b.label).join(', ');
                    showNotification(`Project synchronized, but these memory blocks were not updated: ${labels}. ${skipped[0].reason}`, 'warning');
                } else {
                    showNotification('Project synchronized with template successfully!', 'success');
                }
            }
            // Reload page to see changes; leave time to read a warning
            setTimeout(() => {
                window.location.reload();
            }, skipped.length || knowledgeNotes.length ? 6000 : 1500);
        })
        .catch(error => {
            console.error('Error syncing template:', error);
            btn.disabled = false;
            btn.textContent = 'Apply Updates';
            document.getElementById('templateSyncError').hidden = false;
            document.getElementById('templateSyncError').textContent = `Error syncing template: ${error.message || 'Unknown error'}`;
        });
}
