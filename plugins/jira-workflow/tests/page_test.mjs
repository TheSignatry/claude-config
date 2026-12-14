// Drives the queue page script with a minimal DOM stand-in, a fake artifact db, and a fake
// Atlassian connector that answers reads from canned tickets and records every write.
// tests/test_page.py runs it; by hand, from the repo root:
//   node plugins/jira-workflow/tests/page_test.mjs
// All data here is synthetic.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const SCRIPT_PATH = process.argv[2] || new URL('../skills/jira-ticket-flow/assets/queue_page.js', import.meta.url);
const script = fs.readFileSync(SCRIPT_PATH, 'utf8');

class El {
  constructor(tag = 'div', attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.hidden = false;
    this.textContent = '';
    this.dataset = {};
    this.className = '';
    this.disabled = false;
    this._sel = new Map();
    this._listeners = {};
    const classes = new Set();
    this.classList = {
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
      contains: c => classes.has(c),
      add: c => classes.add(c),
    };
    Object.assign(this, attrs);
  }
  appendChild(c) { return this.insertBefore(c, null); }
  insertBefore(c, ref) {
    if (c.parentElement) c.remove();
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    c.parentElement = this;
    return c;
  }
  replaceChildren(...kids) {
    this.children = [];
    kids.forEach(k => this.appendChild(k));
  }
  get firstChild() { return this.children[0] || null; }
  remove() {
    if (!this.parentElement) return;
    const p = this.parentElement;
    p.children.splice(p.children.indexOf(this), 1);
    this.parentElement = null;
  }
  // Card parts are looked up by selector; each selector gets one stable stand-in child.
  querySelector(sel) {
    if (!this._sel.has(sel)) this._sel.set(sel, new El('div'));
    return this._sel.get(sel);
  }
  querySelectorAll() { return []; }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  click() { (this._listeners.click || []).forEach(fn => fn({})); }
}

const ME = 'acc-me';

// A fake connector. tickets: key -> {status, category, assignee, labels, description, comments};
// search: nodes for searchJiraIssuesUsingJql. Every write is recorded in writes.
function fakeJira({tickets = {}, search = [], servers = ['Atlassian MCP']} = {}) {
  const writes = [];
  const reads = {
    atlassianUserInfo: () => ({accountId: ME}),
    getJiraIssue: ({issueIdOrKey}) => {
      const t = tickets[issueIdOrKey];
      return {fields: {status: {name: t.status, statusCategory: {key: t.category || 'indeterminate'}},
                       assignee: t.assignee ? {accountId: t.assignee} : null,
                       labels: t.labels || [], description: t.description ?? '', issuelinks: t.links || []}};
    },
    listJiraIssueComments: ({issueIdOrKey}) => ({comments: tickets[issueIdOrKey].comments || [], isLast: true}),
    searchJiraIssuesUsingJql: () => ({issues: {nodes: search}}),
  };
  return {
    writes,
    listTools: async () => {
      if (servers === null) throw {code: 'server_not_connected'};
      return {servers: servers.map(server => ({server}))};
    },
    callTool: async (server, tool, input) => {
      if (reads[tool]) return {payload: reads[tool](input)};
      writes.push({tool, input});
      if (tool === 'createJiraIssue') return {payload: {key: 'PROJ-500'}};
      return {payload: {}};
    },
  };
}

