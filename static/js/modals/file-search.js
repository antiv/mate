// ============================================================================
// File Search Modal Functions
// ============================================================================

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('closeFileSearchModal', 'deleteFileFromStore', 'deleteFileSearchStore',
                  'filterStoreFiles', 'handleAssignOrCreateStore',
                  'handleStoreSelectChange', 'openFileSearchModal', 'showAllStoreFiles',
                  'toggleStoreFiles', 'unassignFileSearchStore', 'uploadFileToStoreById');

// The prefix of the agent form whose File Search is open: its <prefix>Name and
// <prefix>Project fields name the agent and its project
let fsPrefix = 'agent';

function openFileSearchModal(prefix) {
    fsPrefix = prefix;
    const modal = document.getElementById(`${prefix}FileSearchModal`);
    if (!modal) {
        console.error(`File Search modal not found: ${prefix}FileSearchModal`);
        return;
    }
    mateDialog.open(modal);

    // Load file search data for this agent
    loadFileSearchData(prefix);
}

function closeFileSearchModal(prefix) {
    mateDialog.close(`${prefix}FileSearchModal`);
}

async function loadFileSearchData(prefix) {
    // Get agent name and project ID from the edit form
    const agentNameInput = document.getElementById(fsPrefix + 'Name');
    const projectIdInput = document.getElementById(fsPrefix + 'Project');
    
    if (!agentNameInput) {
        console.error('Could not find the agent name input');
        return;
    }
    
    const agentName = agentNameInput.value;
    if (!agentName) {
        console.error('Agent name not found in form');
        return;
    }
    
    const projectId = projectIdInput ? projectIdInput.value : null;
    
    const summaryEl = document.getElementById(`${prefix}FileSearchSummary`);
    setFileSearchSummary(summaryEl, 'Loading...');
    
    try {
        // Fetch stores and files for this agent, and all stores in project
        const promises = [
            fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/file-search/stores`),
            fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/file-search/files`)
        ];
        
        if (projectId) {
            promises.push(fetch(`/dashboard/api/projects/${projectId}/file-search/stores`));
        }
        
        const [storesResponse, filesResponse, allStoresResponse] = await Promise.all(promises);
        
        const storesData = await storesResponse.json();
        const filesData = await filesResponse.json();
        
        const stores = storesData.stores || [];
        const files = filesData.files || [];
        
        // Load all stores in project for assignment dropdown
        let allStores = [];
        if (allStoresResponse && allStoresResponse.ok) {
            const allStoresData = await allStoresResponse.json();
            allStores = allStoresData.stores || [];
        }
        
        // Update summary
        if (stores.length === 0) {
            setFileSearchSummary(summaryEl, 'No file search stores assigned');
        } else {
            const storeNames = stores.map(s => s.display_name || s.store_name).join(', ');
            setFileSearchSummary(summaryEl, `${stores.length} store(s): ${storeNames} | ${files.length} file(s)`);
        }
        
        // Update modal content
        updateFileSearchModalContent(prefix, stores, files, agentName, allStores);
        
    } catch (error) {
        console.error('Error loading file search data:', error);
        setFileSearchSummary(summaryEl, 'Error loading data', true);
    }
}

function setFileSearchSummary(summaryEl, text, failed) {
    if (!summaryEl) return;
    summaryEl.textContent = text;
    summaryEl.classList.toggle('m-error', !!failed);
    summaryEl.classList.toggle('m-hint', !failed);
}

// A file's row in its store, and the button that shows the rest of a long list
function fileRow(prefix, storeName, file) {
    const name = file.display_name || file.document_name;
    return `
        <li class="fs-file" data-file-name="${escapeHtml(name)}">
            <div class="m-list-main">
                <span class="m-list-title">${escapeHtml(name)}</span>
                <span class="m-hint">${escapeHtml(file.status || 'unknown')}${file.file_size ? ` • ${escapeHtml(formatFileSize(file.file_size))}` : ''}</span>
            </div>
            <button type="button" data-click="deleteFileFromStore" data-args="${mateActions.attr([prefix, storeName, file.document_name])}"
                class="m-btn m-btn-ghost m-btn-danger m-btn-icon" title="Delete file" aria-label="Delete file ${escapeHtml(name)}">
                <i class="fas fa-trash" aria-hidden="true"></i>
            </button>
        </li>`;
}

