/**
 * Evals page — MATE Dashboard: the agents' test suites, their test cases and score
 * history, the answers users rated down, and "Suggest a fix" for a failing case.
 * The Playground tab is static/js/evals-playground.js. The page's markup calls the
 * functions below through data-click (csp-actions.js); a test case's input can be a
 * user's question, so every value is escaped where it is drawn.
 */

// Handlers this page's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('addOnlineToEvals', 'addRatedToEvals', 'applyImprove', 'checkImprove', 'closeAddModal', 'closeImprove',
                  'closeRunModal', 'closeRunSuiteModal', 'deleteTestCase', 'editTestCase',
                  'improveEdited', 'loadOnlineSettings', 'loadRatedDown', 'openImprove', 'openRunModal',
                  'resuggestImprove', 'runSuite', 'addMemoryCases', 'saveOnlineSettings', 'saveTestCase', 'selectAgent', 'showAddModal',
                  'submitRunEval', 'submitRunSuite');

let _selectedAgent = null;
let _scoreChart = null;
let _testCases = [];

// ── Helpers ──────────────────────────────────────────────────────────────────

function scoreBadge(score) {
    if (score === null || score === undefined) return '<span class="m-muted">—</span>';
    const pct = (score * 100).toFixed(0);
    const tone = score >= 0.8 ? 'm-badge-success' : score >= 0.5 ? 'm-badge-warning' : 'm-badge-danger';
    return `<span class="m-badge ${tone}">${pct}%</span>`;
}

function methodBadge(method) {
    const tones = { exact_match: 'm-badge-accent', semantic: 'm-badge-violet', llm_judge: 'm-badge-warning',
                    keeps_only_stated: 'm-badge-success' };
    return `<span class="m-badge ${tones[method] || ''}">${escHtml(method)}</span>`;
}

function truncate(str, n) {
    if (!str) return '—';
    return str.length > n ? str.slice(0, n) + '…' : str;
}

// ── Suites table ─────────────────────────────────────────────────────────────

async function loadSuites() {
    try {
        const data = await apiCall('/dashboard/api/evals');
        const suites = data.suites || [];
        const tbody = document.getElementById('suitesTableBody');
        if (!suites.length) {
            tbody.innerHTML = '<tr class="m-table-empty"><td colspan="4">No test suites yet. Add test cases to get started.</td></tr>';
            return;
        }
        tbody.innerHTML = suites.map(s => `
            <tr data-click="selectAgent" data-args="${mateActions.attr([s.agent_name || ''])}"${_selectedAgent === s.agent_name ? ' class="is-selected" aria-current="true"' : ''}>
                <td class="m-cell-strong">${escHtml(s.agent_name)}</td>
                <td class="is-center">${escHtml(s.test_case_count)}</td>
                <td class="is-center">${scoreBadge(s.avg_score)}</td>
                <td>${s.last_run ? escHtml(new Date(s.last_run).toLocaleDateString()) : '—'}</td>
            </tr>
        `).join('');
    } catch (e) {
        console.error('loadSuites error', e);
    }
}

// ── Agent selection ───────────────────────────────────────────────────────────

async function selectAgent(agentName) {
    _selectedAgent = agentName;
    document.getElementById('tcAgentLabel').textContent = `— ${agentName}`;
    document.getElementById('chartAgentLabel').textContent = `— ${agentName}`;
    document.getElementById('runSuiteBtn').hidden = false;
    document.getElementById('memoryCasesBtn').hidden = false;
    await Promise.all([loadTestCases(agentName), loadHistory(agentName)]);
    // Re-render suites to highlight selected row
    loadSuites();
}

// ── Test cases table ──────────────────────────────────────────────────────────

async function loadTestCases(agentName) {
    try {
        const data = await apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(agentName)}`);
        _testCases = data.test_cases || [];
        renderTestCases();
    } catch (e) {
        console.error('loadTestCases error', e);
    }
}

// The model that answered a stored result, and its group: an agent on a group
// changes model without a new version, so the score alone doesn't say which.
function answeredBy(result) {
    if (!result.model_name && !result.model_group) return '';
    const group = result.model_group ? `group/${result.model_group}` : '';
    // The model's own name, without its provider path; the whole of it on hover
    const short = (result.model_name || '').split(', ').map(m => m.split('/').pop()).join(', ');
    const text = short || group;
    const title = result.model_name && group ? `${result.model_name} (${group})` : (result.model_name || group);
    return `<span class="m-cell-sub m-mono" title="${escAttr(title)}">${escHtml(text)}</span>`;
}

function renderTestCases() {
    const tbody = document.getElementById('tcTableBody');
    if (!_testCases.length) {
        tbody.innerHTML = '<tr class="m-table-empty"><td colspan="5">No test cases for this agent yet.</td></tr>';
        return;
    }
    tbody.innerHTML = _testCases.map(tc => {
        const lr = tc.latest_result;
        return `
            <tr>
                <td title="${escAttr(tc.input)}">${escHtml(truncate(tc.input, 50))}</td>
                <td title="${escAttr(tc.expected_output)}">${escHtml(truncate(tc.expected_output, 50))}</td>
                <td class="is-center">${methodBadge(tc.eval_method)}</td>
                <td class="is-center">${lr ? scoreBadge(lr.score) + answeredBy(lr) : '<span class="m-muted">—</span>'}</td>
                <td class="is-center"><span class="m-cell-actions">
                    <button type="button" data-click="editTestCase" data-args="${mateActions.attr([tc.id])}" class="m-btn m-btn-ghost m-btn-icon" title="Edit" aria-label="Edit"><i class="fas fa-edit" aria-hidden="true"></i></button>
                    <button type="button" data-click="openRunModal" data-args="${mateActions.attr([tc.id])}" class="m-btn m-btn-ghost m-btn-icon" title="Run" aria-label="Run"><i class="fas fa-play" aria-hidden="true"></i></button>
                    <button type="button" data-click="openImprove" data-args="${mateActions.attr([{test_case_id: tc.id}])}" class="m-btn m-btn-ghost m-btn-icon" title="Suggest a fix" aria-label="Suggest a fix"><i class="fas fa-wand-magic-sparkles" aria-hidden="true"></i></button>
                    <button type="button" data-click="deleteTestCase" data-args="${mateActions.attr([tc.id])}" class="m-btn m-btn-ghost m-btn-icon m-btn-danger" title="Delete" aria-label="Delete"><i class="fas fa-trash" aria-hidden="true"></i></button>
                </span></td>
            </tr>
        `;
    }).join('');
}

// ── Score history chart ───────────────────────────────────────────────────────

async function loadHistory(agentName) {
    try {
        const data = await apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(agentName)}/history`);
        const history = data.history || [];
        renderChart(history);
    } catch (e) {
        console.error('loadHistory error', e);
    }
}

