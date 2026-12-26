// The files of a conversation in the chats (static/js/standalone/chat-files.js).
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

globalThis.location = new URL('https://mate.example/dashboard/workroom');
require(path.join(__dirname, '..', '..', '..', 'static', 'js', 'standalone', 'chat-files.js'));
const { link, markdown } = globalThis.mateChatFiles;

const URL_ = '/api/widget/artifacts/coder/ana/s1/sales.xlsx/0';

test('a file is a button that names it', () => {
    assert.match(link(URL_, ''), /^<button [^>]*data-art-url="\/api\/widget\/artifacts\/coder\/ana\/s1\/sales.xlsx\/0">.*<span>sales.xlsx<\/span><\/button>$/);
    assert.match(link(`https://mate.example${URL_}`, 'The <b>'), /<span>The &lt;b&gt;<\/span>/);
});

test('only for a file of this MATE, since the widget sends its key along', () => {
    for (const url of [`https://evil.example${URL_}`, `//evil.example${URL_}`, '/api/widget/artifacts/coder/x',
        '/other/a/b/c/d/0', 'javascript:1', '/api/widget/artifacts/coder/ana/s1/%E0%A4/0']) {
        assert.equal(link(url, 'x'), '', url);
    }
});

test('a saved message links to what it showed', () => {
    assert.equal(markdown([{ url: '/a b/0', name: 'a[1].csv', file: true }, { url: '/c.png/1', name: 'c.png' },
        { type: 'inline', src: 'data:' }]), '\n[a1.csv](/a%20b/0)\n![c.png](/c.png/1)');
    assert.equal(markdown(undefined), '');
});
