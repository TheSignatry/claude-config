// Drives the queue page script (assets/queue_page.js) with a minimal DOM stand-in, a fake
// artifact db with live snapshots, and a fake Atlassian connector that answers reads from
// canned tickets and records every write. test_page.py runs it; by hand, from the plugin folder:
//   node tests/page_test.mjs
// All data here is synthetic.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const SCRIPT_PATH = process.argv[2] || new URL('../skills/jira-ticket-flow/assets/queue_page.js', import.meta.url);
const OPS_PATH = process.env.QUEUE_OPS;  // db writes from jira_queue.py prepare, set by test_page.py
const script = fs.readFileSync(SCRIPT_PATH, 'utf8');

class El {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.hidden = false;
    this.textContent = '';
    this.dataset = {};
    this.className = '';
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.attrs = {};
    this.scrolled = 0;
    this._listeners = {};
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  scrollIntoView() { this.scrolled++; }
  appendChild(c) { return this.insertBefore(c, null); }
  insertBefore(c, ref) {
    if (c.parentElement) c.remove();
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    c.parentElement = this;
    return c;
  }
  replaceChildren(...kids) {
    for (const k of this.children) k.parentElement = null;
    this.children = [];
    kids.forEach(k => this.appendChild(k));
  }
  remove() {
    if (!this.parentElement) return;
    const p = this.parentElement;
    p.children.splice(p.children.indexOf(this), 1);
    this.parentElement = null;
  }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  fire(type) { (this._listeners[type] || []).forEach(fn => fn({})); }
  // All text in this subtree, for assertions.
  get allText() { return [this.textContent, ...this.children.map(c => c.allText)].join(' '); }
  find(pred) {
    if (pred(this)) return this;
    for (const c of this.children) { const f = c.find(pred); if (f) return f; }
    return null;
  }
  findAll(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const c of this.children) c.findAll(pred, out);
    return out;
  }
}

// Every id the page script looks up; test_jira_queue.py checks render() has each one.
const PAGE_IDS = ['to-post', 'review', 'dbnote', 'approve-all', 'done-note', 'n-post', 'n-pending', 'n-flagged', 'n-closed',
  'go-post', 'go-review', 'go-flagged', 'go-closed', 'h-post', 'h-review', 'h-log', 'post-empty', 'review-empty', 'log', 'page-data',
  'post-switch'];
const ME = 'acc-me';
const CONFIG = {site: 's', base: 'https://x/browse/',
  projects: {TT: {flow: ['To Do', 'In Progress', 'Review', 'Done']}}, hash: 'h'};

// New tickets get keys TT-500, TT-501, and on. linksShow: false makes a new link never appear.
// A posted comment gets id c900, c901, and on, and shows on the ticket; postAnswer: false
// posts it but answers with no id, as a lost answer would.
// failMoves: the first that many status moves are refused. postFails: the first that many
// posts fail before reaching Jira, as a dropped request would.
function fakeJira({tickets = {}, search = [], servers = ['Atlassian MCP'], linksShow = true, postAnswer = true, failMoves = 0, postFails = 0} = {}) {
  const writes = [];
  let nextKey = 500;
  let nextComment = 900;
  const reads = {
    atlassianUserInfo: () => ({accountId: ME}),
    getJiraIssue: ({issueIdOrKey}) => {
      const t = tickets[issueIdOrKey];
      return {fields: {status: {name: t.status, statusCategory: {key: t.category || 'indeterminate'}},
        assignee: t.assignee ? {accountId: t.assignee} : null, labels: t.labels || [],
        description: t.description ?? '', summary: t.summary ?? '', issuelinks: t.links || []}};
    },
    listJiraIssueComments: ({issueIdOrKey}) => ({comments: tickets[issueIdOrKey].comments || [], isLast: true}),
    searchJiraIssuesUsingJql: () => ({issues: {nodes: search}}),
  };
  return {
    writes, tickets,
    // servers: the connector names the viewer has; null makes listTools fail.
    listTools: async () => { if (!servers) throw new Error('no answer'); return {servers: servers.map(server => ({server}))}; },
    callTool: async (server, tool, input) => {
      if (reads[tool]) return {payload: reads[tool](input)};
      writes.push({tool, input});
      if (tool === 'transitionJiraIssue' && failMoves > 0) { failMoves--; throw {code: 'tool_error', message: 'Transition refused.'}; }
      if (tool === 'addOrEditJiraIssueComment' && postFails > 0) { postFails--; throw new Error('dropped'); }
      if (tool === 'addOrEditJiraIssueComment') {
        const id = `c${nextComment++}`;
        const t = tickets[input.issueIdOrKey];
        (t.comments ||= []).unshift({id, body: input.commentBody, created: new Date().toISOString(), author: {accountId: ME}});
        return {payload: postAnswer ? {commentId: id} : {}};
      }
      if (tool === 'createJiraIssue') {
        const key = `TT-${nextKey++}`;
        tickets[key] = {status: 'To Do', links: []};
        return {payload: {key}};
      }
      if (tool === 'executeWrite' && input.name === 'createJiraIssueLink' && linksShow) {
        // Jira lists a link on both tickets, each naming the other end.
        const {inwardIssue, outwardIssue, linkType} = input.inputs;
        const linksOf = key => ((tickets[key] ||= {status: 'To Do'}).links ||= []);
        linksOf(inwardIssue).push({type: {name: linkType}, outwardIssue: {key: outwardIssue}});
        linksOf(outwardIssue).push({type: {name: linkType}, inwardIssue: {key: inwardIssue}});
      }
      return {payload: {}};
    },
  };
}

// A fake db: collections of {id: data}, with snapshots to every watcher on each write.
// fromCache: every get() answers as if from the local cache.
// lease: true grants every acquire, false refuses it, null leaves acquire out (an older
// runtime), and a function runs on each acquire with the path and returns the answer.
// leaseCreates: a granted acquire leaves an empty document where there was none.
function fakeDb(initial, {fromCache = false, lease = true, leaseCreates = false} = {}) {
  const store = {rows: {}, drafts: {}, choices: {}, meta: {}, ...structuredClone(initial)};
  const watchers = {};
  const acquired = [];
  const emit = name => (watchers[name] || []).forEach(cb => cb({docs: Object.entries(store[name]).map(([id, v]) => ({id, data: () => v}))}));
  return {
    store, emit, acquired,
    collection: name => ({onSnapshot: cb => { (watchers[name] ||= []).push(cb); cb({docs: Object.entries(store[name] || {}).map(([id, v]) => ({id, data: () => v}))}); }}),
    doc: path => {
      const [name, id] = path.split('/');
      return {
        set: async v => { store[name][id] = structuredClone(v); emit(name); },
        delete: async () => { delete store[name][id]; emit(name); },
        get: async () => ({exists: id in store[name], data: () => store[name][id], metadata: {fromCache}}),
        ...(lease === null ? {} : {acquire: async ({holder, ttlMs}) => {
          acquired.push({path, holder, ttlMs});
          const granted = typeof lease === 'function' ? lease(path) : lease;
          if (granted && leaseCreates && !(id in store[name])) { store[name][id] = {}; emit(name); }
          return {acquired: granted};
        }}),
      };
    },
  };
}

