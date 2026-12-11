/* Research UI uses text nodes exclusively. Tool output is untrusted data. */
(() => {
  const byId = id => document.getElementById(id);
  let selected = new Set(), files = [], pending = false, busy = false, capabilities = {};
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const feedback = text => { byId('file-feedback').textContent = text; };
  async function request(path, options) {
    const r = await fetch(path, options);
    if (!r.ok) {
      let text = `Request failed (${r.status})`;
      try { text = (await r.json()).detail || text; } catch {}
      throw Error(text);
    }
    return r;
  }
  function controls() {
    byId('file-picker').disabled = pending || busy;
    byId('web-search').disabled = busy || !capabilities.search;
    byId('allow-python').disabled = busy || !capabilities.python;
    byId('file-tools').setAttribute('aria-busy', String(pending));
    for (const el of byId('file-list').querySelectorAll('input,button')) el.disabled = pending || busy;
    byId('file-summary').textContent = `Files · ${selected.size} selected`;
  }
  function renderFiles() {
    byId('file-list').replaceChildren();
    selected = new Set([...selected].filter(id => files.some(f => f.id === id)));
    for (const file of files) {
      const li = node('li');
      const label = node('label');
      const input = node('input'); input.type = 'checkbox'; input.checked = selected.has(file.id);
      input.setAttribute('aria-label', `Use ${file.name}`);
      input.onchange = () => { input.checked ? selected.add(file.id) : selected.delete(file.id); controls(); };
      label.append(input, node('span', `${file.name} · ${Math.ceil(file.size / 1024)} KB`));
      const download = node('a', 'Download'); download.href = '/api/files/' + encodeURIComponent(file.id);
      download.download = file.name; download.setAttribute('aria-label', `Download ${file.name}`);
      const remove = node('button', 'Delete'); remove.type = 'button';
      remove.setAttribute('aria-label', `Delete file ${file.name}`);
      remove.onclick = async () => {
        if (!confirm(`Delete ${file.name}? Excerpts already saved in chats will remain.`)) return;
        pending = true; controls();
        try {
          await request('/api/files/' + encodeURIComponent(file.id), {method: 'DELETE'});
          files = files.filter(f => f.id !== file.id); selected.delete(file.id);
          renderFiles(); feedback('File deleted. Saved chat excerpts remain.');
        } catch (error) { feedback(error.message); }
        finally { pending = false; controls(); }
      };
      li.append(label, download, remove); byId('file-list').append(li);
    }
    if (!files.length) byId('file-list').append(node('li', 'Upload files to use them in a message.'));
    controls();
  }
  byId('file-picker').onchange = async event => {
    pending = true; controls();
    const chosen = [...event.target.files];
    let failure = false;
    for (const file of chosen) {
      if (file.size > capabilities.upload_bytes) {
        feedback(`${file.name} exceeds this server's upload size.`); failure = true; break;
      }
      feedback(`Uploading and extracting ${file.name}…`);
      try {
        const saved = await (await request('/api/files?name=' + encodeURIComponent(file.name),
          {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file})).json();
        files.unshift(saved); selected.add(saved.id); renderFiles();
      } catch (error) { feedback(`${file.name}: ${error.message}`); failure = true; break; }
    }
    if (!failure) feedback('Files ready. Selected excerpts will be included with your next message.');
    event.target.value = ''; pending = false; controls();
  };
  byId('files-refresh').onclick = () => refresh();
  async function refresh() {
    if (pending || busy) return;
    pending = true; controls();
    try {
      capabilities = await (await request('/api/capabilities')).json();
      files = await (await request('/api/files')).json();
      byId('research-notice').textContent = `PDF, text, Markdown, CSV and code · ${Math.floor(capabilities.upload_bytes / 1048576)} MB per file. ` +
        (capabilities.search ? 'Web sends your message to search engines. ' : 'Web search is not connected. ') +
        (capabilities.python ? `Python runs offline in a disposable container (${capabilities.runner?.seconds ?? 'server-defined'} seconds/run, ${capabilities.python_calls} calls/turn).` : 'Python runner is not ready.');
      renderFiles(); feedback('');
    } catch (error) { feedback(error.message + ' Use Refresh tools to retry.'); }
    finally { pending = false; controls(); }
  }
  function safeWeb(value) {
    try {
      const u = new URL(value);
      return ['https:', 'http:'].includes(u.protocol) && !u.username && !u.password ? u.href : null;
    } catch { return null; }
  }
  function renderSources(parent, evidence) {
    parent.querySelector('.research-sources')?.remove();
    if (!evidence.sources?.length && !evidence.warnings?.length) return;
    const details = node('details', undefined, 'research-sources');
    details.append(node('summary', `Sources used · ${evidence.sources.length}`));
    details.append(node('p', 'These are the excerpts supplied to the model. Check that they support its claims.', 'source-note'));
    for (const warning of evidence.warnings || []) details.append(node('p', warning, 'tool-warning'));
    for (const source of evidence.sources || []) {
      const card = node('section', undefined, 'source-card');
      card.append(node('b', `[${source.label}] ${source.name} · ${source.locator}`));
      const href = source.kind === 'file' ? '/api/files/' + encodeURIComponent(source.source_id) : safeWeb(source.url);
      if (href) {
        const link = node('a', source.kind === 'file' ? 'Download file' : source.url);
        link.href = href;
        if (source.kind === 'web') { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
        else link.download = source.name;
        card.append(link);
      }
      if (source.retrieved) card.append(node('small', `Retrieved ${new Date(source.retrieved).toLocaleString()}`));
      card.append(node('pre', source.text)); details.append(card);
    }
    parent.append(details);
  }
  function renderPython(parent, result, running = false) {
    parent.querySelector('.python-running')?.remove();
    const details = node('details', undefined, 'python-result' + (running ? ' python-running' : ''));
    details.open = true;
    const state = running ? 'Running…' : result.timed_out ? 'Timed out' :
      result.exit_code === 0 ? 'Completed' : result.exit_code === null ? 'Unavailable' : `Exit ${result.exit_code}`;
    details.append(node('summary', 'Python · ' + state));
    const code = node('pre'); code.append(node('code', result.code)); details.append(code);
    if (!running) {
      details.append(node('b', 'Standard output'), node('pre', result.stdout || '(empty)'));
      if (result.stderr) details.append(node('b', 'Standard error'), node('pre', result.stderr));
      if (result.truncated) details.append(node('p', 'Output reached the runner resource limit.', 'tool-warning'));
      for (const artifact of result.artifacts || []) {
        const button = node('button', `Download ${artifact.name} (${artifact.size} bytes)`); button.type = 'button';
        button.onclick = () => {
          try {
            const bytes = Uint8Array.from(atob(artifact.data), c => c.charCodeAt(0));
            const url = URL.createObjectURL(new Blob([bytes], {type: 'application/octet-stream'}));
            const link = node('a'); link.href = url; link.download = artifact.name.replace(/[\/\\\x00-\x1f]/g, '_');
            link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
          } catch { button.textContent = 'Download failed — reopen the saved chat to retry'; }
        };
        details.append(button);
      }
    }
    parent.append(details);
  }
  globalThis.CrewResearch = {
    snapshot() {
      if (pending) throw Error('Wait for file upload or extraction to finish.');
      return {file_ids: [...selected], web_search: byId('web-search').checked && !!capabilities.search,
        python: byId('allow-python').checked && !!capabilities.python};
    },
    setBusy(value) { busy = value; controls(); },
    reset() { selected.clear(); renderFiles(); },
    render(parent, evidence) {
      renderSources(parent, evidence);
      for (const result of evidence.python || []) renderPython(parent, result);
    },
    event(parent, item) {
      if (item.type === 'sources') renderSources(parent, item.evidence);
      if (item.type === 'tool_start') renderPython(parent, {code: item.code}, true);
      if (item.type === 'tool_result') renderPython(parent, item.result);
    }
  };
  refresh();
})();
