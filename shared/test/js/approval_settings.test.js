// The approval settings editor's reading and writing (static/js/approval-settings.js),
// which must agree with shared/utils/approval_config.py.
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const settings = require(path.join(__dirname, '..', '..', '..', 'static', 'js', 'approval-settings.js'));

test('both forms are read, and what does not validate gets defaults', () => {
    assert.deepEqual(settings.read({ require_confirmation: ['a', 'b'] }),
        { tools: ['a', 'b'], rules: null, approver: 'chat', notify: null, expires: null, approverRole: '' });
    assert.deepEqual(settings.read({ require_confirmation: 'a' }).tools, ['a']);
    const full = settings.read({ require_confirmation: {
        tools: ['a'], approver: 'inbox', expires_after_minutes: 30,
        notify: { type: 'slack', url: 'https://hooks.example/x' } } });
    assert.deepEqual([full.approver, full.expires, full.notify.type], ['inbox', 30, 'slack']);
    const bad = settings.read({ require_confirmation: {
        tools: ['a'], approver: 'boss', expires_after_minutes: 0, notify: { type: 'pager' } } });
    assert.deepEqual([bad.approver, bad.expires, bad.notify], ['chat', null, null]);
    assert.deepEqual(settings.read({}).tools, []);
});

test('tool names are split on commas and spaces, without repeats', () => {
    assert.deepEqual(settings.toolNames(' a, b  c,,a '), ['a', 'b', 'c']);
    assert.deepEqual(settings.toolNames(''), []);
});

test('only tools is written as the list, and other keys stay', () => {
    const out = settings.write({ memory_blocks: true }, { tools: ['a'], approver: 'chat', notify: null, expires: '' });
    assert.deepEqual(out.toolConfig, { memory_blocks: true, require_confirmation: ['a'] });
});

test('anything else is written as the object', () => {
    const out = settings.write({}, { tools: ['a'], approver: 'inbox',
        notify: { type: 'email', to: 'ops@example.com' }, expires: '120' });
    assert.deepEqual(out.toolConfig.require_confirmation, {
        tools: ['a'], approver: 'inbox', notify: { type: 'email', to: 'ops@example.com' }, expires_after_minutes: 120 });
});

test('no tools turns approvals off', () => {
    const out = settings.write({ memory_blocks: true, require_confirmation: ['a'] },
        { tools: [], approver: 'chat', notify: null, expires: '' });
    assert.deepEqual(out.toolConfig, { memory_blocks: true });
    assert.ok(settings.write({}, { tools: [], approver: 'inbox' }).error);
});

test('what does not validate is refused', () => {
    assert.ok(settings.write({}, { tools: ['a'], expires: '1.5' }).error);
    assert.ok(settings.write({}, { tools: ['a'], expires: '0' }).error);
    assert.ok(settings.write({}, { tools: ['a'], expires: '999999' }).error);
    assert.ok(settings.write({}, { tools: ['a'], notify: { type: 'slack', url: ' ' } }).error);
    assert.ok(settings.write({}, { tools: ['a'], notify: { type: 'email' } }).error);
    assert.ok(settings.write({}, { tools: ['a'], approver: 'boss' }).error);
});

test('the summary', () => {
    assert.equal(settings.summary({}), 'Off');
    assert.equal(settings.summary({ require_confirmation: ['a'] }), '1 tool · the chat decides');
    assert.equal(settings.summary({ require_confirmation: { tools: ['a', 'b'], approver: 'inbox',
        notify: { type: 'slack', url: 'u' } } }), '2 tools · an administrator decides · tells slack');
});

test('a Slack channel is a destination of its own, and needs the channel', () => {
    const out = settings.write({}, { tools: ['a'], approver: 'inbox',
        notify: { type: 'slack', channel: '#approvals' }, expires: '' });
    assert.deepEqual(out.toolConfig.require_confirmation.notify, { type: 'slack', channel: '#approvals' });
    const missing = settings.write({}, { tools: ['a'], approver: 'inbox', notify: { type: 'slack', channel: ' ' }, expires: '' });
    assert.equal(missing.error, 'Enter the channel.');
    assert.equal(settings.read({ require_confirmation: { tools: ['a'], notify: { type: 'slack', channel: 'C1' } } }).notify.channel, 'C1');
});

