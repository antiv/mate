/**
 * MATE Widget Admin Panel — client-side logic.
 *
 * Globals injected by template:
 *   WIDGET_API_KEY (public, preview widget), WIDGET_ADMIN_KEY (private, API calls),
 *   WIDGET_AGENT_NAME, WIDGET_PROJECT_ID
 */

// Handlers this file's markup calls through data-click and friends (csp-actions.js)
mateActions.allow('widgetAdmin.deleteBlock', 'widgetAdmin.deleteFile', 'widgetAdmin.editBlock',
                  'widgetAdmin.hideBlockModal', 'widgetAdmin.showBlockModal');

(function () {
  "use strict";

  // /widget/api routes require the admin key; the public key only serves the
  // embedded preview widget at the bottom of this page.
  var API_KEY = window.WIDGET_ADMIN_KEY || "";
  var BASE = window.location.origin;

  // --- Helpers ---------------------------------------------------------
  function api(method, path, body) {
    var opts = {
      method: method,
      headers: { "X-Widget-Key": API_KEY, "Content-Type": "application/json" },
    };
    if (body) opts.body = JSON.stringify(body);
    return fetch(BASE + "/widget/api" + path, opts).then(function (r) { return r.json(); });
  }

  function toast(msg, type) {
    var el = document.createElement("div");
    el.className = "admin-toast " + (type || "success");
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(function () { el.remove(); }, 3000);
  }

  // Text and attribute values: names, values and mime types are someone's input
  function escapeHtml(t) {
    return String(t == null ? "" : t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // The tabs are tabs.js's (data-m-tabs)

  // --- Appearance refs -------------------------------------------------
  var appearanceForm = document.getElementById("appearanceForm");
  var cfgTitle = document.getElementById("cfgTitle");
  var cfgGreeting = document.getElementById("cfgGreeting");
  var cfgTheme = document.getElementById("cfgTheme");
  var cfgButtonColor = document.getElementById("cfgButtonColor");
  var cfgIconUrl = document.getElementById("cfgIconUrl");
  var cfgShowAttachments = document.getElementById("cfgShowAttachments");
  var cfgContextInjection = document.getElementById("cfgContextInjection");

  // --- Agent Settings --------------------------------------------------
  var agentForm = document.getElementById("agentForm");
  var agentInstruction = document.getElementById("agentInstruction");
  var agentModel = document.getElementById("agentModel");
  var agentDescription = document.getElementById("agentDescription");

  function loadAgent() {
    api("GET", "/agent").then(function (res) {
      if (res.success && res.agent) {
        agentInstruction.value = res.agent.instruction || "";
        agentModel.value = res.agent.model_name || "";
        agentDescription.value = res.agent.description || "";
      }
    });
  }

  agentForm.addEventListener("submit", function (e) {
    e.preventDefault();
    api("PUT", "/agent", {
      instruction: agentInstruction.value,
      model_name: agentModel.value,
      description: agentDescription.value,
    }).then(function (res) {
      toast(res.success ? "Agent updated" : (res.detail || "Failed"), res.success ? "success" : "error");
    });
  });

  // --- Memory Blocks & Modal -------------------------------------------
  var blocksList = document.getElementById("blocksList");
  var blockForm = document.getElementById("blockForm");
  var blockLabel = document.getElementById("blockLabel");
  var blockValue = document.getElementById("blockValue");
  var blockDesc = document.getElementById("blockDescription");
  var blockFormTitle = document.getElementById("blockFormTitle");
  var editingBlockId = null;

  function showBlockModal(isEdit) {
    if (!isEdit) {
      editingBlockId = null;
      blockLabel.value = "";
      blockValue.value = "";
      blockDesc.value = "";
      blockFormTitle.textContent = "New Memory Block";
    }
    mateDialog.open("blockModal", { focus: "blockLabel" });
  }

  function hideBlockModal() {
    mateDialog.close("blockModal");
  }

  function loadBlocks() {
    api("GET", "/memory-blocks").then(function (res) {
      var empty = document.getElementById("blocksEmpty");
      var blocks = res.success ? (res.blocks || []) : [];
      empty.hidden = blocks.length > 0;
      empty.textContent = !res.success ? "No memory blocks found or tool not configured."
        : 'No memory blocks yet. Click "Add Block" to create one.';
      blocksList.innerHTML = blocks.map(function (b) {
        var valueText = (b.value || "");
        var truncated = valueText.length > 100 ? valueText.substring(0, 100) + "..." : valueText;
        return '<li><div class="m-list-main">'
          + '<span class="m-list-title"><i class="fas fa-brain m-tone-accent" aria-hidden="true"></i> ' + escapeHtml(b.label) + '</span>'
          + '<span class="m-hint m-mono">' + escapeHtml(truncated) + '</span>'
          + '</div>'
          + '<button type="button" class="m-btn m-btn-ghost m-btn-sm" data-click="widgetAdmin.editBlock" data-args="' + mateActions.attr([b.block_id]) + '"><i class="fas fa-edit" aria-hidden="true"></i>Edit</button>'
          + '<button type="button" class="m-btn m-btn-ghost m-btn-danger m-btn-sm" data-click="widgetAdmin.deleteBlock" data-args="' + mateActions.attr([b.block_id]) + '"><i class="fas fa-trash" aria-hidden="true"></i>Delete</button>'
          + '</li>';
      }).join("");
    });
  }

  function editBlock(blockId) {
    api("GET", "/memory-blocks").then(function (res) {
      var block = (res.blocks || []).find(function (b) { return b.block_id === blockId; });
      if (!block) return;
      editingBlockId = blockId;
      blockLabel.value = block.label || "";
      blockValue.value = block.value || "";
      blockDesc.value = block.description || "";
      blockFormTitle.textContent = "Edit Memory Block";
      showBlockModal(true);
    });
  }

  function deleteBlock(blockId) {
    if (!confirm("Delete this memory block?")) return;
    api("DELETE", "/memory-blocks/" + blockId).then(function (res) {
      toast(res.success ? "Deleted" : "Failed", res.success ? "success" : "error");
      loadBlocks();
    });
  }

  blockForm.addEventListener("submit", function (e) {
    e.preventDefault();
    var data = { label: blockLabel.value, value: blockValue.value, description: blockDesc.value };
    var method = editingBlockId ? "PUT" : "POST";
    var path = editingBlockId ? "/memory-blocks/" + editingBlockId : "/memory-blocks";
    api(method, path, data).then(function (res) {
      toast(res.success ? "Saved" : (res.error || "Failed"), res.success ? "success" : "error");
      if (res.success) {
        blockLabel.value = "";
        blockValue.value = "";
        blockDesc.value = "";
        editingBlockId = null;
        loadBlocks();
        hideBlockModal();
      }
    });
  });

  document.getElementById("blockFormCancel").addEventListener("click", function () {
    editingBlockId = null;
    blockLabel.value = "";
    blockValue.value = "";
    blockDesc.value = "";
    hideBlockModal();
  });

  // --- File Search -----------------------------------------------------
  var fileStoresList = document.getElementById("fileStoresList");
  var uploadStoreSelect = document.getElementById("uploadStore");
  var uploadFileInput = document.getElementById("uploadFile");
  var uploadArea = document.getElementById("uploadArea");

  function loadFiles() {
    api("GET", "/files").then(function (res) {
      if (!res.success || !res.stores || res.stores.length === 0) {
        fileStoresList.innerHTML = '<div class="m-card m-card-body m-hint"><i class="fas fa-folder-open" aria-hidden="true"></i> No file search stores assigned to this agent.</div>';
        uploadStoreSelect.innerHTML = '<option value="">No stores available</option>';
        return;
      }
      uploadStoreSelect.innerHTML = res.stores.map(function (s) {
        var name = s.display_name || s.store_name;
        return '<option value="' + escapeHtml(s.store_name) + '">' + escapeHtml(name) + '</option>';
      }).join("");

      fileStoresList.innerHTML = res.stores.map(function (s) {
        var files = s.files || [];
        var filesHtml = files.length === 0
          ? '<p class="m-hint">No files in this store.</p>'
          : '<ul class="m-list">' + files.map(function (f) {
              return '<li><div class="m-list-main">'
                + '<span class="m-list-title"><i class="fas fa-file-alt m-muted" aria-hidden="true"></i> ' + escapeHtml(f.display_name || f.document_name) + '</span>'
                + '<span class="m-hint">' + escapeHtml(f.mime_type || "") + ' — ' + escapeHtml(_fmtSize(f.file_size)) + '</span>'
                + '</div>'
                + '<button type="button" class="m-btn m-btn-ghost m-btn-danger m-btn-sm" data-click="widgetAdmin.deleteFile" data-args="' + mateActions.attr([f.id]) + '"><i class="fas fa-trash" aria-hidden="true"></i>Delete</button>'
                + '</li>';
            }).join("") + '</ul>';

        return '<section class="m-card m-card-body m-stack">'
          + '<h3 class="m-section-title"><i class="fas fa-folder m-tone-accent" aria-hidden="true"></i> ' + escapeHtml(s.display_name || s.store_name) + '</h3>'
          + filesHtml
          + '</section>';
      }).join("");
    });
  }

  function deleteFile(fileId) {
    if (!confirm("Delete this file?")) return;
    api("DELETE", "/files/" + fileId).then(function (res) {
      toast(res.success ? "Deleted" : "Failed", res.success ? "success" : "error");
      loadFiles();
    });
  }

  // Upload drag/drop + click
  if (uploadArea) {
    // The area is the file input's label: a click opens the picker
    uploadArea.addEventListener("dragover", function (e) { e.preventDefault(); uploadArea.classList.add("is-dragging"); });
    uploadArea.addEventListener("dragleave", function () { uploadArea.classList.remove("is-dragging"); });
    uploadArea.addEventListener("drop", function (e) {
      e.preventDefault();
      uploadArea.classList.remove("is-dragging");
      if (e.dataTransfer.files.length) {
        uploadFileInput.files = e.dataTransfer.files;
        _doUpload(e.dataTransfer.files[0]);
      }
    });
    uploadFileInput.addEventListener("change", function () {
      if (uploadFileInput.files.length) _doUpload(uploadFileInput.files[0]);
    });
  }

  function _doUpload(file) {
    var store = uploadStoreSelect.value;
    if (!store) { toast("Select a store first", "error"); return; }
    var fd = new FormData();
    fd.append("file", file);
    fd.append("store_name", store);
    fd.append("display_name", file.name);

    fetch(BASE + "/widget/api/files/upload", {
      method: "POST",
      headers: { "X-Widget-Key": API_KEY },
      body: fd,
    })
    .then(function (r) { return r.json(); })
    .then(function (res) {
      toast(res.success ? "Uploaded" : (res.error || "Failed"), res.success ? "success" : "error");
      if (res.success) loadFiles();
    });
  }

  function _fmtSize(bytes) {
    if (!bytes) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / 1048576).toFixed(1) + " MB";
  }

  // --- Appearance ------------------------------------------------------
  function loadAppearance() {
    api("GET", "/widget-config").then(function (res) {
      if (!res.success) return;
      var cfg = res.widget_config || {};
      cfgTitle.value = cfg.title || "";
      cfgGreeting.value = cfg.greeting || "";
      cfgTheme.value = cfg.theme || "auto";
      cfgButtonColor.value = cfg.button_color || "#2563eb";
      cfgIconUrl.value = cfg.icon_url || "";
      cfgShowAttachments.checked = cfg.show_attachments !== false; // default true
      cfgContextInjection.checked = !!cfg.context_injection;
    });
  }

  // Real-time color update: floating button + chat iframe
  cfgButtonColor.addEventListener("input", function () {
    var color = cfgButtonColor.value;
    var btn = document.getElementById("mate-widget-btn");
    if (btn) btn.style.background = color;
    var iframe = document.getElementById("mate-widget-iframe");
    if (iframe && iframe.contentWindow) {
      try { iframe.contentWindow.postMessage({ type: "mate-color", button_color: color }, "*"); } catch (_) {}
    }
  });

  appearanceForm.addEventListener("submit", function (e) {
    e.preventDefault();
    api("PUT", "/widget-config", {
      title: cfgTitle.value,
      greeting: cfgGreeting.value,
      theme: cfgTheme.value,
      button_color: cfgButtonColor.value,
      icon_url: cfgIconUrl.value,
      show_attachments: cfgShowAttachments.checked,
      context_injection: cfgContextInjection.checked,
    }).then(function (res) {
      toast(res.success ? "Appearance saved" : (res.detail || "Failed"), res.success ? "success" : "error");
      if (res.success) {
        // Reload the widget iframe if it has been opened, so new config takes effect
        var iframe = document.getElementById("mate-widget-iframe");
        if (iframe && iframe.src && iframe.src !== "about:blank") {
          var base = iframe.src.split("&_t=")[0];
          iframe.src = base + "&_t=" + Date.now();
        }
      }
    });
  });

  // --- Init ------------------------------------------------------------
  loadAgent();
  loadBlocks();
  loadFiles();
  loadAppearance();

  // Expose for the data-click actions above
  window.widgetAdmin = {
    editBlock: editBlock,
    deleteBlock: deleteBlock,
    deleteFile: deleteFile,
    showBlockModal: showBlockModal,
    hideBlockModal: hideBlockModal,
  };
})();