async function settle() { for (let i = 0; i < 40; i++) await new Promise(r => setImmediate(r)); }

async function load({rows = {}, drafts = {}, choices = {}, jira = null, meta = null, server = 'Atlassian MCP', fromCache = false, postOn = false, lease = true, leaseCreates = false}) {
  const ids = {};
  for (const id of PAGE_IDS) ids[id] = new El();
  ids['page-data'].textContent = JSON.stringify({render_id: '20261214T120000000000-aa', server});
  const db = fakeDb({rows, drafts, choices, meta: {...(meta || {config: CONFIG}), ...(postOn ? {prefs: {post_comments: true}} : {})}}, {fromCache, lease, leaseCreates});
  const clipboard = {text: null};
  globalThis.document = {getElementById: id => ids[id] || null, createElement: tag => new El(tag)};
  globalThis.window = {claude: {use: async name => (name === 'db' ? db : name === 'mcp' ? jira : null)}};
  globalThis.claude = globalThis.window.claude;
  globalThis.setTimeout = () => 0;
  globalThis.clearTimeout = () => {};
  Object.defineProperty(globalThis, 'navigator', {value: {clipboard: {writeText: async t => { clipboard.text = t; }}}, configurable: true});
  new Function(script)();
  await settle();
  return {ids, db, jira, clipboard};
}

const card = (page, id) => page.ids['to-post'].find(e => e.tagName === 'ARTICLE' && e.dataset.id === String(id))
  || page.ids['review'].find(e => e.tagName === 'ARTICLE' && e.dataset.id === String(id));
// An exact label first, so "Approve" is never "Approve and post in Jira"; else the label's start.
const btn = (root, label) => root.find(e => e.tagName === 'BUTTON' && e.textContent === label)
  || root.find(e => e.tagName === 'BUTTON' && e.textContent.startsWith(label));
async function click(root, label) {
  const b = btn(root, label);
  assert.ok(b, `no button "${label}" in: ${root.allText.replace(/\s+/g, ' ').slice(0, 300)}`);
  assert.ok(!b.disabled, `button "${label}" is disabled`);
  b.fire('click');
  await settle();
}

const row = (id, ticket, extra = {}) => ({id, ticket, title: 'T', repo: 'r', source: 'ticket-flow', moment: 'm' + id,
  plan: '', created: '2026-12-14T10:00:00-05:00', drafted: 'd' + id, draft_version: 1, logged: false, ...extra});
const draft = (id, extra = {}) => ({id, drafted: 'd' + id, status_from: null, status_to: null, comment: '',
  new_ticket: null, fields: null, base: null, flags: [], others_ticket: false, ...extra});
const posted = (id, body, created = '2026-12-14T16:00:00.000-0500') => ({id, body, created, author: {accountId: ME}});

// A page with one new-ticket row (row 1, NEW-1), and the two clicks that apply row 1.
const split = (extra = {}) => ({project: 'TT', type: 'Task', summary: 'Follow up', description: 'Do the thing.', ...extra});
const found = key => ({key, fields: {summary: 'Follow up'}});
const newTicketPage = (jira, ticket = split(), extra = {}) =>
  load({jira, rows: {1: row(1, 'NEW-1')}, drafts: {1: draft(1, {new_ticket: ticket})}, ...extra});
async function approveAndApply(page) {
  await click(card(page, 1), 'Approve and apply in Jira');
  await click(card(page, 1), 'Apply now');
}
const linkWrites = jira => jira.writes.filter(w => w.tool === 'executeWrite').map(w => {
  assert.equal(w.input.name, 'createJiraIssueLink');
  return w.input.inputs;
});

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test('rows appear live and land in the right sections', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Hello there team.'})}});
  assert.ok(card(page, 1), 'card 1 in review');
  assert.equal(page.ids['n-pending'].textContent, 1);
  page.db.store.rows[2] = row(2, 'TT-2');
  page.db.store.drafts[2] = draft(2, {status_to: 'Review', status_from: 'In Progress'});
  page.db.emit('rows'); page.db.emit('drafts');
  await settle();
  assert.ok(card(page, 2), 'new row appears without a reload');
  assert.equal(page.ids['n-pending'].textContent, 2);
});

test('a row whose draft has not arrived waits', async () => {
  const page = await load({rows: {1: row(1, 'TT-1', {drafted: 'new'})}, drafts: {1: draft(1, {comment: 'x'})}});
  assert.match(card(page, 1).allText, /Loading this draft/);
  assert.equal(btn(card(page, 1), 'Approve'), null);
});

test('approve a comment, copy, mark posted, apply the move', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', comments: [posted('77', 'Work started in repo on branch tt1.')]}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Work started in repo on branch tt1.', status_from: 'To Do', status_to: 'In Progress'})}});
  await click(card(page, 1), 'Approve');
  assert.equal(page.db.store.choices[1].action, 'approve');
  assert.ok(page.ids['to-post'].find(e => e.dataset.id === '1'), 'moved to "to post"');
  await click(card(page, 1), 'Copy comment');
  assert.equal(page.clipboard.text, 'Work started in repo on branch tt1.');
  await click(card(page, 1), 'Mark posted');
  assert.match(card(page, 1).allText, /Move TT-1 in Jira from To Do to In Progress/);
  await click(card(page, 1), 'Apply now');
  const d = page.db.store.choices[1];
  assert.equal(d.action, 'done');
  assert.equal(d.comment_id, '77');
  assert.deepEqual(jira.writes.map(w => w.tool), ['transitionJiraIssue']);
  assert.equal(card(page, 1), null, 'finished rows leave the cards');
  assert.match(page.ids.log.allText, /posted/);
});

test('comment only skips the move', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', comments: [posted('77', 'Some words for the team here.')]}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Some words for the team here.', status_to: 'In Progress'})}});
  const tick = card(page, 1).find(e => e.tagName === 'INPUT');
  tick.checked = true; tick.fire('change'); await settle();
  await click(card(page, 1), 'Approve');
  assert.equal(page.db.store.choices[1].comment_only, true);
  await click(card(page, 1), 'Mark posted');
  assert.doesNotMatch(card(page, 1).allText, /Move TT-1/);
  await click(card(page, 1), 'Apply now');
  assert.equal(page.db.store.choices[1].action, 'done');
  assert.equal(page.db.store.choices[1].comment_only, true, 'carried to done');
  assert.deepEqual(jira.writes, []);
});

test('edited wording is what is copied, matched, and recorded', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'In Progress', comments: [posted('80', 'My own better words about the change.')]}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Draft words nobody will post.'})}});
  await click(card(page, 1), 'Edit wording');
  const area = card(page, 1).find(e => e.tagName === 'TEXTAREA');
  area.value = 'My own better words about the change.'; area.fire('input');
  await click(card(page, 1), 'Approve with these words');
  assert.equal(page.db.store.choices[1].comment, 'My own better words about the change.');
  await click(card(page, 1), 'Copy comment');
  assert.equal(page.clipboard.text, 'My own better words about the change.');
  await click(card(page, 1), 'Mark posted');
  await click(card(page, 1), 'Apply now');
  assert.equal(page.db.store.choices[1].action, 'done');
  assert.equal(page.db.store.choices[1].comment, 'My own better words about the change.');
});

