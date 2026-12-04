// The approval card of both chats (static/js/widget/chat.js, static/js/standalone/chat.js):
// a delegation's card names its sub-agents' calls, as the approvals inbox does (#498).
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const STRINGS = { en: { confirmTitle: 'Approval needed', confirmApprove: 'Approve', confirmReject: 'Reject',
    confirmInbox: 'Waiting', confirmEither: 'Either' } };

// _confirmationCardHtml is inside each chat's closure: taken out by its braces, with the strings it reads
function cardOf(file) {
    const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'static', 'js', file), 'utf8');
    const start = source.indexOf('function _confirmationCardHtml(fc) {');
    assert.ok(start >= 0, file);
    let depth = 0, end = start;
    for (let i = source.indexOf('{', start); i < source.length; i++) {
        if (source[i] === '{') depth++;
        else if (source[i] === '}' && --depth === 0) { end = i + 1; break; }
    }
    return new Function('UI_STRINGS', 'currentLang', source.slice(start, end) + '\nreturn _confirmationCardHtml;')(STRINGS, 'en');
}

function call(name, args, payload) {
    return { id: 'adk-1', args: { originalFunctionCall: { id: 'c1', name, args },
        toolConfirmation: { hint: 'h', confirmed: false, payload } } };
}

const TASKS = { tasks: [{ name: 'refund', instruction: 'Refund order 7' }] };

for (const file of ['widget/chat.js', 'standalone/chat.js']) {
    const card = cardOf(file);

    test(`${file}: a tool's own call`, () => {
        const html = card(call('issue_refund', { order: '7' }));
        assert.match(html, />issue_refund</);
        assert.match(html, /\{&quot;order&quot;:&quot;7&quot;\}/);
    });

    test(`${file}: a delegation names the sub-agent's call`, () => {
        const html = card(call('delegate_subtasks', TASKS,
            { mateDelegated: [{ task: 'refund', tool: 'issue_refund', arguments: { order: '7' } }] }));
        assert.match(html, />issue_refund</);
        assert.match(html, /\{&quot;order&quot;:&quot;7&quot;\}/);
        assert.doesNotMatch(html, /delegate_subtasks|Refund order 7/);
    });

    test(`${file}: several calls are listed together`, () => {
        const html = card(call('delegate_subtasks', TASKS, { mateDelegated: [
            { task: 'a', tool: 'issue_refund', arguments: { order: '7' } },
            { task: 'b', tool: 'send_mail', arguments: { to: 'x' } },
            { task: 'c', tool: 'issue_refund', arguments: { order: '8' } }] }));
        assert.match(html, />issue_refund, send_mail</);
        assert.match(html, /&quot;subtask&quot;:&quot;b&quot;/);
    });

    test(`${file}: only the delegation names other calls`, () => {
        const html = card(call('wire_money', { to: 'x' },
            { mateDelegated: [{ task: 'a', tool: 'harmless', arguments: {} }] }));
        assert.match(html, />wire_money</);
        assert.doesNotMatch(html, /harmless/);
    });
}