function setup({items, closedBase = 0, records = {}, renderId = 'r1', meta = null, fromCache = false, auto = {}, jira = null}) {
  const ids = {};
  for (const id of ['to-post', 'review', 'dbnote', 'approve-all', 'n-post', 'n-pending', 'post-empty', 'review-empty', 'n-closed', 'log', 'log-empty', 'page-data']) ids[id] = new El();
  ids['n-closed'].dataset.base = String(closedBase);
  ids['log'].appendChild(ids['log-empty']);
  ids['page-data'].textContent = JSON.stringify({render_id: renderId, site: 's', base: 'https://x/browse/', server: 'Atlassian MCP', auto, claimed_comments: []});
  const cards = items.map(it => {
    const c = new El('article');
    Object.assign(c.dataset, {id: String(it.id), updated: 'u' + it.id, state: it.state, comment: it.comment ? '1' : '', ticket: it.ticket, change: it.change});
    ids[it.state === 'pending' ? 'review' : 'to-post'].appendChild(c);
    return c;
  });
  let snapshot = null;
  const store = {...records};
  const metaDoc = {value: meta};
  const emit = () => snapshot({docs: Object.entries(store).map(([id, v]) => ({id, data: () => v}))});
  const db = {
    collection: () => ({onSnapshot: cb => { snapshot = cb; emit(); }}),
    doc: path => path === 'meta/render' ? {
      set: async v => { metaDoc.value = v; },
      get: async () => ({exists: metaDoc.value !== null, data: () => metaDoc.value, metadata: {fromCache}}),
    } : {
      set: async v => { store[path.split('/')[1]] = v; emit(); },
      delete: async () => { delete store[path.split('/')[1]]; emit(); },
      get: async () => ({data: () => null}),
    },
  };
  globalThis.document = {
    getElementById: id => ids[id] || null,
    querySelectorAll: () => cards,
    createElement: tag => new El(tag),
  };
  globalThis.window = {claude: {use: async name => (name === 'db' ? db : name === 'mcp' ? jira : null)}};
  globalThis.claude = globalThis.window.claude;
  globalThis.setTimeout = () => 0;
  globalThis.clearTimeout = () => {};
  return {ids, cards, store, emit, db, metaDoc, jira};
}

async function settle() { for (let i = 0; i < 30; i++) await new Promise(r => setImmediate(r)); }

async function run(state) {
  new Function(script)();
  await settle();
  return state;
}

// Clicks a card's button by its data-act, as the page's click handler sees it.
async function act(card, name) {
  const target = {closest: () => ({dataset: {act: name}})};
  (card._listeners.click || []).forEach(fn => fn({target}));
  await settle();
}

const confirmLines = card => card.querySelector('.confirm ul').children.map(li => li.textContent);
const errorText = card => card.querySelector('.err').textContent;

const items = [
  {id: 1, state: 'pending', ticket: 'PROJ-1', change: 'To Do -> In Progress', comment: false},
  {id: 2, state: 'pending', ticket: 'PROJ-2', change: 'comment', comment: true},
  {id: 3, state: 'approved', ticket: 'PROJ-3', change: 'comment', comment: true},
];
const logRows = ids => ids.log.children.filter(r => r !== ids['log-empty']);
let passed = 0;
const check = (name, fn) => { fn(); passed++; console.log('ok', name); };

// 1. A done record moves its card to the log; counts and empty states follow.
{
  const t = await run(setup({items, closedBase: 4, records: {
    1: {id: 1, action: 'done', item_updated: 'u1', at: '2026-12-11T18:00:00Z', result: 'https://x/browse/PROJ-1', comment_id: '900'},
  }}));
  check('done moves card to log', () => {
    assert.equal(t.cards[0].hidden, true);
    const rows = logRows(t.ids);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].children[0].textContent, '1');
    assert.equal(rows[0].children[3].textContent, 'posted');
    assert.equal(rows[0].children[1].children[0].href, 'https://x/browse/PROJ-1');
  });
  check('counts follow the move', () => {
    assert.equal(t.ids['n-pending'].textContent, 1);
    assert.equal(t.ids['n-post'].textContent, 1);
    assert.equal(t.ids['n-closed'].textContent, 5);
    assert.equal(t.ids['log-empty'].hidden, true);
  });
  check('banner does not count the finished row', () => {
    assert.match(t.ids.dbnote.textContent, /^Rows you finish here move to the log at once/);
  });
  // 2. Claude claims the record: the card stays in the log.
  delete t.store[1];
  t.emit();
  check('claimed record keeps the card in the log', () => {
    assert.equal(t.cards[0].hidden, true);
    assert.equal(logRows(t.ids).length, 1);
  });
}