test('several matching comments: pick one', async () => {
  const body = 'Merged into dev: the report shows the EIN.';
  const jira = fakeJira({tickets: {'TT-1': {status: 'Review', comments: [posted('90', body), posted('91', body)]}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: body})}, choices: {1: {id: 1, action: 'approve', item_updated: 'd1'}}});
  await click(card(page, 1), 'Mark posted');
  assert.match(card(page, 1).allText, /Pick the one/);
  const choices = card(page, 1).findAll(e => e.tagName === 'BUTTON' && e.textContent.startsWith('Use the comment'));
  assert.equal(choices.length, 2);
  choices[1].fire('click'); await settle();
  await click(card(page, 1), 'Apply now');
  assert.equal(page.db.store.choices[1].comment_id, '91');
});

test('a comment already recorded for another row is not matched again', async () => {
  const body = 'Merged into dev: the report shows the EIN.';
  const jira = fakeJira({tickets: {'TT-1': {status: 'Review', comments: [posted('90', body)]}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1'), 2: row(2, 'TT-1')}, drafts: {1: draft(1, {comment: body}), 2: draft(2, {comment: body})},
    choices: {1: {id: 1, action: 'done', item_updated: 'd1', comment_id: '90', at: 'x'}, 2: {id: 2, action: 'approve', item_updated: 'd2'}}});
  await click(card(page, 2), 'Mark posted');
  assert.match(card(page, 2).allText, /was not found/);
});

test('field changed in Jira since the draft: close as failed', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', summary: 'Someone renamed it'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {fields: {summary: 'New name'}, base: {summary: 'Old name'}})}});
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /changed in Jira since the draft/);
  await click(card(page, 1), 'Close as failed');
  const d = page.db.store.choices[1];
  assert.equal(d.action, 'failed');
  assert.match(d.reason, /changed in Jira/);
  assert.match(page.ids.log.allText, /failed/);
  assert.deepEqual(jira.writes, []);
});

test('field edit applies when the base still holds', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', summary: 'Old name', labels: ['A']}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {fields: {summary: 'New name', labels: ['NPS']}, base: {summary: 'Old name'}})}});
  await approveAndApply(page);
  const edit = jira.writes.find(w => w.tool === 'editJiraIssue');
  assert.deepEqual(edit.input.fields, [{id: 'summary', value: 'New name'}, {id: 'labels', value: ['A', 'NPS']}]);
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('a new ticket linked to another row\'s new ticket waits, then uses its key', async () => {
  const jira = fakeJira({tickets: {}});
  const nt = n => ({project: 'TT', type: 'Task', summary: 'Ticket ' + n, description: 'D'});
  const page = await load({jira,
    rows: {1: row(1, 'NEW-1'), 2: row(2, 'NEW-2')},
    drafts: {1: draft(1, {new_ticket: nt(1)}), 2: draft(2, {new_ticket: {...nt(2), links: [{type: 'Blocks', inward: 'NEW', outward: 'NEW-1', wording: 'blocks'}]}})}});
  await click(card(page, 2), 'Approve and apply in Jira');
  assert.match(card(page, 2).allText, /waits for row 1/);
  assert.equal(btn(card(page, 2), 'Close as failed'), null, 'waiting is not failing');
  await approveAndApply(page);
  assert.equal(page.db.store.choices[1].created_key, 'TT-500');
  await click(card(page, 2), 'Approve and apply in Jira');
  assert.match(card(page, 2).allText, /Link: the new ticket blocks TT-500 \(Blocks link\)\./);
  await click(card(page, 2), 'Apply now');
  assert.deepEqual(linkWrites(jira), [{linkType: 'Blocks', inwardIssue: 'TT-501', outwardIssue: 'TT-500'}]);
  assert.equal(page.db.store.choices[2].action, 'done');
  assert.equal(page.db.store.choices[2].created_key, 'TT-501');
});

test('a new ticket whose linked row was rejected can only close', async () => {
  const jira = fakeJira({tickets: {}});
  const page = await load({jira,
    rows: {1: row(1, 'NEW-1'), 2: row(2, 'NEW-2')},
    drafts: {1: draft(1, {new_ticket: {project: 'TT', type: 'Task', summary: 'A', description: 'D'}}),
      2: draft(2, {new_ticket: {project: 'TT', type: 'Task', summary: 'B', description: 'D', links: [{type: 'Blocks', inward: 'NEW', outward: 'NEW-1'}]}})},
    choices: {1: {id: 1, action: 'reject', item_updated: 'd1', at: 'x'}}});
  await click(card(page, 2), 'Approve and apply in Jira');
  assert.match(card(page, 2).allText, /was rejected/);
  assert.ok(btn(card(page, 2), 'Close as failed'));
});

test('stale and unknown choices ask to decide again', async () => {
  const page = await load({rows: {1: row(1, 'TT-1'), 2: row(2, 'TT-2')}, drafts: {1: draft(1, {comment: 'a b c'}), 2: draft(2, {comment: 'a b c'})},
    choices: {1: {id: 1, action: 'approve', item_updated: 'old'}, 2: {id: 2, action: 'posted', item_updated: 'd2'}}});
  for (const id of [1, 2]) {
    assert.match(card(page, id).allText, /decide again/);
    assert.equal(btn(card(page, id), 'Mark posted'), null);
  }
  await click(card(page, 1), 'Undo');
  assert.equal(page.db.store.choices[1], undefined);
  assert.ok(btn(card(page, 1), 'Approve'));
});

test('reject goes to the log; undo brings it back', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'a b c'})}});
  await click(card(page, 1), 'Reject');
  assert.equal(card(page, 1), null);
  await click(page.ids.log, 'Undo');
  assert.ok(card(page, 1));
});

test('without the connector, approvals save and Jira buttons are disabled', async () => {
  const page = await load({rows: {1: row(1, 'TT-1'), 2: row(2, 'TT-2')}, drafts: {1: draft(1, {comment: 'a b c'}), 2: draft(2, {status_to: 'Review'})}});
  assert.match(page.ids.dbnote.textContent, /Jira is off on this page.*Approvals and rejections still save/);
  await click(card(page, 2), 'Approve');
  assert.equal(page.db.store.choices[2].action, 'approve');
  assert.ok(btn(card(page, 2), 'Apply in Jira').disabled);
  await click(card(page, 1), 'Approve');
  assert.ok(btn(card(page, 1), 'Mark posted').disabled);
});

test('approve all skips flagged rows', async () => {
  const jira = fakeJira();
  const page = await load({jira, rows: {1: row(1, 'TT-1'), 2: row(2, 'TT-2'), 3: row(3, 'TT-3')},
    drafts: {1: draft(1, {comment: 'a b c'}), 2: draft(2, {comment: 'a b c', flags: ['check first']}), 3: draft(3, {status_to: 'Review'})}});
  assert.equal(page.ids['approve-all'].textContent, 'Approve all unflagged (1)');
  page.ids['approve-all'].fire('click'); await settle();
  assert.equal(page.db.store.choices[1].action, 'approve');
  assert.equal(page.db.store.choices[2], undefined);
  assert.equal(page.db.store.choices[3], undefined);
});

