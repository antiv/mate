/**
 * Skills page — MATE Dashboard (#498, Agent Skills; shared/utils/skills.py).
 *
 * The workspace's skills in a table. Adding or editing one is two steps in one dialog:
 * edit (paste a SKILL.md, upload a zip, edit any file), then review, which shows the
 * skill whole as the server checked it, with its errors and notes. Only the review
 * saves, and only what it showed. Versions opens an earlier save in the editor.
 * Add from catalog lists the skills MATE ships; one goes straight to the review.
 * Generate has a model draft a skill from a description; the draft goes to the review.
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('SkillsPage.openNew', 'SkillsPage.openEdit', 'SkillsPage.closeDialog', 'SkillsPage.readZip',
                  'SkillsPage.selectFile', 'SkillsPage.removeFile', 'SkillsPage.addFile', 'SkillsPage.editText',
                  'SkillsPage.review', 'SkillsPage.backToEdit', 'SkillsPage.save', 'SkillsPage.remove',
                  'SkillsPage.openVersions', 'SkillsPage.closeVersions', 'SkillsPage.openVersion',
                  'SkillsPage.openCatalog', 'SkillsPage.closeCatalog', 'SkillsPage.useCatalog',
                  'SkillsPage.openGenerate', 'SkillsPage.closeGenerate', 'SkillsPage.generate');
const SkillsPage = (function () {
    'use strict';

    const API = '/dashboard/api/skills';
    const SKILL_MD = 'SKILL.md';
    const esc = MateTable.esc;

    let table = null;
    let versionsTable = null;
    let catalogTable = null;
    let catalog = [];           // the catalog's skills, whole
    const skills = new Map();   // id -> the skill as the list shows it
    let versions = [];          // the open skill's versions
    // The skill being edited: id null for a new one
    let draft = { id: null, skill_md: '', files: {} };
    let selected = SKILL_MD;
    let reviewed = null;        // the draft the review showed, as JSON: what Save sends
    let busy = false;

    function init() {
        table = new MateTable(document.getElementById('skillsTable'), {
            noun: ['skill', 'skills'],
            label: 'Skills',
            empty: 'No skills yet. Add one from a SKILL.md or a zip of its folder.',
            search: { placeholder: 'Search name or description' },
            sort: { key: 'name', dir: 'asc' },
            columns: [
                { key: 'name', label: 'Name', className: 'm-cell-strong m-mono' },
                { key: 'description', label: 'Description', render: (s) => `<span class="m-cell-clip" title="${esc(s.description)}">${esc(s.description)}</span>` },
                { key: 'file_count', label: 'Files', searchable: false, render: (s) => esc(s.file_count + 1) },
                { key: 'version', label: 'Version', searchable: false },
                { key: 'updated_at', label: 'Updated', searchable: false,
                  render: (s) => `${esc(_when(s.updated_at))}<span class="m-cell-sub">${esc(s.updated_by || '')}</span>` },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        versionsTable = new MateTable(document.getElementById('skillVersionsTable'), {
            noun: ['version', 'versions'],
            label: 'Versions',
            empty: 'No versions.',
            sort: { key: 'version', dir: 'desc' },
            columns: [
                { key: 'version', label: 'Version' },
                { key: 'name', label: 'Name', className: 'm-mono' },
                { key: 'saved_by', label: 'Saved by' },
                { key: 'saved_at', label: 'Saved', render: (v) => esc(_when(v.saved_at)) },
                { label: 'Actions', align: 'right', render: (v) => `<button type="button" data-click="SkillsPage.openVersion"
                    data-args="${mateActions.attr([v.version])}" class="m-btn m-btn-ghost m-btn-sm">Open in editor</button>` },
            ],
        });
        catalogTable = new MateTable(document.getElementById('skillCatalogTable'), {
            noun: ['skill', 'skills'],
            label: 'Catalog',
            empty: 'The catalog is empty.',
            sort: { key: 'name', dir: 'asc' },
            columns: [
                { key: 'name', label: 'Name', className: 'm-cell-strong m-mono' },
                { key: 'description', label: 'Description', render: (c) => `<span class="m-cell-clip" title="${esc(c.description)}">${esc(c.description)}</span>` },
                { key: 'license', label: 'License', searchable: false },
                { label: 'Actions', align: 'right', render: (c) => (c.in_workspace
                    ? '<span class="m-badge">In this workspace</span>'
                    : `<button type="button" data-click="SkillsPage.useCatalog" data-args="${mateActions.attr([c.name])}"
                        class="m-btn m-btn-ghost m-btn-sm" aria-label="${esc(`Review ${c.name}`)}">Review</button>`) },
            ],
        });
        load();
    }

    async function load() {
        try {
            const data = await _json(API);
            skills.clear();
            (data.skills || []).forEach((s) => skills.set(s.id, s));
            table.setRows(data.skills || []);
        } catch (err) {
            table.setError(err.message);
        }
    }

    function _actions(s) {
        const button = (action, icon, label, danger) => `<button type="button" data-click="SkillsPage.${action}"
            data-args="${mateActions.attr([s.id])}" class="m-btn m-btn-ghost m-btn-icon${danger ? ' m-btn-danger' : ''}"
            title="${label}" aria-label="${esc(`${label} ${s.name}`)}"><i class="fas ${icon}" aria-hidden="true"></i></button>`;
        return `<span class="m-cell-actions">${button('openEdit', 'fa-pen', 'Edit')}${
            button('openVersions', 'fa-history', 'Versions')}${button('remove', 'fa-trash', 'Delete', true)}</span>`;
    }

    // ── Editing ──────────────────────────────────────────────

    function openNew() {
        _openEditor({ id: null, skill_md: '', files: {} }, 'Add skill');
    }

    async function openEdit(id) {
        try {
            const { skill } = await _json(`${API}/${id}`);
            _openEditor({ id: skill.id, skill_md: skill.skill_md, files: skill.files || {} }, `Edit ${skill.name}`);
        } catch (err) {
            _notify(`Could not open the skill: ${err.message}`, 'error');
        }
    }

    function _openEditor(next, title) {
        draft = { id: next.id, skill_md: next.skill_md || '', files: { ...(next.files || {}) } };
        selected = SKILL_MD;
        document.getElementById('skillDialogTitle').textContent = title;
        document.getElementById('skillZip').value = '';
        document.getElementById('skillNewPath').value = '';
        _showStep('edit');
        _renderFiles();
        mateDialog.open('skillDialog', { focus: 'skillText' });
    }

    function closeDialog() {
        mateDialog.close('skillDialog');
    }

    function _paths() {
        return [SKILL_MD, ...Object.keys(draft.files).sort()];
    }

    function _renderFiles() {
        const select = document.getElementById('skillFile');
        select.innerHTML = _paths().map((p) => `<option value="${esc(p)}"${p === selected ? ' selected' : ''}>${esc(p)}</option>`).join('');
        document.getElementById('skillTextLabel').textContent = selected;
        document.getElementById('skillText').value = selected === SKILL_MD ? draft.skill_md : (draft.files[selected] || '');
        document.getElementById('skillRemoveFile').disabled = selected === SKILL_MD;
        _editError('');
    }

    function selectFile() {
        selected = document.getElementById('skillFile').value;
        _renderFiles();
    }

    function editText() {
        const text = document.getElementById('skillText').value;
        if (selected === SKILL_MD) {
            draft.skill_md = text;
        } else {
            draft.files[selected] = text;
        }
    }

    function addFile() {
        const input = document.getElementById('skillNewPath');
        const path = input.value.trim().replace(/\\/g, '/');
        if (!/^(references|assets|scripts)\/[^/].*[^/]$/.test(path)) {
            _editError('A file\'s path starts with references/, assets/ or scripts/, as in references/guide.md.');
            return;
        }
        if (path in draft.files) {
            _editError(`${path} is there already.`);
            return;
        }
        draft.files[path] = '';
        selected = path;
        input.value = '';
        _renderFiles();
        document.getElementById('skillText').focus();
    }

    function removeFile() {
        if (selected === SKILL_MD) return;
        delete draft.files[selected];
        selected = SKILL_MD;
        _renderFiles();
    }

    async function readZip() {
        const input = document.getElementById('skillZip');
        const file = input.files && input.files[0];
        if (!file) return;
        const form = new FormData();
        form.append('file', file);
        try {
            const resp = await fetch(`${API}/read-zip`, { method: 'POST', body: form, credentials: 'same-origin' });
            const data = await _body(resp);
            // The zip replaces what the editor held; the id stays, so an edit saves over the skill
            draft = { id: draft.id, skill_md: data.check.skill_md, files: { ...data.check.files } };
            selected = SKILL_MD;
            _renderFiles();
            _showReview(data.check);
        } catch (err) {
            _editError(`The zip can't be used: ${err.message}`);
        } finally {
            input.value = '';
        }
    }

    function _editError(message) {
        const el = document.getElementById('skillEditError');
        el.textContent = message;
        el.hidden = !message;
    }

    // ── Review and save ──────────────────────────────────────

    async function review() {
        if (busy) return;
        busy = true;
        try {
            const data = await _json(`${API}/check`, 'POST', { skill_md: draft.skill_md, files: draft.files });
            _showReview(data.check);
        } catch (err) {
            _editError(`Could not check the skill: ${err.message}`);
        } finally {
            busy = false;
        }
    }

    function _showReview(check) {
        const errors = document.getElementById('skillErrors');
        errors.innerHTML = (check.errors || []).map((e) => `<li>${esc(e)}</li>`).join('');
        errors.hidden = !(check.errors || []).length;
        document.getElementById('skillNotesList').innerHTML = (check.notes || []).map((n) => `<li>${esc(n)}</li>`).join('');
        document.getElementById('skillNotes').hidden = !(check.notes || []).length;
        const details = [['Name', check.name], ['Description', check.description], ['License', check.license],
                         ['Compatibility', check.compatibility]].filter(([, v]) => v);
        document.getElementById('skillDetails').innerHTML = details.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
        // The whole skill, as the server will save it
        const files = [[SKILL_MD, check.skill_md], ...Object.keys(check.files || {}).sort().map((p) => [p, check.files[p]])];
        document.getElementById('skillContent').innerHTML = files.map(([path, text]) => `<div class="m-field">
            <span class="m-label m-mono">${esc(path)}</span><pre class="m-pre">${esc(text)}</pre></div>`).join('');
        reviewed = check.ok ? JSON.stringify({ skill_md: check.skill_md, files: check.files || {} }) : null;
        document.getElementById('skillSave').disabled = !check.ok;
        _showStep('review');
    }

    function backToEdit() {
        _showStep('edit');
        document.getElementById('skillText').focus();
    }

    function _showStep(step) {
        const reviewing = step === 'review';
        document.getElementById('skillEdit').hidden = reviewing;
        document.getElementById('skillReview').hidden = !reviewing;
        document.getElementById('skillBack').hidden = !reviewing;
        document.getElementById('skillReviewButton').hidden = reviewing;
        document.getElementById('skillSave').hidden = !reviewing;
        if (!reviewing) reviewed = null;
    }

    async function save() {
        if (busy || !reviewed) return;
        busy = true;
        try {
            const url = draft.id ? `${API}/${draft.id}` : API;
            const { skill } = await _json(url, draft.id ? 'PUT' : 'POST', JSON.parse(reviewed));
            _notify(draft.id ? `Saved ${skill.name}, version ${skill.version}.` : `Added ${skill.name}.`, 'success');
            closeDialog();
            load();
        } catch (err) {
            _notify(`Could not save the skill: ${err.message}`, 'error');
        } finally {
            busy = false;
        }
    }

    async function remove(id) {
        const s = skills.get(id);
        if (!s) return;
        const confirmed = await showConfirm(`Delete the skill ${s.name} and its ${s.version} version(s)? This can't be undone.`,
                                            'Delete skill', 'Delete', 'Cancel', 'danger');
        if (!confirmed) return;
        try {
            await _json(`${API}/${id}`, 'DELETE');
            _notify(`Deleted ${s.name}.`, 'success');
            load();
        } catch (err) {
            _notify(`Could not delete the skill: ${err.message}`, 'error');
        }
    }

    // ── Versions ─────────────────────────────────────────────

    let versionsOf = null;      // the skill whose versions are open

    async function openVersions(id) {
        const s = skills.get(id);
        if (!s) return;
        versionsOf = s;
        document.getElementById('skillVersionsTitle').textContent = `Versions of ${s.name}`;
        versionsTable.setRows([]);
        mateDialog.open('skillVersionsDialog', { onClose: () => { versionsOf = null; } });
        try {
            versions = (await _json(`${API}/${id}/versions`)).versions || [];
            versionsTable.setRows(versions);
        } catch (err) {
            versionsTable.setError(err.message);
        }
    }

    function closeVersions() {
        mateDialog.close('skillVersionsDialog');
    }

    function openVersion(number) {
        const v = versions.find((x) => x.version === number);
        const s = versionsOf;
        if (!v || !s) return;
        closeVersions();
        _openEditor({ id: s.id, skill_md: v.skill_md, files: v.files }, `Edit ${s.name} from version ${v.version}`);
    }

    // ── Catalog ──────────────────────────────────────────────

    async function openCatalog() {
        catalogTable.setRows([]);
        mateDialog.open('skillCatalogDialog');
        try {
            catalog = (await _json(`${API}/catalog`)).skills || [];
            catalogTable.setRows(catalog);
        } catch (err) {
            catalogTable.setError(err.message);
        }
    }

    function closeCatalog() {
        mateDialog.close('skillCatalogDialog');
    }

    function useCatalog(name) {
        const c = catalog.find((x) => x.name === name);
        if (!c) return;
        closeCatalog();
        // A new skill: the review shows it whole, and Save adds it
        _openEditor({ id: null, skill_md: c.skill_md, files: c.files }, `Add ${c.name} from the catalog`);
        review();
    }

    // ── Generate ─────────────────────────────────────────────

    function openGenerate() {
        _generateError('');
        mateDialog.open('skillGenerateDialog', { focus: 'skillRequest' });
    }

    function closeGenerate() {
        mateDialog.close('skillGenerateDialog');
    }

    async function generate() {
        const text = document.getElementById('skillRequest').value.trim();
        if (!text) {
            _generateError('Say what the skill should do.');
            return;
        }
        if (busy) return;
        busy = true;
        const button = document.getElementById('skillGenerateButton');
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        _generateError('');
        try {
            const data = await _json(`${API}/generate`, 'POST', { request: text });
            closeGenerate();
            // A new skill: edit the draft, or save it from the review
            _openEditor({ id: null, skill_md: data.check.skill_md, files: data.check.files }, 'Add a generated skill');
            _showReview(data.check);
        } catch (err) {
            _generateError(`Could not generate the skill: ${err.message}`);
        } finally {
            busy = false;
            button.disabled = false;
            button.removeAttribute('aria-busy');
        }
    }

    function _generateError(message) {
        const el = document.getElementById('skillGenerateError');
        el.textContent = message;
        el.hidden = !message;
    }

    // ── Helpers ──────────────────────────────────────────────

    async function _json(url, method = 'GET', body) {
        const options = { method, credentials: 'same-origin' };
        if (body !== undefined) {
            options.headers = { 'Content-Type': 'application/json' };
            options.body = JSON.stringify(body);
        }
        return _body(await fetch(url, options));
    }

    async function _body(resp) {
        let data = null;
        try {
            data = await resp.json();
        } catch (e) {
            data = null;
        }
        if (!resp.ok) {
            const detail = data && data.detail;
            throw new Error(typeof detail === 'string' ? detail : `Server returned ${resp.status}`);
        }
        return data || {};
    }

    function _when(iso) {
        if (!iso) return '';
        const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
        return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
    }

    function _notify(message, type) {
        if (typeof showNotification === 'function') showNotification(message, type);
    }

    document.addEventListener('DOMContentLoaded', init);

    return { openNew, openEdit, closeDialog, readZip, selectFile, removeFile, addFile, editText, review,
             backToEdit, save, remove, openVersions, closeVersions, openVersion, openCatalog, closeCatalog,
             useCatalog, openGenerate, closeGenerate, generate };
})();
// A top-level const is not on window, where csp-actions.js looks names up
window.SkillsPage = SkillsPage;