function renderChart(history) {
    const container = document.getElementById('chartContainer');
    const placeholder = document.getElementById('chartPlaceholder');

    if (!history.length) {
        container.hidden = true;
        placeholder.hidden = false;
        placeholder.textContent = 'No eval results yet for this agent.';
        return;
    }

    container.hidden = false;
    placeholder.hidden = true;

    const colors = typeof getChartColors === 'function' ? getChartColors() : { primary: '#3b82f6', text: '#6b7280' };
    const labels = history.map(h => `v${h.version_number}`);
    const scores = history.map(h => h.avg_score);
    const passRates = history.map(h => h.pass_rate);

    if (_scoreChart) {
        _scoreChart.destroy();
        _scoreChart = null;
    }

    const ctx = document.getElementById('scoreHistoryChart').getContext('2d');
    _scoreChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels,
            datasets: [
                {
                    label: 'Avg Score',
                    data: scores,
                    borderColor: colors.primary || '#3b82f6',
                    backgroundColor: (colors.primary || '#3b82f6') + '33',
                    tension: 0.3,
                    fill: true,
                    pointRadius: 4,
                },
                {
                    label: 'Pass Rate',
                    data: passRates,
                    borderColor: colors.secondary || '#10b981',
                    backgroundColor: (colors.secondary || '#10b981') + '33',
                    tension: 0.3,
                    fill: false,
                    pointRadius: 4,
                    borderDash: [4, 4],
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                y: {
                    min: 0,
                    max: 1.0,
                    ticks: {
                        color: colors.text || '#6b7280',
                        callback: v => (v * 100).toFixed(0) + '%',
                    },
                    grid: { color: colors.grid || '#e5e7eb' },
                },
                x: {
                    ticks: { color: colors.text || '#6b7280' },
                    grid: { color: colors.grid || '#e5e7eb' },
                },
            },
            plugins: {
                legend: { labels: { color: colors.text || '#6b7280', font: { size: 11 } } },
                tooltip: {
                    callbacks: {
                        label: ctx => `${ctx.dataset.label}: ${(ctx.parsed.y * 100).toFixed(1)}%`,
                    },
                },
            },
        },
    });
}

// ── Add / Edit modal ──────────────────────────────────────────────────────────

function resetRatedSource() {
    document.getElementById('tcModalRatedAnswerLabel').firstChild.textContent = 'Answer that was rated down ';
    document.getElementById('tcModalSourceFeedback').value = '';
    document.getElementById('tcModalRatedAnswer').textContent = '';
    document.getElementById('tcModalRatedAnswerRow').hidden = true;
}

function showAddModal() {
    resetRatedSource();
    document.getElementById('tcModalId').value = '';
    document.getElementById('modalTitle').textContent = 'Add Test Case';
    document.getElementById('tcModalAgent').value = _selectedAgent || '';
    document.getElementById('tcModalInput').value = '';
    document.getElementById('tcModalExpected').value = '';
    document.getElementById('tcModalMethod').value = 'exact_match';
    document.getElementById('tcModalThreshold').value = '0.7';
    document.getElementById('tcModalJudgeModel').value = '';
    mateDialog.open('testCaseModal', { focus: 'tcModalAgent' });
}

function editTestCase(id) {
    const tc = _testCases.find(t => t.id === id);
    if (!tc) return;
    resetRatedSource();
    document.getElementById('tcModalId').value = tc.id;
    document.getElementById('modalTitle').textContent = 'Edit Test Case';
    document.getElementById('tcModalAgent').value = tc.agent_name;
    document.getElementById('tcModalInput').value = tc.input;
    document.getElementById('tcModalExpected').value = tc.expected_output;
    document.getElementById('tcModalMethod').value = tc.eval_method;
    document.getElementById('tcModalThreshold').value = tc.threshold;
    document.getElementById('tcModalJudgeModel').value = tc.judge_model || '';
    mateDialog.open('testCaseModal', { focus: 'tcModalInput' });
}

