// ============================================================================
// Template Gallery - Load, display, and import agent templates
// ============================================================================

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('deleteTemplate', 'importTemplate', 'loadTemplates');

let allTemplates = [];

async function loadTemplates() {
    const grid = document.getElementById('templateGrid');
    const loading = document.getElementById('templateLoading');
    const empty = document.getElementById('templateEmpty');
    const search = document.getElementById('templateSearch')?.value || '';
    const category = document.getElementById('categoryFilter')?.value || '';

    loading.hidden = false;
    empty.hidden = true;
    document.querySelectorAll('.template-card').forEach(el => el.remove());

    try {
        const params = new URLSearchParams();
        if (search) params.append('search', search);
        if (category) params.append('category', category);
        const url = `/dashboard/api/templates${params.toString() ? '?' + params.toString() : ''}`;
        const data = await apiCall(url);
        allTemplates = data.templates || [];
        renderTemplates(allTemplates);
    } catch (error) {
        console.error('Failed to load templates:', error);
        showNotification('Failed to load templates: ' + (error.message || 'Unknown error'), 'error');
        allTemplates = [];
    } finally {
        loading.hidden = true;
    }
}

function renderTemplates(templates) {
    const grid = document.getElementById('templateGrid');
    const loading = document.getElementById('templateLoading');
    const empty = document.getElementById('templateEmpty');

    loading.hidden = true;
    document.querySelectorAll('.template-card').forEach(el => el.remove());

    if (!templates || templates.length === 0) {
        empty.hidden = false;
        return;
    }
    empty.hidden = true;

    const categoryTones = {
        support: 'm-badge-success',
        research: 'm-badge-accent',
        code: 'm-badge-violet',
        content: 'm-badge-warning',
        demo: '',
    };

    templates.forEach((t) => {
        const card = document.createElement('div');
        card.className = 'template-card tg-card m-card m-card-body';
        const cat = (t.category || 'demo').toLowerCase();
        const tone = categoryTones[cat] || '';
        const name = t.name || t.id || 'Unnamed';
        card.innerHTML = `
            <div class="tg-card-head">
                <h3 class="m-section-title">${escapeHtml(name)}</h3>
                <span class="m-badge ${tone}">${escapeHtml(cat)}</span>
            </div>
            <p class="m-hint tg-description">${escapeHtml(t.description || '')}</p>
            ${t.version ? `<p class="m-hint">v${escapeHtml(t.version)}</p>` : ''}
            <div class="tg-actions">
                <button type="button" data-click="importTemplate" data-args="${mateActions.attr([t.id])}" class="m-btn m-btn-primary">
                    <i class="fas fa-download" aria-hidden="true"></i>Import
                </button>
                <button type="button" data-click="deleteTemplate" data-args="${mateActions.attr([t.id, name])}" class="m-btn m-btn-ghost m-btn-danger m-btn-icon" title="Delete Template" aria-label="Delete template ${escapeHtml(name)}">
                    <i class="fas fa-trash-alt" aria-hidden="true"></i>
                </button>
            </div>
        `;
        grid.appendChild(card);
    });
}


// Text for HTML, inside an attribute's quotes too
function escapeHtml(text) {
    if (!text) return '';
    return String(text)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

async function importTemplate(templateId) {
    const projectName = prompt('Project name (leave empty to use template default):');
    if (projectName === null) return;

    try {
        const body = { template_id: templateId };
        if (projectName.trim()) body.project_name = projectName.trim();

        const result = await apiCall('/dashboard/api/templates/import', 'POST', body);

        if (result.success) {
            showNotification(
                `Imported: ${result.agents_created} agents, ${result.memory_blocks_created} memory blocks`
                + `${((result.skills || {}).added || []).length ? `, ${result.skills.added.length} skill(s)` : ''}`
                + `${(result.knowledge_sources_made || []).length ? `, ${result.knowledge_sources_made.length} knowledge source(s)` : ''}`
                + `. Project: ${result.project_name}`
                + [...((result.skills || {}).notes || []), ...((result.skills || {}).error ? [result.skills.error] : []),
                   ...(result.knowledge_notes || []), ...(result.integration_notes || [])]
                    .map((note) => `. ${note}`).join(''),
                'success'
            );
            window.location.href = `/dashboard/agents?project_id=${result.project_id}`;
        } else {
            const errMsg = result.error || result.detail || 'Import failed';
            showNotification(typeof errMsg === 'string' ? errMsg : JSON.stringify(errMsg), 'error');
        }
    } catch (error) {
        const msg = error?.detail || error?.message || 'Import failed';
        showNotification(typeof msg === 'string' ? msg : JSON.stringify(msg), 'error');
    }
}

async function deleteTemplate(templateId, templateName) {
    const confirmed = await showConfirm(
        `Are you sure you want to delete the template "${templateName}"?\nThis action cannot be undone.`,
        'Delete Template',
        'Delete',
        'Cancel',
        'danger'
    );

    if (!confirmed) {
        return;
    }

    try {
        const result = await apiCall(`/dashboard/api/templates/${templateId}`, 'DELETE');
        if (result.success) {
            showNotification(`Template "${templateName}" deleted successfully.`, 'success');
            loadTemplates(); // Reload the grid
        } else {
            const errMsg = result.error || result.detail || 'Delete failed';
            showNotification(typeof errMsg === 'string' ? errMsg : JSON.stringify(errMsg), 'error');
        }
    } catch (error) {
        const msg = error?.detail || error?.message || 'Delete failed';
        showNotification(typeof msg === 'string' ? msg : JSON.stringify(msg), 'error');
    }
}

// Debounced search
let searchTimeout;
document.addEventListener('DOMContentLoaded', function () {
    loadTemplates();

    const searchEl = document.getElementById('templateSearch');
    const categoryEl = document.getElementById('categoryFilter');
    if (searchEl) {
        searchEl.addEventListener('input', function () {
            clearTimeout(searchTimeout);
            searchTimeout = setTimeout(loadTemplates, 300);
        });
    }
    if (categoryEl) {
        categoryEl.addEventListener('change', loadTemplates);
    }
});