function showAllRow(storeId, storeName, total, shown) {
    return `
        <li class="fs-file fs-more" id="${storeId}-show-all-container">
            <button type="button" data-click="showAllStoreFiles" data-args="${mateActions.attr([storeId, storeName, total])}" class="m-btn m-btn-ghost m-btn-sm">
                Show all ${total} files (${total - shown} more)
            </button>
        </li>`;
}

// Store files data globally for "Show all" functionality
window.fileSearchFilesData = window.fileSearchFilesData || {};

function updateFileSearchModalContent(prefix, stores, files, agentName, allStores = []) {
    const storesList = document.getElementById(`${prefix}FileSearchStoresList`);
    const uploadStoreSelect = document.getElementById(`${prefix}UploadStoreSelect`);
    const assignStoreSelect = document.getElementById(`${prefix}AssignStoreSelect`);
    
    // Store files data globally for this prefix
    window.fileSearchFilesData[prefix] = files;
    
    // Track which stores are expanded (preserve state after reload)
    if (!window.fileSearchExpandedStores) {
        window.fileSearchExpandedStores = {};
    }
    if (!window.fileSearchExpandedStores[prefix]) {
        window.fileSearchExpandedStores[prefix] = new Set();
    }
    
    // Group files by store
    const filesByStore = {};
    files.forEach(file => {
        const storeName = file.store_name;
        if (!filesByStore[storeName]) {
            filesByStore[storeName] = [];
        }
        filesByStore[storeName].push(file);
    });
    
    // Update stores list with accordion structure
    if (storesList) {
        if (stores.length === 0) {
            storesList.innerHTML = '<p class="m-hint">No stores assigned</p>';
        } else {
            storesList.innerHTML = stores.map((store, index) => {
                const storeFiles = filesByStore[store.store_name] || [];
                const fileCount = storeFiles.length;
                const storeId = `store-${index}-${prefix}`;
                // Check if this store was previously expanded
                const isExpanded = window.fileSearchExpandedStores[prefix]?.has(store.store_name) || false;

                // Limit initial display to 5 files
                const initialDisplayCount = 5;
                const showAll = storeFiles.length <= initialDisplayCount;
                const displayFiles = showAll ? storeFiles : storeFiles.slice(0, initialDisplayCount);
                const storeName = escapeHtml(store.store_name);

                return `
                    <div class="fs-store" data-store-name="${storeName}">
                        <div class="fs-store-head">
                            <button type="button" class="fs-store-toggle" aria-expanded="${isExpanded}" aria-controls="${storeId}-files"
                                data-click="toggleStoreFiles" data-args="${mateActions.attr([storeId, prefix, store.store_name])}">
                                <i class="fas fa-chevron-${isExpanded ? 'down' : 'right'} m-muted" id="${storeId}-icon" aria-hidden="true"></i>
                                <span class="m-list-main">
                                    <span class="m-list-title">${escapeHtml(store.display_name || store.store_name)}</span>
                                    <span class="m-hint">${fileCount} file${fileCount !== 1 ? 's' : ''} • ${storeName}</span>
                                </span>
                            </button>
                            <button type="button" data-click="unassignFileSearchStore" data-args="${mateActions.attr([prefix, agentName, store.store_name])}"
                                class="m-btn m-btn-secondary m-btn-sm" title="Remove from this agent">Remove</button>
                            <button type="button" data-click="deleteFileSearchStore" data-args="${mateActions.attr([prefix, store.store_name, store.display_name || store.store_name])}"
                                class="m-btn m-btn-ghost m-btn-danger m-btn-icon" title="Delete store completely" aria-label="Delete store">
                                <i class="fas fa-trash" aria-hidden="true"></i>
                            </button>
                        </div>

                        <div id="${storeId}-files" class="fs-store-body"${isExpanded ? '' : ' hidden'}>
                            <div class="m-row m-row-fill">
                                <input type="file" id="${storeId}-file-upload" aria-label="File to upload" class="m-input m-input-sm">
                                <button type="button" id="${storeId}-upload-button" class="m-btn m-btn-primary m-btn-sm"
                                    data-click="uploadFileToStoreById" data-args="${mateActions.attr([storeId, prefix, store.store_name])}">
                                    <i class="fas fa-upload" aria-hidden="true"></i>Upload
                                </button>
                            </div>
                            <p id="${storeId}-upload-loader" class="m-notice" hidden>
                                <i class="fas fa-spinner fa-spin" aria-hidden="true"></i>Uploading file... This may take a while.
                            </p>
                            ${fileCount === 0 ? '<p class="m-hint">No files in this store</p>' : `
                                ${fileCount > initialDisplayCount ? `
                                    <input type="search" id="${storeId}-search" placeholder="Search files..." aria-label="Search files" class="m-input m-input-sm fs-search"
                                        data-input="filterStoreFiles" data-args="${mateActions.attr([String(storeId), String(store.store_name)])}">
                                ` : ''}
                                <ul id="${storeId}-files-list" class="m-list fs-files" data-prefix="${escapeHtml(prefix)}" data-store-name="${storeName}" data-initial-display-count="${initialDisplayCount}" data-show-all="${showAll}">
                                    ${displayFiles.map(file => fileRow(prefix, store.store_name, file)).join('')}
                                    ${!showAll ? showAllRow(storeId, store.store_name, storeFiles.length, initialDisplayCount) : ''}
                                </ul>
                            `}
                        </div>
                    </div>
                `;
            }).join('');
        }
    }

    // Update upload store dropdown
    if (uploadStoreSelect) {
        if (stores.length === 0) {
            uploadStoreSelect.innerHTML = '<option value="">No stores available</option>';
            uploadStoreSelect.disabled = true;
        } else {
            uploadStoreSelect.innerHTML = '<option value="">Select a store...</option>' + 
                stores.map(store => 
                    `<option value="${escapeHtml(store.store_name)}">${escapeHtml(store.display_name || store.store_name)}</option>`
                ).join('');
            uploadStoreSelect.disabled = false;
        }
    }
    
    // Update assign store dropdown (all stores in project, excluding already assigned, plus "New store" option)
    if (assignStoreSelect) {
        const assignedStoreNames = new Set(stores.map(s => s.store_name));
        const availableStores = allStores.filter(s => !assignedStoreNames.has(s.store_name));
        
        let options = '<option value="">Select a store to assign...</option>';
        options += '<option value="__new_store__">➕ Create New Store</option>';
        
        if (availableStores.length > 0) {
            options += availableStores.map(store => 
                `<option value="${escapeHtml(store.store_name)}">${escapeHtml(store.display_name || store.store_name)}</option>`
            ).join('');
        }
        
        assignStoreSelect.innerHTML = options;
        assignStoreSelect.disabled = false;
        
        // Reset new store input visibility
        const newStoreContainer = document.getElementById(`${prefix}NewStoreNameContainer`);
        if (newStoreContainer) {
            newStoreContainer.hidden = true;
        }
        const assignButtonText = document.getElementById(`${prefix}AssignButtonText`);
        if (assignButtonText) {
            assignButtonText.textContent = 'Assign Store';
        }
    }
}

