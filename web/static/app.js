// Obsidian Mind Palace v2 Web App

const WING_FOLDERS = new Set([
  '01_Explicit_Rules',
  '02_Projects',
  '03_Career',
  '04_System_and_Tools',
  '05_Finance'
]);

let state = {
  currentTab: 'rooms',
  notes: [],
  activeNotePath: '00_Map.md',
  activeNoteContent: '',
  searchQuery: '',
  searchScope: 'all',
  config: {},
  graphData: { nodes: [], links: [] },
  graphSettings: { showLabels: true, scale: 1, panX: 0, panY: 0 },
  isEditing: false
};

// --- Initialization ---
document.addEventListener('DOMContentLoaded', () => {
  initEventListeners();
  loadStatus();
  loadNotes();
  loadNote('00_Map.md');
  setInterval(loadStatus, 8000);
});

function initEventListeners() {
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      activateTab(btn.dataset.tab);
    });
  });

  const revBadge = document.getElementById('badge-review');
  if (revBadge) {
    revBadge.addEventListener('click', () => activateTab('review'));
  }

  // Search + Scope
  const searchInput = document.getElementById('search-input');
  const scopeSelect = document.getElementById('search-scope');
  let searchTimeout = null;

  const triggerSearch = () => {
    clearTimeout(searchTimeout);
    state.searchQuery = searchInput.value.trim();
    state.searchScope = scopeSelect ? scopeSelect.value : 'all';
    if (state.searchQuery.length > 0) {
      searchTimeout = setTimeout(() => performSearch(state.searchQuery, state.searchScope), 160);
    } else {
      document.getElementById('search-results-pane').classList.add('hidden');
    }
  };

  searchInput.addEventListener('input', triggerSearch);
  if (scopeSelect) {
    scopeSelect.addEventListener('change', triggerSearch);
  }

  window.addEventListener('keydown', (e) => {
    if (e.key === '/' && document.activeElement !== searchInput && !state.isEditing) {
      e.preventDefault();
      searchInput.focus();
    }
  });

  document.getElementById('btn-sync').addEventListener('click', handleSync);
  document.getElementById('btn-compress').addEventListener('click', handleCompress);

  document.getElementById('btn-edit-note').addEventListener('click', toggleEditNote);
  document.getElementById('btn-cancel-edit').addEventListener('click', toggleEditNote);
  document.getElementById('btn-save-note').addEventListener('click', saveCurrentNote);
  document.getElementById('btn-open-obsidian').addEventListener('click', openInNativeObsidian);

  const modal = document.getElementById('settings-modal');
  document.getElementById('btn-settings').addEventListener('click', () => modal.classList.remove('hidden'));
  document.getElementById('btn-close-settings').addEventListener('click', () => modal.classList.add('hidden'));
  document.getElementById('btn-save-settings').addEventListener('click', saveSettings);

  document.getElementById('btn-reset-graph').addEventListener('click', resetGraphView);
  document.getElementById('btn-toggle-labels').addEventListener('click', () => {
    state.graphSettings.showLabels = !state.graphSettings.showLabels;
    if (state.currentTab === 'graph') initGraphSimulation();
  });
}

function activateTab(tabName) {
  state.currentTab = tabName;
  document.querySelectorAll('.tab-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tabName);
  });

  if (tabName === 'graph') {
    showView('graph');
    loadGraph();
  } else if (tabName === 'review') {
    showView('note');
    loadReviewView();
  } else {
    showView('note');
    renderNotesList();
  }
}

// --- API Calls ---

