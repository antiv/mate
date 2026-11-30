/* eslint-disable */
/**
 * Agent Config Version History – modal, diff viewer, rollback, tagging.
 * Relies on Monaco Editor (already loaded by the agents page).
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('_vhRunEvals', '_vhSelectVersion', '_vhTagVersion',
                  'hideVersionHistoryModal', 'rollbackToVersion',
                  'showVersionHistoryForForm');

(function () {
    'use strict';

    let _agentConfigId = null;
    let _agentName = '';
    let _versions = [];
    let _selectedVersionId = null;
    let _openVersionId = null;
    let _diffEditor = null;

    // ── Public API (attached to window) ──────────────────────────────────

    // The agent form's History button: the version history of the agent it is editing
    window.showVersionHistoryForForm = function (idPrefix) {
        window.showVersionHistoryModal(document.getElementById(idPrefix + 'Id').value,
                                       document.getElementById(idPrefix + 'Name').value);
    };

    // versionId, when given, is selected once the list loads (Trace Replay opens
    // the version an agent ran on)
    window.showVersionHistoryModal = function (configId, agentName, versionId) {
        document.getElementById('vhAgentName').textContent = '— ' + agentName;
        window.loadVersionHistory(configId, agentName, versionId);
        mateDialog.open('versionHistoryModal', { onClose: _disposeDiffEditor });
    };

    // Fills the panes (dashboard/partials/version_history_panes.html) wherever they
    // are: in the dialog above, or in the agent page's Versions tab
    window.loadVersionHistory = function (configId, agentName, versionId) {
        _agentConfigId = configId;
        _agentName = agentName;
        _selectedVersionId = null;
        _openVersionId = versionId || null;
        document.getElementById('vhVersionList').innerHTML = '<p class="m-hint vh-state"><i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Loading…</p>';
        document.getElementById('vhDiffTitle').textContent = 'Select a version to view changes';
        document.getElementById('vhDiffActions').hidden = true;
        _clearDiff();
        _fetchVersions();
    };

    window.hideVersionHistoryModal = function () {
        mateDialog.close('versionHistoryModal');
    };

    function _disposeDiffEditor() {
        if (_diffEditor) {
            _diffEditor.dispose();
            _diffEditor = null;
        }
    }

    window.rollbackToVersion = async function () {
        if (!_selectedVersionId || !_agentConfigId) return;
        const ver = _versions.find(v => v.id === _selectedVersionId);
        const label = ver ? `v${ver.version_number}` : `#${_selectedVersionId}`;
        const confirmed = await showConfirmDialog(
            `Rollback agent "${_agentName}" to version ${label}?\n\nThis will overwrite the current configuration and create a new rollback version.`,
            'Confirm Rollback',
            'Rollback',
            'Cancel',
            'warning'
        );
        if (!confirmed) return;

        try {
            const resp = await fetch(`/dashboard/api/agents/${_agentConfigId}/rollback/${_selectedVersionId}`, {
                method: 'POST',
                credentials: 'same-origin',
            });
            const data = await resp.json();
            if (data.success) {
                showNotification(`Rolled back to version ${label}`, 'success');
                _fetchVersions();
                // Refresh the edit form behind the modal with the new config
                if (data.config) {
                    _refreshEditForm(data.config);
                }
                // Trigger agent reinitialize
                fetch(`/dashboard/api/agents/${_agentName}/reinitialize`, { method: 'POST', credentials: 'same-origin' }).catch(() => {});
            } else {
                showNotification(data.message || 'Rollback failed', 'error');
            }
        } catch (err) {
            showNotification('Rollback error: ' + err.message, 'error');
        }
    };

    // ── Internal helpers ─────────────────────────────────────────────────

    async function _fetchVersions() {
        try {
            const resp = await fetch(`/dashboard/api/agents/${_agentConfigId}/versions`, { credentials: 'same-origin' });
            const data = await resp.json();
            _versions = data.versions || [];
            document.getElementById('vhVersionCount').textContent = _versions.length;
            _renderVersionList();
            if (_openVersionId && _versions.some(v => v.id === _openVersionId)) {
                window._vhSelectVersion(_openVersionId);
            }
            _openVersionId = null;
        } catch (err) {
            document.getElementById('vhVersionList').innerHTML =
                '<p class="m-error vh-state">Failed to load versions</p>';
        }
    }

    function _changeTypeIcon(type) {
        switch (type) {
            case 'create':   return '<i class="fas fa-plus-circle m-tone-success" title="Created"></i> ';
            case 'update':   return '<i class="fas fa-pen m-tone-accent" title="Updated"></i> ';
            case 'rollback': return '<i class="fas fa-undo m-tone-warning" title="Rollback"></i> ';
            default:         return '<i class="fas fa-circle m-muted" aria-hidden="true"></i> ';
        }
    }

    function _renderVersionList() {
        const list = document.getElementById('vhVersionList');
        if (_versions.length === 0) {
            list.innerHTML = '<p class="m-hint vh-state">No versions yet</p>';
            return;
        }
        const html = _versions.map(v => {
            const isSelected = v.id === _selectedVersionId;
            const date = v.created_at ? new Date(v.created_at) : null;
            const timeStr = date ? date.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '';
            return `
            <div class="vh-item${isSelected ? ' is-selected' : ''}"
                 data-click="_vhSelectVersion" data-args="${mateActions.attr([v.id])}">
                <div class="vh-item-head">
                    <span class="m-mono vh-strong">${_changeTypeIcon(v.change_type)}v${v.version_number}</span>
                    <span class="m-hint">${_escHtml(timeStr)}</span>
                </div>
                ${v.tag ? `<span class="m-badge m-badge-warning">${_escHtml(v.tag)}</span>` : ''}
                ${v.changed_by ? `<div class="m-hint"><i class="fas fa-user" aria-hidden="true"></i> ${_escHtml(v.changed_by)}</div>` : ''}
                <button type="button" data-click="_vhTagVersion" data-args="${mateActions.attr([v.id, v.tag || ''])}" data-stop class="m-btn m-btn-ghost m-btn-icon vh-tag" title="Tag this version" aria-label="Tag this version">
                    <i class="fas fa-tag" aria-hidden="true"></i>
                </button>
            </div>`;
        }).join('');
        list.innerHTML = html;
    }

    window._vhSelectVersion = function (versionId) {
        _selectedVersionId = versionId;
        _renderVersionList();
        _showDiff(versionId);
    };

    window._vhTagVersion = async function (versionId, currentTag) {
        const newTag = prompt('Enter a tag (e.g. "v1-production") or leave empty to clear:', currentTag || '');
        if (newTag === null) return;
        try {
            const resp = await fetch(`/dashboard/api/agents/versions/${versionId}/tag`, {
                method: 'PUT',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ tag: newTag }),
            });
            const data = await resp.json();
            if (data.success) {
                showNotification(newTag ? `Tagged as "${newTag}"` : 'Tag removed');
                _fetchVersions();
            } else {
                showNotification(data.message || 'Failed to tag', 'error');
            }
        } catch (err) {
            showNotification('Error tagging version', 'error');
        }
    };

    window._vhRunEvals = async function () {
        if (!_selectedVersionId) return;
        const btn = document.getElementById('vhRunEvalsBtn');
        const resultEl = document.getElementById('vhEvalsResult');
        if (!btn || !resultEl) return;

        btn.disabled = true;
        btn.innerHTML = '<i class="fas fa-spinner fa-spin" aria-hidden="true"></i>Running…';
        resultEl.hidden = true;

        try {
            const resp = await fetch(`/dashboard/api/evals/version/${_selectedVersionId}/run`, {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ results: [] }),
            });
            const data = await resp.json();

            if (!data.results && !data.passed && !data.failed) {
                resultEl.innerHTML = '<span class="m-hint">No active test cases for this agent. Add test cases on the <a href="/dashboard/evals" class="m-link">Evals page</a>.</span>';
                resultEl.hidden = false;
                return;
            }

            if (data.detail || data.error) {
                showNotification(data.detail || data.error, 'error');
                return;
            }

            const avg = data.avg_score !== null && data.avg_score !== undefined ? (data.avg_score * 100).toFixed(1) + '%' : '—';
            const passRate = data.pass_rate !== null && data.pass_rate !== undefined ? (data.pass_rate * 100).toFixed(0) + '%' : '—';
            const regressionHtml = data.regression_alert
                ? '<span class="m-tone-danger vh-strong"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i> Regression detected</span>'
                : '';

            resultEl.innerHTML = `
                <div class="m-row">
                    <span class="m-muted">Evals:</span>
                    <span class="m-tone-success vh-strong">${data.passed || 0} passed</span>
                    <span class="m-tone-danger">${data.failed || 0} failed</span>
                    <span class="m-muted">avg <strong>${_escHtml(avg)}</strong></span>
                    <span class="m-muted">pass rate <strong>${_escHtml(passRate)}</strong></span>
                    ${(data.models || []).length ? `<span class="m-muted">on <span class="m-mono">${_escHtml(data.models.join('; '))}</span></span>` : ''}
                    ${regressionHtml}
                </div>`;
            resultEl.hidden = false;
            showNotification('Evals complete', 'success');
        } catch (err) {
            showNotification('Eval run error: ' + err.message, 'error');
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<i class="fas fa-flask" aria-hidden="true"></i>Run Evals';
        }
    };

    function _showDiff(versionId) {
        const ver = _versions.find(v => v.id === versionId);
        if (!ver) return;
        const idx = _versions.indexOf(ver);
        // Previous version (versions array is newest-first, so previous = idx+1)
        const prevVer = idx < _versions.length - 1 ? _versions[idx + 1] : null;

        const leftLabel = prevVer ? `v${prevVer.version_number}` : '(empty)';
        const rightLabel = `v${ver.version_number}`;
        document.getElementById('vhDiffTitle').textContent = `${leftLabel}  →  ${rightLabel}`;
        document.getElementById('vhDiffActions').hidden = false;

        const leftJson = prevVer ? JSON.stringify(prevVer.config_snapshot, null, 2) : '{}';
        const rightJson = JSON.stringify(ver.config_snapshot, null, 2);

        _renderMonacoDiff(leftJson, rightJson, leftLabel, rightLabel);
    }

    function _renderMonacoDiff(leftText, rightText, leftLabel, rightLabel) {
        const container = document.getElementById('vhDiffContainer');
        container.innerHTML = '';

        if (_diffEditor) {
            _diffEditor.dispose();
            _diffEditor = null;
        }

        // Monaco may already be loaded globally via require
        if (typeof monaco !== 'undefined') {
            _createDiffEditor(container, leftText, rightText);
            return;
        }
        // Fall back to require
        if (typeof require !== 'undefined' && typeof require.config === 'function') {
            require.config({ paths: { vs: 'https://cdn.jsdelivr.net/npm/monaco-editor@0.44.0/min/vs' } });
            require(['vs/editor/editor.main'], function () {
                _createDiffEditor(container, leftText, rightText);
            });
        } else {
            // Plain text fallback
            container.innerHTML = `<pre class="m-pre vh-plain">${_escHtml(rightText)}</pre>`;
        }
    }

    function _createDiffEditor(container, leftText, rightText) {
        const isDark = document.documentElement.classList.contains('dark') ||
                       document.body.classList.contains('dark');
        _diffEditor = monaco.editor.createDiffEditor(container, {
            readOnly: true,
            renderSideBySide: true,
            theme: isDark ? 'vs-dark' : 'vs',
            automaticLayout: true,
            minimap: { enabled: false },
            scrollBeyondLastLine: false,
            fontSize: 12,
        });
        _diffEditor.setModel({
            original: monaco.editor.createModel(leftText, 'json'),
            modified: monaco.editor.createModel(rightText, 'json'),
        });
    }

    function _clearDiff() {
        const container = document.getElementById('vhDiffContainer');
        if (container) container.innerHTML = '<p class="m-hint vh-state"><i class="fas fa-code-branch" aria-hidden="true"></i> Select a version to compare</p>';
        if (_diffEditor) {
            _diffEditor.dispose();
            _diffEditor = null;
        }
    }

    function _refreshEditForm(freshConfig) {
        // Update in-memory configs array so the rest of the page stays consistent
        if (typeof configs !== 'undefined' && Array.isArray(configs)) {
            const idx = configs.findIndex(c => c.id == freshConfig.id);
            if (idx !== -1) {
                configs[idx] = freshConfig;
            }
        }
        // Re-render the agents table with updated data
        if (typeof filterAgents === 'function') {
            filterAgents();
        }
        // The agent page reloads on the rolled-back version, which may have another name
        if (window.mateAgentPage) {
            window.mateAgentPage.reloadAs(freshConfig.name);
        }
    }

    function _escHtml(s) {
        const d = document.createElement('div');
        d.textContent = s || '';
        return d.innerHTML;
    }
})();
