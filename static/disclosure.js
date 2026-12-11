/* Small native-details enhancement. Native summary keyboard behavior is preserved. */
(function () {
  function bindDisclosureMenus(root = document) {
    const menus = () => [...root.querySelectorAll('details[data-popover]')];
    const closeOthers = current => {
      for (const menu of menus()) if (menu !== current) menu.open = false;
    };
    function onToggle(event) {
      const menu = event.target;
      if (menu.matches?.('details[data-popover]') && menu.open) closeOthers(menu);
    }
    function onClick(event) {
      for (const menu of menus()) if (menu.open && !menu.contains(event.target)) menu.open = false;
    }
    function onKey(event) {
      if (event.key !== 'Escape') return;
      const menu = menus().find(item => item.open);
      if (!menu) return;
      event.preventDefault();
      menu.open = false;
      menu.querySelector('summary')?.focus();
    }
    root.addEventListener('toggle', onToggle, true);
    root.addEventListener('click', onClick);
    root.addEventListener('keydown', onKey);
    return () => {
      root.removeEventListener('toggle', onToggle, true);
      root.removeEventListener('click', onClick);
      root.removeEventListener('keydown', onKey);
    };
  }
  globalThis.bindDisclosureMenus = bindDisclosureMenus;
})();