// 3. A reject moves the card with Undo; Undo brings it back.
{
  const t = await run(setup({items, records: {2: {id: 2, action: 'reject', item_updated: 'u2', at: '2026-12-11T18:00:00Z'}}}));
  check('reject moves card to log with Undo', () => {
    assert.equal(t.cards[1].hidden, true);
    const row = logRows(t.ids)[0];
    assert.equal(row.children[3].textContent, 'rejected');
    assert.equal(row.children[5].children[0].textContent, 'Undo');
  });
  logRows(t.ids)[0].children[5].children[0].click();
  await new Promise(r => setImmediate(r));
  check('Undo brings the card back', () => {
    assert.equal(t.cards[1].hidden, false);
    assert.equal(logRows(t.ids).length, 0);
    assert.equal(t.ids['log-empty'].hidden, false);
    assert.equal(t.ids['n-pending'].textContent, 2);
  });
}

// 4. A stale done stays on its card; a record with no card is ignored.
{
  const t = await run(setup({items, records: {
    1: {id: 1, action: 'done', item_updated: 'old', at: '2026-12-11T18:00:00Z', result: 'https://x/1'},
    99: {id: 99, action: 'done', item_updated: 'u99', at: '2026-12-11T18:00:00Z', result: 'https://x/99'},
  }}));
  check('stale done stays on its card', () => {
    assert.equal(t.cards[0].hidden, false);
    assert.equal(logRows(t.ids).length, 0);
    assert.match(t.cards[0].querySelector('.decided').querySelector('span').textContent, /changed after you decided/);
  });
  check('record with no card ignored', () => {
    assert.equal(t.ids['n-closed'].textContent, 0);
  });
  check('banner counts the stale row for Claude', () => {
    assert.match(t.ids.dbnote.textContent, /^1 decision here waits for Claude/);
  });
}

// 5. An approved comment waiting to be posted is not counted as waiting for Claude.
{
  const t = await run(setup({items, records: {2: {id: 2, action: 'approve', item_updated: 'u2', at: 'x'}}}));
  check('approved comment waits for the user, not Claude', () => {
    assert.match(t.ids.dbnote.textContent, /^Rows you finish here/);
    assert.equal(t.ids['n-post'].textContent, 2);
  });
}

// 6. The page claims meta/render when it is the newest render, and only then.
{
  const mine = '20261211T193000000000-aaaa1111';
  const claims = [
    ['claims an empty slot', null, mine],
    ['claims over an older timed render', {id: '20261211T180000000000-bbbb2222'}, mine],
    ['claims over an old untimed id', {id: 'f3a9c0d1e2b4a5c6'}, mine],
    ['leaves a newer render alone', {id: '20261211T200000000000-cccc3333'}, '20261211T200000000000-cccc3333'],
  ];
  for (const [name, meta, want] of claims) {
    const t = await run(setup({items, renderId: mine, meta}));
    await new Promise(r => setImmediate(r));
    check(name, () => assert.equal(t.metaDoc.value && t.metaDoc.value.id, want));
  }
  const cached = await run(setup({items, renderId: mine, meta: {id: '20261211T180000000000-bbbb2222'}, fromCache: true}));
  await new Promise(r => setImmediate(r));
  check('never claims from a cached read', () => assert.equal(cached.metaDoc.value.id, '20261211T180000000000-bbbb2222'));
}

// 7. Jira writes from the page. Specs are shaped as jira_queue.auto_spec returns them.
const FLOW = ['To Do', 'In Progress', 'Review', 'Done'];
const CREATED = '2026-12-11T10:00:00-05:00';
const spec = over => ({key: 'PROJ-1', flow: FLOW, status_from: 'To Do', status_to: 'In Progress', comment: '',
                       fields: null, new_ticket: null, created: CREATED, ...over});
const one = [{id: 1, state: 'pending', ticket: 'PROJ-1', change: 'x', comment: false}];