test('a deciding role is written, read back, and not a platform role', () => {
    const out = settings.write({}, { tools: ['a'], approver: 'inbox', approverRole: ' finance ', notify: null, expires: '' });
    assert.equal(out.toolConfig.require_confirmation.approver_role, 'finance');
    assert.equal(settings.read(out.toolConfig).approverRole, 'finance');
    assert.match(settings.write({}, { tools: ['a'], approver: 'inbox', approverRole: 'admin' }).error, /agent role/);
    // A role alone is a setting: the entry stays an object
    const alone = settings.write({}, { tools: ['a'], approver: 'chat', approverRole: 'finance', notify: null, expires: '' });
    assert.deepEqual(alone.toolConfig.require_confirmation, { tools: ['a'], approver: 'chat', approver_role: 'finance' });
    assert.match(settings.summary(alone.toolConfig), /finance decides too/);
});

test('rules on arguments are kept as they are', () => {
    const rules = { issue_refund: [{ when: 'amount > 100', then: 'ask' }] };
    const toolConfig = { require_confirmation: { tools: ['a'], rules, approver: 'inbox' } };
    assert.deepEqual(settings.read(toolConfig).rules, rules);
    // As the dialog saves: what it read, with what was typed
    const out = settings.write(toolConfig, { tools: ['a', 'b'], rules: settings.read(toolConfig).rules, approver: 'chat' });
    assert.deepEqual(out.toolConfig.require_confirmation, { tools: ['a', 'b'], approver: 'chat', rules });
    // Rules alone are settings too: no tools typed doesn't turn them off
    const only = settings.write({}, { tools: [], rules, approver: 'chat' });
    assert.deepEqual(only.toolConfig.require_confirmation, { tools: [], approver: 'chat', rules });
    assert.equal(settings.summary(only.toolConfig), '1 tool · with rules · the chat decides');
    assert.equal(settings.summary(toolConfig), '2 tools · with rules · an administrator decides');
});

test('the rules editor: rows from the rules and back', () => {
    const rules = { issue_refund: [{ when: 'amount > 100', then: 'ask' },
        { when: "currency not in ['EUR']", then: 'refuse', reason: 'Only EUR' }], wire: [{ when: 'x', then: 'ask' }] };
    const rows = settings.ruleRows(rules);
    assert.deepEqual(rows.map((r) => [r.tool, r.then, r.reason]),
        [['issue_refund', 'ask', ''], ['issue_refund', 'refuse', 'Only EUR'], ['wire', 'ask', '']]);
    assert.deepEqual(settings.rulesOf(rows).rules, rules);
    // An empty row is left out; none left is no rules
    assert.deepEqual(settings.rulesOf([{ tool: ' ', when: '', reason: '' }]), { rules: null });
    assert.match(settings.rulesOf([{ tool: '', when: 'a > 1' }]).error, /Rule 1: name the tool/);
    assert.match(settings.rulesOf([{ tool: 'a', when: 'a > 1' }, { tool: 'b', when: ' ' }]).error, /Rule 2: write its condition/);
    assert.deepEqual(settings.rulesOf([{ tool: ' t ', when: ' a > 1 ', then: 'other', reason: ' ' }]).rules,
        { t: [{ when: 'a > 1', then: 'ask' }] });
});

test('what Try shows', () => {
    assert.equal(settings.tried({ outcome: 'run' }), 'Runs without asking');
    assert.equal(settings.tried({ outcome: 'ask', rule: { when: 'amount > 100' } }), 'Asks for approval · rule: amount > 100');
    assert.equal(settings.tried({ outcome: 'ask', rule: { when: 'a > 1' }, why: 'a is missing' }),
        "Asks for approval · rule: a > 1 · it can't be checked: a is missing");
    assert.match(settings.tried({ outcome: 'refuse', rule: { when: 'x' }, message: 'refused: Only EUR' }),
        /^Refused: it does not run · rule: x · the agent is told: "refused: Only EUR"$/);
});

test('an agent with client tools is offered MATE Workroom\'s by name', () => {
    const names = settings.clientTools({ client_tools: true }).map((t) => t.name);
    assert.ok(names.includes('local_run_code'));
    assert.ok(names.includes('local_write_file'));
    assert.deepEqual(settings.clientTools({}), []);
    assert.deepEqual(settings.clientTools({ client_tools: 'yes' }), []);
    assert.deepEqual(settings.clientTools(null), []);
    // Each call gets its own copies
    settings.clientTools({ client_tools: true })[0].name = 'x';
    assert.equal(settings.clientTools({ client_tools: true })[0].name, 'local_run_code');
});

test('adding a tool keeps what was typed and adds it once', () => {
    assert.equal(settings.withTool('', 'local_run_code'), 'local_run_code');
    assert.equal(settings.withTool('issue_refund,  local_run_code', 'local_run_code'), 'issue_refund, local_run_code');
    assert.equal(settings.withTool('issue_refund', 'local_write_file'), 'issue_refund, local_write_file');
});