test('an older render refuses to act in Jira', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})},
    meta: {config: CONFIG, render: {id: '20991231T000000000000-ff'}}});
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /older than the latest version/);
  assert.deepEqual(jira.writes, []);
});

test('someone else\'s ticket: the move is left alone', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', assignee: 'acc-other', comments: [posted('5', 'Words for the other person here.')]}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Words for the other person here.', status_to: 'In Progress'})},
    choices: {1: {id: 1, action: 'approve', item_updated: 'd1'}}});
  await click(card(page, 1), 'Mark posted');
  assert.match(card(page, 1).allText, /Leave the status alone: TT-1 is assigned to someone else/);
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('a new ticket reads as sentences, not JSON', async () => {
  const t = {project: 'TT', type: 'Task', summary: 'Follow up', description: 'Do the thing.', labels: ['NPS'],
    assignee: {accountId: 'acc-123456789'}, links: [{type: 'Blocks', inward: 'NEW', outward: 'TT-9', wording: 'blocks'},
      {type: 'Relates', inward: 'NEW-2', outward: 'NEW', wording: 'relates to'}, {type: 'Cloners', inward: 'TT-7', outward: 'NEW'}]};
  const page = await load({rows: {1: row(1, 'NEW-1'), 2: row(2, 'NEW-2')},
    drafts: {1: draft(1, {new_ticket: t}), 2: draft(2, {new_ticket: {...t, links: []}})}});
  const text = card(page, 1).allText;
  assert.doesNotMatch(text, /[[{]"/, 'no raw JSON');
  assert.match(text, /This new ticket blocks TT-9 \(Blocks link\)/);
  assert.match(text, /Row 2's new ticket relates to this new ticket \(Relates link\)/);
  assert.match(text, /Cloners link from TT-7 to this new ticket/, 'a link without wording names its type');
  assert.match(text, /Assign to account …456789/);
  assert.ok(card(page, 1).find(e => e.className === 'chip' && e.textContent === 'NPS'), 'labels as chips');
});

test('a description edit shows what it holds now and what it will hold', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')},
    drafts: {1: draft(1, {fields: {description: 'New words.', labels: ['FGS']}, base: {description: 'Old words.'}})}});
  const text = card(page, 1).allText;
  assert.match(text, /Now .*Old words\..*Will be .*New words\./s);
  assert.match(text, /Add labels/);
  assert.doesNotMatch(text, /\["FGS"\]/);
});

test('flags show before the move and the comment', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')},
    drafts: {1: draft(1, {comment: 'Hello there team.', status_from: 'To Do', status_to: 'In Progress', flags: ['Check the owner.']})}});
  const body = card(page, 1).find(e => e.className === 'body');
  const at = cls => body.children.findIndex(e => e.className === cls);
  assert.ok(at('flags') >= 0 && at('flags') < at('move') && at('flags') < at('comment'), 'flags come first');
});

test('copy says Copied, and the ticket opens from a link', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Some words here.'})},
    choices: {1: {id: 1, action: 'approve', item_updated: 'd1'}}});
  await click(card(page, 1), 'Copy comment');
  assert.ok(btn(card(page, 1), 'Copied'), 'label changes');
  const open = card(page, 1).find(e => e.tagName === 'A' && e.textContent === 'Open TT-1');
  assert.equal(open.href, 'https://x/browse/TT-1');
});

test('a busy row says what it is doing', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_from: 'To Do', status_to: 'In Progress'})}});
  btn(card(page, 1), 'Approve and apply').fire('click');
  assert.match(card(page, 1).allText, /Checking Jira…/);
  await settle();
  assert.doesNotMatch(card(page, 1).allText, /Checking Jira/);
});

test('a finished row is announced near the top, and dbnote is left alone', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1'), 2: row(2, 'TT-2')},
    drafts: {1: draft(1, {status_from: 'To Do', status_to: 'In Progress'}), 2: draft(2, {comment: 'Words.'})}});
  await click(card(page, 1), 'Approve and apply');
  await click(card(page, 1), 'Apply now');
  const note = page.ids['done-note'];
  assert.equal(note.hidden, false);
  assert.match(note.allText, /Row 1 finished: moved TT-1 from To Do to In Progress/);
  assert.ok(note.find(e => e.tagName === 'A' && e.href === 'https://x/browse/TT-1'), 'result link');
  await click(card(page, 2), 'Reject');
  assert.match(note.allText, /Row 2 rejected/);
  await click(note, 'Undo');
  assert.equal(page.db.store.choices[2], undefined);
  assert.equal(note.hidden, true);
});

test('count tiles jump to their sections; to post is hot only above zero', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Words.'})}});
  assert.equal(page.ids['go-post'].className, 'tile');
  page.ids['go-review'].fire('click');
  assert.equal(page.ids['h-review'].scrolled, 1);
  await click(card(page, 1), 'Approve');
  assert.equal(page.ids['go-post'].className, 'tile hot');
});

test('the log shows the local date', async () => {
  // test_page.py runs this with TZ=America/New_York.
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Words.'})},
    choices: {1: {id: 1, action: 'reject', item_updated: 'd1', at: '2026-12-15T02:00:00.000Z'}}});
  if (process.env.TZ === 'America/New_York') assert.match(page.ids.log.allText, /2026-12-14/);
});

test('edited wording must keep the AI disclosure line', async () => {
  const words = 'Progress here.\n\nDrafted with AI assistance (Claude Code) and reviewed by Test Person.';
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: words})}});
  await click(card(page, 1), 'Edit wording');
  await click(card(page, 1), 'Approve with these words');  // unchanged: fine
  assert.equal(page.db.store.choices[1].action, 'approve');
  await click(card(page, 1), 'Undo');
  await click(card(page, 1), 'Edit wording');
  const typed = text => { const area = card(page, 1).find(e => e.tagName === 'TEXTAREA'); area.value = text; area.fire('input'); };
  typed('Progress here, reworded.');
  await click(card(page, 1), 'Approve with these words');
  assert.equal(page.db.store.choices[1], undefined, 'not saved');
  assert.match(card(page, 1).allText, /Keep the line that starts "Drafted with AI assistance \(Claude Code\)"/);
  assert.equal(card(page, 1).find(e => e.tagName === 'TEXTAREA').value, 'Progress here, reworded.', 'the edit is kept');
  typed('Progress here, reworded.\n\nDrafted with AI assistance (Claude Code) and reviewed by Test Person.');
  await click(card(page, 1), 'Approve with these words');
  assert.equal(page.db.store.choices[1].comment, 'Progress here, reworded.\n\nDrafted with AI assistance (Claude Code) and reviewed by Test Person.');
});