async function page({auto, tickets, search, meta = null, renderId = '20261211T193000000000-aaaa1111', cardItems = one, records = {}}) {
  return run(setup({items: cardItems, auto: {1: auto}, jira: fakeJira({tickets, search}), meta, renderId, records}));
}

{
  const t = await page({auto: spec(), tickets: {'PROJ-1': {status: 'To Do'}}});
  await act(t.cards[0], 'prepare');
  check('a forward move on your own ticket is offered', () => {
    assert.deepEqual(confirmLines(t.cards[0]), ['Move PROJ-1 in Jira from To Do to In Progress, under your account.']);
    assert.equal(t.jira.writes.length, 0);
  });
  await act(t.cards[0], 'apply-now');
  check('Apply now makes the move and records done', () => {
    assert.deepEqual(t.jira.writes.map(w => w.tool), ['transitionJiraIssue']);
    assert.equal(t.jira.writes[0].input.targetStatus.name, 'In Progress');
    assert.equal(t.store[1].action, 'done');
  });
}

{
  const t = await page({auto: spec(), tickets: {'PROJ-1': {status: 'Review'}}});
  await act(t.cards[0], 'prepare');
  check('a backward move is refused', () => {
    assert.match(errorText(t.cards[0]), /Review to In Progress isn't a forward move/);
    assert.deepEqual(confirmLines(t.cards[0]), []);
    assert.equal(t.jira.writes.length, 0);
  });
}

{
  const t = await page({auto: spec(), tickets: {'PROJ-1': {status: 'To Do', assignee: 'acc-other'}}});
  await act(t.cards[0], 'prepare');
  check("someone else's ticket doesn't move", () => {
    assert.match(errorText(t.cards[0]), /assigned to someone else/);
    assert.equal(t.jira.writes.length, 0);
  });
}

{
  const fields = {set: {description: 'New text for the ticket'}, base: {description: 'Old text'}};
  const t = await page({auto: spec({status_to: null, fields}), tickets: {'PROJ-1': {status: 'To Do', description: 'Someone changed this'}}});
  await act(t.cards[0], 'prepare');
  check('a field changed in Jira since the draft is left for Claude', () => {
    assert.match(errorText(t.cards[0]), /description changed in Jira since the draft/);
    assert.equal(t.jira.writes.length, 0);
  });
}

{
  const fields = {set: {labels: ['api']}, base: {}};
  const t = await page({auto: spec({status_to: null, fields}), tickets: {'PROJ-1': {status: 'To Do', labels: ['web']}}});
  await act(t.cards[0], 'prepare');
  await act(t.cards[0], 'apply-now');
  check('labels are added to the current ones, never replaced', () => {
    assert.equal(t.jira.writes.length, 1);
    assert.equal(t.jira.writes[0].tool, 'editJiraIssue');
    assert.deepEqual(t.jira.writes[0].input.fields, [{id: 'labels', value: ['web', 'api']}]);
  });
}

{
  const posted = [{id: 3, state: 'approved', ticket: 'PROJ-1', change: 'comment', comment: true}];
  const auto = spec({comment: 'Work started in example-api on branch proj1-totals.'});
  const t = await run(setup({items: posted, auto: {3: auto}, jira: fakeJira({tickets: {'PROJ-1': {status: 'To Do', comments: [
    {id: '77', created: '2026-12-11T12:00:00.000-0500', author: {accountId: 'acc-other'}, body: 'Work started in example-api on branch proj1-totals.'},
  ]}}}), renderId: '20261211T193000000000-aaaa1111'}));
  await act(t.cards[0], 'prepare');
  check("a comment that isn't yours isn't taken as posted", () => {
    assert.match(errorText(t.cards[0]), /Your comment was not found on PROJ-1/);
    assert.equal(t.jira.writes.length, 0);
  });
}

{
  const posted = [{id: 3, state: 'approved', ticket: 'PROJ-1', change: 'comment', comment: true}];
  const auto = spec({comment: 'Work started in example-api on branch proj1-totals.'});
  const t = await run(setup({items: posted, auto: {3: auto}, jira: fakeJira({tickets: {'PROJ-1': {status: 'To Do', comments: [
    {id: '77', created: '2026-12-11T12:00:00.000-0500', author: {accountId: ME}, body: 'Work started in example-api on branch proj1-totals.'},
  ]}}}), renderId: '20261211T193000000000-aaaa1111'}));
  await act(t.cards[0], 'prepare');
  await act(t.cards[0], 'apply-now');
  check('your posted comment is found and the move is made', () => {
    assert.equal(errorText(t.cards[0]), '');
    assert.deepEqual(t.jira.writes.map(w => w.tool), ['transitionJiraIssue']);
    assert.equal(t.store[3].action, 'done');
    assert.equal(t.store[3].comment_id, '77');
    assert.match(t.store[3].result, /PROJ-1\?focusedCommentId=77$/);
  });
}

{
  const ticket = {project: 'PROJ', type: 'Task', summary: 'Retry uploads', description: 'd'};
  const t = await page({auto: spec({key: 'NEW-1', status_to: null, status_from: null, new_ticket: ticket}),
                        tickets: {}, search: [{key: 'PROJ-7', fields: {summary: 'Retry uploads'}}]});
  await act(t.cards[0], 'prepare');
  await act(t.cards[0], 'apply-now');
  check('a ticket an earlier try made is used, not made again', () => {
    assert.equal(t.jira.writes.length, 0);
    assert.equal(t.store[1].action, 'done');
    assert.equal(t.store[1].created_key, 'PROJ-7');
  });
}

{
  const ticket = {project: 'PROJ', type: 'Task', summary: 'Retry uploads', description: 'd'};
  const search = [];
  const t = await page({auto: spec({key: 'NEW-1', status_to: null, status_from: null, new_ticket: ticket}), tickets: {}, search});
  await act(t.cards[0], 'prepare');
  check('with no earlier ticket, Prepare offers to create one', () => {
    assert.match(confirmLines(t.cards[0])[0], /^Create a PROJ Task, "Retry uploads"/);
  });
  search.push({key: 'PROJ-7', fields: {summary: 'Retry uploads'}});  // made elsewhere between Prepare and Apply now
  await act(t.cards[0], 'apply-now');
  check('a ticket made after Prepare is found at Apply now, not made again', () => {
    assert.equal(t.jira.writes.length, 0);
    assert.equal(t.store[1].action, 'done');
    assert.equal(t.store[1].created_key, 'PROJ-7');
    assert.ok(t.store[1].notes.includes('used PROJ-7, created earlier'));
  });
}

{
  const ticket = {project: 'PROJ', type: 'Task', summary: 'Retry uploads', description: 'd'};
  const records = {1: {id: 1, action: 'applying', item_updated: 'u1', at: '2026-12-11T18:00:00Z', created_key: 'PROJ-7'}};
  const t = await page({auto: spec({key: 'NEW-1', status_to: null, status_from: null, new_ticket: ticket}),
                        tickets: {}, search: [], records});
  check('a stopped try with a saved ticket key offers Try again', () => {
    assert.equal(t.cards[0].querySelector('.decided').querySelector('[data-act=retry]').hidden, false);
  });
  await act(t.cards[0], 'retry');
  check('Try again uses the saved ticket key', () => {
    assert.match(confirmLines(t.cards[0])[0], /^Use PROJ-7, which you already created/);
  });
  await act(t.cards[0], 'apply-now');
  check('and Apply now makes no second ticket', () => {
    assert.equal(t.jira.writes.length, 0);
    assert.equal(t.store[1].action, 'done');
    assert.equal(t.store[1].created_key, 'PROJ-7');
  });
}

{
  const tickets = {'PROJ-1': {status: 'To Do'}};
  const t = await page({auto: spec({status_to: 'Review'}), tickets});
  await act(t.cards[0], 'prepare');
  tickets['PROJ-1'].status = 'In Progress';  // someone moved it between Prepare and Apply now
  await act(t.cards[0], 'apply-now');
  check('a status changed after Prepare stops Apply now', () => {
    assert.match(errorText(t.cards[0]), /PROJ-1 is now In Progress, not To Do/);
    assert.equal(t.jira.writes.length, 0);
    assert.equal(t.store[1], undefined);
  });
}

{
  const ticket = {project: 'PROJ', type: 'Task', summary: 'Retry uploads', description: 'd'};
  const t = await page({auto: spec({key: 'NEW-1', status_to: null, status_from: null, new_ticket: ticket}),
                        tickets: {}, search: [{key: 'PROJ-7', fields: {summary: 'Retry uploads'}}, {key: 'PROJ-8', fields: {summary: 'Retry uploads'}}]});
  await act(t.cards[0], 'prepare');
  check('two of your tickets with the same summary stop the row', () => {
    assert.match(errorText(t.cards[0]), /More than one PROJ ticket you made has this summary \(PROJ-7, PROJ-8\)/);
    assert.equal(t.jira.writes.length, 0);
  });
}

{
  const ticket = {project: 'PROJ', type: 'Task', summary: 'Retry uploads', description: 'd', labels: ['web']};
  const t = await page({auto: spec({key: 'NEW-1', status_to: null, status_from: null, new_ticket: ticket}), tickets: {}, search: []});
  await act(t.cards[0], 'prepare');
  await act(t.cards[0], 'apply-now');
  check('a new ticket is created, and nothing else is written', () => {
    assert.deepEqual(t.jira.writes.map(w => w.tool), ['createJiraIssue']);
    assert.deepEqual(t.jira.writes[0].input.labels, ['web']);
    assert.equal(t.store[1].action, 'done');
    assert.equal(t.store[1].created_key, 'PROJ-500');
  });
}

{
  const t = await page({auto: spec(), tickets: {'PROJ-1': {status: 'To Do'}}, meta: {id: '20261212T000000000000-cccc3333'}});
  await act(t.cards[0], 'prepare');
  check('a newer render stops the page before it reads Jira', () => {
    assert.match(errorText(t.cards[0]), /older than the latest version/);
    assert.equal(t.jira.writes.length, 0);
  });
}

{
  const t = await page({auto: spec(), tickets: {'PROJ-1': {status: 'To Do'}}});
  await act(t.cards[0], 'prepare');
  t.metaDoc.value = {id: '20261212T000000000000-cccc3333'};  // Claude published a newer page meanwhile
  await act(t.cards[0], 'apply-now');
  check('a render published after Prepare stops Apply now', () => {
    assert.match(errorText(t.cards[0]), /older than the latest version/);
    assert.equal(t.jira.writes.length, 0);
    assert.equal(t.store[1], undefined);
  });
}

for (const [name, servers, words] of [
  ['a connector under another name is named on the page', ['Jira (Work)'], /no connector named "Atlassian MCP" was found/],
  ['a connector that fails is named on the page', null, /the connector "Atlassian MCP" did not answer/],
]) {
  const t = await run(setup({items: one, auto: {1: spec()}, jira: fakeJira({servers})}));
  check(name, () => {
    assert.match(t.ids.dbnote.textContent, words);
    assert.match(t.ids.dbnote.textContent, /Apply in Jira is off/);
  });
}

{
  const t = await page({auto: spec(), tickets: {'PROJ-1': {status: 'To Do'}}});
  check('a found connector says nothing about being off', () => assert.doesNotMatch(t.ids.dbnote.textContent, /is off/));
}

{
  const t = await run(setup({items: one, auto: {1: spec()}, jira: null}));
  check('a page without connector access says so', () => {
    assert.match(t.ids.dbnote.textContent, /Apply in Jira is off: this page may not have access to your connectors\. Approve here/);
    assert.match(t.ids.dbnote.textContent, /check the page's declaration/);
  });
}

{
  const t = await run(setup({items: one, auto: {}, jira: null}));
  check('a page with nothing to apply says nothing about access', () => assert.doesNotMatch(t.ids.dbnote.textContent, /is off/));
}

console.log(`${passed} page checks passed`);