function closeAddModal() {
    mateDialog.close('testCaseModal');
}

async function saveTestCase() {
    const id = document.getElementById('tcModalId').value;
    const payload = {
        agent_name:       document.getElementById('tcModalAgent').value.trim(),
        input:            document.getElementById('tcModalInput').value.trim(),
        expected_output:  document.getElementById('tcModalExpected').value.trim(),
        eval_method:      document.getElementById('tcModalMethod').value,
        threshold:        parseFloat(document.getElementById('tcModalThreshold').value) || 0.7,
        judge_model:      document.getElementById('tcModalJudgeModel').value.trim() || null,
    };
    const sourceFeedback = parseInt(document.getElementById('tcModalSourceFeedback').value, 10);
    if (!id && sourceFeedback) payload.source_feedback_id = sourceFeedback;
    if (!payload.agent_name || !payload.input || !payload.expected_output) {
        showNotification('Agent name, input, and expected output are required', 'error');
        return;
    }
    try {
        let data;
        if (id) {
            data = await apiCall(`/dashboard/api/evals/${id}`, 'PUT', payload);
        } else {
            data = await apiCall('/dashboard/api/evals', 'POST', payload);
        }
        if (data.error || data.detail) { showNotification(data.error || data.detail, 'error'); return; }
        showNotification(id ? 'Test case updated' : 'Test case created', 'success');
        closeAddModal();
        loadSuites();
        if (payload.source_feedback_id) loadRatedDown();
        if (_selectedAgent === payload.agent_name) loadTestCases(_selectedAgent);
    } catch (e) {
        showNotification('Save failed: ' + e.message, 'error');
    }
}

// The built-in cases of what an agent keeps about a person (shared/utils/memory_eval.py)
async function addMemoryCases() {
    if (!_selectedAgent) return;
    try {
        const data = await apiCall('/dashboard/api/evals/memory-cases', 'POST', { agent_name: _selectedAgent });
        if (data.error || data.detail) { showNotification(data.error || data.detail, 'error'); return; }
        showNotification(data.added ? `Added ${data.added} memory case${data.added === 1 ? '' : 's'}` : 'The suite has them already', 'success');
        loadSuites();
        loadTestCases(_selectedAgent);
    } catch (e) {
        showNotification('Adding failed: ' + e.message, 'error');
    }
}

// ── Delete ────────────────────────────────────────────────────────────────────

async function deleteTestCase(id) {
    if (!await showConfirm('Delete this test case?', 'Delete test case', 'Delete', 'Cancel', 'danger')) return;
    try {
        const data = await apiCall(`/dashboard/api/evals/${id}`, 'DELETE');
        if (data.error) { showNotification(data.error, 'error'); return; }
        showNotification('Test case deleted', 'success');
        loadSuites();
        if (_selectedAgent) loadTestCases(_selectedAgent);
    } catch (e) {
        showNotification('Delete failed: ' + e.message, 'error');
    }
}

// ── Run single eval ───────────────────────────────────────────────────────────

