// Drives the queue page script with a minimal DOM stand-in and a fake artifact db.
// Run from the repo root:
//   python3 -c "import sys; sys.path.insert(0, 'plugins/jira-workflow/skills/jira-ticket-flow/scripts'); import jira_queue as q; open('/tmp/page_script.js', 'w').write(q.PAGE_SCRIPT)"
//   node plugins/jira-workflow/tests/page_test.mjs /tmp/page_script.js
// All data here is synthetic.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const script = fs.readFileSync(process.argv[2], 'utf8');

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

function setup({items, closedBase = 0, records = {}, renderId = 'r1', meta = null, fromCache = false}) {
  const ids = {};
  for (const id of ['to-post', 'review', 'dbnote', 'approve-all', 'n-post', 'n-pending', 'post-empty', 'review-empty', 'n-closed', 'log', 'log-empty', 'page-data']) ids[id] = new El();
  ids['n-closed'].dataset.base = String(closedBase);
  ids['log'].appendChild(ids['log-empty']);
  ids['page-data'].textContent = JSON.stringify({render_id: renderId, site: 's', base: 'https://x/browse/', server: 'Atlassian MCP', auto: {}, claimed_comments: []});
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
  globalThis.window = {claude: {use: async name => (name === 'db' ? db : null)}};
  globalThis.claude = globalThis.window.claude;
  globalThis.setTimeout = () => 0;
  globalThis.clearTimeout = () => {};
  return {ids, cards, store, emit, db, metaDoc};
}

async function run(state) {
  new Function(script)();
  await new Promise(r => setImmediate(r));
  return state;
}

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

console.log(`${passed} page checks passed`);
