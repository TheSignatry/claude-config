// The Jira update queue page. Rows come live from the artifact db (rows/{n} and drafts/{n},
// written by Claude); the user's decisions and the page's progress go to choices/{n}. Every
// row is decided and finished here: approve, reject, edit wording, copy and mark posted, and,
// through the viewer's own Atlassian connector, verify a posted comment, create a new ticket
// and its links, apply field edits, and make the status move. It posts a comment only when
// the viewer's switch (meta/prefs) is on and they click Apply now on a plan that says so,
// or to finish a post a click already started, whatever the switch says by then.
// Shared and Jira data is set with textContent only.
{
const DATA = JSON.parse(document.getElementById('page-data').textContent);
const $ = id => document.getElementById(id);
const note = $('dbnote');
const allBtn = $('approve-all');
const postSwitch = $('post-switch');
const rows = new Map();      // id -> rows/{n}
const drafts = new Map();    // id -> drafts/{n}
const decided = new Map();   // id -> choices/{n}
const cards = new Map();     // id -> article element
const plans = new Map();     // id -> {lines, plan}: what Apply now will do
const errors = new Map();    // id -> {text, close, choices}
const picks = new Map();     // id -> the comment id the user picked when several matched
const onlyBox = new Map();   // id -> "comment only" ticked
const editing = new Map();   // id -> the wording being edited
const copiedAt = new Map();  // id -> when Copy comment last worked, for the "Copied" label
const phases = new Map();    // id -> what a busy row is doing, shown in its card
const busyIds = new Set();
const calm = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
const ENTER_MS = 700;  // the longest entrance animation in queue_page.css
const HALTED = ['Blocked', 'Canceled', 'ARCHIVED'];
const ACTIONS = ['approve', 'reject', 'applying', 'done', 'failed'];
const CLOSED = ['done', 'reject', 'failed'];  // a row in one of these leaves for the log
const CARRY = ['comment', 'comment_only', 'comment_id', 'created_key', 'posting_at', 'claimed_at', 'posting_tab'];  // kept as a row moves from approve to done
const LEASE_MS = 5000;         // the db lease on a claim; it ends on its own
const CLAIM_MS = 120000;       // another tab's claim younger than this is a post in progress
const LOOKBACK_MS = 60000;     // a retry counts the viewer's comments from this long before the first try
const CLOCK_SLACK_MS = 120000; // a comment this long before its row was queued still matches it
const SERVER = DATA.server || 'Atlassian MCP';  // the connector's name from the settings, as the page declares it
const KEY = /^([A-Z][A-Z0-9]*)-\d+$/;
const MENTION = /(^|\s)@[A-Z]/;
const NEW_KEY = /^NEW-\d+$/;
let config = null;
let prefs = {};  // meta/prefs: the viewer's own page settings; the page is its only writer
let prefsError = '';  // why the switch didn't save, kept in dbnote until it saves
const TAB = Math.random().toString(36).slice(2, 12);  // names this tab when it claims a post
let db = null;
let jira = null;
let me = null;
let jiraMissing = '';  // why the connector isn't usable here, once that is known
let counted = false;  // counts pulse when they change, not when the queue first loads
let notice = null;  // {id, at}: the row this tab last finished, rejected, or closed

const noDb = setTimeout(() => {
  if (!db) note.textContent = 'The queue could not load in this view. Open it in claude.ai, signed in as its owner.';
}, 10000);

// ---------- building blocks ----------

function el(tag, props, kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'data') Object.assign(e.dataset, v);
    else if (k === 'attrs') for (const [a, x] of Object.entries(v)) e.setAttribute(a, x);
    else e[k] = v;
  }
  for (const kid of kids || []) if (kid) e.appendChild(kid);
  return e;
}

function button(label, fn, cls) {
  const b = el('button', {textContent: label, className: cls || ''});
  b.addEventListener('click', () => fn());
  return b;
}

function ticketLink(key) {
  const base = config && config.base;
  if (base && KEY.test(String(key || ''))) return el('a', {href: base + key, textContent: key});
  return el('span', {textContent: key || ''});
}

function stamp(s) { return String(s || '').slice(0, 16).replace('T', ' '); }