async function openRunModal(testCaseId) {
    const tc = _testCases.find(t => t.id === testCaseId);
    document.getElementById('runTcId').value = testCaseId;
    document.getElementById('runTcAgent').value = tc ? tc.agent_name : (_selectedAgent || '');
    document.getElementById('runResultArea').hidden = true;
    document.getElementById('runSingleSubmitBtn').disabled = false;
    document.getElementById('runSingleSubmitBtn').innerHTML = '<i class="fas fa-play"></i>Run';

    const sel = document.getElementById('runVersionSelect');
    sel.innerHTML = '<option value="">Loading versions…</option>';
    mateDialog.open('runSingleModal', { focus: 'runVersionSelect' });

    const agentName = tc ? tc.agent_name : (_selectedAgent || '');
    if (agentName) {
        try {
            const data = await apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(agentName)}/versions-list`);
            const versions = data.versions || [];
            sel.innerHTML = versions.length
                ? versions.map(v => `<option value="${v.id}">v${v.version_number}${v.tag ? ' — ' + escHtml(v.tag) : ''} (${new Date(v.created_at).toLocaleDateString()})</option>`).join('')
                : '<option value="">No versions found</option>';
        } catch (e) {
            sel.innerHTML = '<option value="">Error loading versions</option>';
        }
    }
}

function closeRunModal() {
    mateDialog.close('runSingleModal');
}

async function submitRunEval() {
    const tcId = document.getElementById('runTcId').value;
    const versionId = parseInt(document.getElementById('runVersionSelect').value, 10);
    if (!versionId) { showNotification('Select a version', 'error'); return; }

    const btn = document.getElementById('runSingleSubmitBtn');
    btn.disabled = true;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Running…';

    try {
        const data = await apiCall(`/dashboard/api/evals/${tcId}/run`, 'POST', { version_id: versionId });
        if (data.detail || data.error) { showNotification(data.detail || data.error, 'error'); return; }
        const r = data.result;
        const resultArea = document.getElementById('runResultArea');
        const passLabel = r.passed ? '<span class="m-badge m-badge-success">PASS</span>' : '<span class="m-badge m-badge-danger">FAIL</span>';
        const score = r.score !== null ? (r.score * 100).toFixed(1) + '%' : '—';
        resultArea.innerHTML = `<div class="m-stack">
            <p>${passLabel} Score: <strong>${score}</strong>${r.model_name ? ` on <span class="m-mono">${escHtml(r.model_name)}</span>` : ''}</p>
            ${r.actual_output ? `<p class="m-hint">Agent said: <em>${escHtml(r.actual_output.slice(0, 200))}${r.actual_output.length > 200 ? '…' : ''}</em></p>` : ''}
            ${r.details ? `<p class="m-muted">${escHtml(r.details)}</p>` : ''}</div>`;
        resultArea.hidden = false;
        if (_selectedAgent) { loadTestCases(_selectedAgent); loadHistory(_selectedAgent); }
    } catch (e) {
        showNotification('Run failed: ' + e.message, 'error');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fas fa-play"></i>Run';
    }
}

// ── Run Suite ─────────────────────────────────────────────────────────────────

async function runSuite() {
    if (!_selectedAgent) return;
    document.getElementById('rsSuiteAgent').textContent = _selectedAgent;
    document.getElementById('rsSuiteResultBar').hidden = true;
    document.getElementById('rsSuiteSubmitBtn').disabled = false;
    document.getElementById('rsSuiteSubmitBtn').innerHTML = '<i class="fas fa-play"></i>Run All';
    mateDialog.open('runSuiteModal', { focus: 'rsSuiteVersion' });

    const [versionsData, casesData] = await Promise.all([
        apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(_selectedAgent)}/versions-list`),
        apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(_selectedAgent)}`),
    ]);

    const versions = versionsData.versions || [];
    const versionSel = document.getElementById('rsSuiteVersion');
    versionSel.innerHTML = versions.length
        ? versions.map(v => `<option value="${v.id}">v${v.version_number}${v.tag ? ' — ' + escHtml(v.tag) : ''} (${new Date(v.created_at).toLocaleDateString()})</option>`).join('')
        : '<option value="">No versions found</option>';

    const cases = casesData.test_cases || [];
    document.getElementById('rsCasesContainer').innerHTML = cases.length
        ? `<span>${cases.length} test case${cases.length !== 1 ? 's' : ''} will be run against the selected version.</span>`
        : 'No active test cases for this agent.';
}

function closeRunSuiteModal() {
    mateDialog.close('runSuiteModal');
}

function escHtml(str) {
    return MateTable.esc(str);
}

async function submitRunSuite() {
    const versionId = parseInt(document.getElementById('rsSuiteVersion').value, 10);
    if (!versionId) { showNotification('Select a version', 'error'); return; }

    const btn = document.getElementById('rsSuiteSubmitBtn');
    btn.disabled = true;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Running…';

    try {
        // Pass empty results — backend will invoke the agent automatically for each test case
        const data = await apiCall(`/dashboard/api/evals/version/${versionId}/run`, 'POST', { results: [] });
        if (data.detail || data.error) { showNotification(data.detail || data.error, 'error'); return; }

        const avg = data.avg_score !== null && data.avg_score !== undefined ? (data.avg_score * 100).toFixed(1) + '%' : '—';
        const passRate = data.pass_rate !== null && data.pass_rate !== undefined ? (data.pass_rate * 100).toFixed(0) + '%' : '—';
        const regression = data.regression_alert ? ' <span class="m-badge m-badge-danger"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i>Regression detected</span>' : '';
        const bar = document.getElementById('rsSuiteResultBar');
        const models = (data.models || []).length ? ` on <span class="m-mono">${escHtml(data.models.join('; '))}</span>` : '';
        bar.innerHTML = `<p>Done: <span class="m-tone-success">${escHtml(data.passed || 0)} passed</span> · <span class="m-tone-danger">${escHtml(data.failed || 0)} failed</span> · avg <strong>${avg}</strong> · pass rate <strong>${passRate}</strong>${models}${regression}</p>`;
        bar.hidden = false;

        showNotification('Suite complete', 'success');
        if (_selectedAgent) { loadTestCases(_selectedAgent); loadHistory(_selectedAgent); loadSuites(); }
    } catch (e) {
        showNotification('Suite run failed: ' + e.message, 'error');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fas fa-play"></i>Run All';
    }
}

// ── Rated-down responses ──────────────────────────────────────────────────────

let _ratedDown = [];

async function loadRatedDown() {
    const filter = document.getElementById('rdAgentFilter');
    const agent = filter.value;
    const tbody = document.getElementById('rdTableBody');
    try {
        const data = await apiCall(`/dashboard/api/evals/feedback?agent_name=${encodeURIComponent(agent)}`);
        if (data.detail) {
            tbody.innerHTML = `<tr class="m-table-empty"><td colspan="6">${escHtml(data.detail)}</td></tr>`;
            return;
        }
        const agents = data.agents || [];
        filter.innerHTML = '<option value="">All agents</option>' +
            agents.map(a => `<option value="${escHtml(a)}">${escHtml(a)}</option>`).join('');
        filter.value = agents.includes(agent) ? agent : '';
        _ratedDown = data.responses || [];
        renderRatedDown();
    } catch (e) {
        console.error('loadRatedDown error', e);
    }
}

function renderRatedDown() {
    const tbody = document.getElementById('rdTableBody');
    if (!_ratedDown.length) {
        tbody.innerHTML = '<tr class="m-table-empty"><td colspan="6">No thumbs-down ratings yet.</td></tr>';
        return;
    }
    const unavailable = '<span class="m-muted"><em>session no longer available</em></span>';
    tbody.innerHTML = _ratedDown.map((r, i) => {
        // From a standalone build: its session is not on this server, so the text is what the build sent
        const reported = r.reported ? '<span class="m-cell-sub" title="This server cannot read the build\'s session"><em>sent by a standalone build</em></span>' : '';
        const question = (r.question ? escHtml(truncate(r.question, 80)) : (r.session_available ? '—' : unavailable)) + reported;
        const answer = r.answer ? escHtml(truncate(r.answer, 80)) : (r.session_available ? '—' : unavailable);
        let action;
        if (r.test_case_id) {
            action = `<button type="button" data-click="selectAgent" data-args="${mateActions.attr([r.agent_name || ''])}" class="m-link" title="Open the agent's suite"><i class="fas fa-check" aria-hidden="true"></i> Test case #${escHtml(r.test_case_id)}</button>`;
        } else if (r.question && r.agent_name) {
            action = `<button type="button" data-click="addRatedToEvals" data-args="[${i}]" class="m-btn m-btn-primary m-btn-sm"><i class="fas fa-plus" aria-hidden="true"></i>Add to evals</button>`;
        } else {
            action = '<span class="m-muted">—</span>';
        }
        if (r.question && r.agent_name) {
            action += ` <button type="button" data-click="openImprove" data-args="${mateActions.attr([{feedback_id: r.id}])}" class="m-btn m-btn-ghost m-btn-sm" title="Suggest a fix"><i class="fas fa-wand-magic-sparkles" aria-hidden="true"></i>Suggest a fix</button>`;
        }
        return `
            <tr>
                <td class="is-top m-cell-nowrap">${r.updated_at ? escHtml(new Date(r.updated_at).toLocaleDateString()) : '—'}</td>
                <td class="is-top m-cell-strong">${escHtml(r.agent_name || '—')}</td>
                <td class="is-top">${question}</td>
                <td class="is-top">${answer}</td>
                <td class="is-top">${r.comment ? escHtml(truncate(r.comment, 60)) : '—'}</td>
                <td class="is-top is-center">${action}</td>
            </tr>`;
    }).join('');
}

