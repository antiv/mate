/**
 * Knowledge page — MATE Dashboard (#555, step 2.3; server/knowledge_routes.py).
 *
 * A project's knowledge sources in a table: their state, last and next sync, error and
 * documents. Add source and Edit open one dialog, whose fields follow the kind;
 * credentials are sent, never shown, and an edit that leaves them empty keeps them.
 * Documents lists a source's documents, and takes files for an upload source. Try
 * searches the project's sources as an agent's search_knowledge does. While a source
 * syncs, the table reloads every few seconds.
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('KnowledgePage.changeProject', 'KnowledgePage.openNew', 'KnowledgePage.openEdit',
                  'KnowledgePage.closeSource', 'KnowledgePage.showKind', 'KnowledgePage.saveSource',
                  'KnowledgePage.remove', 'KnowledgePage.sync', 'KnowledgePage.openDocuments',
                  'KnowledgePage.closeDocuments', 'KnowledgePage.uploadFiles', 'KnowledgePage.removeDocument',
                  'KnowledgePage.tryQuery', 'KnowledgePage.share');
const KnowledgePage = (function () {
    'use strict';

    const API = '/dashboard/api/knowledge';
    const POLL_MS = 3000;
    // The project the Agents page and the Visual Builder last showed, shared with them
    const STORAGE_KEY = 'agentDashboardSelectedProjectId';
    const EXCERPT_CHARS = 600;
    const KIND_LABELS = { upload: 'Upload', site: 'Site', gdrive: 'Google Drive', s3: 'S3', client: "A person's folder" };
    // A person's own folder (kind client): theirs alone until an admin shares it
    const SHARING = { null: 'searched only for them', requested: 'asks to share it', yes: 'shared with the project' };
    const esc = MateTable.esc;

    let table = null;
    let documentsTable = null;
    const sources = new Map();   // id -> the source as the list shows it
    let editing = null;          // the source being edited, null for a new one
    let openSource = null;       // the source whose documents are shown
    let poll = null;
    let busy = false;

    function init() {
        table = new MateTable(document.getElementById('knowledgeTable'), {
            noun: ['source', 'sources'],
            label: 'Knowledge sources',
            empty: 'No sources in this project yet. Add one to give its agents documents to search.',
            search: { placeholder: 'Search name or kind' },
            sort: { key: 'name', dir: 'asc' },
            filters: document.getElementById('knowledgeFilters'),
            columns: [
                { key: 'name', label: 'Name', value: (s) => `${s.name} ${KIND_LABELS[s.kind] || s.kind}`,
                  render: (s) => `<span class="m-cell-strong">${esc(s.name)}</span>`
                      + `<span class="m-cell-sub">${esc(KIND_LABELS[s.kind] || s.kind)}${_where(s) ? ` · ${esc(_where(s))}` : ''}</span>` },
                { key: 'status', label: 'State', searchable: false, render: _state },
                { key: 'documents', label: 'Documents', searchable: false,
                  render: (s) => `${esc(s.documents)}<span class="m-cell-sub">${esc(_chunks(s))}</span>` },
                { key: 'last_sync_at', label: 'Last sync', searchable: false,
                  render: (s) => `${esc(_when(s.last_sync_at) || 'Never')}<span class="m-cell-sub">${esc(_next(s))}</span>` },
                { label: 'Actions', align: 'right', render: _actions },
            ],
        });
        documentsTable = new MateTable(document.getElementById('knowledgeDocumentsTable'), {
            noun: ['document', 'documents'],
            label: 'Documents',
            empty: 'No documents yet.',
            search: { placeholder: 'Search title or name' },
            sort: { key: 'title', dir: 'asc' },
            columns: [
                { key: 'title', label: 'Title', value: (d) => `${d.title || ''} ${d.external_id}`,
                  render: (d) => `${d.url ? `<a href="${esc(d.url)}" class="m-link" target="_blank" rel="noopener noreferrer">${esc(d.title || d.external_id)}</a>`
                      : `<span class="m-cell-strong">${esc(d.title || d.external_id)}</span>`}`
                      + `<span class="m-cell-sub m-mono">${esc(d.external_id)}</span>` },
                { key: 'chunks', label: 'Chunks', searchable: false },
                { key: 'updated_at', label: 'Updated', searchable: false, render: (d) => esc(_when(d.updated_at)) },
                { label: 'Actions', align: 'right', render: (d) => `<button type="button" data-click="KnowledgePage.removeDocument"
                    data-args="${mateActions.attr([d.id])}" class="m-btn m-btn-ghost m-btn-icon m-btn-danger" title="Delete"
                    aria-label="${esc(`Delete ${d.title || d.external_id}`)}"><i class="fas fa-trash" aria-hidden="true"></i></button>` },
            ],
        });
        const select = document.getElementById('knowledgeProject');
        let stored = null;
        try { stored = localStorage.getItem(STORAGE_KEY); } catch (e) { /* storage off: the first project */ }
        const wanted = new URLSearchParams(location.search).get('project') || stored;
        if (wanted && Array.from(select.options).some((o) => o.value === wanted)) select.value = wanted;
        load();
    }

    function _project() {
        return document.getElementById('knowledgeProject').value;
    }

    function changeProject() {
        try { localStorage.setItem(STORAGE_KEY, _project()); } catch (e) { /* not remembered */ }
        const url = new URL(location.href);
        url.searchParams.set('project', _project());
        history.replaceState(null, '', url);
        document.getElementById('knowledgeTryResults').innerHTML = '';
        _tryStatus('');
        load();
    }

    async function load() {
        clearTimeout(poll);
        const project = _project();
        if (!project) {
            table.setRows([]);
            return;
        }
        try {
            const data = await _json(`${API}/sources?${new URLSearchParams({ project_id: project })}`);
            if (project !== _project()) return;   // the project changed meanwhile
            sources.clear();
            (data.sources || []).forEach((s) => sources.set(s.id, s));
            table.setRows(data.sources || []);
            _defaultModel(data.default_embedding_model);
            if ((data.sources || []).some((s) => s.status === 'syncing')) poll = setTimeout(load, POLL_MS);
        } catch (err) {
            table.setError(err.message);
        }
    }

    function _defaultModel(model) {
        const hint = document.getElementById('knowledgeModel');
        hint.textContent = model
            ? `A source with no model of its own is embedded with ${model} (KNOWLEDGE_EMBEDDING_MODEL) and searched by meaning and by keyword.`
            : 'A source with no model of its own is searched by keyword: KNOWLEDGE_EMBEDDING_MODEL is off.';
        document.getElementById('sourceModel').placeholder = model ? `The server's: ${model}` : "The server's: off";
    }

    // ── The table's cells ────────────────────────────────────

    function _where(s) {
        const c = s.config || {};
        if (s.kind === 'site') return c.url || '';
        if (s.kind === 'gdrive') return c.folder_id ? `folder ${c.folder_id}` : '';
        if (s.kind === 's3') return c.bucket ? `s3://${c.bucket}/${c.prefix || ''}` : '';
        if (s.kind === 'client') return `${s.owner_user_id}, ${SHARING[s.sharing] || s.sharing}`;
        return '';
    }

    function _state(s) {
        const badges = {
            idle: ['m-badge', s.kind === 'upload' ? 'Ready' : 'Not synced'],
            syncing: ['m-badge m-badge-accent', 'Syncing'],
            ok: ['m-badge m-badge-success', 'Synced'],
            error: ['m-badge m-badge-danger', 'Failed'],
        };
        const [cls, label] = badges[s.status] || ['m-badge', s.status];
        // A sync that went through can still have skipped documents: its error says which
        const note = s.error
            ? `<span class="m-cell-sub ${s.status === 'error' ? 'm-tone-danger' : 'm-tone-warning'} m-cell-clip" title="${esc(s.error)}">${esc(s.error)}</span>`
              + '<span class="m-cell-sub">Documents shows it whole</span>'
            : '';
        return `<span class="${cls}">${esc(label)}</span>${note}`;
    }

    function _chunks(s) {
        const parts = [`${s.chunks} chunk${s.chunks === 1 ? '' : 's'}`];
        if (s.effective_embedding_model) parts.push(`${s.embedded_chunks} embedded with ${s.effective_embedding_model}`);
        else parts.push('keyword only');
        return parts.join(' · ');
    }

    function _next(s) {
        if (s.kind === 'upload') return 'Files added here';
        if (s.kind === 'client') return 'Sent by their app';
        if (!s.schedule) return 'When asked';
        return s.next_sync_at ? `Next ${_when(s.next_sync_at)}` : s.schedule;
    }

    function _actions(s) {
        const button = (action, icon, label, danger, disabled) => `<button type="button" data-click="KnowledgePage.${action}"
            data-args="${mateActions.attr([s.id])}" class="m-btn m-btn-ghost m-btn-icon${danger ? ' m-btn-danger' : ''}"
            title="${label}" aria-label="${esc(`${label} ${s.name}`)}"${disabled ? ' disabled' : ''}><i class="fas ${icon}" aria-hidden="true"></i></button>`;
        const syncing = s.status === 'syncing';
        if (s.kind === 'client') {
            // Its documents are its owner's until it is shared
            const shared = s.sharing === 'yes';
            const toggle = `<button type="button" data-click="KnowledgePage.share" data-args="${mateActions.attr([s.id, !shared])}"
                class="m-btn m-btn-ghost m-btn-sm"${!shared && s.sharing !== 'requested' ? ' disabled title="Its owner hasn\'t asked"' : ''}>${shared ? 'Stop sharing' : 'Share'}</button>`;
            return `<span class="m-cell-actions">${toggle}${button('sync', 'fa-rotate', 'Embed what is not embedded', false, syncing)}${
                shared ? button('openDocuments', 'fa-file-lines', 'Documents') : ''}${button('remove', 'fa-trash', 'Delete', true, syncing)}</span>`;
        }
        return `<span class="m-cell-actions">${button('sync', 'fa-rotate', s.kind === 'upload' ? 'Embed what is not embedded' : 'Sync now', false, syncing)}${
            button('openDocuments', 'fa-file-lines', 'Documents')}${button('openEdit', 'fa-pen', 'Edit')}${
            button('remove', 'fa-trash', 'Delete', true, syncing)}</span>`;
    }

    // ── Adding and editing a source ──────────────────────────

    function openNew() {
        if (!_project()) {
            _notify('Make a project first: a source belongs to one.', 'error');
            return;
        }
        editing = null;
        _fill({ kind: 'upload', name: '', config: {}, schedule: '', embedding_model: '' });
        document.getElementById('knowledgeSourceTitle').textContent = 'Add source';
        mateDialog.open('knowledgeSourceDialog', { focus: 'sourceName' });
    }

    function openEdit(id) {
        const s = sources.get(id);
        if (!s) return;
        editing = s;
        _fill(s);
        document.getElementById('knowledgeSourceTitle').textContent = `Edit ${s.name}`;
        mateDialog.open('knowledgeSourceDialog', { focus: 'sourceName' });
    }

    function _fill(s) {
        const c = s.config || {};
        const set = (id, value) => { document.getElementById(id).value = value == null ? '' : value; };
        set('sourceName', s.name);
        set('sourceKind', s.kind);
        document.getElementById('sourceKind').disabled = Boolean(editing);
        set('siteUrl', c.url);
        set('sitePrefix', c.path_prefix);
        set('sitePages', c.max_pages);
        set('driveFolder', c.folder_id);
        set('driveAccount', '');
        set('s3Bucket', c.bucket);
        set('s3Prefix', c.prefix);
        set('s3Region', c.region);
        set('s3Endpoint', c.endpoint_url);
        set('s3KeyId', '');
        set('s3Secret', '');
        set('sourceSchedule', s.schedule);
        set('sourceModel', s.embedding_model);
        // Stored credentials are never sent back: an edit keeps them unless new ones are typed
        const kept = Boolean(editing && editing.has_credentials);
        document.getElementById('driveAccount').placeholder = kept ? 'Stored. Paste a key to replace it.' : '';
        document.getElementById('s3KeyId').placeholder = kept ? 'Stored. Type both to replace them.' : '';
        document.getElementById('s3Secret').placeholder = kept ? 'Stored' : '';
        _sourceError('');
        showKind();
    }

    function showKind() {
        const kind = document.getElementById('sourceKind').value;
        document.querySelectorAll('#knowledgeSourceForm [data-kind]').forEach((el) => {
            el.hidden = !el.dataset.kind.split(' ').includes(kind);
        });
    }

    function _settings(kind) {
        const value = (id) => document.getElementById(id).value.trim();
        if (kind === 'site') {
            const config = { url: value('siteUrl') };
            if (value('sitePrefix')) config.path_prefix = value('sitePrefix');
            if (value('sitePages')) config.max_pages = parseInt(value('sitePages'), 10);
            return { config };
        }
        if (kind === 'gdrive') {
            const account = value('driveAccount');
            return { config: { folder_id: value('driveFolder') },
                     credentials: account ? { service_account_json: account } : null };
        }
        if (kind === 's3') {
            const config = { bucket: value('s3Bucket') };
            ['prefix', 'region'].forEach((k) => { const v = value(`s3${k[0].toUpperCase()}${k.slice(1)}`); if (v) config[k] = v; });
            if (value('s3Endpoint')) config.endpoint_url = value('s3Endpoint');
            const keyId = value('s3KeyId');
            const secret = value('s3Secret');
            return { config, credentials: keyId || secret ? { access_key_id: keyId, secret_access_key: secret } : null };
        }
        return { config: {} };
    }

    async function saveSource() {
        if (busy) return;
        const kind = editing ? editing.kind : document.getElementById('sourceKind').value;
        const name = document.getElementById('sourceName').value.trim();
        if (!name) {
            _sourceError('Give the source a name.');
            return;
        }
        const { config, credentials } = _settings(kind);
        const body = {
            name, config,
            schedule: kind === 'upload' ? null : (document.getElementById('sourceSchedule').value.trim() || null),
            embedding_model: document.getElementById('sourceModel').value.trim() || null,
        };
        if (credentials) body.credentials = credentials;
        busy = true;
        const button = document.getElementById('knowledgeSourceSave');
        button.disabled = true;
        _sourceError('');
        try {
            if (editing) {
                await _json(`${API}/sources/${editing.id}`, 'PUT', body);
                _notify(`Saved ${name}.`, 'success');
            } else {
                const made = await _json(`${API}/sources`, 'POST', { ...body, kind, project_id: parseInt(_project(), 10) });
                _notify(kind === 'upload' ? `Added ${name}. Add its files from Documents.`
                    : `Added ${name}. Click Sync now to read it${body.schedule ? ', or wait for its schedule' : ''}.`, 'success');
                if (kind === 'upload') {
                    mateDialog.close('knowledgeSourceDialog');
                    await load();
                    openDocuments(made.id);
                    return;
                }
            }
            mateDialog.close('knowledgeSourceDialog');
            load();
        } catch (err) {
            _sourceError(err.message);
        } finally {
            busy = false;
            button.disabled = false;
        }
    }

    function closeSource() {
        mateDialog.close('knowledgeSourceDialog');
    }

    function _sourceError(message) {
        const el = document.getElementById('knowledgeSourceError');
        el.textContent = message;
        el.hidden = !message;
    }

    async function remove(id) {
        const s = sources.get(id);
        if (!s) return;
        const confirmed = await showConfirm(`Delete ${s.name} and its ${s.documents} document(s)? Agents no longer find them. `
            + "This can't be undone.", 'Delete source', 'Delete', 'Cancel', 'danger');
        if (!confirmed) return;
        try {
            await _json(`${API}/sources/${id}`, 'DELETE');
            _notify(`Deleted ${s.name}.`, 'success');
            load();
        } catch (err) {
            _notify(`Could not delete the source: ${err.message}`, 'error');
        }
    }

    async function sync(id) {
        const s = sources.get(id);
        if (!s) return;
        try {
            await _json(`${API}/sources/${id}/sync`, 'POST');
            _notify(`Syncing ${s.name}.`, 'success');
            load();
        } catch (err) {
            _notify(`Could not sync ${s.name}: ${err.message}`, 'error');
        }
    }

    // A person's folder: share it with the project once its owner asked, or stop
    async function share(id, allow) {
        const s = sources.get(id);
        if (!s) return;
        try {
            await _json(`${API}/sources/${id}/sharing`, 'POST', { allow });
            _notify(allow ? `${s.name} is shared with the project.` : `${s.name} is ${s.owner_user_id}'s alone again.`, 'success');
            load();
        } catch (err) {
            _notify(`Could not change ${s.name}: ${err.message}`, 'error');
        }
    }

    // ── Documents ────────────────────────────────────────────

    async function openDocuments(id) {
        const s = sources.get(id);
        if (!s) return;
        openSource = s;
        document.getElementById('knowledgeDocumentsTitle').textContent = `Documents of ${s.name}`;
        document.getElementById('knowledgeUpload').hidden = s.kind !== 'upload';
        document.getElementById('knowledgeFiles').value = '';
        _uploadStatus('');
        // The last sync's error whole; the table shows its start
        const error = document.getElementById('knowledgeDocumentsError');
        error.hidden = !s.error;
        document.getElementById('knowledgeDocumentsErrorTitle').textContent =
            s.status === 'error' ? 'The last sync failed:' : 'The last sync skipped documents:';
        document.getElementById('knowledgeDocumentsErrorText').textContent = s.error || '';
        const note = document.getElementById('knowledgeDocumentsNote');
        note.textContent = s.kind === 'upload' ? ''
            : 'A document deleted here comes back at the next sync while the source still has it.';
        note.hidden = s.kind === 'upload';
        // However it closes, the table shows the counts the dialog changed
        mateDialog.open('knowledgeDocumentsDialog', { onClose: () => { openSource = null; load(); } });
        await _loadDocuments();
    }

    async function _loadDocuments() {
        if (!openSource) return;
        try {
            const data = await _json(`${API}/sources/${openSource.id}/documents`);
            documentsTable.setRows(data.documents || []);
            if ((data.total || 0) > (data.documents || []).length) {
                const note = document.getElementById('knowledgeDocumentsNote');
                note.textContent = `Showing ${data.documents.length} of ${data.total} documents.`;
                note.hidden = false;
            }
        } catch (err) {
            documentsTable.setError(err.message);
        }
    }

    function closeDocuments() {
        mateDialog.close('knowledgeDocumentsDialog');
    }

    async function uploadFiles() {
        const input = document.getElementById('knowledgeFiles');
        const files = Array.from(input.files || []);
        if (!files.length || !openSource) return;
        input.disabled = true;
        const failed = [];
        let added = 0;
        for (const [i, file] of files.entries()) {
            _uploadStatus(`Adding ${file.name} (${i + 1} of ${files.length})…`);
            const form = new FormData();
            form.append('file', file);
            try {
                await _body(await fetch(`${API}/sources/${openSource.id}/files`,
                    { method: 'POST', body: form, credentials: 'same-origin' }));
                added += 1;
            } catch (err) {
                failed.push(err.message);
            }
        }
        input.disabled = false;
        input.value = '';
        _uploadStatus([`Added ${added} of ${files.length} file${files.length === 1 ? '' : 's'}.`, ...failed].join(' '));
        _loadDocuments();
    }

    function _uploadStatus(message) {
        const el = document.getElementById('knowledgeUploadStatus');
        el.textContent = message;
        el.hidden = !message;
    }

    async function removeDocument(documentId) {
        if (!openSource) return;
        const confirmed = await showConfirm('Delete this document and its chunks?', 'Delete document', 'Delete',
                                            'Cancel', 'danger');
        if (!confirmed) return;
        try {
            await _json(`${API}/sources/${openSource.id}/documents/${documentId}`, 'DELETE');
            _loadDocuments();
        } catch (err) {
            _notify(`Could not delete the document: ${err.message}`, 'error');
        }
    }

    // ── Try ──────────────────────────────────────────────────

    async function tryQuery() {
        const query = document.getElementById('knowledgeQuery').value.trim();
        const list = document.getElementById('knowledgeTryResults');
        if (!query || !_project()) return;
        const k = parseInt(document.getElementById('knowledgeResults').value, 10) || 5;
        const button = document.getElementById('knowledgeTryButton');
        button.disabled = true;
        _tryStatus('Searching…');
        try {
            const data = await _json(`${API}/search`, 'POST', { project_id: parseInt(_project(), 10), query, k });
            const results = data.results || [];
            list.innerHTML = results.map(_result).join('');
            _tryStatus(results.length
                ? `${results.length} result${results.length === 1 ? '' : 's'}, best first.`
                : 'Nothing found. Try other words, or check that the sources have documents.');
        } catch (err) {
            list.innerHTML = '';
            _tryStatus(`The search failed: ${err.message}`);
        } finally {
            button.disabled = false;
        }
    }

    function _result(r) {
        const title = r.title || 'Untitled';
        const heading = r.url
            ? `<a href="${esc(r.url)}" class="m-link" target="_blank" rel="noopener noreferrer">${esc(title)}</a>` : esc(title);
        const how = (r.found_by || []).map((w) => (w === 'vector' ? 'by meaning' : 'by keyword')).join(' and ');
        return `<li><div class="m-list-main"><span class="m-list-title">${heading}</span>`
            + `<span class="m-hint">${esc(r.source || '')} · found ${esc(how)} · score ${esc(r.score)}</span>`
            + `<span class="m-muted">${esc(_excerpt(r.content))}</span></div></li>`;
    }

    function _excerpt(text) {
        const t = String(text || '');
        return t.length > EXCERPT_CHARS ? `${t.slice(0, EXCERPT_CHARS)}…` : t;
    }

    function _tryStatus(message) {
        const el = document.getElementById('knowledgeTryStatus');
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
        return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
    }

    function _notify(message, type) {
        if (typeof showNotification === 'function') showNotification(message, type);
    }

    document.addEventListener('DOMContentLoaded', init);

    return { changeProject, openNew, openEdit, closeSource, showKind, saveSource, remove, sync, openDocuments,
             closeDocuments, uploadFiles, removeDocument, tryQuery, share };
})();

window.KnowledgePage = KnowledgePage;
