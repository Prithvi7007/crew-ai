/* Presentation-only shell: native mobile navigation, disclosures and small status badges. */
(() => {
  const $ = id => document.getElementById(id);
  const layout = document.querySelector('.layout');
  const sidebar = $('sidebar'), dialog = $('navigation-dialog'), toggle = $('sidebar-toggle');
  const mobile = matchMedia('(max-width: 800px)');
  let appearanceStorage;
  try { appearanceStorage=localStorage; } catch {}
  globalThis.BaiTheme?.mount({document,control:$('appearance-theme'),
    media:matchMedia('(prefers-color-scheme: dark)'),storage:appearanceStorage});
  $('activity-open')?.addEventListener('click',()=>{closeNavigation();$('runs-open').click();});

  // Browser-local display preference; never modifies project or account settings.
  const transparency = $('reduce-transparency');
  if (transparency) {
    try { transparency.checked = localStorage.getItem('crew.reduceTransparency') === 'true'; } catch {}
    const syncMaterial = () => {
      document.documentElement.dataset.transparency = transparency.checked ? 'solid' : 'glass';
    };
    syncMaterial();
    transparency.addEventListener('change', () => {
      syncMaterial();
      try { localStorage.setItem('crew.reduceTransparency', String(transparency.checked)); } catch {}
    });
  }
  let collapsed = false;
  try { collapsed = localStorage.getItem('crew.sidebarCollapsed') === 'true'; } catch {}
  function closeNavigation() { if (dialog.open) dialog.close(); }
  function reconcile() {
    if (mobile.matches) {
      $('navigation-slot').append(sidebar);
      layout.classList.remove('nav-collapsed');
      toggle.setAttribute('aria-controls', 'navigation-dialog');
      toggle.setAttribute('aria-expanded', String(dialog.open));
    } else {
      closeNavigation();
      layout.prepend(sidebar);
      layout.classList.toggle('nav-collapsed', collapsed);
      toggle.setAttribute('aria-controls', 'sidebar');
      toggle.setAttribute('aria-expanded', String(!collapsed));
    }
  }
  toggle.onclick = () => {
    if (mobile.matches) {
      if (dialog.open) closeNavigation();
      else { dialog.showModal(); toggle.setAttribute('aria-expanded', 'true'); }
    } else {
      collapsed = !collapsed;
      try { localStorage.setItem('crew.sidebarCollapsed', String(collapsed)); } catch {}
      reconcile();
    }
  };
  $('sidebar-close').onclick = closeNavigation;
  dialog.addEventListener('close', () => { if (mobile.matches) toggle.setAttribute('aria-expanded', 'false'); });
  dialog.addEventListener('keydown', event => {
    if(event.key!=='Tab' || !dialog.open)return;
    const items=[...dialog.querySelectorAll('button,input,select,a[href],[tabindex]')]
      .filter(el=>!el.disabled && el.tabIndex>=0 && el.getClientRects().length);
    const first=items[0],last=items.at(-1);
    if(!first)return;
    if(event.shiftKey && document.activeElement===first){event.preventDefault();last.focus();}
    else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first.focus();}
  });
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) closeNavigation();
  });
  sidebar.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (mobile.matches && button && !button.disabled && (button.closest('#history') ||
        ['new', 'project-new', 'project-settings', 'chats-open', 'plugins-open', 'tasks-open', 'runs-open', 'memory-open'].includes(button.id))) closeNavigation();
  }, true);
  $('project-select').addEventListener('change', () => { if (mobile.matches) closeNavigation(); });
  mobile.addEventListener('change', reconcile);
  $('chats-open').onclick = () => { closeNavigation(); $('prompt').focus(); };
  $('files-open').onclick = () => $('files-dialog').showModal();
  // Popovers must stay above the actual composer, even when mobile controls
  // wrap, a status message appears, or viewport height changes.
  const composer=document.querySelector('.composer');
  const measureComposer=()=>{
    const clearance=Math.max(0,Math.ceil(innerHeight-composer.getBoundingClientRect().top));
    document.documentElement.style.setProperty('--composer-clearance',clearance+'px');
  };
  if(typeof ResizeObserver==='function')new ResizeObserver(measureComposer).observe(composer);
  addEventListener('resize',measureComposer);
  measureComposer();

  // The actual project checkbox is the single source of truth, including
  // project restoration and submit locks. Mode changes never send messages.
  function syncMode() {
    const think=$('think');
    for (const [id,value] of [['mode-standard',false],['mode-smart',true]]) {
      $(id).setAttribute('aria-pressed',String(think.checked===value));
      $(id).disabled=think.disabled;
    }
  }
  $('think').addEventListener('change',syncMode);
  for (const [id,value] of [['mode-standard',false],['mode-smart',true]]) {
    $(id).addEventListener('click',()=>{
      if($('think').disabled)return;
      $('think').checked=value;
      $('think').dispatchEvent(new Event('change',{bubbles:true}));
    });
  }
  $('messages').addEventListener('click',event=>{
    const action=event.target.closest('.home-actions button');
    if(!action || $('prompt').disabled)return;
    if(action.dataset.open==='files') {
      if(!$('files-open').disabled)$('files-open').click();
      return;
    }
    if(!$('prompt').value && action.dataset.prompt) {
      $('prompt').value=action.dataset.prompt;
      $('prompt').dispatchEvent(new Event('input',{bubbles:true}));
    }
    $('prompt').focus();
  });

  for(const id of ['project-dialog','plugin-dialog','runs-dialog','compare-dialog','memory-dialog','tasks-dialog'])$(id).addEventListener('close',()=>{
    if(mobile.matches && !dialog.open && document.activeElement===document.body)toggle.focus();
  });
  function countBadge(id, count) { $(id).textContent = String(count); $(id).hidden = count === 0; }
  function refreshTools() {
    countBadge('active-tools-count', ['web-search', 'allow-python', 'github-read', 'background-run'].filter(id => $(id).checked).length);
  }
  for (const id of ['web-search', 'allow-python', 'github-read', 'background-run']) $(id).addEventListener('change', refreshTools);
  function connection(connected, description = '') {
    $('health-panel').classList.toggle('is-connected', connected);
    $('health-label').textContent = /No models/i.test(description) ? 'No models' : /Connecting/i.test(description) ? 'Connecting…' : connected ? 'Connected' : 'Offline';
    $('health-toggle').setAttribute('aria-label','Connection details: '+$('health-label').textContent+($('health-activity').hidden?'':' · '+$('health-activity').title));
  }
  globalThis.CrewShell = {
    closeNavigation, refreshTools, connection, syncMode,
    projectChanged(project) { $('workspace-name').textContent = project.name; refreshTools(); },
    filesChanged(count, busy) { countBadge('selected-files-count', count); $('files-open').disabled = busy; }
  };
  globalThis.bindDisclosureMenus(document);
  reconcile(); refreshTools(); syncMode();
  try { countBadge('selected-files-count',globalThis.CrewResearch?.snapshot().file_ids.length || 0); } catch {}
  connection($('dot').classList.contains('online'),$('connection').textContent);
  const project = globalThis.CrewWorkspace?.project;
  if (project?.name) globalThis.CrewShell.projectChanged(project);
})();