function addRatedToEvals(index) {
    const r = _ratedDown[index];
    if (!r) return;
    showAddModal();
    document.getElementById('tcModalAgent').value = r.agent_name || '';
    document.getElementById('tcModalInput').value = r.question || '';
    // A hand-written expected answer rarely matches word for word
    document.getElementById('tcModalMethod').value = 'llm_judge';
    document.getElementById('tcModalSourceFeedback').value = r.id;
    document.getElementById('tcModalRatedAnswer').textContent = r.answer || '(no answer recorded)';
    document.getElementById('tcModalRatedAnswerRow').hidden = false;
    document.getElementById('tcModalExpected').focus();
}

// ── Suggest a fix ─────────────────────────────────────────────────────────────

// {agent_name, source, current_instruction, candidates, current_blocks, checkedState}
let _improve = null;

async function openImprove(source, blockLabels) {
    const candidates = blockLabels && _improve ? _improve.candidates : null;
    _improve = null;
    document.getElementById('imAgent').textContent = '';
    document.getElementById('imLoading').hidden = false;
    document.getElementById('imLoading').innerHTML = '<i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Asking the model for a suggestion…';
    document.getElementById('imBody').hidden = true;
    document.getElementById('imCheck').hidden = true;
    document.getElementById('imCheckBtn').disabled = true;
    document.getElementById('imApplyBtn').disabled = true;
    if (document.getElementById('improveModal').hidden) mateDialog.open('improveModal');
    try {
        const body = Object.assign({}, source, blockLabels ? {block_labels: blockLabels} : {});
        const data = await apiCall('/dashboard/api/evals/improve/propose', 'POST', body);
        if (data.detail) {
            document.getElementById('imLoading').textContent = data.detail;
            return;
        }
        // A second suggestion keeps the candidate list of the first
        const all = candidates || (data.candidate_blocks || []);
        const selected = new Set((data.candidate_blocks || []).filter(b => b.selected).map(b => b.label));
        _improve = {agent_name: data.agent_name, source: source,
                    current_instruction: data.current_instruction,
                    candidates: all.map(b => ({label: b.label, value: b.value, selected: selected.has(b.label)})),
                    current_blocks: {}, checkedState: null};
        _renderImproveBlocks(data.blocks || {}, data.shared_with || []);
        document.getElementById('imAgent').textContent = '— ' + data.agent_name;
        document.getElementById('imQuestion').textContent = data.question || '';
        document.getElementById('imReported').hidden = !data.reported;
        document.getElementById('imReason').textContent = data.reason || '—';
        document.getElementById('imCurrent').value = data.current_instruction || '';
        document.getElementById('imProposed').value = data.instruction || '';
        document.getElementById('imLoading').hidden = true;
        document.getElementById('imBody').hidden = false;
        document.getElementById('imCheckBtn').disabled = false;
    } catch (e) {
        document.getElementById('imLoading').textContent = 'Suggestion failed: ' + e.message;
    }
}

function closeImprove() {
    mateDialog.close('improveModal');
}