// A saved ISO time as the viewer's local date; the raw text when it doesn't parse.
function localDay(s) {
  const t = Date.parse(String(s || ''));
  if (Number.isNaN(t)) return String(s || '').slice(0, 10);
  const d = new Date(t), two = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

// Starts a node's entrance animation at the time it first appeared, so a repaint that
// rebuilds it carries on where it was instead of playing it again.
function enter(node, since, ms) {
  const gone = Date.now() - Number(since || 0);
  if (calm || !(gone >= 0 && gone < (ms || ENTER_MS))) return node;
  node.className = (node.className ? node.className + ' ' : '') + 'enter';
  node.setAttribute('style', `animation-delay:-${gone}ms`);
  return node;
}

function pulse(node) {
  if (!calm && node && typeof node.animate === 'function') {
    node.animate([{transform: 'scale(1.18)'}, {transform: 'none'}], {duration: 320, easing: 'ease-out'});
  }
}

function jump(node) {
  if (node && typeof node.scrollIntoView === 'function') node.scrollIntoView({behavior: calm ? 'auto' : 'smooth', block: 'start'});
}

// Rows of a textarea that fit the text: wrapped lines counted at about 80 characters.
function rowsFor(text) {
  const lines = String(text || '').split('\n').reduce((n, line) => n + Math.max(1, Math.ceil(line.length / 80)), 0);
  return Math.min(30, Math.max(6, lines + 1));
}

// ---------- state ----------

function commentOf(id) {
  const d = decided.get(id);
  if (d && state(id) !== 'stale' && typeof d.comment === 'string') return d.comment;
  return (drafts.get(id) || {}).comment || '';
}

// A comment the page may post: the switch is on, Jira is there, and it has no @Name, which
// posted as markdown would notify nobody, so those stay by hand.
function canPost(id) {
  return !!prefs.post_comments && postable(id);
}

// The row has started a post: its claim or a retry of it.
function posting(id) {
  return !!(decided.get(id) || {}).posting_at;
}

// What a retry of an interrupted post needs, whatever the switch says now.
function postable(id) {
  const text = commentOf(id);
  return !!(jira && text && !MENTION.test(text));
}

// A pending row's tick counts before it is saved: Apply now saves it with the approval.
function commentOnly(id) {
  if (state(id) === 'pending') return !!onlyBox.get(id);
  const d = decided.get(id);
  return !!(d && state(id) !== 'stale' && d.comment_only);
}

// pending, stale, approve, applying, done, reject, failed; loading while the draft hasn't arrived.
function state(id) {
  const row = rows.get(id), draft = drafts.get(id), d = decided.get(id);
  if (!row || !draft || draft.drafted !== row.drafted) return 'loading';
  if (!d) return 'pending';
  if (d.item_updated !== row.drafted || !ACTIONS.includes(d.action)) return 'stale';
  return d.action;
}

// A closed row Claude has already recorded in its plan note stays closed: reopening it would
// leave the note wrong, since a logged row is never reported again. Ask Claude to redraft it.
function canUndo(id) {
  return !(rows.get(id) || {}).logged;
}

function hasOther(id) {
  const d = drafts.get(id) || {};
  return !!(d.status_to || (d.fields && Object.keys(d.fields).length));
}

function changeText(id) {
  const d = drafts.get(id) || {};
  const only = commentOnly(id);
  const parts = [];
  if (d.new_ticket) parts.push('new ticket');
  if (d.status_to && !only) parts.push(`${d.status_from || '?'} -> ${d.status_to}`);
  if (d.fields && !only) parts.push('fields: ' + Object.keys(d.fields).join(', '));
  if (d.comment) parts.push(only ? 'comment only' : 'comment');
  return parts.join(', ');
}

function section(id) {
  const s = state(id);
  if (CLOSED.includes(s)) return 'log';
  // A comment the page is posting waits for nobody, so it stays out of "to post".
  if ((s === 'approve' || s === 'applying') && commentOf(id) && !posting(id)) return 'to-post';
  return 'review';
}

// What the page does in Jira for this row, from the draft and the project's flow.
function specOf(id) {
  const row = rows.get(id), d = drafts.get(id);
  const only = commentOnly(id);
  const match = KEY.exec(row.ticket || '');
  const project = d.new_ticket ? d.new_ticket.project : match && match[1];
  const flow = ((config && config.projects || {})[project] || {}).flow || [];
  return {
    key: row.ticket, flow, status_from: d.status_from || null,
    status_to: only ? null : d.status_to || null,
    comment: commentOf(id),
    fields: only || !d.fields ? null : {set: d.fields, base: d.base || {}},
    new_ticket: d.new_ticket || null, created: row.created,
  };
}

// ---------- painting ----------

function paintAll() {
  const ids = [...rows.keys()].sort((a, b) => Number(a) - Number(b));
  for (const id of [...cards.keys()]) if (!rows.has(id)) { cards.get(id).remove(); cards.delete(id); }
  const log = $('log');
  const logged = [];
  for (const id of ids) {
    const where = section(id);
    if (where === 'log') {
      if (cards.has(id)) { cards.get(id).remove(); cards.delete(id); }
      logged.push(id);
      continue;
    }
    let card = cards.get(id);
    if (!card) { card = el('article', {className: 'item', data: {id, born: String(Date.now())}}); cards.set(id, card); }
    if (!editing.has(id) || state(id) !== 'pending') { editing.delete(id); build(card, id); }
    const home = $(where);
    if (card.parentElement !== home) {
      const after = [...home.children].find(c => Number(c.dataset.id) > Number(id));
      home.insertBefore(card, after || null);
    }
  }
  logged.sort((a, b) => String((decided.get(b) || {}).at || '').localeCompare(String((decided.get(a) || {}).at || '')));
  log.replaceChildren(...logged.map(logRow));
  if (!logged.length) log.appendChild(el('tr', {}, [el('td', {colSpan: 6, textContent: 'Nothing posted, rejected, or failed yet.'})]));
  counts(ids, logged);
  paintNotice();
}

// What this tab just finished, near the top, since the row itself leaves for the log.
function paintNotice() {
  const box = $('done-note');
  const s = notice && rows.has(notice.id) ? state(notice.id) : '';
  if (!CLOSED.includes(s)) { box.hidden = true; box.replaceChildren(); return; }
  const id = notice.id, d = decided.get(id) || {};
  const notes = Array.isArray(d.notes) ? d.notes.filter(n => typeof n === 'string') : [];
  const said = {done: `Row ${id} finished`, reject: `Row ${id} rejected`, failed: `Row ${id} closed as failed`}[s];
  const parts = [el('span', {textContent: said + (s === 'done' && notes.length ? ': ' + notes.join('; ') : '') + '.'})];
  const link = s === 'done' && resultLink(d, 'See the comment', 'See the ticket');
  if (link) parts.push(link);
  if (s !== 'done' && canUndo(id)) parts.push(button('Undo', () => undo(id)));
  parts.push(button('Dismiss', () => { notice = null; paintAll(); }, 'quiet'));
  box.replaceChildren(...parts);
  box.hidden = false;
}

function setNotice(id) {
  notice = {id, at: Date.now()};
  const box = $('done-note');
  if (!calm && typeof box.animate === 'function') {
    box.animate([{opacity: 0, transform: 'translateY(-6px)'}, {opacity: 1, transform: 'none'}], {duration: 260, easing: 'ease-out'});
  }
}

function counts(ids, logged) {
  const posting = ids.filter(id => section(id) === 'to-post');
  const review = ids.filter(id => section(id) === 'review');
  const set = (name, n) => {
    const b = $(name);
    if (counted && String(b.textContent) !== String(n)) pulse(b);
    b.textContent = n;
  };
  set('n-post', posting.length);
  set('n-pending', review.length);
  set('n-flagged', review.filter(id => ((drafts.get(id) || {}).flags || []).length).length);
  set('n-closed', logged.length);
  $('go-post').className = 'tile' + (posting.length ? ' hot' : '');
  counted = !!config;
  $('post-empty').hidden = posting.length > 0;
  $('review-empty').hidden = review.length > 0;
  const open = approvable(ids);
  allBtn.hidden = !db || open.length === 0;
  postSwitch.checked = !!prefs.post_comments;
  postSwitch.disabled = !db || !jira;
  allBtn.textContent = `Approve all unflagged (${open.length})`;
  if (!db) return;
  if (!config) note.textContent = 'Loading the queue.';
  else if (!jira) note.textContent = jiraMissing || `Connect ${SERVER} in claude.ai Settings, Connectors to finish rows here. Approvals and rejections still save.`;
  else note.textContent = prefsError;
}

// Pending, unflagged rows that Approve alone moves on: comments, and with no connector any row.
function approvable(ids) {
  return ids.filter(id => state(id) === 'pending' && !((drafts.get(id) || {}).flags || []).length
    && (!!(drafts.get(id) || {}).comment || !jira));
}

// A finished row's result as a link, only when the page saved an https URL for it.
function resultLink(d, commentText, ticketText) {
  if (typeof d.result !== 'string' || !d.result.startsWith('https://')) return null;
  return el('a', {href: d.result, textContent: d.result.includes('focusedCommentId') ? commentText : ticketText});
}

function logRow(id) {
  const row = rows.get(id), d = decided.get(id) || {};
  const s = state(id);
  const key = s === 'done' && d.created_key ? d.created_key : row.ticket;
  const result = el('td');
  const link = s === 'done' && resultLink(d, 'posted comment', 'ticket');
  if (link) result.appendChild(link);
  if (s === 'failed' && typeof d.reason === 'string') result.appendChild(el('span', {textContent: d.reason + ' '}));
  if ((s === 'reject' || s === 'failed') && canUndo(id)) result.appendChild(button('Undo', () => undo(id)));
  const tr = el('tr');
  if (notice && notice.id === id) enter(tr, notice.at, 2000);
  tr.replaceChildren(
    el('td', {className: 'n', textContent: id}),
    el('td', {}, [ticketLink(key)]),
    el('td', {textContent: changeText(id)}),
    el('td', {textContent: {done: 'posted', reject: 'rejected', failed: 'failed'}[s]}),
    el('td', {textContent: localDay(d.at)}),
    result,
  );
  return tr;
}

function dl(pairs) {
  const box = el('dl', {className: 'fields'});
  for (const [k, v] of pairs) {
    if (v == null || v === '') continue;
    box.appendChild(el('dt', {textContent: k}));
    box.appendChild(el('dd', {}, [typeof v === 'string' ? el('span', {textContent: v}) : v]));
  }
  return box;
}

function chips(list) {
  return el('span', {className: 'chips'}, (Array.isArray(list) ? list : []).map(x => el('span', {className: 'chip', textContent: String(x)})));
}

function accountText(value) {
  const id = idOf(value);
  return id ? `Assign to account …${String(id).slice(-6)}` : 'Leave unassigned';
}

// A link end as the reviewer reads it: this row's own new ticket, another row's, or a key.
function endName(end, self) {
  if (end === 'NEW') return 'this new ticket';
  if (!NEW_KEY.test(String(end))) return String(end);
  const id = [...rows.keys()].filter(k => k !== self && rows.get(k).ticket === end).sort((a, b) => Number(b) - Number(a))[0];
  return id ? `row ${id}'s new ticket` : String(end);
}

function newTicketDetails(id, t) {
  const links = (t.links || []).map(l => {
    const line = linkText(l, end => endName(end, id));
    return el('li', {textContent: line.charAt(0).toUpperCase() + line.slice(1)});
  });
  return dl([
    ['Create', `${t.project || ''} ${t.type || ''}`.trim()],
    ['Summary', t.summary],
    ['Description', t.description ? el('div', {className: 'text', textContent: t.description}) : null],
    ['Labels', t.labels && t.labels.length ? chips(t.labels) : null],
    ['Assignee', t.assignee ? accountText(t.assignee) : null],
    ['Parent', t.parent ? ticketLink(t.parent) : null],
    ['Links', links.length ? el('ul', {className: 'links'}, links) : null],
  ]);
}

// Each field edit as one line; a text field shows what it holds now and what it will hold.
function fieldDetails(d) {
  const box = el('div', {className: 'edits'});
  for (const [name, want] of Object.entries(d.fields || {})) {
    if (name === 'labels') {
      box.appendChild(el('p', {className: 'edit'}, [el('span', {textContent: 'Add labels '}), chips(want)]));
    } else if (name === 'assignee') {
      box.appendChild(el('p', {className: 'edit', textContent: accountText(want)}));
    } else if (typeof want === 'string') {
      const was = (d.base || {})[name];
      box.appendChild(el('p', {className: 'edit', textContent: `Change the ${name}`}));
      box.appendChild(el('div', {className: 'compare'}, [
        el('div', {}, [el('p', {className: 'label', textContent: 'Now'}), el('div', {className: 'text was', textContent: typeof was === 'string' && was ? was : '(empty)'})]),
        el('div', {}, [el('p', {className: 'label', textContent: 'Will be'}), el('div', {className: 'text', textContent: want})]),
      ]));
    } else {
      box.appendChild(el('p', {className: 'edit', textContent: `Set ${name} to ${JSON.stringify(want)}`}));
    }
  }
  return box;
}

function build(card, id) {
  const row = rows.get(id), d = drafts.get(id) || {};
  const s = state(id);
  const only = commentOnly(id);
  const flags = d.flags || [];
  card.className = 'item' + (flags.length ? ' flagged' : '') + (s !== 'pending' && s !== 'loading' ? ' done' : '')
    + (busyIds.has(id) ? ' busy' : '');
  card.removeAttribute('style');
  enter(card, card.dataset.born);
  const parts = [
    el('h3', {}, [ticketLink(row.ticket), el('span', {textContent: ' ' + (row.title || '')})]),
    el('p', {className: 'meta', textContent: [row.repo, row.source, row.moment].filter(Boolean).join(' · ') + ` · drafted ${stamp(row.drafted)}`}),
  ];
  if (s === 'loading') {
    parts.push(el('p', {className: 'meta', textContent: 'Loading this draft.'}));
  } else {
    if (flags.length) parts.push(el('div', {className: 'flags', attrs: {role: 'note'}}, [
      el('p', {className: 'label', textContent: flags.length > 1 ? 'Check these first' : 'Check this first'}),
      el('ul', {}, flags.map(f => el('li', {textContent: f}))),
    ]));
    if (d.status_to) {
      parts.push(only
        ? el('p', {className: 'meta', textContent: `Status move to ${d.status_to} skipped: comment only.`})
        : el('p', {className: 'move'}, [el('span', {textContent: d.status_from || '?'}), el('span', {className: 'arrow', textContent: '→'}), el('b', {textContent: d.status_to})]));
    }
    if (d.new_ticket) parts.push(newTicketDetails(id, d.new_ticket));
    if (d.fields) parts.push(only ? el('p', {className: 'meta', textContent: 'Field edits skipped: comment only.'}) : fieldDetails(d));
    if (commentOf(id)) parts.push(el('pre', {className: 'comment', textContent: commentOf(id)}));
    if (row.plan) parts.push(el('p', {className: 'meta', textContent: 'Plan: ' + row.plan}));
    parts.push(controls(id, s));
  }
  if (busyIds.has(id)) parts.push(el('p', {className: 'working', attrs: {role: 'status'}, textContent: (phases.get(id) || 'Saving') + '…'}));
  const plan = livePlan(id);
  const err = errors.get(id);
  if (err) {
    parts.push(enter(el('p', {className: 'err', attrs: {role: 'alert'}, textContent: err.text}), err.at));
    if (err.choices) parts.push(el('div', {className: 'row'}, err.choices.map(c =>
      button(`Use the comment from ${stamp(c.created)}: ${c.text.slice(0, 80)}`, () => { picks.set(id, c.id); prepare(id); }))));
    if (err.close) parts.push(el('div', {className: 'row'}, [button('Close as failed', () => closeFailed(id))]));
  }
  if (plan) {
    parts.push(enter(el('div', {className: 'confirm'}, [
      el('p', {textContent: 'Apply now will:'}),
      el('ul', {}, plan.lines.map(t => el('li', {textContent: t}))),
      plan.plan && plan.plan.post ? el('p', {className: 'hint', textContent: 'No Restricted data (IT15): no account numbers, government IDs, health details, or credentials. Apply now posts the comment shown, under your account.'}) : null,
      el('div', {className: 'row'}, [button('Apply now', () => applyNow(id), 'go'), button('Cancel', () => { plans.delete(id); paintAll(); })]),
    ]), plan.at));
  }
  card.replaceChildren(el('div', {className: 'num', textContent: id}), el('div', {className: 'body'}, parts));
  if (busyIds.has(id)) disable(card);
}

function controls(id, s) {
  const has = !!commentOf(id);
  const post = canPost(id);
  const box = el('div', {className: 'actions'});
  const row = el('div', {className: 'row'});
  box.appendChild(row);
  const decidedBox = text => box.insertBefore(el('p', {className: 'decided', textContent: text}), row);
  const jiraButton = (label, cls) => { const b = button(label, () => prepare(id), cls); b.disabled = !jira; return b; };  // needs the connector
  if (!db) return box;
  if (s === 'pending' && editing.has(id)) {
    const area = el('textarea', {rows: rowsFor(editing.get(id)), value: editing.get(id)});
    area.addEventListener('input', () => { editing.set(id, area.value); area.rows = rowsFor(area.value); });
    box.replaceChildren(el('div', {className: 'editor'}, [
      el('label', {textContent: 'Wording to approve'}, [area]),
      el('p', {className: 'hint', textContent: 'No Restricted data (IT15): no account numbers, government IDs, health details, or credentials. Your wording is what you post.'}),
      el('div', {className: 'row'}, [
        button('Approve with these words', () => approveEdited(id, area.value), 'go'),
        button('Cancel', () => { editing.delete(id); paintAll(); }),
      ]),
    ]));
    return box;
  }
  if (s === 'pending') {
    if (has) {
      // Nothing is saved yet, as with Approve and apply in Jira: the row stays pending, the check
      // shows what Apply now will do, and Apply now records the approval as it claims the post.
      if (post) row.appendChild(button('Approve and post in Jira', () => prepare(id, {post: true}), 'go'));
      row.appendChild(button('Approve', () => save(id, 'approve', onlyBox.get(id) ? {comment_only: true} : {}), post ? '' : 'go'));
      row.appendChild(button('Edit wording', () => { editing.set(id, commentOf(id)); build(cards.get(id), id); }));
    } else if (jira) {
      row.appendChild(button('Approve and apply in Jira', () => prepare(id), 'go'));
    } else {
      row.appendChild(button('Approve', () => save(id, 'approve'), 'go'));
    }
    row.appendChild(button('Reject', () => save(id, 'reject')));
    if (has && hasOther(id)) {
      const tick = el('input', {type: 'checkbox', checked: !!onlyBox.get(id)});
      tick.addEventListener('change', () => { onlyBox.set(id, !!tick.checked); paintAll(); });
      box.appendChild(el('label', {className: 'only'}, [tick, el('span', {textContent: ' Comment only: skip the status move and field edits'})]));
    }
    return box;
  }
  if (s === 'stale') {
    decidedBox('This draft changed after you decided, or the decision came from an older page. Undo, then decide again.');
    row.appendChild(button('Undo', () => undo(id)));
    return box;
  }
  if (s === 'approve') {
    if (has) {
      const d = decided.get(id);
      decidedBox(`Approved${typeof d.comment === 'string' ? ' with your wording' : ''}${d.comment_only ? ', comment only' : ''}. `
        + (post ? 'Click Post it for me to post it in Jira under your account. Or copy it, post it yourself, and click Mark posted.' : 'Copy the comment, post it in Jira, then click Mark posted.'));
      if (post) row.appendChild(button('Post it for me', () => prepare(id, {post: true}), 'go'));
      // A pasted @Name is plain text in Jira; only a mention picked from Jira's list notifies anyone.
      if (MENTION.test(commentOf(id))) box.appendChild(el('p', {className: 'hint', textContent: "Before posting, delete each @Name and type @ to pick the person from Jira's list, or they won't be notified."}));
      const copied = copiedAt.has(id);
      row.appendChild(button(copied ? 'Copied' : 'Copy comment', () => copy(id), copied ? 'go copied' : post ? '' : 'go'));
      const key = rows.get(id).ticket;
      if (config && config.base && KEY.test(String(key || ''))) row.appendChild(el('a', {className: 'linkbtn', href: config.base + key, textContent: `Open ${key}`}));
      row.appendChild(jiraButton('Mark posted'));
    } else {
      decidedBox('Approved. Apply it in Jira when the Atlassian connector is connected.');
      row.appendChild(jiraButton('Apply in Jira', 'go'));
    }
    row.appendChild(button('Reject', () => save(id, 'reject')));
    row.appendChild(button('Undo', () => undo(id)));
    return box;
  }
  if (s === 'applying') {
    decidedBox(decided.get(id).posting_at && !decided.get(id).comment_id
      ? 'Posting the comment did not finish, or is running now. Try again looks for it on the ticket first, so it is never posted twice. If you close this as failed, check the ticket: the comment may already be there.'
      : 'Applying in Jira did not finish, or is running now. Try again re-reads the ticket before changing anything.');
    row.appendChild(jiraButton('Try again', 'go'));
    row.appendChild(button('Close as failed', () => closeFailed(id)));
  }
  return box;
}

function disable(card) {
  const walk = e => { if (e.tagName === 'BUTTON') e.disabled = true; (e.children ? [...e.children] : []).forEach(walk); };
  walk(card);
}

function busy(id, on) {
  if (on) busyIds.add(id); else busyIds.delete(id);
  const card = cards.get(id);
  if (card && on && !editing.has(id)) build(card, id);
  else if (card && on) disable(card);
  if (!on) paintAll();
}

// A longer job (checking or changing Jira) names itself for the busy line until it ends.
function phase(id, text) {
  if (text) phases.set(id, text); else phases.delete(id);
}

function setError(id, text, extra) {
  if (text) errors.set(id, {text, at: Date.now(), ...(extra || {})}); else errors.delete(id);
}

// ---------- saving decisions ----------

async function save(id, action, extra) {
  const prev = decided.get(id) || {};
  const row = rows.get(id);
  const data = {id: Number(id), action, item_updated: row.drafted, at: new Date().toISOString()};
  if (prev.item_updated === row.drafted && ACTIONS.includes(prev.action) && action !== 'reject') {
    for (const k of CARRY) if (prev[k] !== undefined) data[k] = prev[k];
  }
  Object.assign(data, extra || {});
  notice = null;
  busy(id, true);
  setError(id, '');
  try {
    await db.doc('choices/' + id).set(data);
    decided.set(id, data);  // the snapshot confirms it; this keeps the next step from racing it
    if (CLOSED.includes(action)) setNotice(id);
    return true;
  } catch (err) {
    setError(id, 'Could not save this. Try again.');
    return false;
  } finally {
    busy(id, false);
  }
}

// The start of the AI disclosure line (IT14 Policy 6); the name after it differs per user.
const DISCLOSURE = 'Drafted with AI assistance (Claude Code)';

function approveEdited(id, value) {
  const text = String(value || '').trim();
  // A repaint leaves a card with its editor open alone, so this card is rebuilt to show the error.
  const refuse = why => { setError(id, why); const c = cards.get(id); if (c) build(c, id); };
  if (!text) return refuse('The wording is empty. Reject the draft instead, or cancel.');
  const original = ((drafts.get(id) || {}).comment || '').trim();
  if (original.includes(DISCLOSURE) && !text.includes(DISCLOSURE)) {
    return refuse(`Keep the line that starts "${DISCLOSURE}": comments drafted with AI say so (IT14 Policy 6).`);
  }
  editing.delete(id);
  const extra = text === original ? {} : {comment: text};
  if (onlyBox.get(id)) extra.comment_only = true;
  return save(id, 'approve', extra);
}

function closeFailed(id) {
  const err = errors.get(id);
  plans.delete(id);
  picks.delete(id);
  errors.delete(id);
  return save(id, 'failed', {reason: (err && err.text) || 'Closed on the page.'});
}

async function undo(id) {
  notice = null;
  busy(id, true);
  try {
    await db.doc('choices/' + id).delete();
    decided.delete(id);
    return true;
  } catch (err) {
    setError(id, 'Could not undo. Try again.');
    return false;
  } finally {
    busy(id, false);
  }
}

async function copy(id) {
  try {
    await navigator.clipboard.writeText(commentOf(id));
    setError(id, '');
    const at = Date.now();
    copiedAt.set(id, at);
    setTimeout(() => { if (copiedAt.get(id) === at) { copiedAt.delete(id); paintAll(); } }, 2000);
  } catch (err) {
    setError(id, 'Copy was blocked here. Select the comment above and press Cmd+C.');
  }
  paintAll();
}

// ---------- Jira, through the viewer's own Atlassian connector ----------
// Reads first, then only the approved writes: a new ticket and its links, field edits, a
// status move, and with the viewer's switch on, the approved comment.

async function call(tool, input) {
  const result = await jira.callTool(SERVER, tool, input, {cache: false});
  return result.payload;
}

async function whoAmI() {
  if (me) return me;
  const p = await call('atlassianUserInfo', {});
  me = (p && p.data && p.data.accountId) || (p && p.accountId) || null;
  if (!me) throw {code: 'tool_error', message: 'Jira did not say which account you are signed in as.'};
  return me;
}

function firstIssue(p) { return (p && p.issues && p.issues.nodes && p.issues.nodes[0]) || (p && p.data) || p; }

function idOf(v) { return (v && typeof v === 'object' && (v.accountId || v.id)) || null; }

async function readIssue(key, spec) {
  const fields = ['status', 'assignee'];
  if (spec && spec.fields) for (const k of Object.keys(spec.fields.set)) if (!fields.includes(k)) fields.push(k);
  const p = await call('getJiraIssue', {cloudId: config.site, issueIdOrKey: key, fields, fieldsByKeys: true});
  const node = firstIssue(p);
  const f = node && node.fields;
  if (!f || !f.status || typeof f.status.name !== 'string') throw {code: 'tool_error', message: `Jira did not return the status of ${key}.`};
  return {status: f.status.name, category: (f.status.statusCategory && f.status.statusCategory.key) || '', assignee: idOf(f.assignee), fields: f};
}

async function readLinks(key) {
  const p = await call('getJiraIssue', {cloudId: config.site, issueIdOrKey: key, fields: ['issuelinks'], fieldsByKeys: true});
  const node = firstIssue(p);
  if (!node || !node.fields) throw {code: 'tool_error', message: `Jira did not return the links of ${key}.`};
  return Array.isArray(node.fields.issuelinks) ? node.fields.issuelinks : [];
}

function jiraTime(s) {
  const t = Date.parse(String(s).replace(/([+-]\d\d)(\d\d)$/, '$1:$2'));
  if (Number.isNaN(t)) throw {code: 'tool_error', message: 'Could not read a comment time from Jira.'};
  return t;
}

function words(text) { return new Set(String(text).toLowerCase().match(/[a-z0-9]{3,}/g) || []); }

function plainText(body) {
  let text = String(body || '');
  if (/<[a-z][^>]*>/i.test(text)) text = new DOMParser().parseFromString(text, 'text/html').body.textContent || '';
  return text.replace(/\\(.)/g, '$1');
}

// Every word in order, lowercased, apostrophes kept; markdown markers, punctuation, and
// spacing dropped, since Jira's markdown round trip changes those and not the words.
function sequence(text) {
  return (String(text || '').replace(/\\(.)/g, '$1').toLowerCase().replace(/[‘’]/g, "'")
    .match(/[a-z0-9]+(?:'[a-z0-9]+)*/g) || []).join(' ');
}

// Jira returns a body as HTML when it holds media, mentions, panels, and the like. Same
// test as RICH in jira_queue.py.
function isRich(text) { return /<\/?(p|div|span|a|img|table|ul|ol|li|h[1-6]|br|pre|code|strong|em)\b[^>]*>/i.test(String(text || '')); }

function wordCount(text) { return (String(text || '').match(/\S+/g) || []).length; }

function overlap(a, b) {
  let shared = 0;
  for (const w of a) if (b.has(w)) shared++;
  return shared / ((a.size + b.size - shared) || 1);
}

// Comments by the viewer, made after the row was queued, sharing at least 80% of their
// words with the approved wording, and not already recorded for another row.
function findComment(id, spec, myId) {
  const want = words(spec.comment);
  return myComments(id, spec, myId, Date.parse(spec.created) - CLOCK_SLACK_MS, body => overlap(want, words(body)) >= 0.8);
}

// Every comment of the viewer's made since `after` and not recorded for another row, however
// its words read back: a post whose answer was lost may come back from Jira's markdown round
// trip under 80%.
function findSince(id, spec, myId, after) {
  return myComments(id, spec, myId, after, () => true);
}

async function myComments(id, spec, myId, since, keep) {
  const taken = new Set();
  for (const [other, d] of decided) if (other !== id && d && d.comment_id) taken.add(String(d.comment_id));
  const hits = [];
  for (let start = 0; ;) {
    const p = await call('listJiraIssueComments', {cloudId: config.site, issueIdOrKey: spec.key, orderBy: '-created', maxResults: 100, startAt: start, view: 'evidence'});
    const page = (p && p.data) || p || {};
    const list = Array.isArray(page.comments) ? page.comments : [];
    let older = false;
    for (const c of list) {
      if (jiraTime(c.created) < since) { older = true; continue; }
      if (!c.author || c.author.accountId !== myId || taken.has(String(c.id))) continue;
      const body = plainText(c.body);
      if (keep(body)) hits.push({id: String(c.id), created: String(c.created), text: body.trim()});
    }
    if (older || page.isLast !== false || list.length === 0) break;
    start += list.length;
  }
  return hits;
}

// Rules 2 and 3 of the skill, as of now: forward along the flow only, never out of
// Blocked, Canceled, ARCHIVED, or a Done-category status, and not on someone else's ticket.
function statusPlan(spec, issue, myId) {
  if (!spec.status_to) return {move: false, note: ''};
  const to = spec.status_to;
  if (issue.status === to) return {move: false, note: `${spec.key} is already ${to}`};
  if (HALTED.includes(issue.status) || issue.category === 'done') return {move: false, note: `${spec.key} is ${issue.status}, which doesn't move`};
  const from = spec.flow.indexOf(issue.status);
  if (from < 0 || spec.flow.indexOf(to) <= from) return {move: false, note: `${issue.status} to ${to} isn't a forward move`};
  if (issue.assignee && issue.assignee !== myId) return {move: false, note: `${spec.key} is assigned to someone else`};
  const drift = spec.status_from && spec.status_from !== issue.status ? ` (drafted as ${spec.status_from})` : '';
  return {move: true, note: `${issue.status} to ${to}${drift}`};
}

// Field edits, checked against the live ticket. A field already holding the approved value
// is skipped; one still holding the value it had when drafted (base) is changed; anything
// else means someone edited it in Jira since, so the row can't finish as drafted. Labels are
// only ever added. Rule 3: not on someone else's ticket.
function fieldPlan(spec, issue, myId) {
  const out = {edits: [], assignee: null, lines: [], applied: [], before: {}, stop: ''};
  if (!spec.fields) return out;
  const key = spec.key, f = issue.fields || {};
  // A ticket already assigned to the person this row assigns it to is the row's own doing.
  const theirs = issue.assignee && issue.assignee !== myId;
  const reassigned = theirs && issue.assignee === idOf(spec.fields.set.assignee);
  const others = `${key} is now assigned to someone else, so its fields can't be changed from here. Close this as failed, or tick Comment only on a fresh draft.`;
  if (theirs && !reassigned) { out.stop = others; return out; }
  for (const [name, want] of Object.entries(spec.fields.set)) {
    const base = spec.fields.base[name];
    if (name === 'labels') {
      const live = Array.isArray(f.labels) ? f.labels.filter(x => typeof x === 'string') : [];
      const missing = want.filter(x => !live.includes(x));
      if (!missing.length) { out.applied.push(`labels already include ${want.join(', ')}`); continue; }
      if (theirs) { out.stop = others; return out; }
      out.edits.push({id: 'labels', value: live.concat(missing)});
      out.before.labels = live;
      out.lines.push(`Add the label${missing.length > 1 ? 's' : ''} ${missing.join(', ')} to ${key}, keeping its current labels.`);
      continue;
    }
    if (name === 'assignee') {
      const target = idOf(want), was = base == null ? null : idOf(base);
      if (issue.assignee === target) { out.applied.push('assignee already set'); continue; }
      if (issue.assignee !== was) { out.stop = `${key}'s assignee changed in Jira since the draft. Close this as failed; Claude can draft it again.`; return out; }
      out.assignee = target;
      out.before.assignee = issue.assignee;
      out.lines.push(`Assign ${key} to the person in the draft.`);
      continue;
    }
    const raw = f[name];
    const live = typeof raw === 'string' ? raw : raw == null ? '' : null;
    if (live === null) { out.stop = `Jira returned ${key}'s ${name} in a form this page can't compare. Close this as failed and make the change in Jira by hand.`; return out; }
    if (isRich(live)) { out.stop = `${key}'s ${name} now has rich content (images, mentions, or panels) that this edit would drop. Close this as failed and make the change in Jira by hand.`; return out; }
    if (sequence(live) === sequence(want)) { out.applied.push(`${name} already matches`); continue; }
    if (sequence(live) !== sequence(base)) { out.stop = `${key}'s ${name} changed in Jira since the draft. Close this as failed; Claude can draft it again against the new text.`; return out; }
    if (theirs) { out.stop = others; return out; }
    out.edits.push({id: name, value: want});
    out.before[name] = live;
    out.lines.push(name === 'description'
      ? `Replace ${key}'s description with the approved text (${wordCount(want)} words; the current one has ${wordCount(live)}).`
      : `Change ${key}'s ${name} to "${want}".`);
  }
  return out;
}

// A link end naming another row's new ticket (NEW-n) becomes that ticket's key once the
// row is done. The newest row with that label counts.
function resolveEnd(end, self) {
  if (end === 'NEW' || !NEW_KEY.test(String(end))) return {key: end};
  const id = [...rows.keys()].filter(k => k !== self && rows.get(k).ticket === end).sort((a, b) => Number(b) - Number(a))[0];
  if (!id) return {stop: `No row in the queue creates ${end}. Close this as failed.`};
  const s = state(id), d = decided.get(id) || {};
  if (s === 'done' && d.created_key) return {key: d.created_key};
  if (s === 'reject' || s === 'failed') return {stop: `Row ${id}, which creates ${end}, was ${s === 'reject' ? 'rejected' : 'closed as failed'}. Close this row as failed.`};
  return {stop: `This row waits for row ${id} to create ${end}. Apply row ${id} first, then try again.`, wait: true};
}

// A link as the reviewer reads it, with name() naming each end. The wording is Claude's; the
// type is what Jira gets. Both show, so the user approves the real link.
function linkText(link, name) {
  const from = name(link.inward), to = name(link.outward);
  return link.wording ? `${from} ${link.wording} ${to} (${link.type} link)` : `${link.type} link from ${from} to ${to}`;
}

// Names a link end once the new ticket's key is known (or not yet: "the new ticket").
const newAs = key => end => end === 'NEW' ? (key || 'the new ticket') : end;

const manyTickets = (t, found) => `More than one ${t.project} ticket you made has this summary (${found.join(', ')}). Close this as failed and link them in Jira by hand.`;

// On the new ticket, a link created with the new ticket as the inward end shows the other
// ticket as outwardIssue, and the other way round.
function hasLink(links, link) {
  const other = link.inward === 'NEW' ? link.outward : link.inward;
  const side = link.inward === 'NEW' ? 'outwardIssue' : 'inwardIssue';
  return links.some(l => l && l.type && l.type.name === link.type && l[side] && l[side].key === other);
}

// Tickets the viewer created in the project since the day before the draft, with exactly
// this summary, so a retry uses the ticket an earlier try made instead of making another.
async function findCreated(spec) {
  const t = spec.new_ticket;
  const since = new Date(Date.parse(spec.created) - 86400000).toISOString().slice(0, 10);
  const phrase = t.summary.replace(/[^\p{L}\p{N}\s]/gu, ' ').replace(/\s+/g, ' ').trim();
  const jql = `project = "${t.project}" AND reporter = currentUser() AND created >= "${since}" AND summary ~ "\\"${phrase}\\""`;
  const p = await call('searchJiraIssuesUsingJql', {cloudId: config.site, jql, fields: ['summary'], maxResults: 20});
  const nodes = (p && p.issues && p.issues.nodes) || [];
  return nodes.filter(n => n && n.fields && String(n.fields.summary || '').trim() === t.summary.trim()).map(n => n.key);
}

async function createTicket(t) {
  const input = {cloudId: config.site, projectKey: t.project, issueType: t.type, summary: t.summary, description: t.description};
  if (t.labels && t.labels.length) input.labels = t.labels;
  if (t.assignee) input.assignee = {id: idOf(t.assignee)};
  if (t.parent) input.parent = t.parent;
  const p = await call('createJiraIssue', input);
  const node = firstIssue(p);
  const key = (p && (p.key || (p.issue && p.issue.key))) || (node && node.key);
  if (!KEY.test(String(key || ''))) throw {code: 'tool_error', message: 'Jira did not return the new ticket key. Check Jira before trying again: the page looks for the ticket first.'};
  return key;
}

// Render ids start with their UTC render time, so a later render sorts higher. Ids made
// before that (16 hex characters) count as older than any timed one.
function renderTime(id) { return /^\d{8}T\d{12}-[0-9a-f]+$/.test(String(id || '')) ? String(id) : ''; }

// The db's short lease on a document, so two tabs that claim it at the same moment can't both
// win: a bare read then write lets both. Leases end on their own. A runtime without leases
// skips this and keeps the read-then-write.
async function lease(ref, holder) {
  if (typeof ref.acquire !== 'function') return true;
  const result = await ref.acquire({holder, ttlMs: LEASE_MS});
  return !!(result && result.acquired);
}

// A document read from the server: its data ({} when missing), or null when the read came
// from the local cache, which is never trusted for a claim.
async function readFresh(ref) {
  const snap = await ref.get();
  if (snap.metadata && snap.metadata.fromCache) return null;
  return (snap.exists && snap.data()) || {};
}

// The page acts in Jira only while meta/render names it or an older render. It claims the
// slot when it is newer, under the lease and after reading the slot again, so a tab left on
// an older render refuses. Never judged or claimed from a cache. Returns '' when this page
// may act, else why not.
async function current() {
  const ref = db.doc('meta/render');
  const liveRender = async () => {
    const d = await readFresh(ref);
    return d === null ? null : String(d.id || '');
  };
  const newer = live => live !== DATA.render_id && renderTime(live) >= renderTime(DATA.render_id);
  let live = await liveRender();
  if (live === DATA.render_id) return '';
  if (live === null) return UNREAD;
  if (newer(live)) return OUT_OF_DATE;
  if (!(await lease(ref, DATA.render_id))) return RENDER_BUSY;
  live = await liveRender();
  if (live === null) return UNREAD;
  if (newer(live)) return OUT_OF_DATE;
  if (live !== DATA.render_id) await ref.set({id: DATA.render_id});
  return '';
}

function jiraError(err, write) {
  const code = err && err.code;
  if (code === 'needs_reauth') return `Reconnect ${SERVER} in claude.ai Settings, Connectors, then try again.`;
  if (['server_not_connected', 'selection_required', 'server_not_found'].includes(code)) return `${SERVER} is not connected for this page. Check claude.ai Settings, Connectors, then try again.`;
  if (['not_in_manifest', 'approval_required', 'blocked_by_policy', 'consent_required'].includes(code)) return 'This page is not allowed to use Jira for you right now. Allow it when claude.ai asks, then try again.';
  if (code === 'held_export') return (err.message && String(err.message)) || 'Jira is not available on this page right now.';
  if (code === 'tool_error' || code === 'changed') return 'Jira: ' + String((err && err.message) || 'the request was refused').slice(0, 300);
  return write
    ? 'Jira did not answer clearly, so the change may or may not have gone through. Try again: the page re-reads the ticket first.'
    : 'Jira did not answer. Try again in a moment.';
}

const OUT_OF_DATE = 'This page is older than the latest version, so it can\'t act in Jira. Reload it.';
const UNREAD = 'Could not read this page\'s version from the server, so it won\'t act in Jira yet. Try again in a moment.';
const RENDER_BUSY = 'Another open copy of this page is taking its turn to act in Jira. Try again in a moment.';
const DRAFT_CHANGED = 'This draft changed after you checked it. Check it again.';
const BUSY_ELSEWHERE = `Another tab or device is posting this row. Wait ${CLAIM_MS / 60000} minutes, then try again.`;
const manyMine = key => `More than one of your comments on ${key} matches this row. Pick the one you posted for it.`;

// A plan holds only for the draft it was made from. Rows and drafts arrive in separate
// snapshots, so both must still carry the stamp.
function sameDraft(id, stamp) {
  const row = rows.get(id), draft = drafts.get(id);
  return !!(stamp && row && draft && row.drafted === stamp && draft.drafted === stamp);
}

// The row's checked plan if it still holds, else drops it. It holds for the draft, the
// Comment only tick, and the wording it was made from, and for a post not yet started only
// while the switch stays on: a started post is finished whatever the switch says.
function livePlan(id) {
  const p = plans.get(id);
  if (!p) return null;
  if (!sameDraft(id, p.drafted)) { plans.delete(id); setError(id, DRAFT_CHANGED); return null; }
  if (editing.has(id) || p.only !== commentOnly(id) || (p.plan && p.plan.post && !prefs.post_comments && !posting(id))) { plans.delete(id); return null; }
  return p;
}

// A row that can't go on as it stands: say why, and offer Close as failed unless it only waits.
function stop(id, text, extra) {
  setError(id, text, {close: true, ...(extra || {})});
}

async function prepareTicket(id, spec) {
  const t = spec.new_ticket;
  const links = [];
  for (const l of t.links || []) {
    const inward = resolveEnd(l.inward, id), outward = resolveEnd(l.outward, id);
    const blocked = inward.stop ? inward : outward.stop ? outward : null;
    if (blocked) return {stop: blocked.stop, wait: blocked.wait};
    links.push({...l, inward: inward.key, outward: outward.key});
  }
  const prior = (decided.get(id) || {}).created_key;
  const found = prior ? [prior] : await findCreated(spec);
  if (found.length > 1) return {stop: manyTickets(t, found)};
  const extras = [t.labels && t.labels.length ? `labels ${t.labels.join(', ')}` : '', t.assignee ? 'assigned as drafted' : '', t.parent ? `parent ${t.parent}` : ''].filter(Boolean);
  const lines = [found.length
    ? `Use ${found[0]}, which you already created with this summary, instead of creating another.`
    : `Create a ${t.project} ${t.type}, "${t.summary}", with the description shown (${wordCount(t.description)} words)${extras.length ? ', ' + extras.join(', ') : ''}, under your account.`];
  for (const l of links) lines.push(`Link: ${linkText(l, newAs(found[0]))}.`);
  return {lines, plan: {existing: found[0] || '', links}};
}

// What Apply now does with the row's comment: {commentId} records one, {post} posts it, and
// {stop} says why neither can (wait: true when it only needs the user, with no Close as
// failed). A comment this row already posted or recorded is used by its saved id, so a
// retry after a later step failed never searches for it again. Posting is asked for by its
// own buttons, or carried by a post that did not finish; Mark posted never posts.
async function commentPlan(id, spec, myId, opts) {
  const d = (state(id) !== 'stale' && decided.get(id)) || {};
  const record = commentId => ({commentId: String(commentId), lines: [`Record your comment on ${spec.key} as posted.`]});
  if (d.comment_id) return record(d.comment_id);
  const unfinished = !!d.posting_at;
  const wantPost = !!(opts && opts.post) || unfinished;
  if (wantPost && !postable(id)) return {stop: 'This comment can\'t be posted from here. Copy it, post it in Jira yourself, then click Mark posted.', wait: true};
  let hits = await findComment(id, spec, myId);
  let loose = false;
  if (!hits.length && unfinished) {
    hits = await findSince(id, spec, myId, Date.parse(d.posting_at) - LOOKBACK_MS);
    loose = hits.length > 0;
  }
  const chosen = hits.length === 1 && !loose ? hits[0] : hits.find(h => h.id === picks.get(id));
  if (hits.length === 0 && !wantPost) return {stop: `Your comment was not found on ${spec.key}. Post it in Jira, then click Mark posted again.`};
  if (hits.length === 0) return {post: true, lines: [`Post the comment shown on ${spec.key} under your account.`]};
  if (!chosen) {
    return {choices: hits, stop: loose
      ? `You added a comment to ${spec.key} after this row started posting, and it may be this row's. Pick it if it is; otherwise close this as failed and check the ticket. It is not posted again.`
      : manyMine(spec.key)};
  }
  return record(chosen.id);
}

// A plan's stop: its text, its choices, and Close as failed unless it only waits.
function halt(id, result) {
  if (result.wait) return setError(id, result.stop);
  return stop(id, result.stop, result.choices ? {choices: result.choices} : {});
}

async function prepare(id, opts) {
  if (!jira || !config) return;
  const spec = specOf(id);
  const stamp = (rows.get(id) || {}).drafted;
  notice = null;
  phase(id, 'Checking Jira');
  busy(id, true);
  setError(id, '');
  plans.delete(id);
  try {
    const why = await current();
    if (why) return setError(id, why);
    const myId = await whoAmI();
    let lines = [];
    let plan;
    if (spec.new_ticket) {
      const tp = await prepareTicket(id, spec);
      if (tp.stop) return halt(id, tp);
      lines = tp.lines;
      plan = tp.plan;
    } else {
      const issue = await readIssue(spec.key, spec);
      let commentId = '';
      let post = false;
      if (spec.comment) {
        const cp = await commentPlan(id, spec, myId, opts);
        if (cp.stop) return halt(id, cp);
        lines.push(...cp.lines);
        commentId = cp.commentId || '';
        post = !!cp.post;
      }
      const fp = fieldPlan(spec, issue, myId);
      if (fp.stop) return stop(id, fp.stop);
      lines.push(...fp.lines);
      if (fp.applied.length) lines.push(`Already in Jira: ${fp.applied.join('; ')}.`);
      const sp = statusPlan(spec, issue, myId);
      if (sp.move) lines.push(`Move ${spec.key} in Jira from ${sp.note}, under your account.`);
      else if (spec.status_to) lines.push(`Leave the status alone: ${sp.note}.`);
      if (!spec.comment && fp.lines.length === 0 && !sp.move) {
        const already = fp.applied.length > 0 || (spec.status_to && issue.status === spec.status_to);
        if (!already) return stop(id, `Nothing can be applied: ${sp.note}. Reject the row, or close it as failed.`);
        lines.push('Record this row as applied: Jira already shows the change.');
      }
      plan = {commentId, from: issue.status, post};
    }
    plans.set(id, {lines, plan, at: Date.now(), drafted: stamp, only: commentOnly(id)});
  } catch (err) {
    stop(id, jiraError(err, false));
  } finally {
    phase(id, '');
    busy(id, false);
  }
}

async function applyTicket(id, spec, plan) {
  const t = spec.new_ticket;
  // Saved first: only the owner can write here, so nobody else's click reaches Jira.
  if (!(await save(id, 'applying', plan.existing ? {created_key: plan.existing} : {}))) return;
  busy(id, true);
  let key = plan.existing;
  const notes = [];
  if (key) {
    notes.push(`used ${key}, created earlier`);
  } else {
    const found = await findCreated(spec);
    if (found.length > 1) return stop(id, manyTickets(t, found));
    key = found[0] || await createTicket(t);
    notes.push(found[0] ? `used ${key}, created earlier` : `created ${key}`);
    if (!(await save(id, 'applying', {created_key: key}))) return stop(id, `${key} exists in Jira, but this page could not note that. Try again: it finds ${key} first.`);
    busy(id, true);
  }
  for (const l of plan.links) {
    const words = linkText(l, newAs(key));
    if (hasLink(await readLinks(key), l)) { notes.push(`already linked: ${words}`); continue; }
    const inward = l.inward === 'NEW' ? key : l.inward;
    const outward = l.outward === 'NEW' ? key : l.outward;
    await call('executeWrite', {name: 'createJiraIssueLink', cloudId: config.site, inputs: {linkType: l.type, inwardIssue: inward, outwardIssue: outward}});
    if (!hasLink(await readLinks(key), l)) throw {code: 'tool_error', message: `The link "${words}" did not show on ${key} as drafted. Check ${key}'s links in Jira.`};
    notes.push(`linked: ${words}`);
  }
  plans.delete(id);
  await save(id, 'done', {result: config.base + key, created_key: key, notes});
}

// Claims a post for this tab: under the row's lease, the row read fresh from the server,
// refused while another tab's claim is under CLAIM_MS old, then this tab's claim written and
// read back. So two tabs or devices never both post one row. Each claim is timed on its own
// (claimed_at); the first try's time (posting_at) is kept for a retry's lookup. The claim is
// written over the fresh read, so it keeps what another device saved, and a comment another
// device already posted is used instead of claimed. A row still pending (Approve and post in
// Jira) has no decision saved yet; the claim is its approval, with Comment only if ticked.
// Returns null when refused (having said why), {commentId} when it is already posted, else {}.
async function claimPost(id) {
  const refuse = why => { setError(id, why); return null; };
  const ref = db.doc('choices/' + id);
  if (!(await lease(ref, TAB))) return refuse(BUSY_ELSEWHERE);
  const live = await readFresh(ref);
  if (live === null) return refuse('Could not read this row from the server. Try again in a moment.');
  const saved = !!live.action;  // a lease may leave the document behind with no decision in it
  const fresh = !saved && state(id) === 'pending';
  if (!fresh && (!['approve', 'applying'].includes(live.action) || live.item_updated !== (rows.get(id) || {}).drafted)) return refuse(DRAFT_CHANGED);
  if (live.comment_id) { decided.set(id, live); return {commentId: String(live.comment_id)}; }
  const only = commentOnly(id) ? {comment_only: true} : {};
  const age = Date.now() - Date.parse(live.claimed_at || live.posting_at || 0);
  if (live.action === 'applying' && live.posting_tab && live.posting_tab !== TAB && age < CLAIM_MS) return refuse(BUSY_ELSEWHERE);
  if (saved) decided.set(id, live);  // save() builds on this tab's copy; the fresh read replaces it
  const now = new Date().toISOString();
  if (!(await save(id, 'applying', {...only, posting_at: live.posting_at || now, claimed_at: now, posting_tab: TAB}))) return null;
  if (((await readFresh(ref)) || {}).posting_tab !== TAB) return refuse(BUSY_ELSEWHERE);
  return {};
}

// Posts the row's comment under this tab's claim, unless it is there already: recorded by
// another tab or device, or put on the ticket since the check. Returns {commentId, posted},
// {stop, choices} when the row can't go on, or null when the claim was refused.
async function postComment(id, spec, myId) {
  const claim = await claimPost(id);
  if (!claim) return null;
  if (claim.commentId) return {commentId: claim.commentId, posted: false};
  busy(id, true);
  const again = await findComment(id, spec, myId);
  if (again.length > 1) return {stop: manyMine(spec.key), choices: again};
  if (again.length === 1) return {commentId: again[0].id, posted: false};
  const p = await call('addOrEditJiraIssueComment', {cloudId: config.site, issueIdOrKey: spec.key, commentBody: spec.comment, contentFormat: 'markdown'});
  const made = p && (p.commentId || p.id || (p.data && (p.data.commentId || p.data.id)));
  if (!made) throw {code: 'tool_error', message: `Jira did not return the new comment's id. Try again: it looks for the comment on ${spec.key} first.`};
  return {commentId: String(made), posted: true};
}

async function applyNow(id) {
  const spec = specOf(id);
  const prepared = livePlan(id);
  if (!prepared) return paintAll();
  const plan = prepared.plan;
  plans.delete(id);
  setError(id, '');
  phase(id, 'Making the change in Jira');
  try {
    const why = await current();
    if (why) return setError(id, why);
    if (spec.new_ticket) return await applyTicket(id, spec, plan);
    const myId = await whoAmI();
    const issue = await readIssue(spec.key, spec);
    const fp = fieldPlan(spec, issue, myId);
    if (fp.stop) return stop(id, fp.stop);
    const sp = statusPlan(spec, issue, myId);
    if (sp.move && issue.status !== plan.from) throw {code: 'changed', message: `${spec.key} is now ${issue.status}, not ${plan.from}. Try again to check it afresh.`};
    let postedNow = false;
    if (plan.post) {
      const pc = await postComment(id, spec, myId);
      if (!pc) return;
      if (pc.stop) return halt(id, pc);
      plan.commentId = pc.commentId;
      postedNow = pc.posted;
    }
    // Saved first, as in applyTicket, with the values being replaced kept as an undo copy.
    const extra = {before: fp.before};
    if (plan.commentId) extra.comment_id = plan.commentId;
    if (commentOnly(id)) extra.comment_only = true;  // a pending row's tick, saved with its approval
    if (!(await save(id, 'applying', extra))) {
      return postedNow ? halt(id, {stop: `The comment is on ${spec.key}, but this page could not note that. Try again: it finds the comment first.`}) : undefined;
    }
    busy(id, true);
    const notes = postedNow ? ['posted the comment'] : plan.commentId ? ['comment found on the ticket'] : [];
    if (sp.move) {
      await call('transitionJiraIssue', {cloudId: config.site, issueIdOrKey: spec.key, targetStatus: {name: spec.status_to}});
      notes.push(`moved ${spec.key} from ${sp.note}`);
    } else if (spec.status_to) {
      notes.push(`status left alone: ${sp.note}`);
    }
    if (fp.edits.length || fp.assignee) {
      const input = {cloudId: config.site, issueIdOrKey: spec.key};
      if (fp.edits.length) input.fields = fp.edits;
      if (fp.assignee) input.assignee = {id: fp.assignee};
      await call('editJiraIssue', input);
      notes.push(`updated ${spec.key}: ${fp.edits.map(e => e.id).concat(fp.assignee ? ['assignee'] : []).join(', ')}`);
    }
    notes.push(...fp.applied);
    const done = {result: config.base + spec.key + (plan.commentId ? '?focusedCommentId=' + plan.commentId : ''), notes, before: fp.before};
    if (plan.commentId) done.comment_id = plan.commentId;
    picks.delete(id);
    await save(id, 'done', done);
  } catch (err) {
    stop(id, jiraError(err, true));
  } finally {
    phase(id, '');
    busy(id, false);
  }
}

$('go-post').addEventListener('click', () => jump($('h-post')));
$('go-review').addEventListener('click', () => jump($('h-review')));
$('go-closed').addEventListener('click', () => jump($('h-log')));
$('go-flagged').addEventListener('click', () => {
  const first = [...cards.values()].find(c => c.parentElement === $('review') && String(c.className).includes('flagged'));
  jump(first || $('h-review'));
});

// The page is meta/prefs' only writer; Claude never writes it.
postSwitch.addEventListener('change', async () => {
  const on = !!postSwitch.checked;
  postSwitch.disabled = true;
  try {
    const next = {...prefs, post_comments: on};
    await db.doc('meta/prefs').set(next);
    prefs = next;
    prefsError = '';
  } catch (err) {
    prefsError = 'Could not save the switch. Try again.';
  }
  paintAll();
});

allBtn.addEventListener('click', async () => {
  allBtn.disabled = true;
  for (const id of approvable([...rows.keys()])) await save(id, 'approve', onlyBox.get(id) ? {comment_only: true} : {});
  allBtn.disabled = false;
});

// ---------- loading ----------

function watch(name, into, onDoc) {
  db.collection(name).onSnapshot(snap => {
    clearTimeout(noDb);
    into.clear();
    for (const doc of snap.docs) {
      const v = doc.data();
      if (v && typeof v === 'object') onDoc(String(doc.id), v);
    }
    paintAll();
  }, () => {
    note.textContent = 'The queue could not be loaded. Reload the page.';
  });
}

const use = name => (window.claude ? claude.use(name) : Promise.resolve(null));

use('db').then(found => {
  if (!found) return;
  db = found;
  watch('rows', rows, (id, v) => rows.set(id, v));
  watch('drafts', drafts, (id, v) => drafts.set(id, v));
  watch('choices', decided, (id, v) => { if (v.action) decided.set(id, v); });  // one with no action is a lease's, not a decision
  db.collection('meta').onSnapshot(snap => {
    for (const doc of snap.docs) {
      if (String(doc.id) === 'config') config = doc.data();
      if (String(doc.id) === 'prefs') prefs = doc.data() || {};
    }
    paintAll();
  }, () => {});
  current().catch(() => {});  // claim meta/render if this is the newest render
  const missing = (why, check) => {
    jiraMissing = `Jira is off on this page: ${why}. Approvals and rejections still save; finish rows once it works, or ask Claude to check ${check}.`;
    paintAll();
  };
  use('mcp').then(async found => {
    // Some views aren't granted connectors at all; a page whose declaration lost them looks the same.
    if (!found) return missing('this page may not have access to your connectors', "the page's declaration");
    const listed = await found.listTools(SERVER);
    if (listed.servers.some(s => s.server === SERVER)) { jira = found; paintAll(); }
    else missing(`no connector named "${SERVER}" was found`, 'the connector name with setup');
  }).catch(() => missing(`the connector "${SERVER}" did not answer`, 'the connector name with setup'));
}).catch(() => {});
}
