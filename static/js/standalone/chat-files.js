/**
 * The files of a conversation (artifacts) as buttons that download them. Used by the Work
 * Room and standalone chat (standalone/chat.js) and the widget (widget/chat.js); it is in
 * standalone/ because a standalone build copies that folder. Images are shown by chat.js.
 *
 *   mateChatFiles.link(url, label)          the button's HTML, or "" for another site's URL
 *   mateChatFiles.download(button, headers) saves its file: the server answers with JSON
 *   mateChatFiles.markdown(images)          links to what a message shows, to save it with
 */
(function (root) {
    'use strict';

    const PATH = /\/api\/widget\/artifacts\/(?:[^/]+\/){3}([^/?#]+)\/\d+$/;

    function escape(text) {
        return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function nameIn(url) {
        try {
            const parsed = new URL(url, root.location.href);
            const found = parsed.origin === root.location.origin && PATH.exec(parsed.pathname);
            return found ? decodeURIComponent(found[1]) : '';
        } catch (_) {
            return '';
        }
    }

    function link(url, label) {
        const name = nameIn(url);
        return name && '<button type="button" class="widget-msg-file" data-art-url="' + escape(url) + '">'
            + '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"'
            + ' stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            + '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/></svg>'
            + '<span>' + escape(label || name) + '</span></button>';
    }

    async function download(button, headers) {
        const url = button.getAttribute('data-art-url');
        button.disabled = true;
        button.classList.remove('failed');
        try {
            const answer = await fetch(url, { headers: headers || {} });
            if (!answer.ok) throw new Error('HTTP ' + answer.status);
            const file = await answer.json();
            const data = (file.inlineData || file.inline_data).data.replace(/-/g, '+').replace(/_/g, '/');
            const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
            const a = document.createElement('a');
            a.href = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
            a.download = nameIn(url);
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        } catch (error) {
            button.classList.add('failed');
            console.error('The file was not downloaded:', error);
        }
        button.disabled = false;
    }

    function markdown(images) {
        return (images || []).filter((image) => image.url)
            .map((image) => '\n' + (image.file ? '' : '!') + '[' + image.name.replace(/[[\]]/g, '') + ']('
                + encodeURI(image.url) + ')').join('');
    }

    root.mateChatFiles = { link, download, markdown };
})(typeof window !== 'undefined' ? window : globalThis);
