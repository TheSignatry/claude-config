// The queue page's script, inlined into the page by jira_queue.py render.
// Saves one decision per card to the artifact db (decisions/{id}) and shows the saved
// ones. On auto rows it can also verify a posted comment, create a new ticket and its links,
// apply field edits, and make the status move in Jira through the viewer's Atlassian
// connector. It never posts a comment. Shared and Jira data is set with
// textContent only.
{
const DATA = JSON.parse(document.getElementById('page-data').textContent);
const AUTO = DATA.auto || {};
const cards = [...document.querySelectorAll('article.item[data-id]')];
const note = document.getElementById('dbnote');
const allBtn = document.getElementById('approve-all');
const decided = new Map();
const applyPlans = new Map();
const finished = new Map();  // id -> {row, comment_id}: cards this tab moved to the log
const undone = new Set();    // ids whose record this tab deleted with Undo
const HALTED = ['Blocked', 'Canceled', 'ARCHIVED'];
const WORDS = {approve: 'Approved', reject: 'Rejected', posted: 'Marked posted'};
let db = null;
let jira = null;
let me = null;

const noDb = setTimeout(() => {
  if (!db) note.textContent = 'Approval controls are not available in this view. Approve by number in the Claude Code chat.';
}, 10000);

function part(card, sel) { return card.querySelector(sel); }

// A pending comment approved here (wording unchanged) waits in "to post" until it is posted.
function toPost(card, d) {
  if (card.dataset.state !== 'pending' || card.dataset.comment !== '1' || !d || d.item_updated !== card.dataset.updated) return false;
  return d.action === 'approve' ? typeof d.comment !== 'string' : ['applying', 'done', 'posted'].includes(d.action);
}

function place(card, d) {
  const home = document.getElementById(!toPost(card, d) && card.dataset.state === 'pending' ? 'review' : 'to-post');
  if (card.parentElement === home) return;
  const after = [...home.children].find(c => Number(c.dataset.id) > Number(card.dataset.id));
  home.insertBefore(card, after || null);
}

function decisionText(d, card) {
  if (d.action === 'done') {
    const notes = Array.isArray(d.notes) ? d.notes.filter(n => typeof n === 'string').join('; ') : '';
    return `Applied in Jira${notes ? ': ' + notes : ''}.`;
  }
  if (d.action === 'applying') return 'Applying in Jira did not finish, or is running now. Try again: the page re-reads the ticket before changing anything.';
  if (d.action === 'approve' && typeof d.comment === 'string') return 'Approved here, with the edited wording below. Claude checks the new wording, then it moves to the posting list.';
  if (d.action === 'approve' && toPost(card, d)) return 'Approved. Copy the comment, post it in Jira, then click Mark posted.';
  if (d.action === 'posted' && card.dataset.state === 'pending') return 'Marked posted. Claude checks the comment is on the ticket, then makes any other change on this row.';
  return `${WORDS[d.action] || 'Decided'} here. Claude applies it the next time it works the queue.`;
}

// A row the page finished itself: applied in Jira, or the current draft rejected.
function finishedBy(card, d) {
  return !!d && d.item_updated === card.dataset.updated && (d.action === 'done' || d.action === 'reject');
}

function logRow(card, d) {
  const tr = document.createElement('tr');
  const cell = text => {
    const td = document.createElement('td');
    if (text !== undefined) td.textContent = text;
    tr.appendChild(td);
    return td;
  };
  cell(card.dataset.id).className = 'n';
  const key = card.dataset.ticket || '';
  const ticket = cell();
  if (DATA.base && key.includes('-') && !/^NEW/i.test(key)) {
    const a = document.createElement('a');
    a.href = DATA.base + key;
    a.textContent = key;
    ticket.appendChild(a);
  } else ticket.textContent = key;
  cell(card.dataset.change || '');
  cell(d.action === 'done' ? 'posted' : 'rejected');
  cell(String(d.at || '').slice(0, 10));
  const result = cell();
  if (d.action === 'done' && typeof d.result === 'string' && d.result.startsWith('https://')) {
    const a = document.createElement('a');
    a.href = d.result;
    a.textContent = 'posted comment';
    result.appendChild(a);
  } else if (d.action === 'reject') {
    const b = document.createElement('button');
    b.dataset.act = 'undo';
    b.textContent = 'Undo';
    b.addEventListener('click', async () => {
      if (db && !(await undo(card))) b.textContent = 'Could not undo';
    });
    result.appendChild(b);
  }
  return tr;
}

// Moves a finished card to the top of the log. It stays there when its record later
// disappears, because Claude caught it up; only this tab's own Undo brings it back.
function finish(card, d) {
  const row = logRow(card, d);
  const log = document.getElementById('log');
  log.insertBefore(row, log.firstChild);
  card.hidden = true;
  finished.set(card.dataset.id, {row, comment_id: d.comment_id ? String(d.comment_id) : null});
}

function unfinish(card) {
  finished.get(card.dataset.id).row.remove();
  finished.delete(card.dataset.id);
  card.hidden = false;
}

function paint(card) {
  const id = card.dataset.id;
  const d = decided.get(id);
  if (finished.has(id)) {
    if (d || !undone.has(id)) return;
    undone.delete(id);
    unfinish(card);
  } else if (finishedBy(card, d)) {
    return finish(card, d);
  }
  const box = part(card, '.decided');
  place(card, d);
  const post = part(card, '.post');
  if (post) post.hidden = !(db && d && d.action === 'approve' && toPost(card, d));
  part(card, '.actions').hidden = !db || !!d;
  if (d) part(card, '.leave').hidden = true;
  card.classList.toggle('done', !!d);
  box.hidden = !d;
  if (!d) return;
  const stale = d.item_updated !== card.dataset.updated;
  box.classList.toggle('stale', stale);
  part(box, 'span').textContent = stale ? 'This draft changed after you decided. Undo, then decide again.' : decisionText(d, card);
  part(box, '[data-act=retry]').hidden = stale || d.action !== 'applying' || !jira;
  part(box, '[data-act=undo]').hidden = d.action === 'done' && !stale;
  const edited = part(box, 'pre.edited');
  edited.hidden = typeof d.comment !== 'string';
  edited.textContent = typeof d.comment === 'string' ? d.comment : '';
}

// What "Approve all unflagged" counts and approves: undecided, unflagged drafts still on show.
function approvable(c) {
  return c.dataset.state === 'pending' && !c.classList.contains('flagged') && !decided.has(c.dataset.id) && !c.hidden;
}

function shown(id) { return [...document.getElementById(id).children].filter(c => !c.hidden).length; }

function paintAll() {
  cards.forEach(paint);
  const posting = shown('to-post');
  const reviewing = shown('review');
  const closed = document.getElementById('n-closed');
  closed.textContent = Number(closed.dataset.base) + finished.size;
  const empty = document.getElementById('log-empty');
  if (empty) empty.hidden = finished.size > 0;
  document.getElementById('n-post').textContent = posting;
  document.getElementById('n-pending').textContent = reviewing;
  document.getElementById('post-empty').hidden = posting > 0;
  document.getElementById('review-empty').hidden = reviewing > 0;
  const open = cards.filter(approvable);
  allBtn.hidden = !db || open.length === 0;
  allBtn.textContent = `Approve all unflagged (${open.length})`;
  // Decisions only Claude can finish: not rows finished here, and not comments waiting for you to post.
  const n = cards.filter(c => {
    const d = decided.get(c.dataset.id);
    return d && !finished.has(c.dataset.id) && !(d.action === 'approve' && toPost(c, d));
  }).length;
  if (!db) return;
  const jiraLine = jira ? ' Rows marked for it are applied in Jira from this page: status moves, field edits, and new tickets.' : '';
  note.textContent = (n
    ? `${n} decision${n === 1 ? '' : 's'} here wait${n === 1 ? 's' : ''} for Claude. Ask Claude to apply queue decisions, or it will the next time it works the queue.`
    : 'Rows you finish here move to the log at once. Other decisions are saved for Claude.') + jiraLine;
}

function showError(card, text) {
  const e = part(card, '.err');
  e.textContent = text;
  e.hidden = !text;
}

function showLeave(card, show) { part(card, '.leave').hidden = !show; }

function busy(card, on) { card.querySelectorAll('button').forEach(b => b.disabled = on); }

async function save(card, action, extra) {
  const data = {id: Number(card.dataset.id), action, item_updated: card.dataset.updated, at: new Date().toISOString(), ...(extra || {})};
  busy(card, true);
  showError(card, '');
  try {
    await db.doc('decisions/' + card.dataset.id).set(data);
    return true;
  } catch (err) {
    showError(card, 'Could not save this decision. Try again, or decide in the chat.');
    return false;
  } finally {
    busy(card, false);
  }
}

async function undo(card) {
  busy(card, true);
  if (finished.has(card.dataset.id)) undone.add(card.dataset.id);
  try {
    await db.doc('decisions/' + card.dataset.id).delete();
    return true;
  } catch (err) {
    undone.delete(card.dataset.id);
    showError(card, 'Could not undo. Claude may have applied it already; check the chat.');
    return false;
  } finally {
    busy(card, false);
  }
}

async function copy(card) {
  const pre = part(card, 'pre.comment');
  try {
    await navigator.clipboard.writeText(pre.textContent);
    showError(card, '');
    part(card, '[data-act=copy]').textContent = 'Copied';
  } catch (err) {
    const range = document.createRange();
    range.selectNodeContents(pre);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    showError(card, 'Copy was blocked here. The comment is selected: press Cmd+C.');
  }
}

// Jira, through the viewer's own Atlassian connector. Reads first, then only the approved
// writes: a new ticket and its links, field edits, and a status move. Never a comment.

async function call(tool, input) {
  const result = await jira.callTool(DATA.server, tool, input, {cache: false});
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

async function readFields(key, fields) {
  const node = firstIssue(await call('getJiraIssue', {cloudId: DATA.site, issueIdOrKey: key, fields, fieldsByKeys: true}));
  return node && node.fields;
}

async function readIssue(key, spec) {
  const fields = ['status', 'assignee'];
  if (spec && spec.fields) for (const k of Object.keys(spec.fields.set)) if (!fields.includes(k)) fields.push(k);
  const f = await readFields(key, fields);
  if (!f || !f.status || typeof f.status.name !== 'string') throw {code: 'tool_error', message: `Jira did not return the status of ${key}.`};
  return {status: f.status.name, category: (f.status.statusCategory && f.status.statusCategory.key) || '', assignee: idOf(f.assignee), fields: f};
}

async function readLinks(key) {
  const f = await readFields(key, ['issuelinks']);
  if (!f) throw {code: 'tool_error', message: `Jira did not return the links of ${key}.`};
  return Array.isArray(f.issuelinks) ? f.issuelinks : [];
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

// Jira returns a body as HTML when it holds media, mentions, panels, and the like.
function isRich(text) { return /<\/?(p|div|span|a|img|table|ul|ol|li|h[1-6]|br|pre|code|strong|em)\b[^>]*>/i.test(String(text || '')); }

function wordCount(text) { return (String(text || '').match(/\S+/g) || []).length; }

function overlap(a, b) {
  let shared = 0;
  for (const w of a) if (b.has(w)) shared++;
  return shared / ((a.size + b.size - shared) || 1);
}

// Comments by the viewer, made after the draft, sharing at least 80% of their words
// with it, and not already recorded for another row.
async function findComment(card, spec, myId) {
  const want = words(spec.comment);
  const since = Date.parse(spec.created) - 120000;
  const taken = new Set(DATA.claimed_comments || []);
  for (const [id, d] of decided) if (id !== card.dataset.id && d && d.comment_id) taken.add(String(d.comment_id));
  for (const f of finished.values()) if (f.comment_id) taken.add(f.comment_id);  // claimed by Claude, not yet republished
  const hits = [];
  for (let start = 0; ;) {
    const p = await call('listJiraIssueComments', {cloudId: DATA.site, issueIdOrKey: spec.key, orderBy: '-created', maxResults: 100, startAt: start, view: 'evidence'});
    const page = (p && p.data) || p || {};
    const list = Array.isArray(page.comments) ? page.comments : [];
    let older = false;
    for (const c of list) {
      if (jiraTime(c.created) < since) { older = true; continue; }
      if (!c.author || c.author.accountId !== myId || taken.has(String(c.id))) continue;
      if (overlap(want, words(plainText(c.body))) >= 0.8) hits.push(String(c.id));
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
// else means someone edited it in Jira since, so the row is left for Claude. Labels are only
// ever added. Rule 3: not on someone else's ticket.
function fieldPlan(spec, issue, myId) {
  const out = {edits: [], assignee: null, lines: [], applied: [], before: {}, stop: ''};
  if (!spec.fields) return out;
  const key = spec.key, f = issue.fields || {};
  // A ticket already assigned to the person this row assigns it to is the row's own doing.
  const theirs = issue.assignee && issue.assignee !== myId;
  const reassigned = theirs && issue.assignee === idOf(spec.fields.set.assignee);
  const others = `${key} is assigned to someone else, so its fields are left for Claude.`;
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
      if (issue.assignee !== was) { out.stop = `${key}'s assignee changed in Jira since the draft. Leave it for Claude.`; return out; }
      out.assignee = target;
      out.before.assignee = issue.assignee;
      out.lines.push(`Assign ${key} to the person in the draft.`);
      continue;
    }
    const raw = f[name];
    const live = typeof raw === 'string' ? raw : raw == null ? '' : null;
    if (live === null) { out.stop = `Jira returned ${key}'s ${name} in a form this page can't compare. Leave it for Claude.`; return out; }
    if (isRich(live)) { out.stop = `${key}'s ${name} has rich content (images, mentions, or panels) that this edit would drop. Leave it for Claude.`; return out; }
    if (sequence(live) === sequence(want)) { out.applied.push(`${name} already matches`); continue; }
    if (sequence(live) !== sequence(base)) { out.stop = `${key}'s ${name} changed in Jira since the draft. Leave it for Claude to redraft against the new text.`; return out; }
    if (theirs) { out.stop = others; return out; }
    out.edits.push({id: name, value: want});
    out.before[name] = live;
    out.lines.push(name === 'description'
      ? `Replace ${key}'s description with the approved text (${wordCount(want)} words; the current one has ${wordCount(live)}).`
      : `Change ${key}'s ${name} to "${want}".`);
  }
  return out;
}

function linkText(link, key) {
  const name = end => end === 'NEW' ? (key || 'the new ticket') : end;
  return link.wording ? `${name(link.inward)} ${link.wording} ${name(link.outward)}` : `${link.type} link from ${name(link.inward)} to ${name(link.outward)}`;
}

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
  const p = await call('searchJiraIssuesUsingJql', {cloudId: DATA.site, jql, fields: ['summary'], maxResults: 20});
  const nodes = (p && p.issues && p.issues.nodes) || [];
  return nodes.filter(n => n && n.fields && String(n.fields.summary || '').trim() === t.summary.trim()).map(n => n.key);
}

async function createTicket(t) {
  const input = {cloudId: DATA.site, projectKey: t.project, issueType: t.type, summary: t.summary, description: t.description};
  if (t.labels && t.labels.length) input.labels = t.labels;
  if (t.assignee) input.assignee = {id: idOf(t.assignee)};
  if (t.parent) input.parent = t.parent;
  const p = await call('createJiraIssue', input);
  const node = firstIssue(p);
  const key = (p && (p.key || (p.issue && p.issue.key))) || (node && node.key);
  if (!/^[A-Z][A-Z0-9]*-\d+$/.test(String(key || ''))) throw {code: 'tool_error', message: 'Jira did not return the new ticket key. Check Jira before trying again: the page looks for the ticket first.'};
  return key;
}

// Render ids start with their UTC render time, so a later render sorts higher. Ids made
// before that (16 hex characters) count as older than any timed one.
function renderTime(id) { return /^\d{8}T\d{12}-[0-9a-f]+$/.test(String(id || '')) ? String(id) : ''; }

// The page acts in Jira only while meta/render names it or an older render. It claims the
// slot when it is newer, so a session that publishes without saving the id doesn't disable
// it, and a tab left on an older render still refuses. Never judged or claimed from a cache.
async function current() {
  const snap = await db.doc('meta/render').get();
  if (snap.metadata && snap.metadata.fromCache) return false;
  const live = snap.exists ? (snap.data() || {}).id : '';
  if (live === DATA.render_id) return true;
  if (renderTime(live) >= renderTime(DATA.render_id)) return false;
  await db.doc('meta/render').set({id: DATA.render_id});
  return true;
}

function jiraError(err, write) {
  const code = err && err.code;
  if (code === 'needs_reauth') return `Reconnect ${DATA.server} in claude.ai Settings, Connectors, then try again.`;
  if (['server_not_connected', 'selection_required', 'server_not_found'].includes(code)) return 'The Atlassian connector is not connected for this page. Check claude.ai Settings, Connectors, or leave this row for Claude.';
  if (['not_in_manifest', 'approval_required', 'blocked_by_policy', 'consent_required'].includes(code)) return 'This page is not allowed to use Jira for you right now. Allow it when claude.ai asks, or leave this row for Claude.';
  if (code === 'held_export') return (err.message && String(err.message)) || 'Jira is not available on this page. Leave this row for Claude.';
  if (code === 'tool_error' || code === 'changed') return 'Jira: ' + String((err && err.message) || 'the request was refused').slice(0, 300);
  return write
    ? 'Jira did not answer clearly, so the change may or may not have gone through. Try again: the page re-reads the ticket first.'
    : 'Jira did not answer. Try again in a moment.';
}

const OUT_OF_DATE = 'This page is older than the latest version, so it can\'t apply this in Jira. Reload it, or click Leave it for Claude to save your click. If a reload doesn\'t help, ask Claude to republish the queue page.';

function stop(card, text) {
  showError(card, text);
  showLeave(card, true);
}

function duplicateNote(t, found) {
  return `More than one ${t.project} ticket you made has this summary (${found.join(', ')}). Leave it for Claude.`;
}

async function prepareTicket(card, spec) {
  const t = spec.new_ticket;
  const prior = (decided.get(card.dataset.id) || {}).created_key;
  const found = prior ? [prior] : await findCreated(spec);
  if (found.length > 1) return {stop: duplicateNote(t, found)};
  const extras = [t.labels && t.labels.length ? `labels ${t.labels.join(', ')}` : '', t.assignee ? 'assigned as drafted' : '', t.parent ? `parent ${t.parent}` : ''].filter(Boolean);
  const lines = [found.length
    ? `Use ${found[0]}, which you already created with this summary, instead of creating another.`
    : `Create a ${t.project} ${t.type}, "${t.summary}", with the description shown (${wordCount(t.description)} words)${extras.length ? ', ' + extras.join(', ') : ''}, under your account.`];
  for (const l of t.links || []) lines.push(`Link: ${linkText(l, found[0])}.`);
  return {lines, plan: {existing: found[0] || ''}};
}

async function prepare(card) {
  const spec = AUTO[card.dataset.id];
  busy(card, true);
  showError(card, '');
  showLeave(card, false);
  try {
    if (!(await current())) return stop(card, OUT_OF_DATE);
    const myId = await whoAmI();
    let lines = [];
    let plan;
    if (spec.new_ticket) {
      const tp = await prepareTicket(card, spec);
      if (tp.stop) return stop(card, tp.stop);
      lines = tp.lines;
      plan = tp.plan;
    } else {
      const issue = await readIssue(spec.key, spec);
      let commentId = '';
      if (spec.comment) {
        const hits = await findComment(card, spec, myId);
        if (hits.length === 0) return stop(card, `Your comment was not found on ${spec.key}. Post it in Jira, then click Mark posted again.`);
        if (hits.length > 1) return stop(card, `More than one of your comments on ${spec.key} matches this draft.`);
        commentId = hits[0];
        lines.push(`Record your comment on ${spec.key} as posted.`);
      }
      const fp = fieldPlan(spec, issue, myId);
      if (fp.stop) return stop(card, fp.stop);
      lines.push(...fp.lines);
      if (fp.applied.length) lines.push(`Already in Jira: ${fp.applied.join('; ')}.`);
      const sp = statusPlan(spec, issue, myId);
      if (sp.move) lines.push(`Move ${spec.key} in Jira from ${sp.note}, under your account.`);
      else if (spec.status_to) lines.push(`Leave the status alone: ${sp.note}.`);
      if (!spec.comment && fp.lines.length === 0 && !sp.move) {
        const already = fp.applied.length > 0 || (spec.status_to && issue.status === spec.status_to);
        if (!already) return stop(card, `Nothing to apply: ${sp.note}. Reject the row, or leave it for Claude.`);
        lines.push('Record this row as applied: Jira already shows the change.');
      }
      plan = {commentId, from: issue.status};
    }
    applyPlans.set(card.dataset.id, plan);
    const list = part(card, '.confirm ul');
    list.replaceChildren(...lines.map(text => { const li = document.createElement('li'); li.textContent = text; return li; }));
    part(card, '.confirm').hidden = false;
  } catch (err) {
    stop(card, jiraError(err, false));
  } finally {
    busy(card, false);
  }
}

async function applyTicket(card, spec, plan) {
  const t = spec.new_ticket;
  // Saved first: only the owner can write here, so nobody else's click reaches Jira.
  if (!(await save(card, 'applying', plan.existing ? {created_key: plan.existing} : {}))) return;
  busy(card, true);
  let key = plan.existing;
  const notes = [];
  if (key) {
    notes.push(`used ${key}, created earlier`);
  } else {
    const found = await findCreated(spec);
    if (found.length > 1) return stop(card, duplicateNote(t, found));
    key = found[0] || await createTicket(t);
    notes.push(found[0] ? `used ${key}, created earlier` : `created ${key}`);
    if (!(await save(card, 'applying', {created_key: key}))) return stop(card, `${key} exists in Jira, but this page could not note that. Leave the rest for Claude.`);
    busy(card, true);
  }
  for (const l of t.links || []) {
    if (hasLink(await readLinks(key), l)) { notes.push(`already linked: ${linkText(l, key)}`); continue; }
    const inward = l.inward === 'NEW' ? key : l.inward;
    const outward = l.outward === 'NEW' ? key : l.outward;
    await call('executeWrite', {name: 'createJiraIssueLink', cloudId: DATA.site, inputs: {linkType: l.type, inwardIssue: inward, outwardIssue: outward}});
    if (!hasLink(await readLinks(key), l)) throw {code: 'tool_error', message: `The link "${linkText(l, key)}" did not show on ${key} as drafted. Check ${key}'s links in Jira and leave the rest for Claude.`};
    notes.push(`linked: ${linkText(l, key)}`);
  }
  applyPlans.delete(card.dataset.id);
  await save(card, 'done', {result: DATA.base + key, created_key: key, notes});
}

async function applyNow(card) {
  const spec = AUTO[card.dataset.id];
  const plan = applyPlans.get(card.dataset.id);
  if (!plan) return;
  part(card, '.confirm').hidden = true;
  showError(card, '');
  try {
    if (!(await current())) return stop(card, OUT_OF_DATE);
    if (spec.new_ticket) return await applyTicket(card, spec, plan);
    const myId = await whoAmI();
    const issue = await readIssue(spec.key, spec);
    const fp = fieldPlan(spec, issue, myId);
    if (fp.stop) return stop(card, fp.stop);
    const sp = statusPlan(spec, issue, myId);
    if (sp.move && issue.status !== plan.from) throw {code: 'changed', message: `${spec.key} is now ${issue.status}, not ${plan.from}. Try again to check it afresh.`};
    // Saved first: only the owner can write here, so nobody else's click reaches Jira.
    // The values being replaced are kept with it, as an undo copy.
    const claim = plan.commentId ? {comment_id: plan.commentId} : {};
    if (!(await save(card, 'applying', {before: fp.before, ...claim}))) return;
    busy(card, true);
    const notes = plan.commentId ? ['comment found on the ticket'] : [];
    if (sp.move) {
      await call('transitionJiraIssue', {cloudId: DATA.site, issueIdOrKey: spec.key, targetStatus: {name: spec.status_to}});
      notes.push(`moved ${spec.key} from ${sp.note}`);
    } else if (spec.status_to) {
      notes.push(`status left alone: ${sp.note}`);
    }
    if (fp.edits.length || fp.assignee) {
      const input = {cloudId: DATA.site, issueIdOrKey: spec.key};
      if (fp.edits.length) input.fields = fp.edits;
      if (fp.assignee) input.assignee = {id: fp.assignee};
      await call('editJiraIssue', input);
      notes.push(`updated ${spec.key}: ${fp.edits.map(e => e.id).concat(fp.assignee ? ['assignee'] : []).join(', ')}`);
    }
    notes.push(...fp.applied);
    applyPlans.delete(card.dataset.id);
    await save(card, 'done', {result: DATA.base + spec.key + (plan.commentId ? '?focusedCommentId=' + plan.commentId : ''),
                              notes, before: fp.before, ...claim});
  } catch (err) {
    stop(card, jiraError(err, true));
  } finally {
    busy(card, false);
  }
}

function onClick(card, act) {
  const editor = part(card, '.editor');
  if (act === 'approve' || act === 'reject' || act === 'posted') return save(card, act);
  if (act === 'posted-here') return save(card, 'posted', {approved: true});
  if (act === 'undo') return undo(card);
  if (act === 'copy') return copy(card);
  if (act === 'edit') { editor.hidden = false; part(editor, 'textarea').focus(); return; }
  if (act === 'cancel') { editor.hidden = true; return; }
  if (act === 'approve-edit') {
    const text = part(editor, 'textarea').value.trim();
    const original = part(card, 'pre.comment').textContent.trim();
    if (!text) return showError(card, 'The wording is empty. Reject the draft instead, or cancel.');
    return save(card, 'approve', text === original ? {} : {comment: text});
  }
  if (!jira || !AUTO[card.dataset.id]) return;
  if (act === 'prepare' || act === 'retry') return prepare(card);
  if (act === 'apply-now') return applyNow(card);
  if (act === 'cancel-apply') { part(card, '.confirm').hidden = true; applyPlans.delete(card.dataset.id); return; }
  if (act === 'leave') {
    if (card.dataset.state !== 'pending') return save(card, 'posted');
    return card.dataset.comment === '1' ? save(card, 'posted', {approved: true}) : save(card, 'approve');
  }
}

cards.forEach(card => card.addEventListener('click', ev => {
  const b = ev.target.closest('button[data-act]');
  if (b && db) onClick(card, b.dataset.act);
}));

allBtn.addEventListener('click', async () => {
  allBtn.disabled = true;
  for (const c of cards.filter(approvable)) await save(c, 'approve');
  allBtn.disabled = false;
});

function enableJira(found) {
  jira = found;
  for (const card of cards) {
    if (!AUTO[card.dataset.id]) continue;
    card.querySelectorAll('.jira').forEach(b => b.hidden = false);
    card.querySelectorAll('.nojira').forEach(b => b.hidden = true);
  }
  paintAll();
}

const use = name => (window.claude ? claude.use(name) : Promise.resolve(null));

use('db').then(found => {
  if (!found) return;
  db = found;
  db.collection('decisions').onSnapshot(snap => {
    clearTimeout(noDb);
    decided.clear();
    for (const doc of snap.docs) {
      const v = doc.data();
      const id = String(doc.id ?? (v && v.id));
      if (v && typeof v === 'object') decided.set(id, v);
    }
    paintAll();
  }, () => {
    clearTimeout(noDb);
    db = null;
    note.textContent = 'Saved decisions could not be loaded. Approve by number in the Claude Code chat.';
    paintAll();
  });
  current().catch(() => {});  // claim meta/render if this is the newest render
  if (Object.keys(AUTO).length === 0) return;
  use('mcp').then(async found => {
    if (!found) return;
    const listed = await found.listTools(DATA.server);
    if (listed.servers.some(s => s.server === DATA.server)) enableJira(found);
  }).catch(() => {});
}).catch(() => {});
}