// Helper functions for store accordion
function toggleStoreFiles(storeId, prefix, storeName) {
    const filesDiv = document.getElementById(`${storeId}-files`);
    const icon = document.getElementById(`${storeId}-icon`);
    
    if (!filesDiv || !icon || !prefix || !storeName) return;
    
    // Initialize expanded stores tracking if needed
    if (!window.fileSearchExpandedStores) {
        window.fileSearchExpandedStores = {};
    }
    if (!window.fileSearchExpandedStores[prefix]) {
        window.fileSearchExpandedStores[prefix] = new Set();
    }
    
    const isHidden = filesDiv.hidden;
    const toggle = icon.closest('button');
    if (toggle) toggle.setAttribute('aria-expanded', String(isHidden));
    if (isHidden) {
        filesDiv.hidden = false;
        icon.classList.remove('fa-chevron-right');
        icon.classList.add('fa-chevron-down');
        // Track expanded state
        window.fileSearchExpandedStores[prefix].add(storeName);
    } else {
        filesDiv.hidden = true;
        icon.classList.remove('fa-chevron-down');
        icon.classList.add('fa-chevron-right');
        // Remove from expanded set
        window.fileSearchExpandedStores[prefix].delete(storeName);
    }
}

function filterStoreFiles(storeId, storeName) {
    const searchInput = document.getElementById(`${storeId}-search`);
    const filesList = document.getElementById(`${storeId}-files-list`);
    
    if (!searchInput || !filesList) return;
    
    const searchTerm = searchInput.value.toLowerCase().trim();
    const prefix = filesList.getAttribute('data-prefix');
    const actualStoreName = filesList.getAttribute('data-store-name') || storeName;
    
    if (!prefix) return;
    
    // Get all files for this store from global data
    const allFiles = window.fileSearchFilesData[prefix] || [];
    const storeFiles = allFiles.filter(f => f.store_name === actualStoreName);
    
    // If search is empty, restore original display (first N files or all if already expanded)
    if (!searchTerm) {
        // Get original display settings
        const initialDisplayCount = parseInt(filesList.getAttribute('data-initial-display-count') || '5', 10);
        const showAll = filesList.getAttribute('data-show-all') === 'true';
        
        // Get all files for this store
        const allFiles = window.fileSearchFilesData[prefix] || [];
        const storeFiles = allFiles.filter(f => f.store_name === actualStoreName);
        
        // Determine which files to show
        const displayFiles = showAll ? storeFiles : storeFiles.slice(0, initialDisplayCount);

        // Re-render with original display, and "Show all" if needed
        filesList.innerHTML = displayFiles.map(file => fileRow(prefix, actualStoreName, file)).join('')
            + (!showAll && storeFiles.length > initialDisplayCount
                ? showAllRow(storeId, actualStoreName, storeFiles.length, initialDisplayCount) : '');

        return;
    }
    
    // Filter files by search term
    const filteredFiles = storeFiles.filter(file => {
        const fileName = (file.display_name || file.document_name || '').toLowerCase();
        return fileName.includes(searchTerm);
    });
    
    // Re-render with filtered files, or say none match
    filesList.innerHTML = filteredFiles.length
        ? filteredFiles.map(file => fileRow(prefix, actualStoreName, file)).join('')
        : `<li class="fs-file"><span class="m-hint">No files match "${escapeHtml(searchTerm)}"</span></li>`;
}

