/**
 * A graph agent's routing edges (planner_config.edges), as the Visual Builder edits them.
 *
 * The format (docs/user/workflow-agents.md): a list entry is a chain, ["a", "b", "c"];
 * a dict entry is {"from", "to", "route"}, where "to" and "route" may be lists. Every
 * function here takes the edges and returns new ones; the entries it doesn't touch are
 * kept as they were, list chains included.
 *
 * pairs(edges) gives one {from, to, route, ref} per drawn edge. ref says where the edge
 * is: {entry, chain} for the step chain[k] -> chain[k+1] of a list entry, {entry, target}
 * for one target of a dict whose "to" is a list, {entry} for a dict with one target.
 *
 * Exposes window.MateWorkflowEdges = { pairs, add, setRoute, remove, routeLabel, parseRoute, DEFAULT }.
 */
(function (root) {
    'use strict';

    var DEFAULT = '__DEFAULT__';

    function copy(edges) {
        return JSON.parse(JSON.stringify(Array.isArray(edges) ? edges : []));
    }

    function pairs(edges) {
        var out = [];
        (Array.isArray(edges) ? edges : []).forEach(function (edge, entry) {
            if (Array.isArray(edge)) {
                for (var k = 0; k < edge.length - 1; k++) {
                    out.push({ from: edge[k], to: edge[k + 1], route: null, ref: { entry: entry, chain: k } });
                }
            } else if (edge && typeof edge === 'object' && edge.from && edge.to) {
                var route = edge.route != null ? edge.route : null;
                if (Array.isArray(edge.to)) {
                    edge.to.forEach(function (to, target) {
                        out.push({ from: edge.from, to: to, route: route, ref: { entry: entry, target: target } });
                    });
                } else {
                    out.push({ from: edge.from, to: edge.to, route: route, ref: { entry: entry } });
                }
            }
        });
        return out;
    }

    /** The edges with the one at ref as a dict entry of its own; returns {edges, index}. */
    function isolate(edges, ref) {
        var next = copy(edges);
        var entry = next[ref.entry];
        if (Array.isArray(entry) && ref.chain != null) {
            var k = ref.chain;
            var parts = [];
            var before = entry.slice(0, k + 1);
            var after = entry.slice(k + 1);
            if (before.length >= 2) parts.push(before);
            var index = ref.entry + parts.length;
            parts.push({ from: entry[k], to: entry[k + 1] });
            if (after.length >= 2) parts.push(after);
            next.splice.apply(next, [ref.entry, 1].concat(parts));
            return { edges: next, index: index };
        }
        if (entry && Array.isArray(entry.to) && ref.target != null) {
            if (entry.to.length === 1) {
                entry.to = entry.to[0];
                return { edges: next, index: ref.entry };
            }
            var single = { from: entry.from, to: entry.to[ref.target] };
            if (entry.route != null) single.route = copy([entry.route])[0];
            entry.to.splice(ref.target, 1);
            if (entry.to.length === 1) entry.to = entry.to[0];
            next.splice(ref.entry + 1, 0, single);
            return { edges: next, index: ref.entry + 1 };
        }
        return { edges: next, index: ref.entry };
    }

    /** A new edge, with no route; null when the same edge without a route is there already. */
    function add(edges, from, to) {
        var exists = pairs(edges).some(function (p) {
            return p.from === from && p.to === to && p.route == null;
        });
        if (exists) return null;
        var next = copy(edges);
        next.push({ from: from, to: to });
        return next;
    }

    /** route: a string, a list of strings, DEFAULT, or null/'' to clear it. */
    function setRoute(edges, ref, route) {
        var isolated = isolate(edges, ref);
        var entry = isolated.edges[isolated.index];
        var empty = route == null || route === '' || (Array.isArray(route) && !route.length);
        if (empty) delete entry.route;
        else entry.route = route;
        return isolated.edges;
    }

    function remove(edges, ref) {
        var next = copy(edges);
        var entry = next[ref.entry];
        if (Array.isArray(entry) && ref.chain != null) {
            var parts = [entry.slice(0, ref.chain + 1), entry.slice(ref.chain + 1)]
                .filter(function (part) { return part.length >= 2; });
            next.splice.apply(next, [ref.entry, 1].concat(parts));
        } else if (entry && Array.isArray(entry.to) && ref.target != null) {
            entry.to.splice(ref.target, 1);
            if (!entry.to.length) next.splice(ref.entry, 1);
            else if (entry.to.length === 1) entry.to = entry.to[0];
        } else {
            next.splice(ref.entry, 1);
        }
        return next;
    }

    function routeLabel(route) {
        if (route == null) return '';
        if (Array.isArray(route)) return route.join(', ');
        return route === DEFAULT ? 'default' : String(route);
    }

    /** What a person typed: "a, b" is a list of routes, "" none. */
    function parseRoute(text) {
        var parts = String(text || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
        if (!parts.length) return null;
        return parts.length === 1 ? parts[0] : parts;
    }

    var api = { pairs: pairs, add: add, setRoute: setRoute, remove: remove,
                routeLabel: routeLabel, parseRoute: parseRoute, DEFAULT: DEFAULT };
    root.MateWorkflowEdges = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