// Candidate checkboxes and, per ticked block, its current and suggested value.
// Built with DOM nodes: labels and values are data, never markup.
function _renderImproveBlocks(suggested, sharedWith) {
    const wrap = document.getElementById('imBlocks');
    const boxes = document.getElementById('imCandidates');
    const editors = document.getElementById('imBlockEditors');
    boxes.innerHTML = '';
    editors.innerHTML = '';
    wrap.hidden = !_improve.candidates.length;
    for (const b of _improve.candidates) {
        const label = document.createElement('label');
        label.className = 'm-check';
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.checked = b.selected;
        box.dataset.label = b.label;
        const name = document.createElement('span');
        name.textContent = b.label;
        label.append(box, name);
        boxes.appendChild(label);
        if (!b.selected) continue;
        _improve.current_blocks[b.label] = b.value;
        const grid = document.createElement('div');
        grid.className = 'm-grid-2';
        const cls = 'm-input m-input-mono';
        const current = document.createElement('textarea');
        current.rows = 6;
        current.readOnly = true;
        current.className = cls;
        current.value = b.value;
        const proposed = document.createElement('textarea');
        proposed.rows = 6;
        proposed.className = cls;
        proposed.value = b.label in suggested ? suggested[b.label] : b.value;
        proposed.dataset.label = b.label;
        proposed.oninput = improveEdited;
        for (const [area, text] of [[current, 'Current: '], [proposed, 'Suggested: ']]) {
            const col = document.createElement('div');
            col.className = 'm-field';
            const head = document.createElement('span');
            head.className = 'm-label';
            head.textContent = text + b.label;
            area.setAttribute('aria-label', text + b.label);
            col.append(head, area);
            grid.appendChild(col);
        }
        editors.appendChild(grid);
    }
    const shared = document.getElementById('imShared');
    const anySelected = _improve.candidates.some(b => b.selected);
    shared.hidden = !(anySelected && sharedWith.length);
    shared.querySelector('span').textContent = 'Memory blocks are shared by the project. A change also affects '
        + sharedWith.join(', ') + ', whose suites are not checked here.';
}

function resuggestImprove() {
    if (!_improve) return;
    const labels = Array.from(document.querySelectorAll('#imCandidates input:checked')).map(b => b.dataset.label);
    openImprove(_improve.source, labels);
}

// The blocks whose suggested value differs from the current one
function _changedBlocks() {
    const out = {};
    document.querySelectorAll('#imBlockEditors textarea[data-label]').forEach(t => {
        if (t.value !== _improve.current_blocks[t.dataset.label]) out[t.dataset.label] = t.value;
    });
    return out;
}

function _improveState() {
    return JSON.stringify({instruction: document.getElementById('imProposed').value, blocks: _changedBlocks()});
}

function improveEdited() {
    // Apply only what was checked: an edit after the check needs a new one
    if (!_improve) return;
    document.getElementById('imApplyBtn').disabled = _improveState() !== _improve.checkedState;
}

function _checkCell(r) {
    if (!r) return '—';
    if (r.error) return '<span class="m-tone-danger" title="' + escAttr(r.error) + '">error</span>';
    const mark = r.passed ? '<span class="m-tone-success">pass</span>' : '<span class="m-tone-danger">fail</span>';
    return mark + ' ' + scoreBadge(r.score);
}

async function checkImprove() {
    if (!_improve) return;
    const text = document.getElementById('imProposed').value;
    const blocks = _changedBlocks();
    const state = _improveState();
    const btn = document.getElementById('imCheckBtn');
    const area = document.getElementById('imCheck');
    btn.disabled = true;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin" aria-hidden="true"></i>Running both versions…';
    area.hidden = false;
    area.textContent = 'Running the suite with the current and the suggested version. This calls the agent twice per test case.';
    try {
        const data = await apiCall('/dashboard/api/evals/improve/check', 'POST',
                                   {agent_name: _improve.agent_name, instruction: text, blocks: blocks});
        if (data.detail) { area.textContent = data.detail; return; }
        const b = data.before, a = data.after;
        const regressions = data.cases.filter(c => c.before.passed && !c.after.passed).length;
        let html = `<p><strong>Passed: ${escHtml(b.passed)}/${escHtml(b.total)} now → ${escHtml(a.passed)}/${escHtml(a.total)} with the suggestion</strong>`
                 + ` · avg ${scoreBadge(b.avg_score)} → ${scoreBadge(a.avg_score)}`
                 + (regressions ? ` <span class="m-badge m-badge-danger"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i>${regressions} case(s) that passed now fail</span>` : '')
                 + '</p>';
        html += '<div class="m-table-wrap"><table class="m-table"><thead><tr><th scope="col">Input</th><th scope="col">Now</th><th scope="col">Suggested</th></tr></thead><tbody>';
        html += data.cases.map(c => {
            const worse = c.before.passed && !c.after.passed;
            return `<tr${worse ? ' class="is-worse"' : ''}>`
                 + `<td title="${escAttr(c.input)}">${escHtml(truncate(c.input, 70))}</td>`
                 + `<td class="m-cell-nowrap">${_checkCell(c.before)}</td>`
                 + `<td class="m-cell-nowrap">${_checkCell(c.after)}</td></tr>`;
        }).join('');
        html += '</tbody></table></div>';
        area.innerHTML = html;
        _improve.checkedState = state;
        improveEdited();
    } catch (e) {
        area.textContent = 'Check failed: ' + e.message;
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fas fa-vial" aria-hidden="true"></i>Check against suite';
    }
}