function showAllStoreFiles(storeId, storeName, totalCount) {
    const filesList = document.getElementById(`${storeId}-files-list`);
    if (!filesList) return;
    
    // Check if search is active - don't show all if searching
    const searchInput = document.getElementById(`${storeId}-search`);
    if (searchInput && searchInput.value.trim()) {
        // If search is active, just trigger filter to refresh
        filterStoreFiles(storeId, storeName);
        return;
    }
    
    // Get prefix and store name from data attributes
    const prefix = filesList.getAttribute('data-prefix');
    const actualStoreName = filesList.getAttribute('data-store-name') || storeName;
    
    if (!prefix) return;
    
    const allFiles = window.fileSearchFilesData[prefix] || [];
    const storeFiles = allFiles.filter(f => f.store_name === actualStoreName);
    
    // Update data attribute to mark as "show all"
    filesList.setAttribute('data-show-all', 'true');
    
    // Remove "Show all" button
    const showAllContainer = document.getElementById(`${storeId}-show-all-container`);
    if (showAllContainer) {
        showAllContainer.remove();
    }
    
    // Render all files
    filesList.innerHTML = storeFiles.map(file => fileRow(prefix, actualStoreName, file)).join('');
}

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

function formatFileSize(bytes) {
    if (!bytes) return '';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

async function unassignFileSearchStore(prefix, agentName, storeName) {
    const confirmed = await showConfirmDialog(
        `Remove store "${storeName}" from agent "${agentName}"?`,
        'Remove Store',
        'Remove',
        'Cancel',
        'warning'
    );
    if (!confirmed) {
        return;
    }
    
    try {
        const formData = new FormData();
        formData.append('store_name', storeName);
        
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/file-search/stores/unassign`, {
            method: 'POST',
            body: formData
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Reload data
            await loadFileSearchData(prefix);
            // Show message about reinitialization if needed
            if (result.needs_reload) {
                const agentNameInput = document.getElementById(fsPrefix + 'Name');
                const agentName = agentNameInput ? agentNameInput.value : agentName;
                showAlert(`Store unassigned successfully!\n\nNote: Agent "${agentName}" should be reinitialized to apply changes. You can use the "Reinitialize" button in the agent list.`, 'success');
            }
        } else {
            showAlert('Failed to unassign store: ' + (result.message || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error unassigning store:', error);
        showAlert('Error unassigning store: ' + error.message, 'error');
    }
}

async function createFileSearchStore(prefix) {
    const agentNameInput = document.getElementById(fsPrefix + 'Name');
    const projectIdInput = document.getElementById(fsPrefix + 'Project');
    
    if (!agentNameInput) {
        console.error('Could not find the agent name input');
        return;
    }
    
    const agentName = agentNameInput.value;
    const projectId = projectIdInput ? parseInt(projectIdInput.value, 10) : 1;
    const displayNameInput = document.getElementById(`${prefix}NewStoreDisplayName`);
    
    if (!displayNameInput || !displayNameInput.value.trim()) {
        showAlert('Please enter a store display name', 'warning');
        return;
    }
    
    const displayName = displayNameInput.value.trim();
    
    try {
        const payload = {
            display_name: displayName,
            project_id: projectId,
            agent_name: agentName,
            is_primary: false
        };
        
        const response = await fetch('/dashboard/api/file-search/stores/create', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(payload)
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Clear input
            displayNameInput.value = '';
            // Reset select
            const assignStoreSelect = document.getElementById(`${prefix}AssignStoreSelect`);
            if (assignStoreSelect) {
                assignStoreSelect.value = '';
            }
            // Hide new store input
            const newStoreContainer = document.getElementById(`${prefix}NewStoreNameContainer`);
            if (newStoreContainer) {
                newStoreContainer.hidden = true;
            }
            // Reset button text
            const assignButtonText = document.getElementById(`${prefix}AssignButtonText`);
            if (assignButtonText) {
                assignButtonText.textContent = 'Assign Store';
            }
            // Reload data
            await loadFileSearchData(prefix);
            showAlert(`Store created and assigned successfully!`, 'success');
        } else {
            showAlert('Failed to create store: ' + (result.error || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error creating store:', error);
        showAlert('Error creating store: ' + error.message, 'error');
    }
}

async function uploadFileToStoreById(storeId, prefix, storeName) {
    const agentNameInput = document.getElementById(fsPrefix + 'Name');
    if (!agentNameInput) {
        console.error('Could not find the agent name input');
        return;
    }
    
    const agentName = agentNameInput.value;
    const fileInput = document.getElementById(`${storeId}-file-upload`);
    const uploadLoader = document.getElementById(`${storeId}-upload-loader`);
    const uploadButton = document.getElementById(`${storeId}-upload-button`);
    
    if (!fileInput || !fileInput.files || fileInput.files.length === 0) {
        showAlert('Please select a file to upload', 'warning');
        return;
    }
    
    const file = fileInput.files[0];
    
    // Show loader and disable controls
    if (uploadLoader) {
        uploadLoader.hidden = false;
    }
    if (uploadButton) {
        uploadButton.disabled = true;
    }
    if (fileInput) {
        fileInput.disabled = true;
    }
    
    try {
        const formData = new FormData();
        formData.append('file', file);
        formData.append('store_name', storeName);
        formData.append('display_name', file.name);
        formData.append('agent_name', agentName);
        
        const response = await fetch('/dashboard/api/file-search/stores/upload', {
            method: 'POST',
            body: formData
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Clear file input
            fileInput.value = '';
            // Reload data
            await loadFileSearchData(prefix);
            showAlert('File uploaded successfully!', 'success');
        } else {
            showAlert('Failed to upload file: ' + (result.error || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error uploading file:', error);
        showAlert('Error uploading file: ' + error.message, 'error');
    } finally {
        // Hide loader and enable controls
        if (uploadLoader) {
            uploadLoader.hidden = true;
        }
        if (uploadButton) {
            uploadButton.disabled = false;
        }
        if (fileInput) {
            fileInput.disabled = false;
        }
    }
}

async function uploadFileToStore(prefix) {
    const agentNameInput = document.getElementById(fsPrefix + 'Name');
    if (!agentNameInput) {
        console.error('Could not find the agent name input');
        return;
    }
    
    const agentName = agentNameInput.value;
    const storeSelect = document.getElementById(`${prefix}UploadStoreSelect`);
    const fileInput = document.getElementById(`${prefix}FileUpload`);
    const uploadLoader = document.getElementById(`${prefix}UploadLoader`);
    const uploadButton = document.getElementById(`${prefix}UploadButton`);
    
    if (!storeSelect || !storeSelect.value) {
        showAlert('Please select a store', 'warning');
        return;
    }
    
    if (!fileInput || !fileInput.files || fileInput.files.length === 0) {
        showAlert('Please select a file to upload', 'warning');
        return;
    }
    
    const storeName = storeSelect.value;
    const file = fileInput.files[0];
    
    // Show loader and disable controls
    if (uploadLoader) {
        uploadLoader.hidden = false;
    }
    if (uploadButton) {
        uploadButton.disabled = true;
    }
    if (storeSelect) {
        storeSelect.disabled = true;
    }
    if (fileInput) {
        fileInput.disabled = true;
    }
    
    try {
        const formData = new FormData();
        formData.append('file', file);
        formData.append('store_name', storeName);
        formData.append('display_name', file.name);
        formData.append('agent_name', agentName);
        
        const response = await fetch('/dashboard/api/file-search/stores/upload', {
            method: 'POST',
            body: formData
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Clear file input
            fileInput.value = '';
            // Reload data
            await loadFileSearchData(prefix);
            const agentNameInput = document.getElementById(fsPrefix + 'Name');
            const agentName = agentNameInput ? agentNameInput.value : '';
            showAlert(`File uploaded successfully!\n\nNote: Agent "${agentName}" should be reinitialized to use the new file.`, 'success');
        } else {
            showAlert('Failed to upload file: ' + (result.error || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error uploading file:', error);
        showAlert('Error uploading file: ' + error.message, 'error');
    } finally {
        // Hide loader and enable controls
        if (uploadLoader) {
            uploadLoader.hidden = true;
        }
        if (uploadButton) {
            uploadButton.disabled = false;
        }
        if (storeSelect) {
            storeSelect.disabled = false;
        }
        if (fileInput) {
            fileInput.disabled = false;
        }
    }
}

async function deleteFileFromStore(prefix, storeName, documentName) {
    // Prevent event propagation
    if (event) {
        event.stopPropagation();
        event.preventDefault();
    }
    
    const confirmed = await showConfirmDialog(
        `Delete file "${documentName}" from store "${storeName}"?`,
        'Delete File',
        'Delete',
        'Cancel',
        'danger'
    );
    if (!confirmed) {
        return;
    }
    
    try {
        const formData = new FormData();
        formData.append('store_name', storeName);
        formData.append('document_name', documentName);
        
        const response = await fetch(`/dashboard/api/file-search/stores/files/delete`, {
            method: 'POST',
            body: formData
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Reload data
            await loadFileSearchData(prefix);
            showNotification('File deleted successfully', 'success');
        } else {
            showAlert('Failed to delete file: ' + (result.error || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error deleting file:', error);
        showAlert('Error deleting file: ' + error.message, 'error');
    }
}

async function deleteFileSearchStore(prefix, storeName, displayName) {
    // Prevent event propagation
    if (event) {
        event.stopPropagation();
        event.preventDefault();
    }
    
    try {
        // First check which agents are using this store
        const agentsResponse = await fetch(`/dashboard/api/file-search/stores/agents?store_name=${encodeURIComponent(storeName)}`);
        const agentsData = await agentsResponse.json();
        
        if (!agentsData.success) {
            console.error('Failed to get agents for store:', agentsData.error);
            showAlert('Failed to check store usage: ' + (agentsData.error || 'Unknown error'), 'error');
            return;
        }
        
        const agents = agentsData.agents || [];
        
        // Build warning message
        let warningMessage = `Delete store "${displayName}"?\n\n`;
        
        if (agents.length > 0) {
            warningMessage += `⚠️ WARNING: This store is currently used by ${agents.length} agent(s):\n`;
            warningMessage += agents.map(a => `  • ${a}`).join('\n');
            warningMessage += `\n\nThis will remove the store from ALL these agents and delete it completely.`;
        } else {
            warningMessage += `This store is not used by any agents.`;
        }
        
        warningMessage += `\n\nThis action cannot be undone.`;
        
        const confirmed = await showConfirmDialog(
            warningMessage,
            'Delete Store',
            'Delete',
            'Cancel',
            agents.length > 0 ? 'danger' : 'warning'
        );
        if (!confirmed) {
            return;
        }
        
        // Delete the store
        const formData = new FormData();
        formData.append('store_name', storeName);
        
        const response = await fetch('/dashboard/api/file-search/stores/delete', {
            method: 'POST',
            body: formData
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Reload data
            await loadFileSearchData(prefix);
            
            showNotification(result.message || 'Store deleted successfully', 'success');
        } else {
            showAlert('Failed to delete store: ' + (result.error || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error deleting store:', error);
        showAlert('Error deleting store: ' + error.message, 'error');
    }
}

function handleStoreSelectChange(prefix) {
    const assignStoreSelect = document.getElementById(`${prefix}AssignStoreSelect`);
    const newStoreContainer = document.getElementById(`${prefix}NewStoreNameContainer`);
    const assignButtonText = document.getElementById(`${prefix}AssignButtonText`);
    
    if (!assignStoreSelect) return;
    
    const isNewStore = assignStoreSelect.value === '__new_store__';
    
    if (newStoreContainer) {
        if (isNewStore) {
            newStoreContainer.hidden = false;
            if (assignButtonText) {
                assignButtonText.textContent = 'Create Store';
            }
        } else {
            newStoreContainer.hidden = true;
            if (assignButtonText) {
                assignButtonText.textContent = 'Assign Store';
            }
        }
    }
}

async function handleAssignOrCreateStore(prefix) {
    const assignStoreSelect = document.getElementById(`${prefix}AssignStoreSelect`);
    
    if (!assignStoreSelect || !assignStoreSelect.value) {
        showAlert('Please select a store to assign or create', 'warning');
        return;
    }
    
    if (assignStoreSelect.value === '__new_store__') {
        // Create new store
        await createFileSearchStore(prefix);
    } else {
        // Assign existing store
        await assignExistingStore(prefix);
    }
}

async function assignExistingStore(prefix) {
    const agentNameInput = document.getElementById(fsPrefix + 'Name');
    const assignStoreSelect = document.getElementById(`${prefix}AssignStoreSelect`);
    
    if (!agentNameInput) {
        console.error('Could not find the agent name input');
        return;
    }
    
    if (!assignStoreSelect || !assignStoreSelect.value || assignStoreSelect.value === '__new_store__') {
        showAlert('Please select a store to assign', 'warning');
        return;
    }
    
    const agentName = agentNameInput.value;
    const storeName = assignStoreSelect.value;
    
    try {
        const formData = new FormData();
        formData.append('store_name', storeName);
        formData.append('is_primary', 'false');
        
        const response = await fetch(`/dashboard/api/agents/${encodeURIComponent(agentName)}/file-search/stores/assign`, {
            method: 'POST',
            body: formData
        });
        
        const result = await response.json();
        
        if (result.success) {
            // Reload data
            await loadFileSearchData(prefix);
            // Reset select
            assignStoreSelect.value = '';
            // Hide new store input if visible
            const newStoreContainer = document.getElementById(`${prefix}NewStoreNameContainer`);
            if (newStoreContainer) {
                newStoreContainer.hidden = true;
            }
            showAlert(`Store assigned successfully!`, 'success');
        } else {
            showAlert('Failed to assign store: ' + (result.message || 'Unknown error'), 'error');
        }
    } catch (error) {
        console.error('Error assigning store:', error);
        showAlert('Error assigning store: ' + error.message, 'error');
    }
}

// Export functions to window
window.openFileSearchModal = openFileSearchModal;
window.closeFileSearchModal = closeFileSearchModal;
window.unassignFileSearchStore = unassignFileSearchStore;
window.createFileSearchStore = createFileSearchStore;
window.uploadFileToStore = uploadFileToStore;
window.deleteFileFromStore = deleteFileFromStore;
window.deleteFileSearchStore = deleteFileSearchStore;
window.handleStoreSelectChange = handleStoreSelectChange;
window.handleAssignOrCreateStore = handleAssignOrCreateStore;
window.assignExistingStore = assignExistingStore;
window.toggleStoreFiles = toggleStoreFiles;
window.filterStoreFiles = filterStoreFiles;
window.showAllStoreFiles = showAllStoreFiles;
window.uploadFileToStoreById = uploadFileToStoreById;

