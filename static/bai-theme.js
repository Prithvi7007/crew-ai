/* Local appearance preference only. Never sent to a project or provider. */
(() => {
  const key = 'bai.appearance.theme';
  const valid = (value) => ['system','light','dark'].includes(value) ? value : 'system';
  function mount({document,control,media,storage}) {
    if (!control) return;
    let preference='system';
    try { preference=valid(storage?.getItem(key)); } catch {}
    const apply=()=>{
      control.value=preference;
      document.documentElement.dataset.theme=preference==='system'?(media.matches?'dark':'light'):preference;
    };
    const change=()=>{
      preference=valid(control.value);
      apply();
      try { storage?.setItem(key,preference); } catch {}
    };
    const onSystem=()=>{if(preference==='system')apply();};
    control.addEventListener('change',change);
    media.addEventListener('change',onSystem);
    apply();
    return ()=>{
      control.removeEventListener?.('change',change);
      media.removeEventListener?.('change',onSystem);
    };
  }
  globalThis.BaiTheme={mount};
})();