test('the connector is found by the name the settings give', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}, servers: ['Jira (Work)']});
  const page = await load({jira, server: 'Jira (Work)', rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})}});
  assert.ok(btn(card(page, 1), 'Approve and apply'), 'Jira buttons are on');
  assert.equal(page.ids.dbnote.textContent, '');
});

for (const [name, servers, words] of [
  ['a connector under another name is named on the page', ['Jira (Work)'], /no connector named "Atlassian MCP" was found/],
  ['a connector that fails is named on the page', null, /the connector "Atlassian MCP" did not answer/],
]) {
  test(name, async () => {
    const page = await load({jira: fakeJira({servers}), rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})}});
    assert.match(page.ids.dbnote.textContent, words);
    assert.match(page.ids.dbnote.textContent, /Jira is off on this page.*Approvals and rejections still save.*setup/);
    assert.ok(btn(card(page, 1), 'Approve'), 'approving still works');
  });
}

test('a page without connector access says so', async () => {
  const page = await load({jira: null, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Words.'})}});
  assert.match(page.ids.dbnote.textContent, /Jira is off on this page: this page may not have access to your connectors\./);
  assert.match(page.ids.dbnote.textContent, /check the page's declaration/);
});

for (const [name, status, category, words] of [
  ['a backward move is refused', 'Review', null, /Review to In Progress isn't a forward move/],
  ['a Blocked ticket does not move', 'Blocked', null, /TT-1 is Blocked, which doesn't move/],
  ['a ticket in a done status does not move', 'Closed', 'done', /TT-1 is Closed, which doesn't move/],
]) {
  test(name, async () => {
    const jira = fakeJira({tickets: {'TT-1': {status, category}}});
    const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})}});
    await click(card(page, 1), 'Approve and apply in Jira');
    assert.match(card(page, 1).allText, words);
    assert.equal(btn(card(page, 1), 'Apply now'), null);
    assert.deepEqual(jira.writes, []);
  });
}

test('a status changed after Prepare stops Apply now', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_from: 'To Do', status_to: 'Review'})}});
  await click(card(page, 1), 'Approve and apply in Jira');
  jira.tickets['TT-1'].status = 'In Progress';
  await click(card(page, 1), 'Apply now');
  assert.match(card(page, 1).allText, /TT-1 is now In Progress, not To Do/);
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.choices[1], undefined);
});

for (const [name, comment] of [
  ["a comment that isn't yours isn't taken as posted", {...posted('5', 'Merged into dev: the report shows the EIN.'), author: {accountId: 'acc-other'}}],
  ['a comment from before the row was queued is not taken as posted', posted('5', 'Merged into dev: the report shows the EIN.', '2026-12-14T09:57:00.000-0500')],
]) {
  test(name, async () => {
    const jira = fakeJira({tickets: {'TT-1': {status: 'In Progress', comments: [comment]}}});
    const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Merged into dev: the report shows the EIN.', status_to: 'Review'})},
      choices: {1: {id: 1, action: 'approve', item_updated: 'd1'}}});
    await click(card(page, 1), 'Mark posted');
    assert.match(card(page, 1).allText, /was not found on TT-1/);
    assert.deepEqual(jira.writes, []);
  });
}

test('a split row makes each link through executeWrite, pointing the way it was drafted', async () => {
  const jira = fakeJira({tickets: {'TT-8': {status: 'To Do'}, 'TT-9': {status: 'To Do'}}});
  const links = [{type: 'Blocks', inward: 'NEW', outward: 'TT-9', wording: 'blocks'},
    {type: 'Relates', inward: 'TT-8', outward: 'NEW', wording: 'relates to'}];
  const page = await newTicketPage(jira, split({links}));
  await approveAndApply(page);
  assert.deepEqual(linkWrites(jira), [{linkType: 'Blocks', inwardIssue: 'TT-500', outwardIssue: 'TT-9'},
    {linkType: 'Relates', inwardIssue: 'TT-8', outwardIssue: 'TT-500'}]);
  const choice = page.db.store.choices[1];
  assert.equal(choice.action, 'done');
  assert.equal(choice.notes.filter(n => n.startsWith('linked: ')).length, 2);
});

test('a link already in Jira is not made again', async () => {
  const jira = fakeJira({search: [found('TT-7')],
    tickets: {'TT-7': {status: 'To Do', links: [{type: {name: 'Blocks'}, outwardIssue: {key: 'TT-9'}}]}}});
  const links = [{type: 'Blocks', inward: 'NEW', outward: 'TT-9', wording: 'blocks'}];
  const page = await newTicketPage(jira, split({links}));
  await approveAndApply(page);
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.choices[1].action, 'done');
  assert.ok(page.db.store.choices[1].notes.some(n => n.startsWith('already linked: ')));
});

test('a link that does not show after the write stops the row', async () => {
  const jira = fakeJira({tickets: {'TT-9': {status: 'To Do'}}, linksShow: false});
  const links = [{type: 'Blocks', inward: 'NEW', outward: 'TT-9', wording: 'blocks'}];
  const page = await newTicketPage(jira, split({links}));
  await approveAndApply(page);
  assert.match(card(page, 1).allText, /did not show on TT-500 as drafted/);
  assert.notEqual(page.db.store.choices[1].action, 'done');
  assert.equal(page.db.store.choices[1].created_key, 'TT-500', 'the made ticket is kept for Try again');
});

test('a ticket an earlier try made is used, not made again', async () => {
  const jira = fakeJira({search: [found('TT-7')]});
  const page = await newTicketPage(jira);
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /Use TT-7, which you already created/);
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.choices[1].action, 'done');
  assert.equal(page.db.store.choices[1].created_key, 'TT-7');
});

test('a ticket made after Prepare is found at Apply now, not made again', async () => {
  const search = [];
  const jira = fakeJira({search});
  const page = await newTicketPage(jira);
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /Create a TT Task, "Follow up"/);
  search.push(found('TT-8'));
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.choices[1].created_key, 'TT-8');
});

test('Try again uses the saved ticket key and makes no second ticket', async () => {
  const jira = fakeJira();
  const applying = {id: 1, action: 'applying', item_updated: 'd1', created_key: 'TT-7'};
  const page = await newTicketPage(jira, split(), {choices: {1: applying}});
  await click(card(page, 1), 'Try again');
  assert.match(card(page, 1).allText, /Use TT-7/);
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.choices[1].action, 'done');
  assert.equal(page.db.store.choices[1].created_key, 'TT-7');
});

test('two of your tickets with the same summary stop the row', async () => {
  const jira = fakeJira({search: [found('TT-7'), found('TT-8')]});
  const page = await newTicketPage(jira);
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /More than one TT ticket you made has this summary \(TT-7, TT-8\)/);
  assert.ok(btn(card(page, 1), 'Close as failed'));
  assert.deepEqual(jira.writes, []);
});

test('a new ticket is created as drafted, and nothing else is written', async () => {
  const jira = fakeJira();
  const ticket = split({labels: ['api'], assignee: {accountId: 'acc-123'}, parent: 'TT-1'});
  const page = await newTicketPage(jira, ticket);
  await approveAndApply(page);
  assert.deepEqual(jira.writes, [{tool: 'createJiraIssue', input: {cloudId: 's', projectKey: 'TT', issueType: 'Task',
    summary: 'Follow up', description: 'Do the thing.', labels: ['api'], assignee: {id: 'acc-123'}, parent: 'TT-1'}}]);
  assert.equal(page.db.store.choices[1].created_key, 'TT-500');
});

