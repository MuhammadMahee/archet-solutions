/* Attendance uses the portal session; all permissions are also enforced by the API. */
(() => {
  'use strict';
  const labels = {present:'Present', absent:'Absent', weekly_off:'Weekly Off', half_day:'Half Day', late:'Late'};
  let epoch = 0, entryRequest = 0, reportRequest = 0, revision = null, saving = false, initialized = false, canEdit = false, canExport = false, reportQuery = null;
  const active = token => token === epoch && currentUser && !currentUser.rest_mode;
  function message(id, text, error = false) { $(id).textContent = text; $(id).classList.toggle('error', error); }
  function clear() {
    window.attendanceDatePickers.close();
    epoch++; entryRequest++; reportRequest++; initialized = false; revision = null; saving = false; canEdit = false;
    canExport = false; reportQuery = null;
    $('attendance-excel').hidden = true; $('attendance-excel').disabled = true; $('attendance-export-note').hidden = true;
    $('attendance-form').closest('.attendance-entry').hidden = true;
    $('attendance-form').reset(); $('attendance-report-filters').reset();
    ['attendance-person','attendance-report-person','attendance-summary','attendance-rows'].forEach(id => $(id).replaceChildren());
    ['attendance-message','attendance-report-message','attendance-total','attendance-entry-state'].forEach(id => message(id,''));
    $('attendance-fields').disabled = true; $('attendance-save').disabled = true;
    $('attendance-reload').disabled = false; $('attendance-empty').hidden = true;
    window.attendanceDatePickers.sync();
  }
  async function loadEntry() {
    if (saving || !canEdit) return;
    const token = epoch, sequence = ++entryRequest;
    revision = null; $('attendance-save').disabled = true;
    document.querySelectorAll('[name="attendance-status"]').forEach(input => { input.checked = false; input.disabled = true; });
    message('attendance-message',''); message('attendance-entry-state','Loading attendance…');
    try {
      const query = new URLSearchParams({user_id:$('attendance-person').value, date:$('attendance-date').value});
      const data = await api('attendance/entry?' + query);
      if (!active(token) || sequence !== entryRequest) return;
      revision = data.entry?.revision || 0;
      document.querySelectorAll('[name="attendance-status"]').forEach(input => { input.disabled = false; input.checked = input.value === data.entry?.status; });
      message('attendance-entry-state', data.entry ? 'Saved: ' + labels[data.entry.status] : 'Not marked yet. Choose a status to save.');
      $('attendance-save').disabled = false;
    } catch (error) {
      if (!active(token) || sequence !== entryRequest) return;
      message('attendance-entry-state','Entry unavailable.'); message('attendance-message',error.message,true);
    }
  }
  async function loadReport() {
    const token = epoch, sequence = ++reportRequest;
    reportQuery = null; $('attendance-excel').disabled = true;
    message('attendance-report-message','Loading report…');
    $('attendance-rows').replaceChildren(); $('attendance-summary').replaceChildren();
    $('attendance-total').textContent = ''; $('attendance-empty').hidden = true;
    try {
      const query = new URLSearchParams({month:$('attendance-month').value});
      if ($('attendance-report-person').value) query.set('user_id',$('attendance-report-person').value);
      const data = await api('attendance/report?' + query);
      if (!active(token) || sequence !== reportRequest) return;
      reportQuery = query.toString(); $('attendance-excel').disabled = !canExport;
      $('attendance-summary').innerHTML = Object.entries(labels).map(([key,label]) => '<div><span>' + label + '</span><strong>' + data.counts[key] + '</strong></div>').join('');
      $('attendance-total').textContent = data.rows.length + ' saved entries · ' + data.present_days + ' present days (Present/Late = 1; Half Day = 0.5). Dates use Central time.';
      $('attendance-rows').innerHTML = data.rows.map(row => '<tr><td>' + escapeHTML(row.attendance_date) + '</td><td><strong>' + escapeHTML(row.display_name) + '</strong><small>@' + escapeHTML(row.username) + '</small></td><td><span class="attendance-badge ' + row.status + '">' + labels[row.status] + '</span></td><td>' + escapeHTML(row.updated_by_name) + '</td>' + (canEdit ? '<td><button type="button" class="subtle" data-attendance-user="' + escapeHTML(row.user_id) + '" data-attendance-date="' + escapeHTML(row.attendance_date) + '" aria-label="Edit attendance for ' + escapeHTML(row.display_name) + ' on ' + escapeHTML(row.attendance_date) + '">Edit</button></td>' : '') + '</tr>').join('');
      $('attendance-empty').hidden = data.rows.length > 0; message('attendance-report-message','');
    } catch (error) {
      if (active(token) && sequence === reportRequest) message('attendance-report-message',error.message,true);
    }
  }
  async function load() {
    if (saving) return;
    if (initialized) { await Promise.all([loadEntry(),loadReport()]); return; }
    $('attendance-form').closest('.attendance-entry').hidden = true;
    const token = ++epoch;
    const data = await api('attendance/team');
    if (!active(token)) return;
    canEdit = data.can_manage_all === true;
    canExport = data.can_export === true;
    $('attendance-excel').hidden = !canExport; $('attendance-export-note').hidden = !canExport;
    $('attendance-form').closest('.attendance-entry').hidden = !canEdit;
    document.querySelector('#page-attendance thead th:last-child').hidden = !canEdit;
    $('attendance-access').textContent = canEdit ? 'Manage attendance for anyone on your team and review the monthly report.' : 'View attendance and monthly reports.';
    const options = data.people.map(person => '<option value="' + escapeHTML(person.id) + '">' + escapeHTML(person.display_name) + ' (@' + escapeHTML(person.username) + ')' + (person.active ? '' : ' — Inactive') + '</option>').join('');
    $('attendance-person').innerHTML = options; $('attendance-person').value = currentUser.id;
    $('attendance-person').disabled = !data.can_manage_all;
    $('attendance-report-person').innerHTML = '<option value="">Everyone</option>' + options;
    $('attendance-report-person-label').hidden = !data.can_manage_all;
    $('attendance-date').max = data.today; $('attendance-date').value = data.today;
    $('attendance-month').value = data.today.slice(0,7);
    $('attendance-fields').disabled = !canEdit; initialized = true;
    window.attendanceDatePickers.sync();
    await Promise.all([loadEntry(),loadReport()]);
  }
  $('attendance-person').onchange = loadEntry;
  $('attendance-date').onchange = loadEntry;
  $('attendance-reload').onclick = () => initialized ? loadEntry() : load().catch(error => message('attendance-message',error.message,true));
  $('attendance-report-filters').onsubmit = event => { event.preventDefault(); if (initialized) loadReport(); };
  $('attendance-month').onchange = () => { if (initialized) loadReport(); };
  $('attendance-report-person').onchange = () => { if (initialized) loadReport(); };
  $('attendance-excel').onclick = async () => {
    if (!canExport || !reportQuery || !$('attendance-report-filters').reportValidity()) return;
    const token = epoch, sequence = reportRequest, query = reportQuery;
    $('attendance-excel').disabled = true;
    try {
      const response = await fetch('/api/internal/attendance/export?' + query, {credentials:'same-origin'});
      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.message || 'Unable to download attendance. Please retry.');
      }
      const file = await response.blob();
      if (!active(token) || sequence !== reportRequest) return;
      const url = URL.createObjectURL(file), link = document.createElement('a');
      link.href = url; link.download = 'archet-attendance-' + new URLSearchParams(query).get('month') + '.xlsx';
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      if (active(token) && sequence === reportRequest) message('attendance-report-message', error.message, true);
    } finally {
      if (active(token) && sequence === reportRequest) $('attendance-excel').disabled = !canExport || !reportQuery;
    }
  };
  $('attendance-rows').onclick = event => {
    const button = event.target.closest('[data-attendance-user]');
    if (!button || saving || !canEdit) return;
    $('attendance-person').value = button.dataset.attendanceUser;
    $('attendance-person').dispatchEvent(new Event('picker-sync'));
    $('attendance-date').value = button.dataset.attendanceDate;
    window.attendanceDatePickers.sync();
    loadEntry(); $('attendance-form').scrollIntoView({block:'center'}); window.attendanceDatePickers.focusDate();
  };
  $('attendance-form').onsubmit = async event => {
    event.preventDefault();
    const selected = document.querySelector('[name="attendance-status"]:checked');
    if (!selected || revision === null || saving || !canEdit) return;
    const token = epoch;
    const payload = {user_id:$('attendance-person').value, date:$('attendance-date').value, status:selected.value, revision};
    saving = true; $('attendance-fields').disabled = true; $('attendance-reload').disabled = true;
    message('attendance-message','Saving…');
    try {
      const result = await api('attendance','POST',payload);
      if (!active(token)) return;
      revision = result.revision;
      message('attendance-entry-state','Saved: ' + labels[payload.status]);
      message('attendance-message','Attendance saved.');
      $('attendance-month').value = payload.date.slice(0,7);
      window.attendanceDatePickers.sync();
      await loadReport();
    } catch (error) {
      if (active(token)) message('attendance-message',error.message,true);
    } finally {
      if (active(token)) { saving = false; $('attendance-fields').disabled = false; $('attendance-reload').disabled = false; }
    }
  };
  window.attendanceDashboard = {load,clear};
})();