async function applyImprove() {
    if (!_improve || _improveState() !== _improve.checkedState) return;
    const checked = JSON.parse(_improve.checkedState);
    const labels = Object.keys(checked.blocks);
    const what = labels.length ? 'the instruction of ' + _improve.agent_name + ' and the block(s) ' + labels.join(', ')
                               : 'the instruction of ' + _improve.agent_name;
    if (!await showConfirm('Update ' + what + '? Each change becomes a new version, so it can be rolled back.', 'Update instructions', 'Update', 'Cancel', 'warning')) return;
    const baseBlocks = {};
    labels.forEach(l => { baseBlocks[l] = _improve.current_blocks[l]; });
    try {
        const data = await apiCall('/dashboard/api/evals/improve/apply', 'POST', Object.assign({
            agent_name: _improve.agent_name,
            instruction: checked.instruction,
            base_instruction: _improve.current_instruction,
            blocks: checked.blocks,
            base_blocks: baseBlocks,
        }, _improve.source));
        if (data.detail) { showNotification(data.detail, 'error'); return; }
        showNotification(labels.length ? 'Agent and memory blocks updated; new versions created'
                                       : 'Instruction updated; new version created', 'success');
        closeImprove();
        loadSuites();
        if (_selectedAgent) { loadTestCases(_selectedAgent); loadHistory(_selectedAgent); }
    } catch (e) {
        showNotification('Apply failed: ' + e.message, 'error');
    }
}

function escAttr(str) {
    return escHtml(str);
}

// ── Online evals ─────────────────────────────────────────────────────────────

async function loadOnlineAgents() {
    try {
        const data = await apiCall('/dashboard/api/evals/playground/agents');
        const select = document.getElementById('oeAgent');
        select.innerHTML = '<option value="">Select an agent</option>' + (data.agents || [])
            .map(a => `<option value="${escHtml(a.name)}">${escHtml(a.name)}</option>`).join('');
    } catch (e) {
        console.error('loadOnlineAgents error', e);
    }
}

async function loadOnlineSettings() {
    const agent = document.getElementById('oeAgent').value;
    const form = document.getElementById('oeForm');
    document.getElementById('oeStatus').textContent = '';
    if (!agent) { form.hidden = true; return; }
    try {
        const data = await apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(agent)}/online`);
        if (data.detail) { showNotification(data.detail, 'error'); return; }
        const s = data.settings || {};
        document.getElementById('oeEnabled').checked = !!data.settings && s.enabled !== false;
        document.getElementById('oeCriteria').value = (s.criteria || []).join('\n');
        document.getElementById('oeShare').value = s.share ? +(s.share * 100).toFixed(1) : 10;
        document.getElementById('oeCap').value = s.daily_cap || 50;
        document.getElementById('oeJudge').value = s.judge_model || '';
        document.getElementById('oeJudgeHint').textContent = data.default_judge
            ? 'Without a judge model, EVAL_JUDGE_MODEL judges.'
            : 'EVAL_JUDGE_MODEL is not set: name a judge model, or no conversation is scored.';
        form.hidden = false;
        loadOnlineResults(agent);
    } catch (e) {
        console.error('loadOnlineSettings error', e);
    }
}

let _onlineLowest = [];
let _onlineChart = null;

async function loadOnlineResults(agent) {
    const box = document.getElementById('oeResults');
    try {
        const data = await apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(agent)}/online/results`);
        if (data.detail) { box.hidden = true; return; }
        const c = data.counts || {};
        document.getElementById('oeCounts').textContent =
            `${c.scored || 0} scored · ${c.skipped || 0} skipped · ${c.error || 0} failed`;
        const problem = document.getElementById('oeProblem');
        problem.hidden = !data.last_problem;
        if (data.last_problem) {
            problem.textContent = `Last ${data.last_problem.status === 'error' ? 'failure' : 'skip'}: ${data.last_problem.error || ''}`;
        }
        _drawOnlineChart(data.daily || []);
        _onlineLowest = data.lowest || [];
        _renderOnlineLowest(agent);
        box.hidden = false;
    } catch (e) {
        console.error('loadOnlineResults error', e);
    }
}

function _drawOnlineChart(daily) {
    const colors = typeof getChartColors === 'function' ? getChartColors() : { primary: '#3b82f6', text: '#6b7280' };
    if (_onlineChart) { _onlineChart.destroy(); _onlineChart = null; }
    const helpful = daily.map(d => (d.helpful + d.not_helpful) ? d.helpful / (d.helpful + d.not_helpful) : null);
    _onlineChart = new Chart(document.getElementById('oeChart').getContext('2d'), {
        type: 'line',
        data: {
            labels: daily.map(d => new Date(d.date).toLocaleDateString()),
            datasets: [
                { label: 'Avg score', data: daily.map(d => d.avg_score), spanGaps: true, tension: 0.3, pointRadius: 3,
                  borderColor: colors.primary || '#3b82f6', backgroundColor: (colors.primary || '#3b82f6') + '33', fill: true },
                { label: 'Rated helpful', data: helpful, spanGaps: true, tension: 0.3, pointRadius: 3, borderDash: [4, 4],
                  borderColor: colors.secondary || '#10b981', backgroundColor: (colors.secondary || '#10b981') + '33', fill: false },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                y: { min: 0, max: 1, ticks: { color: colors.text || '#6b7280', callback: v => (v * 100).toFixed(0) + '%' },
                     grid: { color: colors.grid || '#e5e7eb' } },
                x: { ticks: { color: colors.text || '#6b7280' }, grid: { color: colors.grid || '#e5e7eb' } },
            },
            plugins: {
                legend: { labels: { color: colors.text || '#6b7280', font: { size: 11 } } },
                tooltip: { callbacks: { label: ctx => {
                    const d = daily[ctx.dataIndex];
                    return ctx.datasetIndex === 0
                        ? `Avg score: ${(ctx.parsed.y * 100).toFixed(0)}% (${d.scored} scored)`
                        : `Rated helpful: ${(ctx.parsed.y * 100).toFixed(0)}% (${d.helpful} of ${d.helpful + d.not_helpful})`;
                } } },
            },
        },
    });
}