test('a render published after Prepare stops Apply now', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})}});
  await click(card(page, 1), 'Approve and apply in Jira');
  page.db.store.meta.render = {id: '20991231T000000000000-ff'};
  await click(card(page, 1), 'Apply now');
  assert.match(card(page, 1).allText, /older than the latest version/);
  assert.deepEqual(jira.writes, []);
  assert.equal(page.db.store.meta.render.id, '20991231T000000000000-ff', 'a newer render keeps the slot');
});

for (const [name, live] of [['no render yet', null], ['an older render', '20261211T180000000000-bbbb2222'],
  ['a render id with no time in it', 'f3a9c0d1e2b4a5c6']]) {
  test(`the page claims the render slot over ${name}`, async () => {
    const page = await load({meta: {config: CONFIG, ...(live ? {render: {id: live}} : {})}});
    assert.equal(page.db.store.meta.render.id, '20261214T120000000000-aa');
  });
}

test('a cached read never claims the render or acts in Jira', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, fromCache: true, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})}});
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.equal(page.db.store.meta.render, undefined);
  assert.match(card(page, 1).allText, /Could not read this page's version from the server/);
  assert.deepEqual(jira.writes, []);
});

test('the render claim is taken under a lease', async () => {
  const page = await load({});
  assert.ok(page.db.acquired.some(a => a.path === 'meta/render' && a.holder === '20261214T120000000000-aa'));
  assert.equal(page.db.store.meta.render.id, '20261214T120000000000-aa');
});

test('a refused render lease stops Apply now and leaves the slot alone', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, lease: false, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})}});
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /Another open copy of this page is taking its turn/);
  assert.equal(page.db.store.meta.render, undefined);
  assert.deepEqual(jira.writes, []);
});

test('a newer render that lands while the lease is taken keeps the slot', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  let store;
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {status_to: 'In Progress'})},
    lease: path => { if (path === 'meta/render' && store) store.meta.render = {id: '20991231T000000000000-ff'}; return true; }});
  store = page.db.store;
  delete store.meta.render;
  await click(card(page, 1), 'Approve and apply in Jira');
  assert.match(card(page, 1).allText, /older than the latest version/);
  assert.equal(store.meta.render.id, '20991231T000000000000-ff');
  assert.deepEqual(jira.writes, []);
});

test('a runtime without leases still claims the render slot', async () => {
  const page = await load({lease: null});
  assert.equal(page.db.store.meta.render.id, '20261214T120000000000-aa');
});

test('Apply now refuses a draft that changed after the check', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', summary: 'Old name'}}});
  const page = await load({jira, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {fields: {summary: 'New name'}, base: {summary: 'Old name'}})}});
  await click(card(page, 1), 'Approve and apply in Jira');
  const apply = btn(card(page, 1), 'Apply now');
  // Claude redrafts the row; the drafts snapshot lands before the rows one.
  page.db.store.drafts[1] = draft(1, {drafted: 'd1b', fields: {summary: 'Another name'}, base: {summary: 'Old name'}});
  page.db.emit('drafts'); await settle();
  apply.fire('click'); await settle();
  assert.deepEqual(jira.writes, []);
  page.db.store.rows[1] = row(1, 'TT-1', {drafted: 'd1b'});
  page.db.emit('rows'); await settle();
  assert.match(card(page, 1).allText, /This draft changed after you checked it/);
  assert.equal(btn(card(page, 1), 'Apply now'), null, 'the old plan is gone');
  assert.equal(page.db.store.choices[1], undefined);
});

test('approve all keeps a ticked Comment only', async () => {
  const page = await load({jira: fakeJira(), rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: 'Some words for the team.', status_to: 'In Progress'})}});
  const tick = card(page, 1).find(e => e.tagName === 'INPUT');
  tick.checked = true; tick.fire('change'); await settle();
  page.ids['approve-all'].fire('click'); await settle();
  assert.equal(page.db.store.choices[1].action, 'approve');
  assert.equal(page.db.store.choices[1].comment_only, true);
});

test('a rejected row Claude has logged offers no Undo', async () => {
  const page = await load({rows: {1: row(1, 'TT-1', {logged: true}), 2: row(2, 'TT-2')},
    drafts: {1: draft(1, {comment: 'a b c'}), 2: draft(2, {comment: 'a b c'})},
    choices: {1: {id: 1, action: 'reject', item_updated: 'd1', at: 'x'}}});
  assert.equal(btn(page.ids.log, 'Undo'), null, 'logged row');
  await click(card(page, 2), 'Reject');
  assert.ok(btn(page.ids['done-note'], 'Undo'), 'a row not yet logged keeps Undo');
  page.db.store.rows[2] = row(2, 'TT-2', {logged: true});
  page.db.emit('rows'); await settle();
  assert.equal(btn(page.ids['done-note'], 'Undo'), null, 'not in the notice once logged');
  assert.equal(btn(page.ids.log, 'Undo'), null);
});

test('a comment with an @mention says to pick the person in Jira', async () => {
  const page = await load({rows: {1: row(1, 'TT-1'), 2: row(2, 'TT-2')},
    drafts: {1: draft(1, {comment: '@Pat Example, a question on this ticket: which date?'}), 2: draft(2, {comment: 'Mail ops@Example.org about it.'})},
    choices: {1: {id: 1, action: 'approve', item_updated: 'd1'}, 2: {id: 2, action: 'approve', item_updated: 'd2'}}});
  assert.match(card(page, 1).allText, /type @ to pick the person from Jira's list/);
  assert.doesNotMatch(card(page, 2).allText, /pick the person/, 'an address is not a mention');
});

// ---------- the page posts approved comments when its switch is on ----------

const WORDS = 'Work started in repo on branch tt1.';
const postPage = (jira, extra = {}) => load({jira, postOn: true, rows: {1: row(1, 'TT-1')},
  drafts: {1: draft(1, {comment: WORDS, status_from: 'To Do', status_to: 'In Progress'})}, ...extra});
const posts = jira => jira.writes.filter(w => w.tool === 'addOrEditJiraIssueComment');
const inSection = (page, name, id) => !!page.ids[name].find(e => e.tagName === 'ARTICLE' && e.dataset.id === String(id));

test('switch off: no post button, and nothing is posted', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira, {postOn: false});
  assert.equal(page.ids['post-switch'].checked, false);
  assert.equal(page.ids['post-switch'].disabled, false, 'usable with the connector');
  assert.equal(btn(card(page, 1), 'Approve and post'), null);
  await click(card(page, 1), 'Approve');
  assert.equal(btn(card(page, 1), 'Post it for me'), null);
  assert.match(card(page, 1).allText, /Copy the comment, post it in Jira, then click Mark posted/);
  assert.deepEqual(jira.writes, []);
});

