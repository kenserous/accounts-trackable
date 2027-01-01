'use strict';

const byId = id => document.getElementById(id);
// Keep the original key so accounts saved before the rename remain visible.
const key = 'trackable.accounts.v1';
const dialog = byId('dialog');
const filter = byId('filter');
const search = byId('search');
const dateFormat = new Intl.DateTimeFormat('en-AU', {dateStyle: 'medium'});
let editing = null;
let records = [];

function readRecords() {
  const data = JSON.parse(localStorage.getItem(key) ?? '[]');
  if (!Array.isArray(data) || !data.every(row =>
    typeof row.id === 'string' && typeof row.website === 'string' &&
    typeof row.email === 'string' && Number.isFinite(Date.parse(row.added)))) {
    throw new Error('Invalid account data');
  }
  return data;
}

function reportFailure() {
  byId('notice').textContent = 'Unable to access saved accounts. Check browser storage permissions. Changes have not been saved.';
  byId('notice').hidden = false;
}

function refresh() {
  try {
    records = readRecords();
    byId('notice').hidden = true;
  } catch {
    reportFailure();
  }
  render();
}

function save(change) {
  try {
    // Another tab may have saved changes while the form was open.
    const next = change(readRecords());
    localStorage.setItem(key, JSON.stringify(next));
    records = next;
    byId('notice').hidden = true;
    return true;
  } catch (err) {
    if (dialog.open) {
      const error = byId('error');
      error.hidden = false;
      error.textContent = err.constructor === Error ? err.message : 'Could not save. Check your browser storage settings.';
    } else reportFailure();
    return false;
  }
}

function action(label, path, handler) {
  const button = document.createElement('button');
  button.className = 'icon';
  button.title = label;
  button.setAttribute('aria-label', label);
  button.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + path + '"/></svg>';
  button.onclick = handler;
  return button;
}

function render() {
  const emails = [...new Set(records.map(row => row.email))].sort();
  byId('total').textContent = records.length;
  byId('emails').textContent = emails.length;
  byId('sites').textContent = new Set(records.map(row => row.website)).size;
  const selected = filter.value;
  filter.replaceChildren(new Option('All email addresses', ''), ...emails.map(email => new Option(email, email)));
  if (emails.includes(selected)) filter.value = selected;
  const query = search.value.trim().toLowerCase();
  const rows = byId('rows');
  rows.replaceChildren();
  for (const row of records) {
    if (filter.value && row.email !== filter.value) continue;
    if (!row.website.includes(query) && !row.email.includes(query)) continue;
    const tr = rows.insertRow();
    const site = document.createElement('div');
    site.className = 'site';
    const avatar = document.createElement('span');
    avatar.className = 'avatar';
    avatar.setAttribute('aria-hidden', 'true');
    avatar.textContent = row.website.charAt(0).toUpperCase();
    site.append(avatar, row.website);
    tr.insertCell().append(site);
    tr.insertCell().textContent = row.email;
    tr.insertCell().textContent = dateFormat.format(new Date(row.added));
    const actions = document.createElement('div');
    actions.className = 'actions';
    const name = row.website + ' for ' + row.email;
    actions.append(
      action('Edit ' + name, 'M4 16l12-12a3 3 0 0 1 4 4L8 20l-5 1zM14 6l4 4', () => openForm(row)),
      action('Remove ' + name, 'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7', () => {
        if (confirm('Remove ' + name + ' from this tracker?') &&
            save(current => current.filter(item => item.id !== row.id))) render();
      })
    );
    tr.insertCell().append(actions);
  }
  byId('table').hidden = !rows.children.length;
  byId('empty').hidden = !!records.length;
  byId('noresults').hidden = !records.length || !!rows.children.length;
}

function openForm(row) {
  editing = row?.id ?? null;
  byId('title').textContent = editing ? 'Edit website' : 'Add website';
  byId('form').querySelector('[type=submit]').textContent = editing ? 'Save changes' : 'Add website';
  byId('website').value = row?.website ?? '';
  byId('email').value = row?.email ?? filter.value;
  byId('error').hidden = true;
  dialog.showModal();
  byId('website').focus();
}

document.querySelectorAll('[data-add]').forEach(button => button.onclick = () => openForm());
byId('cancel').onclick = () => dialog.close();
byId('form').onsubmit = event => {
  event.preventDefault();
  if (save(current => upsert(current, byId('website').value, byId('email').value, editing))) {
    dialog.close();
    // Clear both filters so the saved account is visible even if its address changed.
    search.value = '';
    filter.value = '';
    render();
  }
};
search.oninput = render;
filter.onchange = render;
window.addEventListener('storage', refresh);
refresh();