function _renderOnlineLowest(agent) {
    const tbody = document.getElementById('oeLowestBody');
    if (!_onlineLowest.length) {
        tbody.innerHTML = '<tr class="m-table-empty"><td colspan="6">No conversation scored yet.</td></tr>';
        return;
    }
    tbody.innerHTML = _onlineLowest.map((r, i) => {
        const failed = r.failed.length
            ? r.failed.map(f => `<div title="${escHtml(f.reasoning || '')}">${escHtml(truncate(f.criterion, 60))}</div>`).join('')
            : '<span class="m-muted">all met</span>';
        const question = r.available ? escHtml(truncate(r.question, 80)) : '<span class="m-muted"><em>session no longer available</em></span>';
        const ratings = (r.helpful || r.not_helpful)
            ? `<span class="m-tone-success">${escHtml(r.helpful)}</span> / <span class="m-tone-danger">${escHtml(r.not_helpful)}</span>`
            : '<span class="m-muted">—</span>';
        const params = new URLSearchParams({ session_id: r.session_id, app_name: agent, user_id: r.user_id || '' });
        let actions = `<a class="m-btn m-btn-ghost m-btn-sm" href="/dashboard/sessions?${params}"><i class="fas fa-comments" aria-hidden="true"></i>Open</a>`;
        if (r.available) {
            actions += ` <button type="button" data-click="addOnlineToEvals" data-args="[${i}]" class="m-btn m-btn-primary m-btn-sm"><i class="fas fa-plus" aria-hidden="true"></i>Add to evals</button>`
                + ` <button type="button" data-click="openImprove" data-args="${mateActions.attr([{online_eval_id: r.id}])}" class="m-btn m-btn-ghost m-btn-sm" title="Suggest a fix"><i class="fas fa-wand-magic-sparkles" aria-hidden="true"></i>Suggest a fix</button>`;
        }
        return `
            <tr>
                <td class="is-top m-cell-nowrap">${r.ended_at ? escHtml(new Date(r.ended_at + 'Z').toLocaleString()) : '—'}</td>
                <td class="is-top is-center" title="${escHtml(r.reasoning || '')}">${scoreBadge(r.score)}</td>
                <td class="is-top">${failed}</td>
                <td class="is-top">${question}</td>
                <td class="is-top is-center">${ratings}</td>
                <td class="is-top is-right m-cell-nowrap">${actions}</td>
            </tr>`;
    }).join('');
}

function addOnlineToEvals(index) {
    const r = _onlineLowest[index];
    if (!r) return;
    showAddModal();
    document.getElementById('tcModalAgent').value = document.getElementById('oeAgent').value;
    document.getElementById('tcModalInput').value = r.question || '';
    document.getElementById('tcModalMethod').value = 'llm_judge';
    document.getElementById('tcModalRatedAnswerLabel').firstChild.textContent = 'Answer in the scored conversation ';
    document.getElementById('tcModalRatedAnswer').textContent = r.answer || '(no answer recorded)';
    document.getElementById('tcModalRatedAnswerRow').hidden = false;
    document.getElementById('tcModalExpected').focus();
}

async function saveOnlineSettings() {
    const agent = document.getElementById('oeAgent').value;
    if (!agent) return;
    const body = {
        enabled: document.getElementById('oeEnabled').checked,
        criteria: document.getElementById('oeCriteria').value.split('\n').map(c => c.trim()).filter(Boolean),
        share: (parseFloat(document.getElementById('oeShare').value) || 0) / 100,
        daily_cap: parseInt(document.getElementById('oeCap').value, 10) || 0,
        judge_model: document.getElementById('oeJudge').value.trim() || null,
    };
    try {
        const data = await apiCall(`/dashboard/api/evals/agent/${encodeURIComponent(agent)}/online`, 'PUT', body);
        if (data.detail) { showNotification(data.detail, 'error'); return; }
        document.getElementById('oeStatus').textContent = 'Saved as a new version of the agent.';
        showNotification('Online eval settings saved', 'success');
    } catch (e) {
        showNotification('Save failed: ' + e.message, 'error');
    }
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
    loadSuites();
    loadRatedDown();
    loadOnlineAgents();
    // ?agent=<name> opens that agent's suite (the agent page's Evals tab links here)
    const linked = new URLSearchParams(window.location.search).get('agent');
    if (linked) selectAgent(linked);
});