test('a switch that does not save says so, and the message stays', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira, {postOn: false});
  const doc = page.db.doc;
  page.db.doc = path => ({...doc(path), ...(path === 'meta/prefs' ? {set: async () => { throw new Error('refused'); }} : {})});
  page.ids['post-switch'].checked = true;
  page.ids['post-switch'].fire('change'); await settle();
  assert.match(page.ids.dbnote.textContent, /Could not save the switch/);
  page.db.emit('rows'); await settle();
  assert.match(page.ids.dbnote.textContent, /Could not save the switch/, 'a repaint keeps it');
  assert.equal(page.ids['post-switch'].checked, false);
});

test('the switch saves to meta/prefs and shows the post buttons', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira, {postOn: false});
  page.ids['post-switch'].checked = true;
  page.ids['post-switch'].fire('change'); await settle();
  assert.deepEqual(page.db.store.meta.prefs, {post_comments: true});
  assert.ok(btn(card(page, 1), 'Approve and post in Jira'));
});

test('switch on: approve and post, then the move', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  assert.equal(page.ids['post-switch'].checked, true);
  await click(card(page, 1), 'Approve and post in Jira');
  assert.match(card(page, 1).allText, /Post the comment shown on TT-1 under your account/);
  assert.match(card(page, 1).allText, /Move TT-1 in Jira from To Do to In Progress/);
  assert.match(card(page, 1).allText, /No Restricted data \(IT15\)/, 'the one-click post shows the reminder too');
  assert.deepEqual(jira.writes, [], 'nothing before Apply now');
  assert.equal(page.db.store.choices[1], undefined, 'no decision saved before Apply now');
  assert.ok(inSection(page, 'review', 1) && !inSection(page, 'to-post', 1), 'the row stays pending, not waiting to post');
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes.map(w => w.tool), ['addOrEditJiraIssueComment', 'transitionJiraIssue']);
  assert.deepEqual(posts(jira)[0].input, {cloudId: 's', issueIdOrKey: 'TT-1', commentBody: WORDS, contentFormat: 'markdown'});
  const d = page.db.store.choices[1];
  assert.equal(d.action, 'done');
  assert.equal(d.comment_id, 'c900');
  assert.ok(d.notes.includes('posted the comment'));
  assert.match(d.result, /focusedCommentId=c900/);
});

test('approve and post, then Edit wording: the check is dropped, so the old text is not posted', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  assert.ok(btn(card(page, 1), 'Apply now'));
  await click(card(page, 1), 'Edit wording');
  assert.equal(btn(card(page, 1), 'Apply now'), null, 'no Apply now beside the editor');
  await click(card(page, 1), 'Cancel');
  assert.equal(btn(card(page, 1), 'Apply now'), null, 'the check does not come back');
  assert.deepEqual(jira.writes, []);
});

test('approve and post, then the switch off: the check is dropped and nothing posts', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  page.ids['post-switch'].checked = false;
  page.ids['post-switch'].fire('change'); await settle();
  assert.equal(btn(card(page, 1), 'Apply now'), null);
  assert.equal(btn(card(page, 1), 'Approve and post in Jira'), null);
  assert.deepEqual(jira.writes, []);
});

test('a lease that leaves an empty choice behind: the row stays pending and posts once', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira, {leaseCreates: true});
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  assert.equal(posts(jira).length, 1);
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('an empty choice reads as no decision', async () => {
  const page = await load({rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: WORDS})}, choices: {1: {}}});
  assert.ok(inSection(page, 'review', 1));
  assert.ok(btn(card(page, 1), 'Approve'));
});

test('approve and post, then Cancel: nothing saved, and the row is still pending', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Cancel');
  assert.equal(page.db.store.choices[1], undefined);
  assert.ok(btn(card(page, 1), 'Approve and post in Jira'));
  assert.deepEqual(jira.writes, []);
});

test('a comment already posted by hand is recorded, not posted again', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', comments: [posted('77', WORDS)]}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  assert.match(card(page, 1).allText, /Record your comment on TT-1 as posted/);
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(posts(jira), []);
  assert.equal(page.db.store.choices[1].comment_id, '77');
});

test('posted by hand between the check and Apply now: recorded, not posted', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  jira.tickets['TT-1'].comments = [posted('78', WORDS)];
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(posts(jira), []);
  assert.equal(page.db.store.choices[1].comment_id, '78');
});

test('Mark posted never posts, even with the switch on', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve');
  assert.ok(btn(card(page, 1), 'Post it for me'));
  await click(card(page, 1), 'Mark posted');
  assert.match(card(page, 1).allText, /Your comment was not found on TT-1/);
  assert.equal(btn(card(page, 1), 'Apply now'), null);
  assert.deepEqual(jira.writes, []);
});

test('Post it for me on an approved row posts it', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve');
  await click(card(page, 1), 'Post it for me');
  await click(card(page, 1), 'Apply now');
  assert.equal(posts(jira).length, 1);
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('a lost answer, then Try again: no second post, and the row asks to pick', async () => {
  const jira = fakeJira({postAnswer: false, tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  assert.equal(posts(jira).length, 1);
  let d = page.db.store.choices[1];
  assert.equal(d.action, 'applying');
  assert.ok(d.posting_at);
  assert.match(card(page, 1).allText, /Posting the comment did not finish/);
  assert.ok(!inSection(page, 'to-post', 1), 'a post the page started waits for nobody');
  // Jira's markdown round trip changed the words enough that the 80% match misses it.
  jira.tickets['TT-1'].comments[0].body = 'Started on it.';
  await click(card(page, 1), 'Try again');
  assert.match(card(page, 1).allText, /after this row started posting/);
  assert.equal(btn(card(page, 1), 'Apply now'), null);
  await click(card(page, 1), 'Use the comment from');
  await click(card(page, 1), 'Apply now');
  assert.equal(posts(jira).length, 1, 'never posted twice');
  d = page.db.store.choices[1];
  assert.equal(d.action, 'done');
  assert.equal(d.comment_id, 'c900');
});

test('comment only, ticked, with approve and post: only the comment is written', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  const tick = card(page, 1).find(e => e.tagName === 'INPUT');
  tick.checked = true; tick.fire('change'); await settle();
  await click(card(page, 1), 'Approve and post in Jira');
  assert.doesNotMatch(card(page, 1).allText, /Move TT-1/);
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes.map(w => w.tool), ['addOrEditJiraIssueComment']);
  assert.equal(page.db.store.choices[1].comment_only, true);
});

test('comment only, ticked, already posted by hand: recorded with Comment only', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do', comments: [posted('77', WORDS)]}}});
  const page = await postPage(jira);
  const tick = card(page, 1).find(e => e.tagName === 'INPUT');
  tick.checked = true; tick.fire('change'); await settle();
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes, []);
  const d = page.db.store.choices[1];
  assert.equal(d.action, 'done');
  assert.equal(d.comment_only, true);
  assert.equal(d.comment_id, '77');
});

