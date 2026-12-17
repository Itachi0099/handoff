// Navigation only. Mutating actions stay in the run and task forms.
(() => {
  const trigger = document.querySelector('#commands');
  const dialog = document.createElement('dialog');
  dialog.id = 'palette';
  dialog.setAttribute('aria-label', 'Command palette');
  const input = el('input','field');
  input.placeholder = 'Find a command or run…';
  input.setAttribute('aria-label', 'Search commands and runs');
  const list = el('div','choices');
  const hint = el('div','muted','↑ ↓ Navigate     ↵ Select     Esc Close');
  dialog.append(input, list, hint);
  document.body.append(dialog);

  function populate() {
    const actions = [
      ['Mission control', renderBoard],
      ['New handoff', newChat],
      [sidebarToggle.title, () => sidebarToggle.click()],
      ...['dark','light','system'].map(mode => ['Theme · '+mode, () => applyTheme(mode)]),
      ...Array.from(document.querySelectorAll('.run-tab'), tab =>
        ['Run · '+tab.textContent, () => {
          // A snapshot can replace tabs while the palette is open.
          const current=document.getElementById(tab.id);
          current?.click();
          current?.focus();
        }]),
      ...runs.filter(run => !workspaceFilter.value || run.workspace===workspaceFilter.value).map(run => [short(run.workspace)+' / '+run.task+' · '+run.id, () => choose(run.id)])
    ];
    list.replaceChildren();
    for (const [title, action] of actions) {
      if (!title.toLowerCase().includes(input.value.toLowerCase().trim())) continue;
      const option = el('button','',title);
      option.onclick = () => {dialog.close(); action();};
      list.append(option);
    }
    if (!list.children.length) list.append(el('p','muted','No matching commands or runs'));
  }
  trigger.onclick = () => {
    input.value = '';
    populate();
    dialog.showModal();
    input.focus();
  };
  input.oninput = populate;
  dialog.addEventListener('keydown', event => {
    if (event.key === 'Enter' && event.target === input) {
      event.preventDefault();
      list.querySelector('button')?.click();
    }
    if (!['ArrowUp','ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    const items = [input, ...list.querySelectorAll('button')];
    items[(items.indexOf(event.target)+(event.key==='ArrowUp'?-1:1)+items.length)%items.length].focus();
  });
  document.addEventListener('keydown', event => {
    if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'k') return;
    event.preventDefault();
    if (document.querySelector('#retry-modal-backdrop')) return;
    if (dialog.open) dialog.close();
    else trigger.click();
  });
})();