async function loadStatus() {
  try {
    const res = await fetch('/api/status');
    const data = await res.json();
    if (data.status === 'online') {
      document.getElementById('daemon-status').textContent = 'Connected';
      document.querySelector('.badge-active .dot').style.background = '#10b981';
      document.getElementById('ram-usage').textContent = `RAM: ${data.ram_usage_mb} MB`;

      const roomsCount = data.vault_stats.rooms_total || 0;
      const sessionsCount = data.vault_stats.conversations || 0;
      document.getElementById('note-count').textContent = `${roomsCount} Rooms · ${sessionsCount} Sessions`;
      document.getElementById('conf-vault-path').value = data.config.vault_path || '';
      document.getElementById('spec-ram').textContent = `${data.ram_usage_mb} MB`;

      const dbMb = data.db_size_kb ? `${(data.db_size_kb / 1024).toFixed(1)} MB` : `${data.vault_stats.vault_size_kb} KB`;
      document.getElementById('spec-db').textContent = dbMb;
      state.config = data.config;

      if (data.review) {
        const flagged = (data.review.counts && data.review.counts.check) || 0;
        const revEl = document.getElementById('review-status');
        if (revEl) {
          revEl.textContent = flagged > 0 ? `Review: ${flagged} flagged` : `Review: ${data.review.pending} clean`;
        }
      }

      if (data.compression) {
        const cmp = data.compression;
        const label = cmp.compressed_count > 0
          ? `${cmp.active_count} Active / ${cmp.compressed_count} Archived`
          : `Auto: ${cmp.threshold_notes} max`;
        const badgeEl = document.getElementById('compression-status');
        if (badgeEl) badgeEl.textContent = label;

        const confThresh = document.getElementById('conf-threshold-notes');
        if (confThresh) confThresh.value = cmp.threshold_notes || 25;
        const confAge = document.getElementById('conf-older-than-days');
        if (confAge) confAge.value = cmp.older_than_days || 14;
        const confSync = document.getElementById('conf-auto-sync');
        if (confSync) confSync.checked = data.config.auto_sync_on_prompt !== false;
        const confComp = document.getElementById('conf-compression-enabled');
        if (confComp) confComp.checked = cmp.enabled !== false;
      }
    }
  } catch (err) {
    document.getElementById('daemon-status').textContent = 'Disconnected';
    document.querySelector('.badge-active .dot').style.background = '#ef4444';
  }
}

async function loadNotes() {
  try {
    const res = await fetch('/api/notes');
    const data = await res.json();
    state.notes = data.notes || [];
    if (state.currentTab !== 'review') {
      renderNotesList();
    }
  } catch (err) {
    console.error('Failed to load notes', err);
  }
}

async function loadNote(relPath, anchor = '') {
  try {
    const encoded = relPath.split('/').map(encodeURIComponent).join('/');
    const res = await fetch(`/api/note/${encoded}`);
    if (!res.ok) {
      if (relPath !== '00_Map.md') {
        showToast(`Note not found: ${relPath}`);
        loadNote('00_Map.md');
      }
      return;
    }
    const data = await res.json();
    state.activeNotePath = data.rel_path;
    state.activeNoteContent = data.content;
    state.isEditing = false;

    const parts = data.rel_path.split('/');
    const folder = parts.length > 1 ? parts.slice(0, -1).join('/') : 'Root';
    const title = parts[parts.length - 1].replace('.md', '');
    document.getElementById('note-folder').textContent = folder;
    document.getElementById('note-title').textContent = title;
    document.getElementById('btn-edit-note').classList.remove('hidden');

    renderMarkdownContent(data.content);

    document.querySelectorAll('.note-item').forEach(el => {
      el.classList.toggle('active', el.dataset.path === data.rel_path);
    });

    showView('note');

    if (anchor) {
      scrollToHeadingAnchor(anchor);
    } else {
      document.querySelector('.note-container').scrollTop = 0;
    }
  } catch (err) {
    console.error('Failed to load note', err);
  }
}

