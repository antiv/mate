/**
 * Agent Visual Builder - React Flow implementation
 * Vanilla JS + React/ReactDOM/ReactFlow UMD bundles.
 */

/* global window, document, fetch */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('applyConfigModal', 'closeConfigModal',
                  'openFileSearchModal', 'resetToolConfig', 'toggleJsonEditor');

(function () {
    const React = window.React;
    const ReactDOM = window.ReactDOM;
    const RF = window.ReactFlow;

    if (!React || !ReactDOM || !RF) {
        console.error('[AgentVisualBuilder] React, ReactDOM, or ReactFlow not available on window.');
        return;
    }

    const {
        ReactFlow: ReactFlowComponent,
        MiniMap,
        Background,
        Controls,
        Handle,
        Position,
        MarkerType,
        addEdge,
        applyNodeChanges,
        applyEdgeChanges,
    } = RF;

    const { useState, useEffect, useCallback, useRef } = React;

    function readInitialState() {
        const state = window.visualBuilderInitialState || {};
        const configs = Array.isArray(state.configs) ? state.configs : [];
        const projects = Array.isArray(state.projects) ? state.projects : [];
        const selectedProjectId = state.selectedProjectId != null ? state.selectedProjectId : null;
        return { configs, projects, selectedProjectId };
    }

    function normalizeAgents(configs) {
        const byName = new Map();
        configs.forEach((cfg) => {
            if (!cfg || !cfg.name) {
                return;
            }
            const copy = Object.assign({}, cfg);
            if (!Array.isArray(copy.parent_agents)) {
                try {
                    if (typeof copy.parent_agents === 'string') {
                        copy.parent_agents = JSON.parse(copy.parent_agents);
                    }
                } catch (e) {
                    copy.parent_agents = [];
                }
            }
            if (!Array.isArray(copy.parent_agents)) {
                copy.parent_agents = [];
            }
            byName.set(copy.name, copy);
        });
        return byName;
    }

    /* routingDrafts: {graphAgentName: edges} not saved yet, drawn in place of planner_config.edges */
    function buildGraph(agentsByName, routingDrafts) {
        const nodes = [];
        const edges = [];

        const parentsByName = new Map();

        agentsByName.forEach((agent, name) => {
            const parents = Array.isArray(agent.parent_agents) ? agent.parent_agents : [];
            parentsByName.set(name, parents);
        });

        const depthByName = new Map();

        function computeDepth(name, stack) {
            if (depthByName.has(name)) {
                return depthByName.get(name);
            }
            const inStack = stack && stack.indexOf(name) !== -1;
            if (inStack) {
                depthByName.set(name, 0);
                return 0;
            }
            const parents = parentsByName.get(name) || [];
            if (!parents.length) {
                depthByName.set(name, 0);
                return 0;
            }
            const nextStack = (stack || []).concat(name);
            let maxParentDepth = 0;
            parents.forEach((parentName) => {
                if (!agentsByName.has(parentName)) {
                    return;
                }
                const d = computeDepth(parentName, nextStack);
                if (d > maxParentDepth) {
                    maxParentDepth = d;
                }
            });
            const depth = maxParentDepth + 1;
            depthByName.set(name, depth);
            return depth;
        }

        agentsByName.forEach((_, name) => {
            computeDepth(name, []);
        });

        const levels = new Map();
        depthByName.forEach((depth, name) => {
            if (!levels.has(depth)) {
                levels.set(depth, []);
            }
            levels.get(depth).push(name);
        });

        const NODE_X_GAP = 100;
        const NODE_Y_SPACING = 280;

        const positionByName = new Map();

        Array.from(levels.keys())
            .sort(function (a, b) {
                return a - b;
            })
            .forEach((depth) => {
                const names = levels.get(depth) || [];
                names.sort();
                /* A box grows with its name (AgentNode: 180px at least, 17px bold) */
                const widths = names.map((name) => Math.max(180, name.length * 10.5 + 60));
                const total = widths.reduce((sum, width) => sum + width, NODE_X_GAP * (names.length - 1));
                let x = 90 - total / 2;
                names.forEach((name, index) => {
                    const y = depth * NODE_Y_SPACING;
                    positionByName.set(name, { x: x, y: y });
                    x += widths[index] + NODE_X_GAP;
                });
            });

        agentsByName.forEach((agent, name) => {
            const isRoot = !agent.parent_agents || agent.parent_agents.length === 0;
            const type = (agent.type || 'llm').toLowerCase();
            const classes = [];
            classes.push(type);
            if (isRoot) {
                classes.push('root');
            }
            if (agent.disabled) {
                classes.push('disabled');
            }

            const position = positionByName.get(name) || { x: 0, y: 0 };

            nodes.push({
                id: name,
                data: {
                    label: name,
                    type: type,
                    isRoot: isRoot,
                    disabled: !!agent.disabled,
                    hardcoded: !!agent.hardcoded,
                },
                position: position,
                className: classes.join(' '),
            });
        });

        agentsByName.forEach((agent) => {
            if (agent.parent_agents && agent.parent_agents.length > 0) {
                agent.parent_agents.forEach((parentName) => {
                    if (!agentsByName.has(parentName)) {
                        return;
                    }
                    const edgeId = parentName + '__' + agent.name;
                    /* Use parent's color for the edge */
                    var parentAgent = agentsByName.get(parentName);
                    var parentType = (parentAgent && parentAgent.type || 'llm').toLowerCase();
                    var edgeColors = NODE_COLORS[parentType] || NODE_COLORS._default;
                    var edgeColor = edgeColors.border;
                    edges.push({
                        id: edgeId,
                        source: parentName,
                        target: agent.name,
                        type: 'smoothstep',
                        animated: true,
                        style: {
                            stroke: edgeColor,
                            strokeWidth: 2.5,
                        },
                        markerEnd: {
                            type: MarkerType.ArrowClosed,
                            color: edgeColor,
                            width: 22,
                            height: 22,
                        },
                    });
                });
            }
        });

        /* ── Workflow routing (graph agents with planner_config.edges) ── */
        agentsByName.forEach(function (agent, agentName) {
            if ((agent.type || '').toLowerCase() !== 'graph') return;
            var plannerCfg;
            try {
                plannerCfg = typeof agent.planner_config === 'string'
                    ? JSON.parse(agent.planner_config || '{}')
                    : (agent.planner_config || {});
            } catch (e) { plannerCfg = {}; }
            var draft = routingDrafts && routingDrafts[agentName];
            var wfEdges = draft || (Array.isArray(plannerCfg.edges) ? plannerCfg.edges : []);
            if (!wfEdges.length) return;

            var agentPos = positionByName.get(agentName) || { x: 0, y: 0 };
            var routerNames = (Array.isArray(plannerCfg.router_nodes) ? plannerCfg.router_nodes : [])
                .map(function (r) { return r && r.name; })
                .filter(Boolean);
            var joinNames = Array.isArray(plannerCfg.join_nodes) ? plannerCfg.join_nodes : [];

            /* One {from, to, route, ref} per edge, list chains and dict form (workflow-edges.js) */
            var pairs = window.MateWorkflowEdges.pairs(wfEdges);

            /* Router/join pill nodes (auto-detect join names used in edges, matching backend) */
            var specialNames = routerNames.concat(joinNames.filter(function (n) { return routerNames.indexOf(n) === -1; }));
            pairs.forEach(function (p) {
                [p.from, p.to].forEach(function (n) {
                    if (n !== 'START' && !agentsByName.has(n) && specialNames.indexOf(n) === -1
                        && String(n).toLowerCase().indexOf('join') !== -1) {
                        specialNames.push(n);
                    }
                });
            });

            var specialNodeIds = {};
            specialNames.forEach(function (name, i) {
                var nodeId = '__wf__' + agentName + '__' + name;
                specialNodeIds[name] = nodeId;
                /* Place below the node routing into it, else below the graph agent */
                var incoming = pairs.filter(function (p) { return p.to === name; })[0];
                var basePos = agentPos;
                if (incoming && incoming.from !== 'START' && agentsByName.has(incoming.from)) {
                    basePos = positionByName.get(incoming.from) || agentPos;
                }
                nodes.push({
                    id: nodeId,
                    type: 'workflow',
                    position: { x: basePos.x + 90, y: basePos.y + 150 + i * 40 },
                    data: {
                        label: name,
                        kind: routerNames.indexOf(name) !== -1 ? 'router' : 'join',
                        agentName: agentName,
                    },
                    draggable: true,
                });
            });

            function workflowNodeId(name) {
                if (name === 'START') return agentName; /* graph agent acts as entry */
                if (specialNodeIds[name]) return specialNodeIds[name];
                if (agentsByName.has(name)) return name;
                return null;
            }

            var ROUTE_COLOR = '#14b8a6';
            pairs.forEach(function (p, i) {
                var sourceId = workflowNodeId(p.from);
                var targetId = workflowNodeId(p.to);
                if (!sourceId || !targetId) return;
                var routeText = window.MateWorkflowEdges.routeLabel(p.route);
                edges.push({
                    id: '__wfedge__' + agentName + '__' + i,
                    source: sourceId,
                    target: targetId,
                    type: 'smoothstep',
                    animated: !!routeText,
                    label: routeText || undefined,
                    interactionWidth: 16,
                    /* Which edge of planner_config.edges it is: the route panel and Delete edit it */
                    data: { routing: { agent: agentName, from: p.from, to: p.to, route: p.route, ref: p.ref } },
                    labelStyle: { fill: ROUTE_COLOR, fontWeight: 700, fontSize: 10 },
                    labelBgStyle: { fill: '#042f2e', fillOpacity: 0.9 },
                    style: { stroke: ROUTE_COLOR, strokeWidth: 1.8, strokeDasharray: '6 4' },
                    markerEnd: {
                        type: MarkerType.ArrowClosed,
                        color: ROUTE_COLOR,
                        width: 18,
                        height: 18,
                    },
                });
            });
        });

        /* ── Tool & MCP child nodes (below agents, centered) ── */
        agentsByName.forEach(function (agent, agentName) {
            var agentPos = positionByName.get(agentName) || { x: 0, y: 0 };
            var ITEM_SPACING = 115;
            var TOOL_ROW_Y = agentPos.y + 130;

            var toolCfg;
            try { toolCfg = JSON.parse(agent.tool_config || '{}'); } catch (e) { toolCfg = {}; }
            var activeTools = TOOL_DEFS ? TOOL_DEFS.filter(function (t) { return !!toolCfg[t.key]; }) : [];

            activeTools.forEach(function (t, i) {
                var nodeId = '__tool__' + agentName + '__' + t.key;
                var xOffset = activeTools.length > 1 ? (i - (activeTools.length - 1) / 2) * ITEM_SPACING : 0;
                nodes.push({
                    id: nodeId,
                    type: 'tool',
                    position: { x: agentPos.x + xOffset, y: TOOL_ROW_Y },
                    data: { label: t.label, toolKey: t.key, agentName: agentName },
                    draggable: true,
                });
                edges.push({
                    id: '__tedge__' + agentName + '__' + t.key,
                    source: agentName,
                    target: nodeId,
                    type: 'straight',
                    style: { stroke: '#f59e0b', strokeWidth: 1.5, strokeDasharray: '5 3' },
                });
            });

            var mcpCfg;
            try { mcpCfg = JSON.parse(agent.mcp_servers_config || '{}'); } catch (e) { mcpCfg = {}; }
            var serverNames = Object.keys((mcpCfg && mcpCfg.mcpServers) || {});

            var mcpRowY = activeTools.length > 0 ? TOOL_ROW_Y + 46 : TOOL_ROW_Y;
            serverNames.forEach(function (serverName, i) {
                var nodeId = '__mcp__' + agentName + '__' + serverName;
                var xOffset = serverNames.length > 1 ? (i - (serverNames.length - 1) / 2) * ITEM_SPACING : 0;
                nodes.push({
                    id: nodeId,
                    type: 'mcp',
                    position: { x: agentPos.x + xOffset, y: mcpRowY },
                    data: { label: serverName, agentName: agentName },
                    draggable: true,
                });
                edges.push({
                    id: '__medge__' + agentName + '__' + serverName,
                    source: agentName,
                    target: nodeId,
                    type: 'straight',
                    style: { stroke: '#818cf8', strokeWidth: 1.5, strokeDasharray: '5 3' },
                });
            });
        });

        return { nodes, edges };
    }

    async function apiGetAgents(projectId) {
        const url = projectId
            ? '/dashboard/api/agents?project_id=' + encodeURIComponent(projectId)
            : '/dashboard/api/agents';
        const resp = await fetch(url, { method: 'GET', credentials: 'same-origin' });
        const data = await resp.json();
        const configs = Array.isArray(data.configs) ? data.configs : [];
        return configs;
    }

    function buildAgentFormData(agent) {
        const formData = new FormData();
        const projectId = agent.project_id || agent.projectId || agent.project || null;

        formData.append('name', agent.name || '');
        formData.append('type', agent.type || 'llm');
        formData.append('project_id', projectId != null ? String(projectId) : '');
        formData.append('model_name', agent.model_name || '');
                        formData.append('model_base_url', agent.model_base_url || '');
        formData.append('fallback_model', agent.fallback_model || '');
                        formData.append('model_api_key', agent.model_api_key || '');
        formData.append('description', agent.description || '');
        formData.append('instruction', agent.instruction || '');

        const parentAgents = Array.isArray(agent.parent_agents) ? agent.parent_agents : [];
        formData.append('parent_agents', JSON.stringify(parentAgents));

        const allowedRoles = agent.allowed_for_roles;
        if (allowedRoles && typeof allowedRoles === 'string') {
            formData.append('allowed_for_roles', allowedRoles);
        } else if (allowedRoles && typeof allowedRoles === 'object') {
            formData.append('allowed_for_roles', JSON.stringify(allowedRoles));
        } else {
            formData.append('allowed_for_roles', '["user","admin"]');
        }

        const jsonFields = [
            'tool_config',
            'mcp_servers_config',
            'planner_config',
            'generate_content_config',
            'input_schema',
            'output_schema',
            'include_contents',
            'guardrail_config',
        ];

        jsonFields.forEach((field) => {
            const value = agent[field];
            if (value === undefined || value === null || value === '') {
                formData.append(field, '');
            } else if (typeof value === 'string') {
                formData.append(field, value);
            } else {
                try {
                    formData.append(field, JSON.stringify(value));
                } catch (e) {
                    formData.append(field, '');
                }
            }
        });

        if (agent.max_iterations != null && agent.max_iterations !== '') {
            formData.append('max_iterations', String(agent.max_iterations));
        } else {
            formData.append('max_iterations', '');
        }

        formData.append('disabled', agent.disabled ? 'true' : 'false');
        formData.append('hardcoded', agent.hardcoded ? 'true' : 'false');
        formData.append('expose_as_model', agent.expose_as_model ? 'true' : 'false');
        formData.append('debug_mode', agent.debug_mode ? 'true' : 'false');

        return formData;
    }

    async function apiCreateAgent(agent) {
        const formData = buildAgentFormData(agent);
        const resp = await fetch('/dashboard/api/agents', {
            method: 'POST',
            credentials: 'same-origin',
            body: formData,
        });
        return resp.json();
    }

    async function apiUpdateAgent(agent) {
        if (!agent.id) {
            throw new Error('Cannot update agent without id');
        }
        const formData = buildAgentFormData(agent);
        const resp = await fetch('/dashboard/api/agents/' + encodeURIComponent(agent.id), {
            method: 'PUT',
            credentials: 'same-origin',
            body: formData,
        });
        const data = await resp.json().catch(function () { return {}; });
        // A refused save (400 for settings that don't validate, 403, 404) is an error, not "Saved"
        if (!resp.ok) throw new Error(data.detail || ('Server returned ' + resp.status));
        return data;
    }

    async function apiDeleteAgent(agentId) {
        const resp = await fetch('/dashboard/api/agents/' + encodeURIComponent(agentId), {
            method: 'DELETE',
            credentials: 'same-origin',
        });
        return resp.json();
    }

    async function apiExportAgents(projectId) {
        const url = projectId
            ? '/dashboard/api/agents/export?project_id=' + encodeURIComponent(projectId)
            : '/dashboard/api/agents/export';
        const resp = await fetch(url, { method: 'GET', credentials: 'same-origin' });
        return resp.json();
    }

    async function apiImportAgents(jsonData, overwrite) {
        const body = Object.assign({ overwrite: !!overwrite }, jsonData);
        const resp = await fetch('/dashboard/api/agents/import', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(body),
        });
        return resp.json();
    }

    function downloadJson(filename, data) {
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        window.URL.revokeObjectURL(url);
    }

    /* ── Color palette per agent type ── */
    var NODE_COLORS = {
        llm: { bg: '#1e40af', border: '#3b82f6', glow: 'rgba(59,130,246,0.35)' },
        graph: { bg: '#581c87', border: '#a855f7', glow: 'rgba(168,85,247,0.35)' },
        loop: { bg: '#991b1b', border: '#ef4444', glow: 'rgba(239,68,68,0.35)' },
        _default: { bg: '#374151', border: '#6b7280', glow: 'rgba(107,114,128,0.3)' },
    };

    function getNodeColors(type) {
        var t = (type || 'llm').toLowerCase();
        return NODE_COLORS[t] || NODE_COLORS._default;
    }

    function DefaultAgentNode(props) {
        var nodeId = props.id;
        var data = props.data || {};
        var selected = props.selected;
        var type = data.type || 'llm';
        var label = data.label || '';
        var colors = getNodeColors(type);

        /* Override colors for special states */
        var bg = colors.bg;
        var border = colors.border;
        if (data.disabled) { bg = '#374151'; border = '#6b7280'; }
        if (data.hardcoded) { border = '#a78bfa'; }
        if (data.isRoot) { border = '#34d399'; }
        if (selected) { border = '#22d3ee'; }

        /* Trace Replay state (see trace-replay.js agentStateAt) */
        var replay = data.replay || null;
        /* The config version the agent ran on. Opens that version in the history;
           amber when the agent has a newer version, grey when no version holds it. */
        function replayConfigChip(config, agentConfig, agentName) {
            var latest = agentConfig ? agentConfig.latest_version : null;
            var older = config.version != null && latest != null && config.version < latest;
            var title = config.version != null
                ? 'Ran on version ' + config.version + (older ? '; the agent is at version ' + latest + ' now' : '')
                : 'Ran on a config no saved version holds (changed outside the dashboard, or not saved since)';
            var canOpen = !!(agentConfig && agentConfig.config_id && window.showVersionHistoryModal);
            return React.createElement(canOpen ? 'button' : 'span', {
                type: canOpen ? 'button' : undefined,
                title: title + (canOpen ? ' · click to open the version history' : ''),
                onClick: canOpen ? function (ev) {
                    ev.stopPropagation();
                    window.showVersionHistoryModal(agentConfig.config_id, agentName, config.versionId);
                } : undefined,
                style: {
                    padding: '2px 8px', borderRadius: 20, fontWeight: 600, border: 'none',
                    pointerEvents: canOpen ? 'auto' : 'none', cursor: canOpen ? 'pointer' : 'default',
                    backgroundColor: older ? '#92400e' : (config.version != null ? '#3730a3' : '#4b5563'),
                    color: older ? '#fde68a' : '#e0e7ff',
                },
            }, window.MateTraceReplay.configLabel(config) + (older ? ' (now v' + latest + ')' : ''));
        }
        var replayFmt = window.MateTraceReplay ? window.MateTraceReplay.formatMs : String;
        var replayGlow = null;
        if (replay && replay.state === 'active') {
            border = '#f59e0b';
            replayGlow = '0 0 0 4px rgba(245,158,11,0.45), 0 0 28px rgba(245,158,11,0.65)';
        } else if (replay && replay.state === 'done') {
            border = replay.error ? '#ef4444' : '#10b981';
        }
        var replayDimmed = !!(replay && (replay.state === 'pending' || replay.state === 'absent'));

        /* Main wrapper — large rounded rectangle like the mockup */
        return React.createElement(
            'div',
            {
                style: {
                    /* Size — wider & taller like the Excalidraw boxes */
                    minWidth: 180,
                    minHeight: 64,
                    padding: '18px 28px',
                    /* Shape */
                    borderRadius: 16,
                    borderWidth: selected ? 3 : 2,
                    borderStyle: 'solid',
                    borderColor: border,
                    backgroundColor: bg,
                    /* Text */
                    color: '#ffffff',
                    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
                    textAlign: 'center',
                    /* Depth */
                    boxShadow: replayGlow || (selected
                        ? '0 0 0 3px rgba(34,211,238,0.25), 0 8px 24px rgba(0,0,0,0.4)'
                        : '0 4px 16px ' + colors.glow + ', 0 2px 6px rgba(0,0,0,0.3)'),
                    opacity: replayDimmed ? 0.4 : 1,
                    transition: 'all 0.25s ease',
                    position: 'relative',
                    cursor: 'pointer',
                },
                onClick: function (e) {
                    const activeTool = window.visualBuilderGetActiveTool ? window.visualBuilderGetActiveTool() : null;
                    if (activeTool === 'delete') {
                        e.stopPropagation();
                        e.preventDefault();
                        if (window.visualBuilderDeleteSpecific) {
                            window.visualBuilderDeleteSpecific(nodeId);
                        }
                    }
                }
            },
            /* ── Target handle (top) ── */
            React.createElement(Handle, {
                type: 'target',
                position: Position.Top,
                style: { background: border, width: 10, height: 10, border: '2px solid ' + bg, top: -6 },
            }),
            /* ── Agent name — big & centered ── */
            React.createElement(
                'div',
                {
                    style: {
                        fontSize: 17,
                        fontWeight: 700,
                        letterSpacing: '0.2px',
                        lineHeight: 1.3,
                        marginBottom: 6,
                        textShadow: '0 1px 3px rgba(0,0,0,0.3)',
                    },
                },
                label,
            ),
            /* ── Subtitle row: type + badges ── */
            React.createElement(
                'div',
                {
                    style: {
                        display: 'flex',
                        justifyContent: 'center',
                        alignItems: 'center',
                        gap: 6,
                        flexWrap: 'wrap',
                    },
                },
                /* Type pill */
                React.createElement('span', {
                    style: {
                        display: 'inline-block',
                        padding: '2px 10px',
                        borderRadius: 20,
                        fontSize: 10,
                        fontWeight: 600,
                        backgroundColor: 'rgba(255,255,255,0.15)',
                        color: 'rgba(255,255,255,0.8)',
                        textTransform: 'uppercase',
                        letterSpacing: '0.8px',
                        backdropFilter: 'blur(4px)',
                    },
                }, type),
                /* Root badge */
                data.isRoot ? React.createElement('span', {
                    style: {
                        display: 'inline-block',
                        padding: '2px 8px',
                        borderRadius: 20,
                        fontSize: 10,
                        fontWeight: 600,
                        backgroundColor: 'rgba(52,211,153,0.25)',
                        color: '#6ee7b7',
                    },
                }, '★ root') : null,
                /* Disabled badge */
                data.disabled ? React.createElement('span', {
                    style: {
                        display: 'inline-block',
                        padding: '2px 8px',
                        borderRadius: 20,
                        fontSize: 10,
                        fontWeight: 600,
                        backgroundColor: 'rgba(239,68,68,0.25)',
                        color: '#fca5a5',
                    },
                }, 'disabled') : null,
                /* Hardcoded badge */
                data.hardcoded ? React.createElement('span', {
                    style: {
                        display: 'inline-block',
                        padding: '2px 8px',
                        borderRadius: 20,
                        fontSize: 10,
                        fontWeight: 600,
                        backgroundColor: 'rgba(167,139,250,0.25)',
                        color: '#c4b5fd',
                    },
                }, 'HC') : null,
            ),
            /* ── Trace Replay: current step, time spent, fallback ── */
            replay && (replay.state === 'active' || replay.state === 'done') ? React.createElement(
                'div',
                /* Above the node, so it does not grow and push into its attachments */
                {
                    style: {
                        position: 'absolute', bottom: '100%', left: '50%', transform: 'translateX(-50%)',
                        marginBottom: 12, display: 'flex', alignItems: 'center', gap: 4, fontSize: 11,
                        whiteSpace: 'nowrap', pointerEvents: 'none',
                    },
                },
                React.createElement('span', {
                    style: { padding: '2px 8px', borderRadius: 20, backgroundColor: replay.state === 'active' ? '#b45309' : (replay.error ? '#b91c1c' : '#047857'), color: '#ffffff', fontWeight: 600, maxWidth: 260, overflow: 'hidden', textOverflow: 'ellipsis' },
                }, replay.state === 'active'
                    ? '▶ ' + (replay.step || 'running') + ' · ' + replayFmt(replay.busyMs)
                    : (replay.error ? '✗ ' : '✓ ') + replayFmt(replay.busyMs)),
                replay.fallback ? React.createElement('span', {
                    title: 'The primary model' + (replay.fallback.primary ? ' (' + replay.fallback.primary + ')' : '') + ' failed; the fallback answered',
                    style: { padding: '2px 8px', borderRadius: 20, backgroundColor: '#78350f', color: '#fde68a', fontWeight: 600, maxWidth: 260, overflow: 'hidden', textOverflow: 'ellipsis' },
                }, 'fallback: ' + (replay.fallback.model || '')) : null,
                replay.config ? replayConfigChip(replay.config, replay.agentConfig, data.label) : null,
            ) : null,
            /* ── Source handle (bottom) ── */
            React.createElement(Handle, {
                type: 'source',
                position: Position.Bottom,
                style: { background: border, width: 10, height: 10, border: '2px solid ' + bg, bottom: -6 },
            }),
        );
    }

    function ToolNode(props) {
        var nodeId = props.id;
        var data = props.data || {};
        var selected = props.selected;
        return React.createElement(
            'div',
            {
                style: {
                    padding: '4px 10px', borderRadius: 20,
                    border: selected ? '2px solid #fcd34d' : '1.5px solid #f59e0b',
                    backgroundColor: selected ? '#78350f' : '#451a03',
                    color: '#fde68a', fontSize: 10, fontWeight: 600,
                    fontFamily: "'Inter', sans-serif", whiteSpace: 'nowrap',
                    cursor: 'pointer',
                    boxShadow: selected ? '0 0 0 3px rgba(252,211,77,0.3)' : 'none',
                    transition: 'all 0.15s ease',
                },
                onClick: function (e) {
                    var activeTool = window.visualBuilderGetActiveTool ? window.visualBuilderGetActiveTool() : null;
                    if (activeTool === 'delete') {
                        e.stopPropagation();
                        if (window.visualBuilderDeleteSpecific) window.visualBuilderDeleteSpecific(nodeId);
                    } else {
                        e.stopPropagation();
                        if (window.visualBuilderSelectAttachment) window.visualBuilderSelectAttachment(nodeId, 'tool', data);
                    }
                },
            },
            React.createElement(Handle, { type: 'target', position: Position.Top, style: { background: '#f59e0b', width: 6, height: 6 } }),
            '⚙ ' + data.label,
        );
    }

    function McpNode(props) {
        var nodeId = props.id;
        var data = props.data || {};
        var selected = props.selected;
        return React.createElement(
            'div',
            {
                style: {
                    padding: '4px 10px', borderRadius: 20,
                    border: selected ? '2px solid #a5b4fc' : '1.5px solid #818cf8',
                    backgroundColor: selected ? '#312e81' : '#1e1b4b',
                    color: '#c4b5fd', fontSize: 10, fontWeight: 600,
                    fontFamily: "'Inter', sans-serif", whiteSpace: 'nowrap',
                    cursor: 'pointer',
                    boxShadow: selected ? '0 0 0 3px rgba(165,180,252,0.3)' : 'none',
                    transition: 'all 0.15s ease',
                },
                onClick: function (e) {
                    var activeTool = window.visualBuilderGetActiveTool ? window.visualBuilderGetActiveTool() : null;
                    if (activeTool === 'delete') {
                        e.stopPropagation();
                        if (window.visualBuilderDeleteSpecific) window.visualBuilderDeleteSpecific(nodeId);
                    } else {
                        e.stopPropagation();
                        if (window.visualBuilderSelectAttachment) window.visualBuilderSelectAttachment(nodeId, 'mcp', data);
                    }
                },
            },
            React.createElement(Handle, { type: 'target', position: Position.Top, style: { background: '#818cf8', width: 6, height: 6 } }),
            '⬡ ' + data.label,
        );
    }

    function WorkflowNode(props) {
        var data = props.data || {};
        var isRouter = data.kind === 'router';
        var color = isRouter ? '#14b8a6' : '#2dd4bf';
        return React.createElement(
            'div',
            {
                style: {
                    padding: '4px 10px', borderRadius: 20,
                    border: '1.5px dashed ' + color,
                    backgroundColor: '#042f2e',
                    color: '#5eead4', fontSize: 10, fontWeight: 600,
                    fontFamily: "'Inter', sans-serif", whiteSpace: 'nowrap',
                    transition: 'all 0.15s ease',
                },
            },
            React.createElement(Handle, { type: 'target', position: Position.Top, style: { background: color, width: 6, height: 6 } }),
            (isRouter ? '⑂ ' : '⧉ ') + data.label,
            React.createElement(Handle, { type: 'source', position: Position.Bottom, style: { background: color, width: 6, height: 6, bottom: -4 } }),
        );
    }

    /* ── ToolConfigPanel ── shown in right panel when a tool node is selected */
    function ToolConfigPanel(props) {
        var attachment = props.attachment; // { nodeId, type:'tool', agentName, toolKey, label }
        var agent = props.agent;
        var onClose = props.onClose;
        var onOpenToolPicker = props.onOpenToolPicker; // fn(agentName)

        if (!attachment || !agent) return null;

        var toolConfig = parseJson(agent.tool_config);
        var toolValue = toolConfig[attachment.toolKey];
        var isEnabled = toolValue !== undefined && toolValue !== false;
        var valuePreview = isEnabled
            ? (typeof toolValue === 'object' ? JSON.stringify(toolValue) : 'true')
            : '—';

        return React.createElement(
            'div',
            { className: 'vb-panel' },
            /* Header */
            React.createElement(
                'div',
                { className: 'vb-panel-head' },
                React.createElement('button', { type: 'button', onClick: onClose, className: 'm-btn m-btn-ghost m-btn-sm' }, '← Back'),
                React.createElement('span', { className: 'vb-panel-title m-tone-warning' }, '⚙ ' + attachment.label),
            ),
            React.createElement('div', { className: 'm-hint' },
                'Agent: ', React.createElement('span', { className: 'm-list-title' }, attachment.agentName),
            ),
            /* Status */
            React.createElement('div', { className: 'vb-box' },
                React.createElement('div', { className: 'm-row' },
                    React.createElement('span', { className: isEnabled ? 'm-tone-success vb-strong' : 'm-muted' },
                        isEnabled ? '✓ Enabled' : '✗ Disabled'),
                ),
                isEnabled && typeof toolValue === 'object' && React.createElement('p', {
                    className: 'm-hint m-mono vb-break',
                }, valuePreview),
            ),
            /* Open tool picker modal */
            React.createElement('button', {
                type: 'button',
                className: 'm-btn m-btn-primary vb-wide',
                onClick: function () { if (onOpenToolPicker) onOpenToolPicker(attachment.agentName); },
                disabled: agent.hardcoded,
                title: agent.hardcoded ? 'Hardcoded agents cannot be modified' : '',
            },
                React.createElement('i', { className: 'fas fa-sliders-h' }),
                'Configure Tools',
            ),
            agent.hardcoded && React.createElement('p', { className: 'm-hint m-tone-warning' }, 'Hardcoded agents cannot be modified.'),
        );
    }

    /* ── McpConfigPanel ── shown in right panel when an MCP node is selected */
    function McpConfigPanel(props) {
        var attachment = props.attachment; // { nodeId, type:'mcp', agentName, serverName: label }
        var agent = props.agent;
        var onClose = props.onClose;
        var onSaveAgent = props.onSaveAgent;
        var saving = props.saving;

        var serverName = attachment ? attachment.label : '';
        var agentMcp = agent ? parseJson(agent.mcp_servers_config) : {};
        var serverCfg = (agentMcp.mcpServers || {})[serverName] || {};

        var [rawJson, setRawJson] = useState(JSON.stringify(serverCfg, null, 2));
        var [jsonError, setJsonError] = useState('');

        useEffect(function () {
            if (!attachment || !agent) return;
            var cfg = parseJson(agent.mcp_servers_config);
            var srv = (cfg.mcpServers || {})[attachment.label] || {};
            setRawJson(JSON.stringify(srv, null, 2));
            setJsonError('');
        }, [attachment && attachment.nodeId, agent && agent.mcp_servers_config]);

        if (!attachment || !agent) return null;

        var handleSave = function () {
            var parsed;
            try { parsed = JSON.parse(rawJson); setJsonError(''); } catch (e) { setJsonError('Invalid JSON: ' + e.message); return; }
            var allMcp = parseJson(agent.mcp_servers_config);
            if (!allMcp.mcpServers) allMcp.mcpServers = {};
            allMcp.mcpServers[serverName] = parsed;
            onSaveAgent(Object.assign({}, agent, { mcp_servers_config: JSON.stringify(allMcp) }));
        };

        return React.createElement(
            'div',
            { className: 'vb-panel' },
            /* Header */
            React.createElement(
                'div',
                { className: 'vb-panel-head' },
                React.createElement('button', { type: 'button', onClick: onClose, className: 'm-btn m-btn-ghost m-btn-sm' }, '← Back'),
                React.createElement('span', { className: 'vb-panel-title m-tone-violet' }, '⬡ ' + serverName),
            ),
            React.createElement('div', { className: 'm-hint' },
                'Agent: ', React.createElement('span', { className: 'm-list-title' }, attachment.agentName),
            ),
            /* Quick-edit JSON */
            React.createElement('label', { className: 'vb-label', htmlFor: 'vbMcpServerJson' }, 'Edit server JSON:'),
            React.createElement('textarea', {
                id: 'vbMcpServerJson',
                className: 'm-input m-input-mono vb-json',
                value: rawJson,
                onChange: function (e) { setRawJson(e.target.value); setJsonError(''); },
                spellCheck: false,
                disabled: agent.hardcoded,
            }),
            jsonError && React.createElement('p', { className: 'm-error' }, jsonError),
            React.createElement('button', {
                type: 'button',
                className: 'm-btn m-btn-primary vb-wide',
                onClick: handleSave,
                disabled: saving || agent.hardcoded,
            }, saving ? 'Saving…' : 'Save JSON'),
        );
    }

    /* ── ToolPickerModal Removed in favor of HTML ToolConfigModal ── */

    /* ── McpAddModal ── appears when activeTool==='mcp' and agent is clicked */
    function McpAddModal(props) {
        var agentName = props.agentName;
        var onSave = props.onSave;
        var onCancel = props.onCancel;

        var nameRef = React.useRef(null);
        var [serverName, setServerName] = useState('');
        var [transport, setTransport] = useState('stdio');
        var [command, setCommand] = useState('');
        var [args, setArgs] = useState('');
        var [url, setUrl] = useState('');
        var [env, setEnv] = useState('{}');

        React.useEffect(function () {
            if (nameRef.current) nameRef.current.focus();
            var handleKey = function (e) { if (e.key === 'Escape') onCancel(); };
            document.addEventListener('keydown', handleKey);
            return function () { document.removeEventListener('keydown', handleKey); };
        }, [onCancel]);

        var inputStyle = { padding: '6px 10px', borderRadius: 6, fontSize: 12, border: '1px solid var(--border)', background: 'var(--bg-surface)', color: 'var(--text-primary)', outline: 'none', width: '100%', fontFamily: "'Inter',sans-serif" };
        var labelStyle = { fontSize: 11, fontWeight: 600, color: 'var(--text-secondary)', fontFamily: "'Inter',sans-serif", display: 'block', marginBottom: 3 };

        var handleSubmit = function () {
            if (!serverName.trim()) return;
            var serverCfg = { transport: transport };
            if (transport === 'stdio') {
                serverCfg.command = command;
                serverCfg.args = args.split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
            } else {
                serverCfg.url = url;
            }
            try { serverCfg.env = JSON.parse(env); } catch (e) { serverCfg.env = {}; }
            onSave(serverName.trim(), serverCfg);
        };

        return React.createElement(
            'div',
            {
                style: { position: 'fixed', inset: 0, zIndex: 9999, display: 'flex', alignItems: 'center', justifyContent: 'center', background: 'rgba(0,0,0,0.5)' },
                onClick: onCancel,
            },
            React.createElement(
                'div',
                {
                    style: { background: 'var(--bg-surface)', borderRadius: 12, padding: '20px 24px', minWidth: 360, maxWidth: 480, width: '90vw', boxShadow: '0 8px 32px rgba(0,0,0,0.5)', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: 12 },
                    onClick: function (e) { e.stopPropagation(); },
                },
                React.createElement('div', { style: { fontSize: 14, fontWeight: 700, color: 'var(--text-primary)', fontFamily: "'Inter',sans-serif" } }, '⬡ Add MCP Server to ' + agentName),
                /* Server Name */
                React.createElement('div', null,
                    React.createElement('label', { style: labelStyle }, 'Server Name'),
                    React.createElement('input', { ref: nameRef, value: serverName, onChange: function (e) { setServerName(e.target.value); }, placeholder: 'e.g. my-mcp-server', style: inputStyle }),
                ),
                /* Transport */
                React.createElement('div', null,
                    React.createElement('label', { style: labelStyle }, 'Transport'),
                    React.createElement('select', { value: transport, onChange: function (e) { setTransport(e.target.value); }, style: inputStyle },
                        React.createElement('option', { value: 'stdio' }, 'stdio'),
                        React.createElement('option', { value: 'sse' }, 'sse'),
                        React.createElement('option', { value: 'streamable-http' }, 'streamable-http'),
                    ),
                ),
                /* Command (stdio) */
                transport === 'stdio' && React.createElement('div', null,
                    React.createElement('label', { style: labelStyle }, 'Command'),
                    React.createElement('input', { value: command, onChange: function (e) { setCommand(e.target.value); }, placeholder: 'e.g. python or node', style: inputStyle }),
                ),
                /* Args (stdio) */
                transport === 'stdio' && React.createElement('div', null,
                    React.createElement('label', { style: labelStyle }, 'Args (one per line)'),
                    React.createElement('textarea', { value: args, onChange: function (e) { setArgs(e.target.value); }, placeholder: 'server.py\n--port\n8080', style: Object.assign({}, inputStyle, { minHeight: 60, resize: 'vertical' }) }),
                ),
                /* URL (sse/http) */
                (transport === 'sse' || transport === 'streamable-http') && React.createElement('div', null,
                    React.createElement('label', { style: labelStyle }, 'URL'),
                    React.createElement('input', { value: url, onChange: function (e) { setUrl(e.target.value); }, placeholder: 'http://localhost:8080/sse', style: inputStyle }),
                ),
                /* Env */
                React.createElement('div', null,
                    React.createElement('label', { style: labelStyle }, 'Environment (JSON)'),
                    React.createElement('textarea', { value: env, onChange: function (e) { setEnv(e.target.value); }, placeholder: '{}', style: Object.assign({}, inputStyle, { minHeight: 50, fontFamily: 'monospace', resize: 'vertical' }) }),
                ),
                React.createElement(
                    'div',
                    { style: { display: 'flex', gap: 8, justifyContent: 'flex-end', paddingTop: 4 } },
                    React.createElement('button', {
                        onClick: onCancel,
                        style: { padding: '7px 16px', borderRadius: 6, fontSize: 12, background: 'transparent', color: 'var(--text-secondary)', border: '1px solid var(--border)', cursor: 'pointer', fontFamily: "'Inter',sans-serif" },
                    }, 'Cancel'),
                    React.createElement('button', {
                        onClick: handleSubmit,
                        style: { padding: '7px 16px', borderRadius: 6, fontSize: 12, background: 'var(--accent)', color: '#fff', border: 'none', cursor: 'pointer', fontWeight: 600, fontFamily: "'Inter',sans-serif" },
                    }, 'Add Server'),
                ),
            ),
        );
    }

    /* ── AgentEditOverlay ── iframe overlay showing only the agent edit panel */

    function AgentCreateModal(props) {
        const inputRef = React.useRef(null);

        React.useEffect(() => {
            if (inputRef.current) inputRef.current.focus();
        }, []);

        React.useEffect(() => {
            const handleKey = (e) => {
                if (e.key === 'Escape') props.onCancel();
            };
            document.addEventListener('keydown', handleKey);
            return () => document.removeEventListener('keydown', handleKey);
        }, [props.onCancel]);

        const handleSubmit = () => {
            const val = inputRef.current ? inputRef.current.value.trim() : '';
            if (val) props.onSubmit(val);
        };

        return React.createElement(
            'div',
            {
                style: {
                    position: 'fixed', inset: 0, zIndex: 9999,
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    background: 'rgba(0,0,0,0.45)',
                },
                onClick: props.onCancel,
            },
            React.createElement(
                'div',
                {
                    style: {
                        background: 'var(--bg-surface)', borderRadius: 12, padding: '24px 28px',
                        minWidth: 320, boxShadow: '0 8px 32px rgba(0,0,0,0.5)',
                        display: 'flex', flexDirection: 'column', gap: 16,
                        border: '1px solid var(--border)',
                    },
                    onClick: (e) => e.stopPropagation(),
                },
                React.createElement('div', {
                    style: {
                        fontSize: 15, fontWeight: 700, color: 'var(--text-primary)',
                        fontFamily: "'Inter', sans-serif"
                    },
                }, 'New Agent'),
                React.createElement('input', {
                    ref: inputRef,
                    placeholder: 'Agent name…',
                    autoComplete: 'off',
                    onKeyDown: (e) => { if (e.key === 'Enter') handleSubmit(); },
                    style: {
                        padding: '8px 12px', borderRadius: 6, fontSize: 14,
                        border: '1px solid var(--border)', background: 'var(--bg-surface)',
                        color: 'var(--text-primary)', outline: 'none', width: '100%',
                        fontFamily: "'Inter', sans-serif",
                    },
                }),
                React.createElement(
                    'div',
                    { style: { display: 'flex', gap: 8, justifyContent: 'flex-end' } },
                    React.createElement('button', {
                        onClick: props.onCancel,
                        style: {
                            padding: '7px 16px', borderRadius: 6, fontSize: 13,
                            background: 'transparent', color: 'var(--text-secondary)', border: '1px solid var(--border)',
                            cursor: 'pointer', fontFamily: "'Inter', sans-serif",
                        },
                    }, 'Cancel'),
                    React.createElement('button', {
                        onClick: handleSubmit,
                        style: {
                            padding: '7px 16px', borderRadius: 6, fontSize: 13,
                            background: 'var(--accent)', color: '#fff', border: 'none',
                            cursor: 'pointer', fontWeight: 600,
                            fontFamily: "'Inter', sans-serif",
                        },
                    }, 'Create'),
                ),
            ),
        );
    }

    function parseJson(str) {
        try { return JSON.parse(str || '{}'); } catch (e) { return {}; }
    }

    /* An agent's planner_config as an object, whether it came as a string or parsed */
    function parsePlannerConfig(agent) {
        if (!agent) return {};
        const cfg = agent.planner_config;
        if (cfg && typeof cfg === 'object') return JSON.parse(JSON.stringify(cfg));
        const parsed = parseJson(cfg);
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
    }

    var TOOL_DEFS = [
        { key: 'google_search', label: 'Google Search' },
        { key: 'google_drive', label: 'Google Drive' },
        { key: 'google_calendar', label: 'Google Calendar' },
        { key: 'browser', label: 'Browser' },
        { key: 'cv_tools', label: 'CV Tools' },
        { key: 'image_tools', label: 'Image Tools' },
        { key: 'image_editing', label: 'Image Editing' },
        { key: 'memory_blocks', label: 'Memory Blocks' },
        { key: 'file_search', label: 'File Search' },
        { key: 'knowledge', label: 'Knowledge' },
        { key: 'user_profile', label: 'User Profile' },
        { key: 'supabase_storage', label: 'Supabase Storage' },
        { key: 'create_agent', label: 'Create Agent' },
        { key: 'code_executor', label: 'Code Executor' },
        { key: 'image_data_extraction', label: 'Image Data Extraction' },
        { key: 'shop', label: 'Shop (E-commerce)' },
        { key: 'subagent_delegation', label: 'Subagent Delegation' },
        { key: 'client_tools', label: 'Client Tools' },
        { key: 'skills', label: 'Skills' },
        { key: 'mystery_gm', label: 'Mystery Game Master' },
        { key: 'mystery_character', label: 'Mystery Character' },
    ];

    /* Model or Group (static/js/model-choice.js), and the fallback model, which a group has no use for */
    function ModelFields(props) {
        const agent = props.agent;
        const choice = window.mateModelChoice;
        const group = choice.isGroup(agent.model_name);
        const [groups, setGroups] = useState(undefined);  // undefined while loading, null when they did not load
        // What the field held before the other kind was chosen
        const [other, setOther] = useState('');

        useEffect(function () {
            let shown = true;
            choice.load().then(function (found) { if (shown) setGroups(found); });
            return function () { shown = false; };
        }, []);

        const setField = function (name) {
            return function (event) { props.onChange(Object.assign({}, agent, { [name]: event.target.value })); };
        };
        const choose = function (toGroup) {
            if (toGroup === group) return;
            setOther(agent.model_name || '');
            props.onChange(Object.assign({}, agent, { model_name: choice.isGroup(other) === toGroup ? other : (toGroup ? choice.PREFIX : '') }));
        };
        const hint = groups === undefined ? { text: '' }
            : choice.hint(agent.model_name, groups, !!(agent.model_base_url || agent.model_api_key));
        const className = 'm-input vb-field';
        const radio = function (label, toGroup) {
            return React.createElement('label', null,
                React.createElement('input', { type: 'radio', name: 'vbModelKind', checked: group === toGroup,
                                               onChange: function () { choose(toGroup); } }),
                React.createElement('span', null, label));
        };

        return React.createElement(
            React.Fragment,
            null,
            React.createElement(
                'div',
                { className: 'vb-field-group' },
                React.createElement('span', { className: 'vb-label', id: 'vbModelLabel' }, 'Model'),
                React.createElement('div', { className: 'm-segments', role: 'radiogroup', 'aria-labelledby': 'vbModelLabel' },
                    radio('Model', false), radio('Group', true)),
                group
                    ? React.createElement('select', { className: className, 'aria-label': 'Model group', value: agent.model_name.trim(),
                                                      onChange: setField('model_name') },
                        choice.options(agent.model_name, groups).map(function (o) {
                            return React.createElement('option', { key: o.value, value: o.value,
                                                                   disabled: o.disabled && o.value !== agent.model_name }, o.text);
                        }))
                    : React.createElement('input', { className: className, 'aria-label': 'Model name', value: agent.model_name || '',
                                                     spellCheck: false, onChange: setField('model_name') }),
                hint.text && React.createElement('p', { className: hint.error ? 'm-error' : 'm-hint', 'aria-live': 'polite' }, hint.text),
            ),
            !group && React.createElement(
                'div',
                null,
                React.createElement('label', { className: 'vb-label', htmlFor: 'vbFallbackModel' }, 'Fallback model'),
                React.createElement('input', { id: 'vbFallbackModel', className: className, value: agent.fallback_model || '',
                                               placeholder: 'Used when the model fails', onChange: setField('fallback_model') }),
            ),
        );
    }

    function ConfigPanel(props) {
        const agent = props.agent;
        const onChange = props.onChange;
        const onSave = props.onSave;
        const onDelete = props.onDelete;
        const saving = props.saving;

        const [fsStores, setFsStores] = useState([]);
        const [fsLoading, setFsLoading] = useState(false);

        var agentName = agent ? agent.name : null;
        useEffect(function () {
            if (!agentName) { setFsStores([]); return; }
            setFsLoading(true);
            fetch('/dashboard/api/agents/' + encodeURIComponent(agentName) + '/file-search/stores', { credentials: 'same-origin' })
                .then(function (r) { return r.json(); })
                .then(function (data) { setFsStores(Array.isArray(data.stores) ? data.stores : []); })
                .catch(function () { setFsStores([]); })
                .finally(function () { setFsLoading(false); });
        }, [agentName]);

        useEffect(function () {
            if (agent) {
                window.onInstructionModalSave = function (targetId, newValue) {
                    if (targetId === 'vbInstruction') {
                        onChange(Object.assign({}, agent, { instruction: newValue }));
                    }
                };
            }
            return function () {
                window.onInstructionModalSave = null;
            };
        }, [agent, onChange]);

        if (!agent) {
            return React.createElement(
                'div',
                { className: 'vb-panel m-hint' },
                React.createElement(
                    'p',
                    null,
                    'Select an agent node on the canvas to edit its configuration.',
                ),
                React.createElement(
                    'p',
                    null,
                    'Use right-click or the toolbar in the canvas to create or connect agents.',
                ),
            );
        }

        const handleInput = function (field) {
            return function (event) {
                const value = event.target.value;
                onChange(Object.assign({}, agent, { [field]: value }));
            };
        };

        const handleCheckbox = function (field) {
            return function (event) {
                const checked = event.target.checked;
                onChange(Object.assign({}, agent, { [field]: checked }));
            };
        };

        const parents = Array.isArray(agent.parent_agents) ? agent.parent_agents : [];

        const toolConfig = parseJson(agent.tool_config);
        const activeToolCount = TOOL_DEFS.filter(function (t) { return !!toolConfig[t.key]; }).length;
        const mcpConfig = parseJson(agent.mcp_servers_config);
        const mcpServerNames = Object.keys(mcpConfig.mcpServers || {});

        return React.createElement(
            'div',
            { className: 'vb-panel' },
            React.createElement(
                'div',
                { className: 'vb-panel-scroll' },
                React.createElement(
                    'div',
                    null,
                    React.createElement(
                        'label',
                        { className: 'vb-label', htmlFor: 'vbPanelName' },
                        'Name',
                    ),
                    React.createElement('input', {
                        id: 'vbPanelName',
                        className: 'm-input vb-field',
                        value: agent.name || '',
                        disabled: true,
                    }),
                ),
                React.createElement(
                    'div',
                    null,
                    React.createElement(
                        'label',
                        { className: 'vb-label', htmlFor: 'vbPanelType' },
                        'Type',
                    ),
                    React.createElement(
                        'select',
                        {
                            id: 'vbPanelType',
                            className: 'm-input vb-field',
                            value: agent.type || 'llm',
                            onChange: handleInput('type'),
                        },
                        React.createElement('option', { value: 'llm' }, 'LLM'),
                        React.createElement('option', { value: 'graph' }, 'Graph'),
                        React.createElement('option', { value: 'loop' }, 'Loop'),
                    ),
                ),
                React.createElement(ModelFields, { key: agent.name, agent: agent, onChange: onChange }),
                React.createElement(
                    'div',
                    null,
                    React.createElement(
                        'label',
                        { className: 'vb-label', htmlFor: 'vbPanelDescription' },
                        'Description ',
                        React.createElement('span', { className: 'vb-req', 'aria-hidden': 'true' }, '*')
                    ),
                    React.createElement('textarea', {
                        id: 'vbPanelDescription',
                        required: true,
                        className: 'm-input vb-field vb-desc',
                        value: agent.description || '',
                        placeholder: 'Description is required...',
                        onChange: handleInput('description'),
                    }),
                ),
                React.createElement(
                    'div',
                    null,
                    React.createElement(
                        'label',
                        { className: 'vb-label', htmlFor: 'vbPanelInstruction' },
                        'Instruction ',
                        React.createElement('span', { className: 'vb-req', 'aria-hidden': 'true' }, '*')
                    ),
                    React.createElement('textarea', {
                        id: 'vbPanelInstruction',
                        required: true,
                        className: 'm-input vb-field vb-instruction',
                        value: agent.instruction || '',
                        readOnly: true,
                        placeholder: 'Click to edit instructions in Markdown editor...',
                        onClick: function () {
                            const ta = document.getElementById('vbInstruction');
                            if (ta) ta.value = agent.instruction || '';
                            if (window.openInstructionModal) {
                                window.openInstructionModal('vbInstruction');
                            }
                        }
                    }),
                ),

                /* ── Tools ── */
                React.createElement(
                    'div',
                    { className: 'vb-section' },
                    React.createElement(
                        'div',
                        { className: 'vb-section-head' },
                        React.createElement('span', { className: 'vb-section-title' },
                            'Tools' + (activeToolCount > 0 ? ' (' + activeToolCount + ')' : '')),
                        React.createElement('button', {
                            type: 'button',
                            className: 'm-btn m-btn-secondary vb-btn',
                            onClick: function () { if (props.onOpenToolPicker) props.onOpenToolPicker(agent.name); },
                            disabled: !!agent.hardcoded,
                            title: agent.hardcoded ? 'Hardcoded agents cannot be modified' : 'Open Tool Settings',
                        },
                            React.createElement('i', { className: 'fas fa-sliders-h' }),
                            ' Configure',
                        ),
                    ),
                    activeToolCount > 0 && React.createElement(
                        'div',
                        { className: 'vb-tags' },
                        TOOL_DEFS.filter(function (t) { return !!toolConfig[t.key]; }).map(function (t) {
                            return React.createElement('span', {
                                key: t.key,
                                className: 'm-badge m-badge-warning',
                            }, t.label);
                        }),
                    ),
                ),

                /* ── Approvals: require_confirmation (static/js/approval-settings.js) ── */
                React.createElement(
                    'div',
                    { className: 'vb-section' },
                    React.createElement(
                        'div',
                        { className: 'vb-section-head' },
                        React.createElement('span', { className: 'vb-section-title' }, 'Approvals'),
                        React.createElement('button', {
                            type: 'button',
                            className: 'm-btn m-btn-secondary vb-btn',
                            onClick: function () { if (props.onOpenApprovals) props.onOpenApprovals(agent.name); },
                            disabled: !!agent.hardcoded,
                            title: agent.hardcoded ? 'Hardcoded agents cannot be modified' : 'Which tools ask first, and who decides',
                        },
                            React.createElement('i', { className: 'fas fa-user-check' }),
                            ' Configure',
                        ),
                    ),
                    React.createElement('p', { className: 'm-hint' },
                        window.mateApprovalSettings ? window.mateApprovalSettings.summary(toolConfig) : ''),
                ),

                /* ── MCP Servers ── */
                React.createElement(
                    'div',
                    { className: 'vb-section' },
                    React.createElement(
                        'div',
                        { className: 'vb-section-head' },
                        React.createElement('span', { className: 'vb-section-title' },
                            'MCP Servers' + (mcpServerNames.length > 0 ? ' (' + mcpServerNames.length + ')' : '')),
                        React.createElement('button', {
                            type: 'button',
                            className: 'm-btn m-btn-secondary vb-btn',
                            onClick: function () { if (props.onAddMcpServer) props.onAddMcpServer(agent.name); },
                            disabled: !!agent.hardcoded,
                            title: agent.hardcoded ? 'Hardcoded agents cannot be modified' : 'Add MCP Server',
                        },
                            React.createElement('i', { className: 'fas fa-plus' }),
                            ' Add',
                        ),
                    ),
                    mcpServerNames.length > 0
                        ? React.createElement(
                            'div',
                            { className: 'vb-list' },
                            mcpServerNames.map(function (name) {
                                return React.createElement(
                                    'button',
                                    {
                                        key: name,
                                        type: 'button',
                                        className: 'vb-mcp-item',
                                        onClick: function () { if (props.onSelectMcpServer) props.onSelectMcpServer(name); },
                                    },
                                    React.createElement('span', { className: 'vb-truncate' }, '⬡ ' + name),
                                    React.createElement('i', { className: 'fas fa-chevron-right vb-chevron', 'aria-hidden': 'true' }),
                                );
                            }),
                        )
                        : React.createElement('p', { className: 'm-hint' }, 'No MCP servers configured.'),
                ),

                /* ── File Search ── */
                React.createElement(
                    'div',
                    { className: 'vb-section' },
                    React.createElement(
                        'div',
                        { className: 'vb-section-head' },
                        React.createElement('span', { className: 'vb-section-title' },
                            'File Search' + (fsStores.length > 0 ? ' (' + fsStores.length + ')' : '')),
                        React.createElement('button', {
                            type: 'button',
                            className: 'm-btn m-btn-secondary vb-btn',
                            onClick: function () { if (props.onOpenFileSearch) props.onOpenFileSearch(); },
                            title: 'Manage File Search stores',
                        },
                            React.createElement('i', { className: 'fas fa-search' }),
                            ' Manage',
                        ),
                    ),
                    fsLoading
                        ? React.createElement('span', { className: 'm-hint' }, 'Loading…')
                        : fsStores.length === 0
                            ? React.createElement('p', { className: 'm-hint' }, 'No stores assigned.')
                            : React.createElement(
                                'div',
                                { className: 'vb-list' },
                                fsStores.map(function (s) {
                                    return React.createElement(
                                        'div',
                                        { key: s.id || s.store_name, className: 'vb-store' },
                                        React.createElement('span', { className: 'm-tone-success', 'aria-hidden': 'true' }, '●'),
                                        React.createElement('span', { className: 'vb-truncate' }, s.display_name || s.store_name),
                                        s.document_count != null && React.createElement(
                                            'span', { className: 'm-hint vb-push' }, s.document_count + ' files',
                                        ),
                                    );
                                }),
                            ),
                ),

                /* ── Memory Blocks (only when memory_blocks tool is enabled) ── */
                !!toolConfig.memory_blocks && React.createElement(
                    'div',
                    { className: 'vb-section' },
                    React.createElement(
                        'div',
                        { className: 'vb-section-head' },
                        React.createElement('span', { className: 'vb-section-title' }, 'Memory Blocks'),
                        React.createElement('button', {
                            type: 'button',
                            className: 'm-btn m-btn-secondary vb-btn',
                            onClick: function () {
                                if (typeof window.showMemoryBlocksModal === 'function') {
                                    window.showMemoryBlocksModal(agent.name);
                                }
                            },
                            title: 'Manage Memory Blocks',
                        },
                            React.createElement('i', { className: 'fas fa-brain' }),
                            ' Manage',
                        ),
                    ),
                ),

                React.createElement(
                    'div',
                    { className: 'vb-row' },
                    React.createElement(
                        'label',
                        { className: 'vb-check' },
                        React.createElement('input', {
                            type: 'checkbox',
                                                        checked: !!agent.disabled,
                            onChange: handleCheckbox('disabled'),
                        }),
                        React.createElement('span', null, 'Disabled'),
                    ),
                    React.createElement(
                        'span',
                        { className: 'm-hint vb-truncate' },
                        parents.length === 0 ? 'Root agent' : 'Parents: ' + parents.join(', '),
                    ),
                ),
                React.createElement(
                    'div',
                    { className: 'vb-row' },
                    React.createElement(
                        'label',
                        { className: 'vb-check' },
                        React.createElement('input', {
                            type: 'checkbox',
                                                        checked: !!agent.expose_as_model,
                            onChange: handleCheckbox('expose_as_model'),
                        }),
                        React.createElement('span', null, 'Expose as Model'),
                    ),
                ),
            ),
            React.createElement(
                'div',
                { className: 'vb-foot' },
                React.createElement(
                    'button',
                    {
                        type: 'button',
                        onClick: props.onAdvancedSetup,
                        className: 'm-btn m-btn-secondary vb-wide',
                    },
                    React.createElement('i', { className: 'fas fa-cog', 'aria-hidden': 'true' }),
                    'Advanced Setup',
                ),
                React.createElement(
                    'div',
                    { className: 'vb-row' },
                    React.createElement(
                        'button',
                        {
                            type: 'button',
                            className: 'm-btn m-btn-danger',
                            onClick: onDelete,
                            disabled: saving || agent.hardcoded,
                            title: agent.hardcoded ? 'Hardcoded agents cannot be deleted from here' : 'Delete agent',
                        },
                        'Delete',
                    ),
                    React.createElement(
                        'button',
                        {
                            type: 'button',
                            className: 'm-btn m-btn-primary',
                            onClick: onSave,
                            disabled: saving,
                        },
                        saving ? 'Saving…' : 'Save',
                    ),
                ),
            ),
        );
    }

    /* ── RouteEdgePanel ── a graph agent's routing edge, picked on the canvas (#375).
       Apply and Delete change the routing draft; Save routing above the canvas saves it. */
    function RouteEdgePanel(props) {
        var edge = props.edge; // { agent, from, to, route, ref }
        var E = window.MateWorkflowEdges;
        var isDefault = edge.route === E.DEFAULT;
        var [text, setText] = useState(isDefault ? '' : E.routeLabel(edge.route));
        var [asDefault, setAsDefault] = useState(isDefault);

        useEffect(function () {
            var d = edge.route === E.DEFAULT;
            setText(d ? '' : E.routeLabel(edge.route));
            setAsDefault(d);
        }, [edge]);

        return React.createElement(
            'div',
            { className: 'vb-panel' },
            React.createElement(
                'div',
                { className: 'vb-panel-head' },
                React.createElement('button', { type: 'button', onClick: props.onClose, className: 'm-btn m-btn-ghost m-btn-sm' }, '← Back'),
                React.createElement('span', { className: 'vb-panel-title vb-break' }, edge.from + ' → ' + edge.to),
            ),
            React.createElement('div', { className: 'm-hint' },
                'Graph agent: ', React.createElement('span', { className: 'm-list-title' }, edge.agent)),
            React.createElement('div', { className: 'vb-field-group' },
                React.createElement('label', { htmlFor: 'vbRouteName', className: 'vb-label' }, 'Route'),
                React.createElement('input', {
                    id: 'vbRouteName',
                    type: 'text',
                    className: 'm-input vb-field',
                    value: text,
                    disabled: asDefault || props.readOnly,
                    placeholder: 'Always followed',
                    'aria-describedby': 'vbRouteHint',
                    onChange: function (e) { setText(e.target.value); },
                }),
                React.createElement('p', { id: 'vbRouteHint', className: 'm-hint' },
                    'Followed when ' + edge.from + ' emits this route; several are separated by commas. Without one, the edge is always followed.'),
            ),
            React.createElement('label', { className: 'vb-check' },
                React.createElement('input', {
                    type: 'checkbox',
                    checked: asDefault,
                    disabled: props.readOnly,
                    onChange: function (e) { setAsDefault(e.target.checked); },
                }),
                'Default route: followed when no other route of ' + edge.from + ' matches',
            ),
            props.readOnly
                ? React.createElement('p', { className: 'm-hint m-tone-warning' }, 'Hardcoded agents cannot be modified.')
                : React.createElement('div', { className: 'm-row' },
                    React.createElement('button', {
                        type: 'button',
                        className: 'm-btn m-btn-primary m-btn-sm',
                        onClick: function () { props.onApply(asDefault ? E.DEFAULT : E.parseRoute(text)); },
                    }, 'Apply'),
                    React.createElement('span', { className: 'm-spacer' }),
                    React.createElement('button', {
                        type: 'button',
                        className: 'm-btn m-btn-ghost m-btn-danger m-btn-sm',
                        onClick: props.onDelete,
                    }, React.createElement('i', { className: 'fas fa-trash', 'aria-hidden': 'true' }), 'Delete edge'),
                ),
            React.createElement('p', { className: 'm-hint' }, 'Changes are kept on the canvas until you click Save routing.'),
        );
    }

    const nodeTypes = {
        default: DefaultAgentNode,
        tool: ToolNode,
        mcp: McpNode,
        workflow: WorkflowNode,
    };

    function AgentsVisualBuilderApp(props) {
        const initialAgentsByName = normalizeAgents(props.configs || []);
        const initialGraph = buildGraph(initialAgentsByName);

        const [agentsByName, setAgentsByName] = useState(initialAgentsByName);
        const [nodes, setNodes] = useState(initialGraph.nodes);
        const [edges, setEdges] = useState(initialGraph.edges);
        const [selectedAgentName, setSelectedAgentName] = useState(null);
        /* Routing edges of graph agents (#375): {graphAgentName: edges} drawn but not saved,
           and the routing edge picked on the canvas ({agent, from, to, route, ref}) */
        const [routingDrafts, setRoutingDrafts] = useState({});
        const routingDraftsRef = useRef({});
        const [selectedRoute, setSelectedRoute] = useState(null);
        const [saving, setSaving] = useState(false);
        const [loading, setLoading] = useState(false);
        const [activeTool, setActiveTool] = useState('select');

        /* Trace Replay (trace-replay.js): plays a traced turn back on the agent nodes */
        const Replay = window.MateTraceReplay || null;
        const [replaySessionId] = useState(function () {
            try { return new URLSearchParams(window.location.search).get('replay') || ''; } catch (e) { return ''; }
        });
        const [replayOpen, setReplayOpen] = useState(!!(Replay && replaySessionId));
        const [replayFrame, setReplayFrame] = useState(null);
        const onReplayFrame = useCallback(function (frame) { setReplayFrame(frame); }, []);
        const canvasAgents = React.useMemo(function () {
            return nodes.filter(function (n) { return !n.type || n.type === 'default'; }).map(function (n) { return n.id; });
        }, [nodes]);
        const displayNodes = React.useMemo(function () {
            if (!Replay || !replayFrame) return nodes;
            return nodes.map(function (n) {
                if (n.type && n.type !== 'default') return n;
                const state = Replay.agentStateAt(replayFrame.turn, n.id, replayFrame.t) || { state: 'absent' };
                state.agentConfig = (replayFrame.configs || {})[n.id] || null;
                return Object.assign({}, n, { data: Object.assign({}, n.data, { replay: state }) });
            });
        }, [nodes, replayFrame, Replay]);
        /* During a replay, the edge from a running agent into the sub-agent it is running carries the hand-off; the others fade */
        const displayEdges = React.useMemo(function () {
            /* The routing edge open in the side panel stands out */
            const shown = !selectedRoute ? edges : edges.map(function (e) {
                const r = e.data && e.data.routing;
                if (!r || r.agent !== selectedRoute.agent || r.from !== selectedRoute.from || r.to !== selectedRoute.to
                    || JSON.stringify(r.route) !== JSON.stringify(selectedRoute.route)) return e;
                return Object.assign({}, e, { style: Object.assign({}, e.style, { strokeWidth: 4, strokeDasharray: 'none' }) });
            });
            if (!Replay || !replayFrame) return shown;
            const agents = replayFrame.turn.agents || {};
            return shown.map(function (e) {
                if (!agents[e.target] && !agents[e.source]) {
                    return Object.assign({}, e, { animated: false, style: Object.assign({}, e.style, { opacity: 0.25 }) });
                }
                const target = Replay.agentStateAt(replayFrame.turn, e.target, replayFrame.t);
                const source = Replay.agentStateAt(replayFrame.turn, e.source, replayFrame.t);
                if (target && target.state === 'active' && source && source.state === 'active') {
                    return Object.assign({}, e, {
                        animated: true,
                        style: Object.assign({}, e.style, { stroke: '#f59e0b', strokeWidth: 4, opacity: 1 }),
                        markerEnd: Object.assign({}, e.markerEnd, { color: '#f59e0b' }),
                    });
                }
                return Object.assign({}, e, { animated: false, style: Object.assign({}, e.style, { opacity: 0.45 }) });
            });
        }, [edges, replayFrame, Replay, selectedRoute]);
        const activeToolRef = useRef(activeTool);
        useEffect(() => {
            activeToolRef.current = activeTool;
            window.visualBuilderGetActiveTool = () => activeToolRef.current;
        }, [activeTool]);
        const [createModal, setCreateModal] = useState(null);
        // { nodeId, type:'tool'|'mcp', agentName, toolKey?, label } — selected tool/mcp node
        const [selectedAttachment, setSelectedAttachment] = useState(null);
        // { agentId, agentName } — open AgentEditOverlay when set

        // { agentName } — ToolPickerModal target (now opens HTML modal)
        const [toolPickerModal, setToolPickerModal] = useState(null);
        // { agentName } — McpAddModal target
        const [mcpAddModal, setMcpAddModal] = useState(null);



        useEffect(() => {
            const handleKeyDown = (e) => {
                // If any input is focused, let it handle the event
                if (e.target && ['INPUT', 'TEXTAREA', 'SELECT'].indexOf(e.target.tagName) !== -1) return;

                if (e.key === 'v' || e.key === 'V' || e.key === 'Escape') {
                    setActiveTool('select');
                } else if (e.key === 'a' || e.key === 'A') {
                    setActiveTool('agent');
                } else if (e.key === 'Delete' || e.key === 'Backspace') {
                    setActiveTool('delete');
                }
            };
            window.addEventListener('keydown', handleKeyDown);
            return () => window.removeEventListener('keydown', handleKeyDown);
        }, []);

        const reactFlowInstanceRef = useRef(null);

        const onNodesChange = useCallback(
            (changes) => {
                setNodes((nds) => applyNodeChanges(changes, nds));
            },
            [setNodes],
        );

        const onEdgesChange = useCallback(
            (changes) => {
                setEdges((eds) => applyEdgeChanges(changes, eds));
            },
            [setEdges],
        );

        const regenerateGraph = useCallback(
            (map) => {
                const g = buildGraph(map, routingDraftsRef.current);
                setNodes(g.nodes);
                setEdges(g.edges);
            },
            [setNodes, setEdges],
        );

        /* A new routing draft: the edges are drawn again, the nodes stay where they were put */
        const applyRoutingDrafts = useCallback(function (drafts) {
            routingDraftsRef.current = drafts;
            setRoutingDrafts(drafts);
            setSelectedRoute(null);
            const g = buildGraph(agentsByName, drafts);
            setNodes(function (current) {
                /* Where each node was put, and its measured size, so its edges are drawn at once */
                const placed = {};
                current.forEach(function (n) { placed[n.id] = n; });
                return g.nodes.map(function (n) {
                    const was = placed[n.id];
                    return was ? Object.assign({}, n, {
                        position: was.position, positionAbsolute: was.positionAbsolute,
                        width: was.width, height: was.height, selected: was.selected,
                    }) : n;
                });
            });
            setEdges(g.edges);
        }, [agentsByName]);

        /* A graph agent's edges as they stand: its draft, else its saved planner_config.edges */
        const routingEdgesOf = useCallback(function (graphName) {
            if (routingDraftsRef.current[graphName]) return routingDraftsRef.current[graphName];
            const cfg = parsePlannerConfig(agentsByName.get(graphName));
            return Array.isArray(cfg.edges) ? cfg.edges : [];
        }, [agentsByName]);

        /* Changes one graph agent's edges with change(edges, E), unless it is hardcoded */
        const editRouting = useCallback(function (graphName, change) {
            const agent = agentsByName.get(graphName);
            if (!agent || agent.hardcoded) {
                if (typeof window.showNotification === 'function') window.showNotification('Cannot modify hardcoded agent', 'warning');
                return false;
            }
            const next = change(routingEdgesOf(graphName), window.MateWorkflowEdges);
            if (!next) return false;
            applyRoutingDrafts(Object.assign({}, routingDraftsRef.current, { [graphName]: next }));
            return true;
        }, [agentsByName, routingEdgesOf, applyRoutingDrafts]);

        /* The edge {from, to, route} as it is now in edges (an earlier change may have moved it) */
        function currentRef(edges, edge) {
            const match = window.MateWorkflowEdges.pairs(edges).filter(function (p) {
                return p.from === edge.from && p.to === edge.to
                    && JSON.stringify(p.route) === JSON.stringify(edge.route);
            })[0];
            return match ? match.ref : null;
        }

        const removeRoutingEdge = useCallback(function (edge) {
            editRouting(edge.agent, function (edges, E) {
                const ref = currentRef(edges, edge);
                return ref ? E.remove(edges, ref) : null;
            });
        }, [editRouting]);

        /* A drag between two nodes of one graph agent: its sub-agents, its routers and joins,
           or from the graph agent itself (START) to one of them. Null when it is not one. */
        const routingConnection = useCallback(function (sourceId, targetId) {
            const isGraph = function (name) {
                const a = agentsByName.get(name);
                return !!a && (a.type || '').toLowerCase() === 'graph';
            };
            const endpoint = function (id) {
                const node = nodes.filter(function (n) { return n.id === id; })[0];
                if (node && node.type === 'workflow') return { name: node.data.label, graphs: [node.data.agentName] };
                const agent = agentsByName.get(id);
                if (!agent) return null;
                return { name: id, graphs: (agent.parent_agents || []).filter(isGraph) };
            };
            const target = endpoint(targetId);
            if (!target) return null;
            if (isGraph(sourceId) && target.graphs.indexOf(sourceId) !== -1) {
                return { graph: sourceId, from: 'START', to: target.name };
            }
            const source = endpoint(sourceId);
            if (!source) return null;
            const graph = source.graphs.filter(function (g) { return target.graphs.indexOf(g) !== -1; })[0];
            return graph ? { graph: graph, from: source.name, to: target.name } : null;
        }, [agentsByName, nodes]);

        const discardRouting = useCallback(function () {
            routingDraftsRef.current = {};
            setRoutingDrafts({});
            setSelectedRoute(null);
            regenerateGraph(agentsByName);
        }, [agentsByName, regenerateGraph]);

        const syncFromDb = useCallback(async () => {
            if (!props.projectId) {
                return;
            }
            setLoading(true);
            try {
                const configs = await apiGetAgents(props.projectId);
                const map = normalizeAgents(configs);
                setAgentsByName(map);
                regenerateGraph(map);
                setSelectedAgentName(null);
            } catch (error) {
                console.error('[AgentVisualBuilder] Failed to sync from DB', error);
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Failed to sync agents from database', 'error');
                }
            } finally {
                setLoading(false);
            }
        }, [props.projectId, regenerateGraph]);

        // Used by ToolConfigPanel / McpConfigPanel / tool picker bridge to save a directly-provided agent object
        const handleSaveAgent = useCallback(async (updatedAgent) => {
            if (!updatedAgent || !updatedAgent.id) return;

            const description = (updatedAgent.description || '').trim();
            const instruction = (updatedAgent.instruction || '').trim();

            if (!description) {
                if (typeof window.showNotification === 'function') window.showNotification('Description is required.', 'error');
                return;
            }
            if (!instruction) {
                if (typeof window.showNotification === 'function') window.showNotification('Instruction is required.', 'error');
                return;
            }

            setSaving(true);
            try {
                await apiUpdateAgent(updatedAgent);
                await syncFromDb();
                if (typeof window.showNotification === 'function') window.showNotification('Saved');
                return true;
            } catch (error) {
                if (typeof window.showNotification === 'function') window.showNotification('Failed to save: ' + error.message, 'error');
                return false;
            } finally {
                setSaving(false);
            }
        }, [syncFromDb]);

        // The approval settings dialog (static/js/approval-settings.js) saves through handleSaveAgent
        const openApprovals = useCallback(function (agentName) {
            const agent = agentsByName.get(agentName);
            if (!agent || !window.mateApprovalSettings) return;
            window.mateApprovalSettings.open(agent, function (toolConfig) {
                return handleSaveAgent(Object.assign({}, agent, { tool_config: toolConfig }));
            });
        }, [agentsByName, handleSaveAgent]);

        // Bridge to HTML configuration modal for tools
        useEffect(() => {
            if (toolPickerModal) {
                const agent = agentsByName.get(toolPickerModal.agentName);
                if (!agent) return;

                const modal = document.getElementById('vbToolConfigModal');
                if (modal) {
                    const ta = document.getElementById('vbToolConfig');
                    if (ta) ta.value = agent.tool_config || '{}';
                    // The project whose knowledge sources the dialog lists (agent-tools.js)
                    const sources = document.getElementById('vbKnowledgeSources');
                    if (sources) sources.dataset.project = agent.project_id != null ? String(agent.project_id) : '';
                    if (window.syncJsonToToolConfig) window.syncJsonToToolConfig('vb');
                    if (window.setupToolListeners && !window.__vbToolListenersSet) {
                        window.setupToolListeners('vb');
                        window.__vbToolListenersSet = true;
                    }
                    // Escape and a click beside it close it too (dialogs.js)
                    mateDialog.open(modal, { onClose: function () { setToolPickerModal(null); } });

                    const origApply = window.__originalApplyConfigModal || window.applyConfigModal;
                    window.__originalApplyConfigModal = origApply;
                    window.applyConfigModal = function (prefix, type) {
                        if (prefix === 'vb' && type === 'ToolConfig') {
                            const newCfgStr = document.getElementById('vbToolConfig').value;
                            let newCfg = {};
                            try { newCfg = JSON.parse(newCfgStr); } catch (e) { }
                            handleSaveAgent(Object.assign({}, agent, { tool_config: JSON.stringify(newCfg) }));
                            mateDialog.close(modal);
                        } else if (origApply) {
                            origApply(prefix, type);
                        }
                    };

                    const origClose = window.__originalCloseConfigModal || window.closeConfigModal;
                    window.__originalCloseConfigModal = origClose;
                    window.closeConfigModal = function (prefix, type) {
                        if (prefix === 'vb' && type === 'ToolConfig') {
                            mateDialog.close(modal);
                        } else if (origClose) {
                            origClose(prefix, type);
                        }
                    };

                    const origReset = window.__originalResetToolConfig || window.resetToolConfig;
                    window.__originalResetToolConfig = origReset;
                    window.resetToolConfig = function (prefix) {
                        if (prefix === 'vb') {
                            const ta = document.getElementById('vbToolConfig');
                            if (ta) ta.value = '{}';
                            if (window.syncJsonToToolConfig) window.syncJsonToToolConfig('vb');
                        } else if (origReset) {
                            origReset(prefix);
                        }
                    };

                    window.toggleJsonEditor = function (textareaId, editorId) {
                        // Monaco isn't bundled in the Visual Builder — keep the plain <textarea>
                        // as the editable JSON editor instead of showing an unusable placeholder.
                        var ta = document.getElementById(textareaId);
                        var ed = document.getElementById(editorId);
                        if (ta) ta.hidden = false;
                        if (ed) ed.hidden = true;
                        if (ta) ta.focus();
                    };
                }
            }
        }, [toolPickerModal, agentsByName, handleSaveAgent]);



        useEffect(() => {
            const nodeCountEl = document.getElementById('visualNodeCount');
            const edgeCountEl = document.getElementById('visualEdgeCount');
            if (nodeCountEl) {
                nodeCountEl.textContent = String(nodes.length) + ' nodes';
            }
            if (edgeCountEl) {
                edgeCountEl.textContent = String(edges.length) + ' connections';
            }
        }, [nodes, edges]);

        useEffect(() => {
            window.visualBuilder = {
                zoomIn: function () {
                    const inst = reactFlowInstanceRef.current;
                    if (!inst) return;
                    inst.zoomTo(inst.getZoom() * 1.2);
                },
                zoomOut: function () {
                    const inst = reactFlowInstanceRef.current;
                    if (!inst) return;
                    inst.zoomTo(inst.getZoom() / 1.2);
                },
                fitView: function () {
                    const inst = reactFlowInstanceRef.current;
                    if (!inst) return;
                    inst.fitView({ padding: 0.2 });
                },
                syncFromDb: function () {
                    syncFromDb();
                },
                exportJson: async function () {
                    try {
                        const data = await apiExportAgents(props.projectId);
                        downloadJson('agents_export.json', data);
                    } catch (err) {
                        console.error('[AgentVisualBuilder] Export failed', err);
                        if (typeof window.showNotification === 'function') {
                            window.showNotification('Failed to export agents JSON', 'error');
                        }
                    }
                },
                importJson: async function (jsonData, overwrite) {
                    try {
                        await apiImportAgents(jsonData, overwrite);
                        if (typeof window.showNotification === 'function') {
                            window.showNotification('Agents imported successfully');
                        }
                        await syncFromDb();
                    } catch (err) {
                        console.error('[AgentVisualBuilder] Import failed', err);
                        if (typeof window.showNotification === 'function') {
                            window.showNotification('Failed to import agents JSON', 'error');
                        }
                    }
                },
                getSelectedNode: function () {
                    return selectedAgentName || null;
                }
            };
        }, [syncFromDb, props.projectId, selectedAgentName]);



        const onConnect = useCallback(
            async (connection) => {
                const sourceName = connection.source;
                const targetName = connection.target;
                if (!sourceName || !targetName || sourceName === targetName) {
                    return;
                }

                /* Inside a graph agent a drag is a routing edge, kept as a draft (#375) */
                const routing = routingConnection(sourceName, targetName);
                if (routing) {
                    const added = editRouting(routing.graph, function (edges, E) {
                        return E.add(edges, routing.from, routing.to);
                    });
                    if (!added && agentsByName.get(routing.graph) && !agentsByName.get(routing.graph).hardcoded
                        && typeof window.showNotification === 'function') {
                        window.showNotification('That edge is there already', 'warning');
                    }
                    return;
                }
                /* A router or join belongs to its graph agent: it has no parents or sub-agents */
                if (sourceName.indexOf('__wf__') === 0 || targetName.indexOf('__wf__') === 0) {
                    return;
                }

                const targetAgent = agentsByName.get(targetName);
                if (!targetAgent) {
                    return;
                }

                const parentAgents = Array.isArray(targetAgent.parent_agents)
                    ? targetAgent.parent_agents.slice()
                    : [];
                if (parentAgents.indexOf(sourceName) === -1) {
                    parentAgents.push(sourceName);
                } else {
                    return;
                }

                const updatedAgent = Object.assign({}, targetAgent, { parent_agents: parentAgents });
                const nextMap = new Map(agentsByName);
                nextMap.set(targetName, updatedAgent);
                setAgentsByName(nextMap);
                regenerateGraph(nextMap);

                try {
                    await apiUpdateAgent(updatedAgent);
                    if (typeof window.showNotification === 'function') {
                        window.showNotification('Connection created');
                    }
                } catch (error) {
                    console.error('[AgentVisualBuilder] Failed to persist connection', error);
                    if (typeof window.showNotification === 'function') {
                        window.showNotification('Failed to save connection', 'error');
                    }
                }
            },
            [agentsByName, regenerateGraph, routingConnection, editRouting],
        );

        const onEdgesDelete = useCallback(
            async (deletedEdges) => {
                if (!Array.isArray(deletedEdges) || deletedEdges.length === 0) {
                    return;
                }
                /* Routing edges leave the draft; the others are parents */
                deletedEdges.forEach(function (edge) {
                    if (edge.data && edge.data.routing) removeRoutingEdge(edge.data.routing);
                });
                deletedEdges = deletedEdges.filter(function (edge) { return !(edge.data && edge.data.routing); });
                if (deletedEdges.length === 0) {
                    return;
                }

                const nextMap = new Map(agentsByName);
                const affectedAgents = new Set();

                deletedEdges.forEach((edge) => {
                    const sourceName = edge.source;
                    const targetName = edge.target;
                    if (!sourceName || !targetName) return;
                    const targetAgent = nextMap.get(targetName);
                    if (!targetAgent || !Array.isArray(targetAgent.parent_agents)) return;
                    const filteredParents = targetAgent.parent_agents.filter(function (p) {
                        return p !== sourceName;
                    });
                    if (filteredParents.length !== targetAgent.parent_agents.length) {
                        const updatedAgent = Object.assign({}, targetAgent, {
                            parent_agents: filteredParents,
                        });
                        nextMap.set(targetName, updatedAgent);
                        affectedAgents.add(updatedAgent);
                    }
                });

                if (affectedAgents.size === 0) {
                    return;
                }

                setAgentsByName(nextMap);
                regenerateGraph(nextMap);

                for (const agent of affectedAgents) {
                    try {
                        await apiUpdateAgent(agent);
                    } catch (err) {
                        console.error('[AgentVisualBuilder] Failed to persist edge removal', err);
                    }
                }
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Connection(s) updated');
                }
            },
            [agentsByName, regenerateGraph, removeRoutingEdge],
        );

        const handleDeleteSpecific = useCallback(async (nodeId) => {
            // Tool node: __tool__<agentName>__<toolKey>
            if (nodeId.startsWith('__tool__')) {
                const rest = nodeId.slice('__tool__'.length);
                const sep = rest.lastIndexOf('__');
                if (sep === -1) return;
                const agentName = rest.slice(0, sep);
                const toolKey = rest.slice(sep + 2);
                const agent = agentsByName.get(agentName);
                if (!agent || agent.hardcoded) {
                    if (typeof window.showNotification === 'function') window.showNotification('Cannot modify hardcoded agent', 'warning');
                    setActiveTool('select');
                    return;
                }
                try { var tc = JSON.parse(agent.tool_config || '{}'); } catch (e) { var tc = {}; }
                delete tc[toolKey];
                setSaving(true);
                try {
                    await apiUpdateAgent(Object.assign({}, agent, { tool_config: JSON.stringify(tc) }));
                    if (typeof window.showNotification === 'function') window.showNotification('Tool removed');
                    await syncFromDb();
                } catch (err) {
                    if (typeof window.showNotification === 'function') window.showNotification('Failed to remove tool', 'error');
                } finally { setSaving(false); setActiveTool('select'); }
                return;
            }

            // MCP node: __mcp__<agentName>__<serverName>
            if (nodeId.startsWith('__mcp__')) {
                const rest = nodeId.slice('__mcp__'.length);
                const sep = rest.indexOf('__');
                if (sep === -1) return;
                const agentName = rest.slice(0, sep);
                const serverName = rest.slice(sep + 2);
                const agent = agentsByName.get(agentName);
                if (!agent || agent.hardcoded) {
                    if (typeof window.showNotification === 'function') window.showNotification('Cannot modify hardcoded agent', 'warning');
                    setActiveTool('select');
                    return;
                }
                try { var mc = JSON.parse(agent.mcp_servers_config || '{}'); } catch (e) { var mc = {}; }
                if (mc.mcpServers) delete mc.mcpServers[serverName];
                setSaving(true);
                try {
                    await apiUpdateAgent(Object.assign({}, agent, { mcp_servers_config: JSON.stringify(mc) }));
                    if (typeof window.showNotification === 'function') window.showNotification('MCP server removed');
                    await syncFromDb();
                } catch (err) {
                    if (typeof window.showNotification === 'function') window.showNotification('Failed to remove MCP server', 'error');
                } finally { setSaving(false); setActiveTool('select'); }
                return;
            }

            // Agent node
            const agent = agentsByName.get(nodeId);
            if (!agent || agent.hardcoded) {
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Cannot delete hardcoded agent', 'warning');
                }
                setActiveTool('select');
                return;
            }
            setSaving(true);
            try {
                await apiDeleteAgent(agent.id);
                if (typeof window.showNotification === 'function') window.showNotification('Agent deleted');
                if (selectedAgentName === nodeId) setSelectedAgentName(null);
                await syncFromDb();
            } catch (error) {
                console.error('[AgentVisualBuilder] Failed to delete agent', error);
                if (typeof window.showNotification === 'function') window.showNotification('Failed to delete agent', 'error');
            } finally {
                setSaving(false);
                setActiveTool('select');
            }
        }, [agentsByName, selectedAgentName, syncFromDb]);

        useEffect(() => {
            window.visualBuilderDeleteSpecific = handleDeleteSpecific;
            return () => { delete window.visualBuilderDeleteSpecific; };
        }, [handleDeleteSpecific]);

        useEffect(() => {
            window.visualBuilderSelectAgent = setSelectedAgentName;
            return () => { delete window.visualBuilderSelectAgent; };
        }, [setSelectedAgentName]);

        useEffect(() => {
            window.visualBuilderSelectAttachment = function (nodeId, type, data) {
                setSelectedAttachment({ nodeId, type, agentName: data.agentName, toolKey: data.toolKey, label: data.label });
                setSelectedAgentName(null);
            };
            return () => { delete window.visualBuilderSelectAttachment; };
        }, []);

        // Clear attachment/advanced only when a specific agent is chosen (not on deselect)
        useEffect(() => {
            if (selectedAgentName) {
                setSelectedAttachment(null);
                setSelectedRoute(null);
            }
        }, [selectedAgentName]);
        useEffect(() => {
            if (selectedAttachment) setSelectedRoute(null);
        }, [selectedAttachment]);

        /* Save routing: each changed graph agent's planner_config with its new edges, its other keys as saved */
        const saveRouting = useCallback(async function () {
            const drafts = routingDraftsRef.current;
            const names = Object.keys(drafts);
            if (!names.length) return;
            setSaving(true);
            const left = Object.assign({}, drafts);
            try {
                for (const name of names) {
                    const agent = agentsByName.get(name);
                    if (!agent) { delete left[name]; continue; }
                    const cfg = parsePlannerConfig(agent);
                    cfg.edges = drafts[name];
                    await apiUpdateAgent(Object.assign({}, agent, { planner_config: JSON.stringify(cfg) }));
                    delete left[name];
                }
                if (typeof window.showNotification === 'function') window.showNotification('Routing saved');
            } catch (error) {
                if (typeof window.showNotification === 'function') window.showNotification('Routing not saved: ' + error.message, 'error');
            } finally {
                routingDraftsRef.current = left;
                setRoutingDrafts(left);
                setSaving(false);
                await syncFromDb();
            }
        }, [agentsByName, syncFromDb]);

        const onNodeClick = useCallback((_event, node) => {
            if (!node || !node.id) return;
            const currentTool = activeToolRef.current;
            const isAttachment = node.id.startsWith('__tool__') || node.id.startsWith('__mcp__');

            if (currentTool === 'delete') {
                // delete handled in node's own onClick
                return;
            }

            if (currentTool === 'tool' && !isAttachment) {
                // Open tool picker for this agent
                setActiveTool('select');
                setToolPickerModal({ agentName: node.id });
                return;
            }

            if (currentTool === 'mcp' && !isAttachment) {
                // Open MCP add modal for this agent
                setActiveTool('select');
                setMcpAddModal({ agentName: node.id });
                return;
            }

            // select mode
            if (isAttachment) {
                // handled in node's own onClick via window.visualBuilderSelectAttachment
            } else {
                setSelectedAgentName(node.id);
            }
        }, []);

        const onEdgeClick = useCallback((event, edge) => {
            const currentTool = activeToolRef.current;
            const routing = edge.data && edge.data.routing;
            if (routing) {
                event.stopPropagation();
                if (currentTool === 'delete') {
                    removeRoutingEdge(routing);
                    setActiveTool('select');
                } else if (currentTool === 'select') {
                    setSelectedRoute(routing);
                    setSelectedAgentName(null);
                    setSelectedAttachment(null);
                }
                return;
            }
            if (currentTool === 'delete') {
                event.stopPropagation();
                const sourceName = edge.source;
                const targetName = edge.target;
                const targetAgent = agentsByName.get(targetName);
                if (!targetAgent || targetAgent.hardcoded) {
                    if (typeof window.showNotification === 'function') window.showNotification('Cannot modify hardcoded agent', 'warning');
                    return;
                }
                const parents = Array.isArray(targetAgent.parent_agents) ? targetAgent.parent_agents : [];
                const newParents = parents.filter(function (p) { return p !== sourceName; });
                if (newParents.length === parents.length) return;

                const updatedAgent = Object.assign({}, targetAgent, { parent_agents: newParents });
                setSaving(true);
                apiUpdateAgent(updatedAgent).then(function () {
                    if (typeof window.showNotification === 'function') window.showNotification('Connection deleted');
                    syncFromDb();
                }).catch(function (err) {
                    console.error('Failed to delete connection', err);
                    if (typeof window.showNotification === 'function') window.showNotification('Failed to delete connection', 'error');
                }).finally(function () {
                    setSaving(false);
                });
                setActiveTool('select');
            }
        }, [agentsByName, syncFromDb, removeRoutingEdge]);

        const onPaneClick = useCallback((event) => {
            const currentTool = activeToolRef.current;
            if (currentTool === 'agent') {
                const inst = reactFlowInstanceRef.current;
                if (!inst) return;

                const pos = inst.screenToFlowPosition({ x: event.clientX, y: event.clientY });

                setActiveTool('select');
                setCreateModal({ flowPos: pos });
            } else if (currentTool === 'select') {
                setSelectedAgentName(null);
                setSelectedRoute(null);
            }
        }, [props.projectId, agentsByName, syncFromDb]);

        const onSelectionChange = useCallback((params) => {
            if (!params || !Array.isArray(params.nodes)) return;
            // Ignore tool/MCP attachment nodes — their own onClick handles selection
            const agentNodes = params.nodes.filter(function (n) {
                return n.id && !n.id.startsWith('__tool__') && !n.id.startsWith('__mcp__');
            });
            if (agentNodes.length > 0) {
                setSelectedAgentName(agentNodes[0].id);
            } else if (params.nodes.length === 0) {
                // Nothing selected at all
                setSelectedAgentName(null);
            }
            // If only attachment nodes are selected, leave selectedAgentName unchanged
        }, []);

        const selectedAgent = selectedAgentName ? agentsByName.get(selectedAgentName) : null;

        const [draftAgent, setDraftAgent] = useState(selectedAgent || null);

        useEffect(() => {
            setDraftAgent(selectedAgent || null);
        }, [selectedAgentName, agentsByName, selectedAgent]);

        const handleDraftChange = useCallback((updated) => {
            setDraftAgent(updated);
        }, []);

        const handleSave = useCallback(async () => {
            if (!draftAgent || !draftAgent.id) {
                return;
            }
            if (draftAgent.model_name === window.mateModelChoice.PREFIX) {
                if (typeof window.showNotification === 'function') window.showNotification('Choose a model group, or a model.', 'error');
                return;
            }
            setSaving(true);
            try {
                await apiUpdateAgent(draftAgent);
                const nextMap = new Map(agentsByName);
                nextMap.set(draftAgent.name, draftAgent);
                setAgentsByName(nextMap);
                regenerateGraph(nextMap);
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Agent updated');
                }
            } catch (error) {
                console.error('[AgentVisualBuilder] Failed to save agent', error);
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Not saved: ' + error.message, 'error');
                }
            } finally {
                setSaving(false);
            }
        }, [draftAgent, agentsByName, regenerateGraph]);

        const handleDelete = useCallback(async () => {
            if (!draftAgent || !draftAgent.id) {
                return;
            }
            const confirmDelete = window.confirm(
                'Are you sure you want to delete agent "' + draftAgent.name + '"?',
            );
            if (!confirmDelete) return;
            setSaving(true);
            try {
                await apiDeleteAgent(draftAgent.id);
                const nextMap = new Map(agentsByName);
                nextMap.delete(draftAgent.name);
                setAgentsByName(nextMap);
                regenerateGraph(nextMap);
                setSelectedAgentName(null);
                setDraftAgent(null);
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Agent deleted');
                }
            } catch (error) {
                console.error('[AgentVisualBuilder] Failed to delete agent', error);
                if (typeof window.showNotification === 'function') {
                    window.showNotification('Failed to delete agent', 'error');
                }
            } finally {
                setSaving(false);
            }
        }, [draftAgent, agentsByName, regenerateGraph]);

        /* handleSaveAgent was moved up to before the toolPickerModal useEffect */

        return React.createElement(
            'div',
            { className: 'vb-layout' },
            React.createElement(
                'div',
                {
                    className: 'vb-board',
                },
                React.createElement(
                    'div',
                    {
                        className: 'vb-bar',
                    },
                    React.createElement(
                        'div',
                        { className: 'm-row' },
                        React.createElement(
                            'span',
                            null,
                            String(nodes.length) + ' nodes, ' + String(edges.length) + ' connections',
                        ),
                        loading &&
                        React.createElement(
                            'span',
                            { className: 'm-tone-accent' },
                            'Syncing…',
                        ),
                    ),
                    React.createElement(
                        'div',
                        { className: 'vb-bar-actions' },
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-ghost vb-btn vb-btn-icon',
                                onClick: function () {
                                    const inst = reactFlowInstanceRef.current;
                                    if (!inst) return;
                                    inst.zoomTo(inst.getZoom() * 1.2);
                                },
                                title: 'Zoom in',
                            },
                            React.createElement('i', { className: 'fas fa-plus' }),
                        ),
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-ghost vb-btn vb-btn-icon',
                                onClick: function () {
                                    const inst = reactFlowInstanceRef.current;
                                    if (!inst) return;
                                    inst.zoomTo(inst.getZoom() / 1.2);
                                },
                                title: 'Zoom out',
                            },
                            React.createElement('i', { className: 'fas fa-minus' }),
                        ),
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-ghost vb-btn vb-btn-icon',
                                onClick: function () {
                                    const inst = reactFlowInstanceRef.current;
                                    if (!inst) return;
                                    inst.fitView({ padding: 0.2 });
                                },
                                title: 'Fit to view',
                            },
                            React.createElement('i', { className: 'fas fa-expand-arrows-alt' }),
                        ),
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-secondary vb-btn',
                                disabled: !props.projectId || loading,
                                onClick: syncFromDb,
                            },
                            React.createElement('i', { className: 'fas fa-sync-alt' }),
                            'Sync',
                        ),
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-secondary vb-btn',
                                disabled: !props.projectId,
                                onClick: function () {
                                    apiExportAgents(props.projectId)
                                        .then(function (data) {
                                            downloadJson('agents_export.json', data);
                                        })
                                        .catch(function (err) {
                                            console.error('[AgentVisualBuilder] Export failed', err);
                                            if (typeof window.showNotification === 'function') {
                                                window.showNotification('Failed to export agents JSON', 'error');
                                            }
                                        });
                                },
                            },
                            React.createElement('i', { className: 'fas fa-download' }),
                            'Export',
                        ),
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-secondary vb-btn',
                                disabled: !props.projectId,
                                onClick: function () {
                                    var input = document.createElement('input');
                                    input.type = 'file';
                                    input.accept = 'application/json';
                                    input.onchange = function (event) {
                                        var file = event.target.files && event.target.files[0];
                                        if (!file) return;
                                        var reader = new FileReader();
                                        reader.onload = function (e) {
                                            try {
                                                var text = e.target && e.target.result ? String(e.target.result) : '';
                                                var json = JSON.parse(text);
                                                apiImportAgents(json, false)
                                                    .then(function () {
                                                        if (typeof window.showNotification === 'function') {
                                                            window.showNotification('Agents imported successfully');
                                                        }
                                                        return syncFromDb();
                                                    })
                                                    .catch(function (err) {
                                                        console.error('[AgentVisualBuilder] Import failed', err);
                                                        if (typeof window.showNotification === 'function') {
                                                            window.showNotification('Failed to import agents JSON', 'error');
                                                        }
                                                    });
                                            } catch (err) {
                                                console.error('[AgentVisualBuilder] Invalid JSON file', err);
                                                if (typeof window.showNotification === 'function') {
                                                    window.showNotification('Invalid JSON file', 'error');
                                                }
                                            }
                                        };
                                        reader.readAsText(file);
                                    };
                                    input.click();
                                },
                            },
                            React.createElement('i', { className: 'fas fa-upload' }),
                            'Import',
                        ),
                        React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-secondary vb-btn',
                                disabled: !props.projectId,
                                onClick: function () {
                                    let rootAgent = (window.visualBuilder && typeof window.visualBuilder.getSelectedNode === 'function') ? window.visualBuilder.getSelectedNode() : null;

                                    if (!rootAgent) {
                                        let rootAgents = (Array.from(agentsByName.values()) || []).filter(a => !a.parent_agents || (Array.isArray(a.parent_agents) && a.parent_agents.length === 0));
                                        if (rootAgents.length === 1) {
                                            rootAgent = rootAgents[0].name;
                                        } else {
                                            if (typeof window.showNotification === 'function') window.showNotification('Please select a root agent node in the graph first.', 'warning');
                                            return;
                                        }
                                    }
                                    
                                    if (typeof window.openAgentChat === 'function') {
                                        window.openAgentChat(rootAgent);
                                    } else {
                                        if (typeof window.showNotification === 'function') window.showNotification('Chat initialization failed. Please refresh.', 'error');
                                    }
                                },
                            },
                            React.createElement('i', { className: 'fas fa-comments' }),
                            'Chat',
                        ),
                        Replay ? React.createElement(
                            'button',
                            {
                                type: 'button',
                                className: 'm-btn m-btn-secondary vb-btn',
                                'aria-pressed': replayOpen,
                                title: 'Replay a traced session on the canvas',
                                onClick: function () { setReplayOpen(!replayOpen); },
                            },
                            React.createElement('i', { className: 'fas fa-film' }),
                            'Replay',
                        ) : null,
                    ),
                ),
                /* Routing drawn on the canvas and not saved yet (#375) */
                Object.keys(routingDrafts).length ? React.createElement(
                    'div',
                    { className: 'm-notice m-notice-warning vb-routing-bar', role: 'status' },
                    React.createElement('i', { className: 'fas fa-route', 'aria-hidden': 'true' }),
                    React.createElement('p', null,
                        'Routing changed in ' + Object.keys(routingDrafts).join(', ') + ', not saved yet.',
                        Object.keys(routingDrafts).filter(function (name) {
                            return !window.MateWorkflowEdges.pairs(routingDrafts[name]).some(function (p) { return p.from === 'START'; });
                        }).map(function (name) {
                            return ' ' + name + ' has no edge from START, so it would not start: draw one from ' + name + ' to the sub-agent that goes first.';
                        }).join(''),
                    ),
                    React.createElement('div', { className: 'm-row vb-routing-actions' },
                        React.createElement('button', { type: 'button', className: 'm-btn m-btn-secondary m-btn-sm', onClick: discardRouting, disabled: saving }, 'Discard'),
                        React.createElement('button', { type: 'button', className: 'm-btn m-btn-primary m-btn-sm', onClick: saveRouting, disabled: saving }, 'Save routing'),
                    ),
                ) : null,
                replayOpen && Replay ? React.createElement(Replay.ReplayBar, {
                    canvasAgents: canvasAgents,
                    initialSessionId: replaySessionId,
                    projectId: props.projectId,
                    onFrame: onReplayFrame,
                    onClose: function () { setReplayOpen(false); },
                }) : null,
                React.createElement(
                    'div',
                    { className: 'vb-stage cursor-tool-' + activeTool },
                    React.createElement(
                        ReactFlowComponent,
                        {
                            nodes: displayNodes,
                            edges: displayEdges,
                            nodeTypes: nodeTypes,
                            onNodesChange: onNodesChange,
                            onEdgesChange: onEdgesChange,
                            onConnect: onConnect,
                            onEdgesDelete: onEdgesDelete,
                            onNodeClick: onNodeClick,
                            onEdgeClick: onEdgeClick,
                            onPaneClick: onPaneClick,
                            onSelectionChange: onSelectionChange,
                            fitView: true,
                            nodesDraggable: activeTool === 'select',
                            nodesConnectable: activeTool === 'select',
                            elementsSelectable: activeTool === 'select',
                            selectNodesOnDrag: activeTool === 'select',
                            panOnScroll: true,
                            zoomOnScroll: true,
                            onInit: function (instance) {
                                reactFlowInstanceRef.current = instance;
                                setTimeout(function () {
                                    instance.fitView({ padding: 0.3 });
                                }, 100);
                            },
                        },
                        React.createElement(MiniMap, { position: 'top-right', style: { width: 150, height: 100 } }),
                        React.createElement(Background, { gap: 16, color: '#9ca3af' }),
                        React.createElement(Controls, null),

                        /* Excalidraw-style Floating Toolbar */
                        React.createElement(
                            'div',
                            { className: 'floating-toolbar' },
                            React.createElement('button', {
                                className: 'tool-btn ' + (activeTool === 'select' ? 'active' : ''),
                                onClick: function () { setActiveTool('select'); },
                                title: 'Select (V)'
                            }, React.createElement('i', { className: 'fas fa-mouse-pointer' }), ' Select'),
                            React.createElement('button', {
                                className: 'tool-btn ' + (activeTool === 'agent' ? 'active' : ''),
                                onClick: function () { setActiveTool('agent'); },
                                title: 'Add Agent (A)'
                            }, React.createElement('i', { className: 'fas fa-plus-square' }), ' Agent'),
                            React.createElement('button', {
                                className: 'tool-btn ' + (activeTool === 'tool' ? 'active' : ''),
                                onClick: function () { setActiveTool('tool'); },
                                title: 'Add Tool to Agent — click an agent node',
                                style: { color: activeTool === 'tool' ? '#fde68a' : undefined },
                            }, React.createElement('i', { className: 'fas fa-wrench' }), ' Tool'),
                            React.createElement('button', {
                                className: 'tool-btn ' + (activeTool === 'mcp' ? 'active' : ''),
                                onClick: function () { setActiveTool('mcp'); },
                                title: 'Add MCP Server to Agent — click an agent node',
                                style: { color: activeTool === 'mcp' ? '#c4b5fd' : undefined },
                            }, React.createElement('i', { className: 'fas fa-plug' }), ' MCP'),
                            React.createElement('button', {
                                className: 'tool-btn ' + (activeTool === 'delete' ? 'active alert' : ''),
                                onClick: function () { setActiveTool('delete'); },
                                title: 'Delete Node (Del)'
                            }, React.createElement('i', { className: 'fas fa-eraser' }), ' Delete')
                        )
                    ),
                ),
            ),
            /* ── Right panel: routes between agent config / tool config / mcp config ── */
            React.createElement(
                'div',
                {
                    className: 'vb-side',
                },
                /* Panel header */
                React.createElement(
                    'div',
                    { className: 'vb-side-head' },
                    React.createElement(
                        'h3',
                        { className: 'm-section-title' },
                        selectedAttachment
                            ? (selectedAttachment.type === 'tool' ? 'Tool Settings' : 'MCP Settings')
                            : (selectedRoute ? 'Routing Edge' : 'Agent Configuration'),
                    ),
                    React.createElement(
                        'span',
                        { className: 'm-hint vb-truncate vb-side-sub' },
                        selectedAttachment
                            ? selectedAttachment.label
                            : (selectedRoute ? selectedRoute.agent : (selectedAgent ? selectedAgent.name : 'No agent selected')),
                    ),
                ),
                /* Tool settings panel */
                selectedAttachment && selectedAttachment.type === 'tool' &&
                React.createElement(ToolConfigPanel, {
                    attachment: selectedAttachment,
                    agent: agentsByName.get(selectedAttachment.agentName) || null,
                    onClose: function () { setSelectedAttachment(null); setSelectedAgentName(selectedAttachment.agentName); },
                    onOpenToolPicker: function (agentName) { setToolPickerModal({ agentName: agentName }); },
                    saving: saving,
                }),
                /* MCP settings panel */
                selectedAttachment && selectedAttachment.type === 'mcp' &&
                React.createElement(McpConfigPanel, {
                    attachment: selectedAttachment,
                    agent: agentsByName.get(selectedAttachment.agentName) || null,
                    onClose: function () { setSelectedAttachment(null); setSelectedAgentName(selectedAttachment.agentName); },
                    onSaveAgent: handleSaveAgent,
                    saving: saving,
                }),
                /* A routing edge of a graph agent */
                !selectedAttachment && selectedRoute &&
                React.createElement(RouteEdgePanel, {
                    edge: selectedRoute,
                    readOnly: !!(agentsByName.get(selectedRoute.agent) || {}).hardcoded,
                    onClose: function () { setSelectedRoute(null); },
                    onApply: function (route) {
                        const edge = selectedRoute;
                        editRouting(edge.agent, function (edges, E) {
                            const ref = currentRef(edges, edge);
                            return ref ? E.setRoute(edges, ref, route) : null;
                        });
                    },
                    onDelete: function () { removeRoutingEdge(selectedRoute); },
                }),
                /* Basic config panel */
                !selectedAttachment && !selectedRoute &&
                React.createElement(ConfigPanel, {
                    agent: draftAgent,
                    onChange: handleDraftChange,
                    onSave: handleSave,
                    onDelete: handleDelete,
                    saving: saving,
                    projectId: props.projectId,
                    onAdvancedSetup: function () {
                        // The agent page, whose back link returns to the canvas
                        if (draftAgent && draftAgent.id) {
                            window.location.href = '/dashboard/agents/' + encodeURIComponent(draftAgent.name) + '?back=visual';
                        }
                    },
                    onOpenToolPicker: function (agentName) { setToolPickerModal({ agentName: agentName }); },
                    onOpenApprovals: openApprovals,
                    onSelectMcpServer: function (serverName) {
                        if (!draftAgent) return;
                        setSelectedAttachment({ nodeId: '__mcp__' + draftAgent.name + '__' + serverName, type: 'mcp', agentName: draftAgent.name, label: serverName });
                        setSelectedAgentName(null);
                    },
                    onAddMcpServer: function (agentName) { setMcpAddModal({ agentName: agentName }); },
                    onOpenFileSearch: function () {
                        if (!draftAgent) return;
                        var nameInput = document.getElementById('vbName');
                        var projectInput = document.getElementById('vbProject');
                        if (nameInput) nameInput.value = draftAgent.name;
                        if (projectInput) projectInput.value = String(draftAgent.project_id || '');
                        if (typeof window.openFileSearchModal === 'function') {
                            window.openFileSearchModal('vb');
                        }
                    },
                }),
            ),
            /* Agent create modal */
            createModal && React.createElement(AgentCreateModal, {
                onSubmit: async function (name) {
                    setCreateModal(null);
                    if (agentsByName.has(name)) {
                        if (typeof window.showNotification === 'function') window.showNotification('Agent already exists', 'error');
                        return;
                    }
                    const agent = {
                        id: null, name: name, type: 'llm',
                        project_id: props.projectId,
                        model_name: '',
                        description: 'Description for ' + name,
                        instruction: 'Instruction for ' + name,
                        parent_agents: [], allowed_for_roles: '["user","admin"]',
                        tool_config: '{}', mcp_servers_config: '{}',
                        planner_config: '{}', generate_content_config: '{}',
                        input_schema: '{}', output_schema: '{}',
                        include_contents: '', guardrail_config: '{}',
                        max_iterations: '', disabled: false, hardcoded: false, expose_as_model: false, debug_mode: false,
                    };
                    setSaving(true);
                    try {
                        await apiCreateAgent(agent);
                        if (typeof window.showNotification === 'function') window.showNotification('Agent created');
                        await syncFromDb();
                    } catch (error) {
                        console.error('[AgentVisualBuilder] Failed to create agent', error);
                        if (typeof window.showNotification === 'function') window.showNotification('Failed to create agent', 'error');
                    } finally {
                        setSaving(false);
                    }
                },
                onCancel: function () { setCreateModal(null); },
            }),
            /* Tool picker modal is now rendered using HTML config_modals macro and triggered via effect */
            /* MCP add modal */
            mcpAddModal && React.createElement(McpAddModal, {
                agentName: mcpAddModal.agentName,
                onSave: async function (serverName, serverCfg) {
                    setMcpAddModal(null);
                    const agent = agentsByName.get(mcpAddModal.agentName);
                    if (!agent) return;
                    const allMcp = parseJson(agent.mcp_servers_config);
                    if (!allMcp.mcpServers) allMcp.mcpServers = {};
                    allMcp.mcpServers[serverName] = serverCfg;
                    await handleSaveAgent(Object.assign({}, agent, { mcp_servers_config: JSON.stringify(allMcp) }));
                },
                onCancel: function () { setMcpAddModal(null); },
            }),

        );
    }

    function bootstrap() {
        const container = document.getElementById('agentVisualRoot');
        if (!container) {
            return;
        }
        const initial = readInitialState();
        if (!initial.selectedProjectId) {
            if (typeof window.showNotification === 'function') {
                window.showNotification('Select a project on the Agents page, then open the visual builder.', 'info');
            }
        }
        const rootElement = React.createElement(AgentsVisualBuilderApp, {
            configs: initial.configs,
            projectId: initial.selectedProjectId,
        });
        ReactDOM.createRoot(container).render(rootElement);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bootstrap);
    } else {
        bootstrap();
    }
})();