test('changing Comment only after the check drops the check', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  const tick = card(page, 1).find(e => e.tagName === 'INPUT');
  tick.checked = true; tick.fire('change'); await settle();
  assert.equal(btn(card(page, 1), 'Apply now'), null);
  assert.deepEqual(jira.writes, []);
});

test('an @mention comment offers no post button', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await load({jira, postOn: true, rows: {1: row(1, 'TT-1')}, drafts: {1: draft(1, {comment: '@Pat Example, which date?'})}});
  assert.equal(btn(card(page, 1), 'Approve and post'), null);
  await click(card(page, 1), 'Approve');
  assert.equal(btn(card(page, 1), 'Post it for me'), null);
  assert.match(card(page, 1).allText, /type @ to pick the person/);
});

test('without the connector the switch is disabled and nothing offers to post', async () => {
  const page = await postPage(null);
  assert.equal(page.ids['post-switch'].disabled, true);
  assert.equal(btn(card(page, 1), 'Approve and post'), null);
});

test('another tab posting the row: Apply now refuses and posts nothing', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  // Another tab claims the post after this one's check.
  page.db.store.choices[1] = {id: 1, item_updated: 'd1', action: 'applying',
    posting_at: new Date().toISOString(), posting_tab: 'other-tab'};
  await click(card(page, 1), 'Apply now');
  assert.match(card(page, 1).allText, /Another tab or device is posting this row/);
  assert.deepEqual(jira.writes, []);
});

test('a refused lease on the row: Apply now posts nothing', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira, {lease: path => path !== 'choices/1'});
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  assert.match(card(page, 1).allText, /Another tab or device is posting this row/);
  assert.deepEqual(jira.writes, []);
});

test('a fresh claim from another tab refuses, however old the first try', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  page.db.store.choices[1] = {id: 1, item_updated: 'd1', action: 'applying', posting_tab: 'other-tab',
    posting_at: new Date(Date.now() - 600000).toISOString(), claimed_at: new Date().toISOString()};
  await click(card(page, 1), 'Apply now');
  assert.match(card(page, 1).allText, /Another tab or device is posting this row/);
  assert.equal(btn(card(page, 1), 'Close as failed'), null, 'waiting is not failing');
  assert.deepEqual(jira.writes, []);
});

test('a stale claim from another tab is taken over and timed afresh', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  const old = new Date(Date.now() - 600000).toISOString();
  page.db.store.choices[1] = {id: 1, item_updated: 'd1', action: 'applying', posting_tab: 'other-tab', posting_at: old, claimed_at: old};
  await click(card(page, 1), 'Apply now');
  assert.equal(posts(jira).length, 1);
  const d = page.db.store.choices[1];
  assert.equal(d.action, 'done');
  assert.equal(d.posting_at, old, 'the first try is kept for a retry');
  assert.notEqual(d.claimed_at, old);
});

test('a comment another device already posted is used, not posted again', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  // Saved by another device after this tab's check; this tab has not seen it yet.
  page.db.store.choices[1] = {id: 1, item_updated: 'd1', action: 'applying', posting_tab: 'other-tab',
    posting_at: new Date().toISOString(), claimed_at: new Date().toISOString(), comment_id: 'c42'};
  await click(card(page, 1), 'Apply now');
  assert.deepEqual(jira.writes.map(w => w.tool), ['transitionJiraIssue']);
  assert.equal(page.db.store.choices[1].comment_id, 'c42');
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('posted, then the move failed: Try again uses the saved comment', async () => {
  const jira = fakeJira({failMoves: 1, tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  assert.equal(page.db.store.choices[1].action, 'applying');
  assert.equal(page.db.store.choices[1].comment_id, 'c900');
  // Jira's round trip changed the words enough that the 80% match would miss it.
  jira.tickets['TT-1'].comments[0].body = 'Started on it.';
  await click(card(page, 1), 'Try again');
  assert.match(card(page, 1).allText, /Record your comment on TT-1 as posted/);
  await click(card(page, 1), 'Apply now');
  assert.equal(posts(jira).length, 1, 'never posted twice');
  assert.equal(page.db.store.choices[1].action, 'done');
  assert.equal(page.db.store.choices[1].comment_id, 'c900');
});

test('a post that never reached Jira: Try again finds nothing and posts it once', async () => {
  const jira = fakeJira({postFails: 1, tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  assert.equal(page.db.store.choices[1].action, 'applying');
  assert.equal((jira.tickets['TT-1'].comments || []).length, 0);
  await click(card(page, 1), 'Try again');
  assert.match(card(page, 1).allText, /Post the comment shown on TT-1/);
  await click(card(page, 1), 'Apply now');
  assert.equal(jira.tickets['TT-1'].comments.length, 1);
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('a post already started finishes on Try again with the switch now off', async () => {
  const jira = fakeJira({postFails: 1, tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  await click(card(page, 1), 'Approve and post in Jira');
  await click(card(page, 1), 'Apply now');
  page.db.store.meta.prefs = {post_comments: false};
  page.db.emit('meta'); await settle();
  assert.equal(page.ids['post-switch'].checked, false);
  await click(card(page, 1), 'Try again');
  await click(card(page, 1), 'Apply now');
  assert.equal(jira.tickets['TT-1'].comments.length, 1);
  assert.equal(page.db.store.choices[1].action, 'done');
});

test('approve all never posts', async () => {
  const jira = fakeJira({tickets: {'TT-1': {status: 'To Do'}}});
  const page = await postPage(jira);
  page.ids['approve-all'].fire('click'); await settle();
  assert.equal(page.db.store.choices[1].action, 'approve');
  assert.deepEqual(jira.writes, []);
});

if (OPS_PATH) {
  test('rows written by jira_queue.py prepare show on the page', async () => {
    const ops = JSON.parse(fs.readFileSync(OPS_PATH, 'utf8')).db_write_calls.flat();
    const docs = {rows: {}, drafts: {}, meta: {}};
    for (const op of ops) { const [name, id] = op.path.split('/'); docs[name][id] = op.data; }
    // prepare stamps the row with the time of the run, so the comment is made just after it.
    const after = new Date(Date.parse(Object.values(docs.rows)[0].created) + 1000).toISOString();
    const jira = fakeJira({tickets: {'PROJ-1': {status: 'To Do', comments: [posted('7', 'Work started in repo on branch proj1-x.', after)]}}});
    const page = await load({jira, rows: docs.rows, drafts: docs.drafts, meta: docs.meta});
    const id = Object.keys(docs.rows)[0];
    assert.match(card(page, id).allText, /Work started in repo on branch proj1-x/);
    await click(card(page, id), 'Approve');
    await click(card(page, id), 'Mark posted');
    assert.match(card(page, id).allText, /Move PROJ-1 in Jira from To Do to In Progress/);
    await click(card(page, id), 'Apply now');
    assert.equal(page.db.store.choices[id].action, 'done');
  });
}

let failed = 0;
for (const [name, fn] of tests) {
  try { await fn(); console.log('ok  ', name); } catch (err) { failed++; console.log('FAIL', name, '\n', err && err.stack || err); }
}
if (failed) { console.log(`${failed} page check(s) failed`); process.exit(1); }
console.log(`${tests.length} page checks passed`);