function scrollToHeadingAnchor(anchor) {
  const clean = anchor.replace(/^#/, '').trim();
  const targetEl = document.getElementById(`heading-${clean}`);
  if (targetEl) {
    targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    targetEl.classList.add('anchor-highlight');
    setTimeout(() => targetEl.classList.remove('anchor-highlight'), 2200);
  }
}

async function loadReviewView() {
  const list = document.getElementById('notes-list');
  list.innerHTML = '<div style="padding:14px; color:#9ca3af; font-size:12px;">Loading local review queue...</div>';
  try {
    const res = await fetch('/api/review?include_context=1&limit=30');
    const data = await res.json();
    document.getElementById('note-folder').textContent = 'Diagnostics';
    document.getElementById('note-title').textContent = 'Local Review & Sync Health';
    document.getElementById('btn-edit-note').classList.add('hidden');

    let md = `# Local Session Review & Sync Health\n\n`;
    md += `> **Queue:** ${data.pending} pending (${data.counts.check || 0} flagged, ${data.counts.context || 0} context)\n\n`;

    if (data.health && data.health.events) {
      md += `## Sync Channels\n\n`;
      md += `| Channel | Timestamp (UTC) | Status |\n| :--- | :--- | :--- |\n`;
      data.health.events.forEach(ev => {
        const st = String(ev.state || '').length > 90 ? String(ev.state).slice(0, 90) + '...' : String(ev.state || '');
        md += `| \`${ev.channel}\` | \`${String(ev.stamp || '').slice(0, 19)}\` | ${st.replace(/\|/g, '/')} |\n`;
      });
      md += `\n`;
    }

    md += `## Review Queue\n\n` + (data.markdown || 'Queue is empty.');
    renderMarkdownContent(md);

    // Populate sidebar with quick links to queued items
    list.innerHTML = '';
    (data.items || []).forEach(it => {
      const item = document.createElement('div');
      item.className = 'note-item';
      const pillClass = it.category === 'check' ? 'auth-explicit' : 'auth-distilled';
      item.innerHTML = `
        <div class="note-item-title">${escapeHtml(it.project)} · ${escapeHtml(it.cid.slice(0, 8))}</div>
        <div class="note-item-meta">
          <div style="display:flex; gap:4px; align-items:center;">
            <span class="note-tag-pill ${pillClass}">${escapeHtml(it.category)}</span>
            <span class="note-tag-pill">${escapeHtml(it.agent)}</span>
          </div>
          <span>${escapeHtml((it.stamp || '').slice(0, 10))}</span>
        </div>
      `;
      item.addEventListener('click', () => {
        const pos = (it.positions && it.positions.length) ? `T${it.positions[it.positions.length - 1]}` : '';
        loadNote(`90_Logs/Turns/${it.cid}.md`, pos);
      });
      list.appendChild(item);
    });
    if (!data.items || data.items.length === 0) {
      list.innerHTML = '<div style="padding:16px; color:#64748b; font-size:12px; text-align:center;">No pending review items.</div>';
    }
  } catch (err) {
    list.innerHTML = '<div style="padding:16px; color:#ef4444; font-size:12px;">Failed to load review queue.</div>';
  }
}

async function performSearch(query, scope = 'all') {
  const pane = document.getElementById('search-results-pane');
  try {
    const res = await fetch(`/api/search?q=${encodeURIComponent(query)}&scope=${encodeURIComponent(scope)}&limit=12`);
    const data = await res.json();
    pane.innerHTML = '';
    pane.classList.remove('hidden');

    if (!data.results || data.results.length === 0) {
      pane.innerHTML = `<div style="padding:10px; color:#64748b; font-size:12px;">No memories found in scope "${escapeHtml(scope)}".</div>`;
      return;
    }

    data.results.forEach(r => {
      const item = document.createElement('div');
      item.className = 'search-result-item';
      let badge = '';
      if (r.authority === 'explicit') {
        badge = '<span class="note-tag-pill auth-explicit">EXPLICIT</span>';
      } else if (r.authority === 'distilled') {
        badge = '<span class="note-tag-pill auth-distilled">DISTILLED</span>';
      } else if ((r.tags && r.tags.includes('agent/codex')) || (r.rel_path && r.rel_path.includes('[Codex]'))) {
        badge = '<span class="note-tag-pill agent-codex">Codex</span>';
      } else if ((r.tags && r.tags.includes('agent/antigravity')) || (r.rel_path && r.rel_path.includes('[Antigravity]'))) {
        badge = '<span class="note-tag-pill agent-antigravity">AGY</span>';
      } else {
        badge = '<span class="note-tag-pill">LOG</span>';
      }

      item.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
          <div style="font-weight:600; font-size:12.5px; color:#f3f4f6; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(r.title)}</div>
          ${badge}
        </div>
        <div style="font-size:10px; color:#a78bfa; margin-top:2px;">${escapeHtml(r.rel_path)}</div>
        <div class="search-snip">${sanitizeSnippetHtml(r.snippet || '')}</div>
      `;
      item.addEventListener('click', () => {
        pane.classList.add('hidden');
        document.getElementById('search-input').value = '';
        loadNote(r.rel_path);
      });
      pane.appendChild(item);
    });
  } catch (err) {
    console.error('Search error', err);
  }
}

function sanitizeSnippetHtml(raw) {
  const escaped = escapeHtml(raw);
  return escaped.replace(/&lt;b&gt;/g, '<b>').replace(/&lt;\/b&gt;/g, '</b>');
}

async function handleSync() {
  const btn = document.getElementById('btn-sync');
  btn.disabled = true;
  btn.innerHTML = '<span>Syncing...</span>';
  try {
    const res = await fetch('/api/sync', { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      const count = data.result.indexed_conversations;
      showToast(`Sync complete: ${count} updated conversation(s).`);
      await loadNotes();
      await loadStatus();
      if (state.currentTab === 'graph') loadGraph();
      if (state.currentTab === 'review') loadReviewView();
    }
  } catch (err) {
    showToast('Sync failed: ' + err.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = `
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>
      <span>Sync</span>
    `;
  }
}

async function handleCompress() {
  const btn = document.getElementById('btn-compress');
  btn.disabled = true;
  btn.innerHTML = '<span>Compressing...</span>';
  try {
    const res = await fetch('/api/compress', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: false })
    });
    const data = await res.json();
    if (data.success) {
      const cmp = data.result;
      if (cmp.status === 'skipped') {
        showToast(`Compression: ${cmp.reason}`);
      } else {
        showToast(`Compressed ${cmp.notes_compressed} session(s), updated ${cmp.digests_created} digest(s).`);
      }
      await loadNotes();
      await loadStatus();
    }
  } catch (err) {
    showToast('Compress failed: ' + err.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = `
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
      <span>Compress</span>
    `;
  }
}

async function saveCurrentNote() {
  const textarea = document.getElementById('editor-textarea');
  const newContent = textarea.value;
  try {
    const res = await fetch('/api/note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rel_path: state.activeNotePath, content: newContent })
    });
    const data = await res.json();
    if (data.success) {
      showToast('Note saved and indexed');
      await loadNotes();
      await loadNote(state.activeNotePath);
    }
  } catch (err) {
    showToast('Failed to save note');
  }
}

async function saveSettings() {
  const vaultPath = document.getElementById('conf-vault-path').value.trim();
  const webPort = parseInt(document.getElementById('conf-web-port').value.trim(), 10) || 3850;
  const autoSync = document.getElementById('conf-auto-sync') ? document.getElementById('conf-auto-sync').checked : true;
  const compressionEnabled = document.getElementById('conf-compression-enabled') ? document.getElementById('conf-compression-enabled').checked : true;
  const thresholdNotes = parseInt(document.getElementById('conf-threshold-notes').value.trim(), 10) || 25;
  const olderThanDays = parseInt(document.getElementById('conf-older-than-days').value.trim(), 10) || 14;

  try {
    const res = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        vault_path: vaultPath,
        web_port: webPort,
        auto_sync_on_prompt: autoSync,
        compression_enabled: compressionEnabled,
        compression_threshold_notes: thresholdNotes,
        compression_older_than_days: olderThanDays
      })
    });
    const data = await res.json();
    if (data.success) {
      showToast('Settings saved');
      document.getElementById('settings-modal').classList.add('hidden');
      loadStatus();
      loadNotes();
    }
  } catch (err) {
    showToast('Error saving settings');
  }
}

// --- Renderers ---

function showView(viewName) {
  const graphView = document.getElementById('graph-view');
  const noteView = document.getElementById('note-view');
  if (viewName === 'graph') {
    graphView.classList.remove('hidden');
    noteView.classList.add('hidden');
  } else {
    graphView.classList.add('hidden');
    noteView.classList.remove('hidden');
  }
}

function renderNotesList() {
  const list = document.getElementById('notes-list');
  list.innerHTML = '';

  const tab = state.currentTab;

  let filtered = state.notes.filter(n => {
    if (tab === 'rooms') {
      return n.rel_path === '00_Map.md' || WING_FOLDERS.has(n.folder);
    }
    if (tab === 'projects') {
      return n.folder === '02_Projects' || n.folder === '02_Projects/History';
    }
    if (tab === 'rules') {
      return n.folder === '01_Explicit_Rules';
    }
    if (tab === 'antigravity') {
      return n.folder === '90_Logs/Sessions' && n.agent === 'antigravity';
    }
    if (tab === 'codex') {
      return n.folder === '90_Logs/Sessions' && n.agent === 'codex';
    }
    if (tab === 'archives') {
      return n.folder === '90_Logs/Archives' || n.compressed === true;
    }
    return true;
  });

  // Order Rooms cleanly: 00_Map.md first, then by wing folder & filename
  if (tab === 'rooms' || tab === 'projects' || tab === 'rules') {
    filtered = [...filtered].sort((a, b) => {
      if (a.rel_path === '00_Map.md') return -1;
      if (b.rel_path === '00_Map.md') return 1;
      return a.rel_path.localeCompare(b.rel_path);
    });
  }

  if (filtered.length === 0) {
    list.innerHTML = '<div style="padding:16px; color:#64748b; font-size:12px; text-align:center;">No notes in this view.</div>';
    return;
  }

  filtered.forEach(n => {
    const item = document.createElement('div');
    item.className = 'note-item';
    item.dataset.path = n.rel_path;
    if (n.rel_path === state.activeNotePath) {
      item.classList.add('active');
    }

    const dateStr = n.updated_at ? n.updated_at.split('T')[0] : '';
    let badge = '';
    if (n.authority === 'explicit') {
      badge = '<span class="note-tag-pill auth-explicit">Explicit</span>';
    } else if (n.authority === 'distilled') {
      badge = '<span class="note-tag-pill auth-distilled">Distilled</span>';
    } else if (n.agent === 'codex') {
      badge = '<span class="note-tag-pill agent-codex">Codex</span>';
    } else if (n.agent === 'antigravity') {
      badge = '<span class="note-tag-pill agent-antigravity">AGY</span>';
    }

    let extraBadge = '';
    if (n.folder === '02_Projects/History') {
      extraBadge = '<span class="note-tag-pill agent-archive">History</span>';
    } else if (n.folder === '90_Logs/Archives') {
      extraBadge = '<span class="note-tag-pill agent-archive">Digest</span>';
    } else if (n.compressed) {
      extraBadge = '<span class="note-tag-pill tag-compressed">Compressed</span>';
    }

    item.innerHTML = `
      <div class="note-item-title">${escapeHtml(n.title)}</div>
      <div class="note-item-meta">
        <div style="display:flex; gap:4px; align-items:center; flex-wrap:wrap;">
          <span class="note-tag-pill">${escapeHtml(n.folder)}</span>
          ${badge}
          ${extraBadge}
        </div>
        <span>${dateStr}</span>
      </div>
    `;
    item.addEventListener('click', () => loadNote(n.rel_path));
    list.appendChild(item);
  });
}

function renderMarkdownContent(content) {
  const container = document.getElementById('note-rendered');
  document.getElementById('note-editor').classList.add('hidden');
  container.classList.remove('hidden');

  let html = '';
  const lines = content.split(/\r?\n/);
  let inYaml = false;
  let yamlRows = [];
  let inCode = false;
  let codeBuffer = [];
  let listBuffer = [];
  let tableBuffer = [];

  const flushList = () => {
    if (listBuffer.length > 0) {
      html += '<ul>' + listBuffer.map(li => `<li>${li}</li>`).join('') + '</ul>';
      listBuffer = [];
    }
  };

  const flushTable = () => {
    if (tableBuffer.length >= 2) {
      const parseRow = row => row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
      const headers = parseRow(tableBuffer[0]);
      const isSep = /^[\s|:-]+$/.test(tableBuffer[1]);
      const startIdx = isSep ? 2 : 1;
      html += '<table><thead><tr>' + headers.map(h => `<th>${parseInlines(h)}</th>`).join('') + '</tr></thead><tbody>';
      for (let r = startIdx; r < tableBuffer.length; r++) {
        const cols = parseRow(tableBuffer[r]);
        html += '<tr>' + cols.map(c => `<td>${parseInlines(c)}</td>`).join('') + '</tr>';
      }
      html += '</tbody></table>';
    } else if (tableBuffer.length === 1) {
      html += `<p>${parseInlines(tableBuffer[0])}</p>`;
    }
    tableBuffer = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (i === 0 && line.trim() === '---') {
      inYaml = true;
      continue;
    }
    if (inYaml) {
      if (line.trim() === '---') {
        inYaml = false;
        html += '<div class="yaml-frontmatter">';
        yamlRows.forEach(r => {
          html += `<div class="yaml-row"><span class="yaml-key">${escapeHtml(r.k)}</span><span class="yaml-val">${escapeHtml(r.v)}</span></div>`;
        });
        html += '</div>';
        continue;
      }
      const parts = line.split(':');
      if (parts.length >= 2 && !line.trim().startsWith('- ')) {
        yamlRows.push({ k: parts[0].trim(), v: parts.slice(1).join(':').trim().replace(/['"]/g, '') });
      }
      continue;
    }

    if (line.trim().startsWith('```')) {
      flushList();
      flushTable();
      if (!inCode) {
        inCode = true;
        codeBuffer = [];
      } else {
        inCode = false;
        html += `<pre><code>${escapeHtml(codeBuffer.join('\n'))}</code></pre>`;
      }
      continue;
    }
    if (inCode) {
      codeBuffer.push(line);
      continue;
    }

    if (line.trim().startsWith('|') && line.trim().endsWith('|')) {
      flushList();
      tableBuffer.push(line);
      continue;
    } else {
      flushTable();
    }

    if (/^\s*[-*]\s+/.test(line)) {
      listBuffer.push(parseInlines(line.replace(/^\s*[-*]\s+/, '')));
      continue;
    } else {
      flushList();
    }

    if (line.startsWith('# ')) {
      html += `<h1>${parseInlines(line.substring(2))}</h1>`;
    } else if (line.startsWith('## ')) {
      const rawH = line.substring(3).trim();
      const idAttr = rawH.replace(/[^\w-]+/g, '-');
      html += `<h2 id="heading-${escapeHtml(idAttr)}">${parseInlines(rawH)}</h2>`;
    } else if (line.startsWith('### ')) {
      html += `<h3>${parseInlines(line.substring(4))}</h3>`;
    } else if (line.startsWith('> ')) {
      html += `<blockquote>${parseInlines(line.substring(2))}</blockquote>`;
    } else if (line.trim() === '---') {
      html += '<hr style="border:none;border-top:1px solid rgba(255,255,255,0.08);margin:18px 0;">';
    } else if (line.trim().length > 0) {
      html += `<p>${parseInlines(line)}</p>`;
    }
  }
  flushList();
  flushTable();

  container.innerHTML = html;

  container.querySelectorAll('.wikilink').forEach(link => {
    link.addEventListener('click', (e) => {
      e.preventDefault();
      navigateToWikilink(link.dataset.target);
    });
  });
}

function parseInlines(text) {
  let res = escapeHtml(text);
  res = res.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
  res = res.replace(/`([^`]+)`/g, '<code>$1</code>');
  res = res.replace(/\[\[(.*?)(?:\|(.*?))?\]\]/g, (match, path, label) => {
    const cleanLabel = label || path.split('/').pop().replace('.md', '');
    return `<span class="wikilink" data-target="${path}">${cleanLabel}</span>`;
  });
  return res;
}

function escapeHtml(text) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
  return String(text).replace(/[&<>"']/g, m => map[m]);
}

function navigateToWikilink(target) {
  let raw = (target || '').trim().replace(/\\/g, '/');
  let anchor = '';
  if (raw.includes('#')) {
    const idx = raw.indexOf('#');
    anchor = raw.slice(idx + 1);
    raw = raw.slice(0, idx);
  }
  if (!raw.endsWith('.md')) raw += '.md';

  const match = state.notes.find(n => n.rel_path === raw || n.rel_path.endsWith('/' + raw));
  if (match) {
    loadNote(match.rel_path, anchor);
  } else {
    loadNote(raw, anchor);
  }
}

function toggleEditNote() {
  const rendered = document.getElementById('note-rendered');
  const editor = document.getElementById('note-editor');
  const textarea = document.getElementById('editor-textarea');

  state.isEditing = !state.isEditing;
  if (state.isEditing) {
    textarea.value = state.activeNoteContent;
    rendered.classList.add('hidden');
    editor.classList.remove('hidden');
    textarea.focus();
  } else {
    rendered.classList.remove('hidden');
    editor.classList.add('hidden');
  }
}

function openInNativeObsidian() {
  const vaultPath = state.config.vault_path || '';
  const vaultName = vaultPath.split(/[\\/]/).filter(Boolean).pop() || 'AntigravityMemory';
  const fileRel = state.activeNotePath.replace(/\.md$/, '');
  const url = `obsidian://open?vault=${encodeURIComponent(vaultName)}&file=${encodeURIComponent(fileRel)}`;
  window.open(url, '_blank');
}

function showToast(msg) {
  const container = document.getElementById('toast-container');
  const toast = document.createElement('div');
  toast.className = 'toast';
  toast.textContent = msg;
  container.appendChild(toast);
  setTimeout(() => toast.remove(), 3500);
}

// --- Interactive Force-Directed Knowledge Graph ---

let simulation = null;

async function loadGraph() {
  try {
    const res = await fetch('/api/graph');
    state.graphData = await res.json();
    initGraphSimulation();
  } catch (err) {
    console.error('Error loading graph', err);
  }
}

function initGraphSimulation() {
  const canvas = document.getElementById('graph-canvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const container = document.getElementById('graph-view');

  function resizeCanvas() {
    const w = container.clientWidth || (window.innerWidth - 320) || 1000;
    const h = (container.clientHeight - 44) || (window.innerHeight - 100) || 700;
    canvas.width = Math.max(w, 400);
    canvas.height = Math.max(h, 300);
  }
  resizeCanvas();

  const cx = canvas.width / 2;
  const cy = canvas.height / 2;

  const nodes = (state.graphData.nodes || []).map((n, i) => {
    const angle = i * (2 * Math.PI / 13) + (Math.random() * 0.2);
    const radius = n.id === '00_Map.md' ? 0 : (55 + (i * 2.8));
    return {
      ...n,
      size: n.size || 12,
      x: cx + Math.cos(angle) * radius,
      y: cy + Math.sin(angle) * radius,
      vx: 0,
      vy: 0
    };
  });

  const nodeById = new Map(nodes.map(d => [d.id, d]));
  const links = (state.graphData.links || [])
    .map(l => ({ source: nodeById.get(l.source), target: nodeById.get(l.target) }))
    .filter(l => l.source && l.target);

  let isDragging = false;
  let dragNode = null;
  let hoveredNode = null;
  let hasMoved = false;

  canvas.onmousedown = (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = (e.clientX - rect.left - state.graphSettings.panX) / state.graphSettings.scale;
    const my = (e.clientY - rect.top - state.graphSettings.panY) / state.graphSettings.scale;
    dragNode = nodes.find(n => Math.hypot(n.x - mx, n.y - my) < (n.size || 12) + 5);
    isDragging = true;
    hasMoved = false;
  };

  canvas.onmousemove = (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = (e.clientX - rect.left - state.graphSettings.panX) / state.graphSettings.scale;
    const my = (e.clientY - rect.top - state.graphSettings.panY) / state.graphSettings.scale;

    if (isDragging) {
      hasMoved = true;
      if (dragNode) {
        dragNode.x = mx;
        dragNode.y = my;
        dragNode.vx = 0;
        dragNode.vy = 0;
      } else {
        state.graphSettings.panX += e.movementX;
        state.graphSettings.panY += e.movementY;
      }
    } else {
      hoveredNode = nodes.find(n => Math.hypot(n.x - mx, n.y - my) < (n.size || 12) + 5);
      canvas.style.cursor = hoveredNode ? 'pointer' : 'grab';
    }
  };

  canvas.onmouseup = () => {
    if (!hasMoved && dragNode) {
      loadNote(dragNode.id);
    }
    isDragging = false;
    dragNode = null;
  };

  canvas.onwheel = (e) => {
    e.preventDefault();
    const zoomFactor = e.deltaY < 0 ? 1.08 : 0.92;
    state.graphSettings.scale = Math.max(0.3, Math.min(3, state.graphSettings.scale * zoomFactor));
  };

  window.onresize = () => {
    if (state.currentTab === 'graph') resizeCanvas();
  };

  if (simulation) cancelAnimationFrame(simulation);

  function tick() {
    const curCx = canvas.width / 2;
    const curCy = canvas.height / 2;

    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i], b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let dist = Math.hypot(dx, dy);
        if (dist < 1) {
          dist = 1;
          dx = Math.random() - 0.5;
          dy = Math.random() - 0.5;
        }
        if (dist < 220) {
          const force = Math.min(2.5, (220 - dist) / dist * 0.015);
          const fx = (dx / dist) * force * 14;
          const fy = (dy / dist) * force * 14;
          if (a !== dragNode) { a.vx -= fx; a.vy -= fy; }
          if (b !== dragNode) { b.vx += fx; b.vy += fy; }
        }
      }
    }

    for (const l of links) {
      const dx = l.target.x - l.source.x;
      const dy = l.target.y - l.source.y;
      const dist = Math.hypot(dx, dy) || 1;
      const desiredDist = 85;
      const force = (dist - desiredDist) * 0.003;
      const fx = (dx / dist) * force * 10;
      const fy = (dy / dist) * force * 10;
      if (l.source !== dragNode) { l.source.vx += fx; l.source.vy += fy; }
      if (l.target !== dragNode) { l.target.vx -= fx; l.target.vy -= fy; }
    }

    for (const n of nodes) {
      if (n !== dragNode) {
        n.vx += (curCx - n.x) * 0.0022;
        n.vy += (curCy - n.y) * 0.0022;
        n.vx *= 0.85;
        n.vy *= 0.85;

        const speed = Math.hypot(n.vx, n.vy);
        if (speed > 7.5) {
          n.vx = (n.vx / speed) * 7.5;
          n.vy = (n.vy / speed) * 7.5;
        }
        n.x += n.vx;
        n.y += n.vy;
      }
    }

    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.save();
    ctx.translate(state.graphSettings.panX, state.graphSettings.panY);
    ctx.scale(state.graphSettings.scale, state.graphSettings.scale);

    ctx.strokeStyle = 'rgba(255, 255, 255, 0.16)';
    ctx.lineWidth = 1;
    for (const l of links) {
      ctx.beginPath();
      ctx.moveTo(l.source.x, l.source.y);
      ctx.lineTo(l.target.x, l.target.y);
      ctx.stroke();
    }

    for (const n of nodes) {
      let color = '#8b5cf6';
      if (n.type === 'codex') color = '#38bdf8';
      else if (n.type === 'antigravity') color = '#8b5cf6';
      else if (n.type === 'archive' || n.type === 'history') color = '#94a3b8';
      else if (n.type === 'topic') color = '#2dd4bf';
      else if (n.type === 'preference') color = '#f59e0b';
      else if (n.type === 'dashboard') color = '#60a5fa';

      const radius = n.size || 12;
      const isHovered = (hoveredNode === n);

      ctx.beginPath();
      ctx.arc(n.x, n.y, isHovered ? radius + 3 : radius, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.shadowColor = color;
      ctx.shadowBlur = isHovered ? 16 : 8;
      ctx.fill();
      ctx.shadowBlur = 0;

      if (isHovered) {
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 2;
        ctx.stroke();
      }

      if (state.graphSettings.showLabels || isHovered) {
        ctx.fillStyle = isHovered ? '#ffffff' : '#f3f4f6';
        ctx.font = isHovered ? 'bold 11px Inter, sans-serif' : '10px Inter, sans-serif';
        ctx.textAlign = 'center';
        const labelText = (n.label || '').substring(0, isHovered ? 38 : 24);
        ctx.fillText(labelText, n.x, n.y + radius + 12);
      }
    }

    ctx.restore();
    simulation = requestAnimationFrame(tick);
  }

  tick();
}

function resetGraphView() {
  state.graphSettings.scale = 1;
  state.graphSettings.panX = 0;
  state.graphSettings.panY = 0;
}
