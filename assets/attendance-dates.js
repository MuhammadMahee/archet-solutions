/* Styled Attendance calendars; native inputs retain validation and API values. */
(() => {
  'use strict';
  const months = ['January','February','March','April','May','June','July','August','September','October','November','December'];
  const weekdays = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
  const pad = number => String(number).padStart(2, '0');
  const iso = date => String(date.getFullYear()).padStart(4, '0') + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate());
  const parse = value => new Date((value.length === 7 ? value + '-01' : value) + 'T12:00:00');
  const shift = (date, days) => { const next = new Date(date); next.setDate(next.getDate() + days); return next; };
  const pickers = new Map();
  let opened = null;

  function makePicker(id, label, monthOnly) {
    const input = document.getElementById(id);
    const trigger = document.createElement('button');
    trigger.type = 'button'; trigger.id = id + '-trigger'; trigger.className = 'picker-trigger attendance-date-trigger';
    trigger.setAttribute('aria-haspopup', 'dialog'); trigger.setAttribute('aria-expanded', 'false');
    const value = document.createElement('span'); value.className = 'picker-value'; trigger.append(value);
    input.classList.add('picker-native'); input.tabIndex = -1; input.setAttribute('aria-hidden', 'true'); input.after(trigger);
    const dialog = document.createElement('dialog');
    dialog.id = id + '-calendar'; dialog.className = 'attendance-calendar';
    dialog.setAttribute('aria-label', 'Choose ' + label.toLowerCase());
    trigger.setAttribute('aria-controls', dialog.id);
    dialog.innerHTML = '<div class="attendance-calendar-top"><span>' + label + '</span><button type="button" class="attendance-calendar-close" aria-label="Close calendar">×</button></div>' +
      '<div class="attendance-calendar-nav"><button type="button" class="attendance-calendar-prev">‹</button><button type="button" class="attendance-calendar-title" aria-live="polite"></button><button type="button" class="attendance-calendar-next">›</button></div>' +
      '<div class="attendance-calendar-grid"></div><div class="attendance-calendar-footer"><button type="button" class="attendance-calendar-today"></button><span></span></div>';
    document.body.append(dialog);
    const title = dialog.querySelector('.attendance-calendar-title');
    const previous = dialog.querySelector('.attendance-calendar-prev');
    const next = dialog.querySelector('.attendance-calendar-next');
    const grid = dialog.querySelector('.attendance-calendar-grid');
    const shortcut = dialog.querySelector('.attendance-calendar-today');
    let view = null, monthView = monthOnly;
    const today = () => document.getElementById('attendance-date').max;
    const allowed = date => {
      const candidate = monthOnly ? iso(date).slice(0, 7) : iso(date);
      return date.getFullYear() >= 1 && date.getFullYear() <= 9999 &&
        (!input.min || candidate >= input.min) && (!input.max || candidate <= input.max);
    };
    const close = () => { if (dialog.open) dialog.close(); };
    function sync() {
      const selected = input.value ? parse(input.value) : null;
      value.textContent = selected ? months[selected.getMonth()] + (monthOnly ? ' ' : ' ' + selected.getDate() + ', ') + selected.getFullYear() : 'Choose ' + label.toLowerCase();
      trigger.setAttribute('aria-label', label + ': ' + value.textContent);
      const disabled = input.matches(':disabled');
      if (trigger.disabled !== disabled) trigger.disabled = disabled;
      if (trigger.disabled || !input.closest('section')?.getClientRects().length) close();
    }
    function choose(date) {
      if (!allowed(date) || input.matches(':disabled')) return;
      input.value = monthOnly ? iso(date).slice(0, 7) : iso(date);
      sync(); close();
      input.dispatchEvent(new Event('input', {bubbles:true}));
      input.dispatchEvent(new Event('change', {bubbles:true}));
    }
    function focusValue(date) {
      grid.querySelector('[data-date="' + (monthView ? iso(date).slice(0, 7) : iso(date)) + '"]:not(:disabled)')?.focus();
    }
    function draw(focus = false, focused = null) {
      grid.replaceChildren();
      grid.classList.toggle('is-months', monthView);
      title.textContent = monthView ? String(view.getFullYear()) : months[view.getMonth()] + ' ' + view.getFullYear();
      title.disabled = monthView;
      title.setAttribute('aria-label', monthView ? 'Year ' + view.getFullYear() : 'Choose month in ' + view.getFullYear());
      previous.setAttribute('aria-label', monthView ? 'Previous year' : 'Previous month');
      next.setAttribute('aria-label', monthView ? 'Next year' : 'Next month');
      const first = new Date(view), last = new Date(view);
      first.setFullYear(view.getFullYear() - (monthView ? 1 : 0), monthView ? 0 : view.getMonth() - 1, 1);
      last.setFullYear(view.getFullYear() + (monthView ? 1 : 0), monthView ? 11 : view.getMonth() + 1, 1);
      previous.disabled = first.getFullYear() < 1 || (!!input.min && iso(first).slice(0, monthView ? 4 : 7) < input.min.slice(0, monthView ? 4 : 7));
      next.disabled = last.getFullYear() > 9999 || (!!input.max && iso(last).slice(0, monthView ? 4 : 7) > input.max.slice(0, monthView ? 4 : 7));
      if (!monthView) weekdays.forEach(day => {
        const heading = document.createElement('span'); heading.className = 'attendance-calendar-weekday'; heading.textContent = day; grid.append(heading);
      });
      const start = monthView ? new Date(view) : shift(view, -view.getDay());
      const count = monthView ? 12 : Math.ceil((view.getDay() + new Date(view.getFullYear(), view.getMonth() + 1, 0).getDate()) / 7) * 7;
      const preferred = focused || (input.value && (monthView ? input.value.slice(0, 4) === iso(view).slice(0, 4) : input.value.slice(0, 7) === iso(view).slice(0, 7)) ? parse(input.value) : view);
      for (let index = 0; index < count; index++) {
        const date = monthView ? new Date(view) : shift(start, index);
        if (monthView) date.setMonth(index);
        const key = monthView ? iso(date).slice(0, 7) : iso(date);
        const button = document.createElement('button'); button.type = 'button'; button.dataset.date = key;
        button.textContent = monthView ? months[index].slice(0, 3) : String(date.getDate());
        button.setAttribute('aria-label', months[date.getMonth()] + (monthView ? ' ' : ' ' + date.getDate() + ', ') + date.getFullYear());
        button.setAttribute('aria-pressed', String(monthView ? input.value.slice(0, 7) === key : input.value === key));
        if (key === (monthView ? today().slice(0, 7) : today())) button.setAttribute('aria-current', 'date');
        button.classList.toggle('is-other-month', !monthView && date.getMonth() !== view.getMonth());
        button.disabled = monthView && !monthOnly ? (!!input.max && key > input.max.slice(0, 7)) || (!!input.min && key < input.min.slice(0, 7)) : !allowed(date);
        button.tabIndex = (monthView ? iso(preferred).slice(0, 7) : iso(preferred)) === key ? 0 : -1;
        button.onclick = () => {
          if (monthView && !monthOnly) { view = new Date(date); monthView = false; draw(true); }
          else choose(date);
        };
        button.onkeydown = event => navigate(event, date);
        grid.append(button);
      }
      if (!grid.querySelector('button[tabindex="0"]:not(:disabled)')) {
        const available = grid.querySelector('button:not(:disabled)'); if (available) available.tabIndex = 0;
      }
      shortcut.textContent = monthOnly ? 'This month' : 'Today';
      shortcut.disabled = !today() || !allowed(parse(monthOnly ? today().slice(0, 7) : today()));
      dialog.querySelector('.attendance-calendar-footer span').textContent = monthOnly ? 'Choose a report month' : 'Dates use Central time';
      position();
      if (focus) { if (focused) focusValue(focused); else grid.querySelector('button[tabindex="0"]')?.focus(); }
    }
    function navigate(event, date) {
      const keys = ['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End','PageUp','PageDown'];
      if (!keys.includes(event.key)) return;
      event.preventDefault();
      const candidate = new Date(date), key = event.key;
      if (monthView) {
        const offset = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-3, ArrowDown:3};
        if (key in offset) candidate.setMonth(candidate.getMonth() + offset[key]);
        else if (key === 'Home' || key === 'End') candidate.setMonth(key === 'Home' ? 0 : 11);
        else candidate.setFullYear(candidate.getFullYear() + (key === 'PageUp' ? -1 : 1));
      } else if (key === 'PageUp' || key === 'PageDown') {
        const day = candidate.getDate(); candidate.setDate(1);
        candidate.setMonth(candidate.getMonth() + (key === 'PageUp' ? -1 : 1));
        candidate.setDate(Math.min(day, new Date(candidate.getFullYear(), candidate.getMonth() + 1, 0).getDate()));
      } else {
        const offset = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-7, ArrowDown:7, Home:-date.getDay(), End:6-date.getDay()};
        candidate.setDate(candidate.getDate() + offset[key]);
      }
      if (monthView && !monthOnly) {
        if (candidate.getFullYear() < 1 || candidate.getFullYear() > 9999 || (input.max && iso(candidate).slice(0, 7) > input.max.slice(0, 7))) return;
      } else if (!allowed(candidate)) return;
      view = new Date(candidate); view.setDate(1); draw(true, candidate);
    }
    function position() {
      if (!dialog.open) return;
      const rect = trigger.getBoundingClientRect(), width = Math.min(320, innerWidth - 24);
      dialog.style.width = width + 'px';
      dialog.style.maxHeight = Math.max(120, innerHeight - 24) + 'px';
      dialog.style.left = Math.max(12, Math.min(rect.left, innerWidth - width - 12)) + 'px';
      const height = dialog.getBoundingClientRect().height;
      const below = rect.bottom + 8;
      dialog.style.top = Math.max(12, Math.min(below + height <= innerHeight - 12 ? below : rect.top - height - 8, innerHeight - height - 12)) + 'px';
    }
    trigger.onclick = () => {
      if (input.matches(':disabled')) return;
      if (opened) opened.close();
      view = parse(input.value || today()); view.setDate(1); monthView = monthOnly;
      draw(); dialog.showModal(); opened = {close, position}; trigger.setAttribute('aria-expanded', 'true');
      position(); grid.querySelector('button[tabindex="0"]')?.focus();
    };
    title.onclick = () => { monthView = true; draw(true); position(); };
    for (const [button, offset] of [[previous, -1], [next, 1]]) button.onclick = () => {
      if (monthView) view.setFullYear(view.getFullYear() + offset); else view.setMonth(view.getMonth() + offset);
      draw(); position();
    };
    shortcut.onclick = () => choose(parse(monthOnly ? today().slice(0, 7) : today()));
    dialog.querySelector('.attendance-calendar-close').onclick = close;
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
    });
    dialog.addEventListener('close', () => {
      trigger.setAttribute('aria-expanded', 'false');
      if (!document.querySelector('.attendance-calendar[open]')) opened = null;
      if (!trigger.matches(':disabled') && trigger.getClientRects().length) trigger.focus({preventScroll:true});
    });
    input.addEventListener('change', sync);
    input.addEventListener('invalid', () => { trigger.focus(); }, true);
    new MutationObserver(sync).observe(input.closest('fieldset') || input, {attributes:true, subtree:true, attributeFilter:['disabled','max','min']});
    pickers.set(id, {sync, close, trigger}); sync();
  }
  makePicker('attendance-date', 'Date', false);
  makePicker('attendance-month', 'Month', true);
  window.addEventListener('resize', () => opened?.position());
  document.addEventListener('click', event => { if (event.target.closest('[data-page],#logout')) opened?.close(); });
  window.attendanceDatePickers = {
    sync: () => pickers.forEach(picker => picker.sync()),
    close: () => pickers.forEach(picker => picker.close()),
    focusDate: () => pickers.get('attendance-date').trigger.focus()
  };
})();
