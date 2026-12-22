#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { fetchAllPages } from '../../frontend/admin/api.js';
import { state as apiState } from '../../frontend/admin/state.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const adminDir = path.resolve(here, '../../frontend/admin');
const frontendDir = path.resolve(here, '../../frontend');
const inviteSource = fs.readFileSync(path.join(adminDir, 'invite.js'), 'utf8');
const membersSource = fs.readFileSync(path.join(adminDir, 'members.js'), 'utf8');
const appSource = fs.readFileSync(path.join(frontendDir, 'app.js'), 'utf8');
const indexSource = fs.readFileSync(path.join(frontendDir, 'index.html'), 'utf8');
const importSource = fs.readFileSync(path.join(adminDir, 'import.js'), 'utf8');
const adminIndexSource = fs.readFileSync(path.join(adminDir, 'index.html'), 'utf8');
const adminAppSource = fs.readFileSync(path.join(adminDir, 'admin-app.js'), 'utf8');
const eventSource = fs.readFileSync(path.join(adminDir, 'event.js'), 'utf8');
const inviteViewSource = fs.readFileSync(path.join(adminDir, 'invite_view.js'), 'utf8');

const AREA_TO_STATE = {
  '502': 'Kentucky',
  '615': 'Tennessee',
  '859': 'Kentucky',
};

function extractFunction(source, name) {
  const re = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\([^)]*\\)\\s*\\{`);
  const match = re.exec(source);
  assert.ok(match, `${name} not found`);
  const start = match.index;
  const braceStart = start + match[0].lastIndexOf('{');
  let depth = 0;
  for (let i = braceStart; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    else if (source[i] === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unterminated function ${name}`);
}

function loadFunction(source, name, extraContext = {}) {
  const context = { AREA_TO_STATE, ...extraContext };
  vm.createContext(context);
  vm.runInContext(`${extractFunction(source, name)}; this.__fn = ${name};`, context);
  return context.__fn;
}

const marketFromMember = loadFunction(inviteSource, 'marketFromMember');
const getMarket = loadFunction(membersSource, 'getMarket');

test('Invite UI uses explicit member market even when phone area code belongs elsewhere', () => {
  assert.equal(
    marketFromMember({ phone: '+16155551212', market: 'Louisville' }),
    'Louisville',
  );
});

test('Louisville and Lexington remain distinct explicit markets', () => {
  assert.equal(marketFromMember({ phone: '+15025550001', market: 'Louisville' }), 'Louisville');
  assert.equal(marketFromMember({ phone: '+15025550002', market: 'Lexington' }), 'Lexington');
});

test('runPreview sends the operator filters and preserves the backend preview lock', async () => {
  const elements = {
    'inv-event-id': { value: 'rooftop-sept2026' },
    'inv-capacity': { value: '100' },
    'inv-female-pct': { value: '60' },
    'inv-wave-size': { value: '25' },
    'invite-include-existing': { checked: false },
    'invite-search': { value: 'Jordan' },
    'invite-market-filter': { value: 'Louisville' },
    'invite-tier-filter': { value: '1' },
    'invite-gender-filter': { value: 'F' },
    'invite-status-filter': { value: '' },
    'inv-wave-number': { value: '' },
  };
  let request;
  const state = { preview: {} };
  const runPreview = loadFunction(inviteSource, 'runPreview', {
    selectedWave: 0, previewRequest: 0, document: { querySelectorAll: () => [] },
    $: (id) => elements[id] || null,
    apiJson: async (route, options) => {
      request = { route, options };
      return {
        ok: true,
        previewSessionId: 'lock-123',
        summary: { waveNumber: 2, waveSize: 25, previewSessionId: 'lock-123' },
        members: [],
      };
    },
    ROUTES: { ADMIN_INVITE_PREVIEW: '/admin/invite/preview' },
    state,
    showToast: () => {},
    clearPreviewUi: () => {},
    renderPreview: () => {},
    getSendEligibleRows: () => [],
    syncPreviewCheckboxes: () => {},
    updatePreviewCount: () => {},
    setSendButtonReady: () => {},
  });

  await runPreview();

  assert.equal(request.route, '/admin/invite/preview');
  assert.deepEqual(JSON.parse(JSON.stringify(request.options.body.audienceFilters)), {
    query: 'Jordan', market: 'Louisville', tier: '1', gender: 'F', inviteStatus: '',
  });
  assert.equal(state.preview.lastPreview.previewSessionId, 'lock-123');
  assert.equal(state.preview.lastPreview.lockedWave, true);
  assert.equal(state.preview.lastPreview.waveNumber, 2);
});

test('executeInviteSend sends the exact preview session and selected phone subset', async () => {
  let request;
  const state = { preview: { removedPhones: new Set(['+15025550003']) } };
  const button = {
    disabled: false,
    textContent: '',
    classList: { remove: () => {} },
  };
  const executeInviteSend = loadFunction(inviteSource, 'executeInviteSend', {
    apiJson: async (route, options) => {
      request = { route, options };
      return { ok: true, jobId: 'job-1' };
    },
    ROUTES: { ADMIN_INVITE_SEND: '/admin/invite/send' },
    state,
    showToast: () => {},
    openJobStatusModal: () => {},
    currentEventLabel: () => 'RSVP Society',
    updatePreviewCount: () => {},
  });
  const preview = {
    eventId: 'rooftop-sept2026',
    capacity: 100,
    waveNumber: 2,
    lockedWave: true,
    previewSessionId: 'lock-123',
    audienceFilters: { market: 'Louisville' },
  };

  await executeInviteSend({ preview, phones: ['+15025550002'], sendButton: button });

  assert.equal(request.route, '/admin/invite/send');
  assert.equal(request.options.body.previewSessionId, 'lock-123');
  assert.deepEqual(Array.from(request.options.body.phones), ['+15025550002']);
  assert.deepEqual(Array.from(request.options.body.removedPhones), ['+15025550003']);
  assert.equal(request.options.body.confirmSend, true);
});

test('invite job status shows the scheduled next wave', async () => {
  const summaries = [];
  let modal;
  const makeNode = (tag, props = {}) => ({
    tag,
    ...props,
    children: [],
    addEventListener() {},
    appendChild(child) { this.children.push(child); },
  });
  const openStatus = loadFunction(inviteViewSource, 'openJobStatusModal', {
    apiJson: async () => ({
      status: 'COMPLETE', smsSent: 20, invitesWritten: 20, failed: 0,
      autoWaveStatus: 'SCHEDULED', autoWaveNumber: 2, autoWaveAt: 48,
    }),
    ROUTES: { ADMIN_INVITE_STATUS: '/admin/invite/status' },
    createNode: makeNode,
    appendChildren: (parent, ...children) => parent.children.push(...children),
    buildSummaryCard: (rows) => { summaries.push(rows); return { rows }; },
    clearNode: (node) => { node.children = []; },
    openModal: (value) => { modal = value; },
    closeModal: () => {},
    currentEventLabel: () => 'RSVP Society',
    window: { setTimeout() { throw new Error('completed job should not poll again'); } },
  });

  openStatus('job-1', { mode: 'Invite Wave', count: 20 });
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.ok(modal);
  assert.ok(summaries.at(-1).some(([label, value]) => label === 'Next Wave' && value === 'Wave 2 in 48 hours'));
});


test('currentPreviewSendTarget sends only checked rows when any are selected', () => {
  const selected = [{ dataset: { phone: '+15025550001' } }];
  const eligible = [
    { dataset: { phone: '+15025550001' } },
    { dataset: { phone: '+15025550002' } },
  ];
  const fn = loadFunction(inviteSource, 'currentPreviewSendTarget', {
    getSelectedPreviewRows: () => selected,
    getVisiblePreviewRows: () => eligible,
    getMatchingPreviewRows: () => eligible,
    sortPreviewRows: (rows) => rows,
    getSendEligibleRows: () => eligible,
  });
  const target = fn();
  assert.equal(target.mode, 'selected');
  assert.deepEqual(Array.from(target.phones), ['+15025550001']);
});

test('currentPreviewSendTarget sends nobody when every checkbox is cleared', () => {
  const eligible = [
    { dataset: { phone: '+15025550001' } },
    { dataset: { phone: '+15025550002' } },
  ];
  const fn = loadFunction(inviteSource, 'currentPreviewSendTarget', {
    getSelectedPreviewRows: () => [],
    getVisiblePreviewRows: () => eligible,
    getMatchingPreviewRows: () => eligible,
    sortPreviewRows: (rows) => rows,
    getSendEligibleRows: () => eligible,
  });
  const target = fn();
  assert.equal(target.mode, 'selected');
  assert.deepEqual(Array.from(target.phones), []);
});

test('Invite UI does not infer residence/market from phone area code', () => {
  assert.equal(marketFromMember({ phone: '+16155551212' }), '');
});

test('Members UI does not display area-code-derived state as member market', () => {
  assert.equal(getMarket({ phone: '+16155551212' }), '—');
});

test('Members UI displays stored city/state location', () => {
  assert.equal(getMarket({ phone: '+16155551212', city: 'Louisville', state: 'KY' }), 'Louisville, KY');
});

test('public signup form requires ZIP and submits zipCode', () => {
  assert.match(indexSource, /autocomplete=["']postal-code["']/i);
  assert.match(indexSource, /id=["']zipInput["']/i);
  assert.match(appSource, /const\s+zipCode\s*=/);
  assert.match(appSource, /zipCode,/);
});


test('CSV first-name detection never steals a Last Name column', () => {
  const getColumnIndex = loadFunction(importSource, 'getColumnIndex');
  const headers = ['phone', 'last name', 'email'];
  const firstNameIndex = getColumnIndex(headers, ['first name', 'name', 'full name', 'attendee']);
  const lastNameIndex = getColumnIndex(headers, ['last name', 'lastname', 'surname']);
  assert.equal(firstNameIndex, -1);
  assert.equal(lastNameIndex, 1);
});

test('CSV header detection still accepts descriptive phone/name headers', () => {
  const getColumnIndex = loadFunction(importSource, 'getColumnIndex');
  const headers = ['primary phone number', 'guest full name', 'surname'];
  assert.equal(getColumnIndex(headers, ['phone', 'mobile', 'cell', 'number', 'tel']), 0);
  assert.equal(getColumnIndex(headers, ['first name', 'name', 'full name', 'attendee']), 1);
});

test('CSV import sends explicit consent confirmation instead of silently opting in', async () => {
  assert.match(adminIndexSource, /id=["']import-sms-consent["']/);
  assert.doesNotMatch(importSource, /smsOptIn:\s*true/);
  const state = { importRows: [{ phone: '+15025551212', name: 'Jordan', zipCode: '40205' }], importSkipped: 0 };
  const elements = {
    'import-confirm-btn': { textContent: 'Import', disabled: false },
    'import-sms-consent': { checked: false },
  };
  let request;
  const fn = loadFunction(importSource, 'confirmImport', {
    state,
    $: (id) => elements[id] || null,
    effectiveImportSource: () => 'csv',
    importConsentConfirmed: () => elements['import-sms-consent'].checked,
    apiJson: async (route, options) => { request = { route, options }; return { imported: 1, skipped: 0 }; },
    ROUTES: { ADMIN_MEMBER_IMPORT: '/admin/members/import' },
    showToast: () => {},
    closeImport: () => {},
    loadMembers: async () => {},
    loadStats: async () => {},
  });
  await fn();
  assert.equal(request.options.body.consentConfirmed, false);
  assert.equal(request.options.body.source, 'csv');
  assert.equal(request.options.body.members[0].smsOptIn, undefined);
});

test('CSV preview accepts members without ZIP location', () => {
  const state = {};
  let previewRendered = false;
  let confirmEnabled;
  class FakeFileReader {
    readAsText() {
      this.onload({ target: { result: 'phone,name\n5025551212,Jordan' } });
    }
  }
  const parseCSV = loadFunction(importSource, 'parseCSV', {
    FileReader: FakeFileReader,
    parseCsvText: () => [['phone', 'name'], ['5025551212', 'Jordan']],
    getColumnIndex: (headers, choices) => headers.findIndex((header) => choices.includes(header)),
    state,
    renderImportPreview: () => { previewRendered = true; },
    setImportConfirmEnabled: (enabled) => { confirmEnabled = enabled; },
  });
  parseCSV({});
  assert.equal(state.importRows.length, 1);
  assert.equal(state.importLocationSkipped, 0);
  assert.equal(previewRendered, true);
  assert.equal(confirmEnabled, true);
});


test('Replacing a valid CSV with an empty file clears the previous import', () => {
  const state = { importRows: [{ phone: '5025551212', zipCode: '40205' }] };
  let enabled = true;
  class FakeReader {
    readAsText() { this.onload({ target: { result: '' } }); }
  }
  loadFunction(importSource, 'parseCSV', {
    FileReader: FakeReader, state, parseCsvText: () => [],
    renderImportPreview: () => {},
    setImportConfirmEnabled: (value) => { enabled = value; },
  })({});
  assert.equal(state.importRows.length, 0);
  assert.equal(enabled, false);
});

test('One-off invite composer is removed', () => { assert.doesNotMatch(adminIndexSource, /id=["']manual-invite-send-btn["']/); });
test('Event editor captures ZIP and per-event promotion radius', () => {
  assert.match(adminIndexSource, /id=["']ev-zip["']/);
  assert.match(adminIndexSource, /id=["']ev-promotion-radius["']/);
  assert.match(eventSource, /eventZipCode:\s*\(\$\('ev-zip'\)/);
  assert.match(eventSource, /promotionRadiusMiles:\s*\(\$\('ev-promotion-radius'\)/);
  assert.match(eventSource, /event_status === 'LIVE'/);
  assert.match(eventSource, /Promotion Radius must be greater than 0 before going Live/);
});

test('Duplicate manual reminder composer is removed', () => { assert.doesNotMatch(adminIndexSource, /id=["']manual-reminder-timing["']/); });
test('CSV imports 7500 rows with more than 100 ZIPs in bounded batches and deduplicates phones', async () => {
  const rows = Array.from({ length: 7500 }, (_, i) => ({ phone: `+1502${String(i).padStart(7, '0')}`, zipCode: String(10000 + i) }));
  const state = { importRows: [...rows, { ...rows[0], phone: rows[0].phone.slice(2) }] };
  const batches = [];
  const button = {};
  await loadFunction(importSource, 'confirmImport', {
    state, $: () => button, effectiveImportSource: () => 'csv', importConsentConfirmed: () => false,
    ROUTES: { ADMIN_MEMBER_IMPORT: '/import' },
    apiJson: async (_, options) => { batches.push(options.body); return { imported: options.body.members.length }; },
    showToast: () => {}, closeImport: () => {}, loadMembers: async () => {}, loadStats: async () => {},
  })();
  assert.equal(batches.length, 300);
  assert.ok(batches.every((b) => b.members.length === 25 && b.consentConfirmed === false));
  assert.equal(new Set(batches.flatMap((b) => b.members.map((m) => m.phone))).size, 7500);
  assert.equal(state.importRows.length, 0);
});

test('CSV stops at a failed batch without replaying completed or uncertain writes', async () => {
  const state = { importRows: Array.from({ length: 80 }, (_, i) => ({ phone: `+1502${String(i).padStart(7, '0')}`, zipCode: '40205' })) };
  let calls = 0; let warning = ''; const button = {};
  const fn = loadFunction(importSource, 'confirmImport', {
    state, $: () => button, effectiveImportSource: () => 'csv', importConsentConfirmed: () => true,
    ROUTES: { ADMIN_MEMBER_IMPORT: '/import' },
    apiJson: async () => { if (++calls === 2) throw new Error('timeout'); return { imported: 25 }; },
    showToast: (message) => { warning = message; }, closeImport: () => {}, loadMembers: async () => {}, loadStats: async () => {},
  });
  await fn(); await fn();
  assert.equal(calls, 2);
  assert.match(warning, /25 processed rows/);
  assert.match(warning, /last batch may have saved/);
  assert.equal(button.disabled, true);
});

test('admin requests ignore stored API overrides and reject external destinations', async () => {
  const source = fs.readFileSync(path.join(adminDir, 'api.js'), 'utf8');
  const calls = [];
  const apiFetch = loadFunction(source, 'apiFetch', {
    state: { apiBase: 'https://untrusted.example', adminToken: 'test-token' },
    API_DEFAULT: 'https://api.rsvpsociety.com', URL,
    FormData: class FormData {},
    fetch: async (...args) => { calls.push(args); return { ok: true }; },
  });
  await apiFetch('/admin/members', { redirect: 'follow' });
  assert.equal(calls[0][0], 'https://api.rsvpsociety.com/admin/members');
  assert.equal(calls[0][1].headers['x-admin-token'], 'test-token');
  assert.equal(calls[0][1].redirect, 'error');
  await assert.rejects(() => apiFetch('https://untrusted.example/steal'), /Untrusted API/);
  await assert.rejects(() => apiFetch('//untrusted.example/steal'), /Untrusted API/);
  assert.equal(calls.length, 1);
});

function mockPages(t, pages, savedLimit = null) {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: { getItem: (key) => key === 'rsvp_max_page_requests' ? savedLimit : null },
  });
  t.after(() => {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else delete globalThis.localStorage;
  });

  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    const index = requests.length;
    requests.push({ url: new URL(url), options });
    assert.ok(index < pages.length, 'unexpected extra page request');
    const page = pages[index];
    return page instanceof Response ? page : Response.json(page);
  });
  return requests;
}

const memberListPath = '/admin/members?status=APPROVED&limit=1';
const getPageMembers = (payload) => payload.members;

test('pagination follows all member cursor aliases, including across empty pages', async (t) => {
  t.mock.property(apiState, 'adminToken', 'test-token');
  const tokens = [
    ['nextPageToken', 'one='],
    ['next_page_token', 'two='],
    ['nextToken', 'three='],
    ['cursor', 'four='],
  ];
  const pages = tokens.map(([field, token], index) => ({
    members: index % 2 === 0 ? [index] : [],
    hasMore: true,
    [field]: token,
  }));
  pages.push({ members: [4], hasMore: false });
  const requests = mockPages(t, pages);

  const startPath = `${memberListPath}&nextPageToken=start%3D`;
  assert.deepEqual(await fetchAllPages(startPath, getPageMembers), { pages, items: [0, 2, 4] });
  for (const [index, { url, options }] of requests.entries()) {
    assert.equal(url.origin, 'https://api.rsvpsociety.com');
    assert.equal(url.searchParams.get('status'), 'APPROVED');
    assert.equal(url.searchParams.get('limit'), '1');
    assert.equal(options.headers['x-admin-token'], 'test-token');
    assert.equal(options.redirect, 'error');
    const expected = index ? tokens[index - 1] : ['nextPageToken', 'start='];
    assert.deepEqual([...url.searchParams].filter(([key]) => key !== 'status' && key !== 'limit'), [expected]);
  }
});

test('pagination rejects a repeated token instead of returning the pages fetched so far', async (t) => {
  const requests = mockPages(t, [
    { members: [1], nextPageToken: 'same' },
    { members: [2], nextPageToken: 'same' },
  ]);
  await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
    code: 'PAGINATION_TOKEN_REPEATED', pagesFetched: 2,
  });
  assert.equal(requests.length, 2);
});

test('pagination rejects a token cycle across aliases without returning partial results', async (t) => {
  const requests = mockPages(t, [
    { members: [1], nextPageToken: 'first' },
    { members: [2], nextPageToken: 'second' },
    { members: [3], cursor: 'first' },
  ]);
  await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
    code: 'PAGINATION_TOKEN_REPEATED', path: memberListPath, pagesFetched: 3,
  });
  assert.equal(requests.length, 3);
});

test('pagination rejects the starting cursor when echoed under a different alias', async (t) => {
  const requests = mockPages(t, [{ members: [1], nextPageToken: 'start=' }]);
  await assert.rejects(fetchAllPages(`${memberListPath}&cursor=start%3D`, getPageMembers), {
    code: 'PAGINATION_TOKEN_REPEATED', pagesFetched: 1,
  });
  assert.equal(requests.length, 1);
});

test('pagination rejects incomplete results without a usable member cursor', async (t) => {
  const hints = [
    { hasMore: true },
    { more: true },
    { pageNumber: 1, pages: 2 },
    { hasMore: true, nextPageToken: '  ' },
    { token: 'unsupported' },
    { nextCursor: 'unsupported' },
    { lastEvaluatedKey: { phone: 'example' } },
  ];
  const requests = mockPages(t, hints.map((hint) => ({ members: [1], ...hint })));
  for (const [index] of hints.entries()) {
    await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
      code: 'PAGINATION_INCOMPLETE', pagesFetched: 1,
    });
    assert.equal(requests.length, index + 1);
  }
});

test('pagination rejects malformed successful responses after a valid page', async (t) => {
  const malformed = [
    new Response('<html>bad gateway</html>'),
    new Response(null, { status: 204 }),
    Response.json(null),
    Response.json('not a collection'),
  ];
  const first = { members: [1], nextPageToken: 'next' };
  const requests = mockPages(t, malformed.flatMap((page) => [first, page]));

  for (const [index] of malformed.entries()) {
    await assert.rejects(fetchAllPages(memberListPath, getPageMembers), /Malformed API response/);
    assert.equal(requests.length, (index + 1) * 2);
  }
});

test('pagination rejects a missing or non-array member collection before fetching another page', async (t) => {
  const invalidCollections = [{}, { members: null }, { members: false }, { members: {} }, { members: 'invalid' }];
  const pages = invalidCollections.map((collection) => ({ ...collection, nextPageToken: 'next' }));
  const requests = mockPages(t, pages);

  for (const [index] of pages.entries()) {
    await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
      code: 'PAGINATION_INCOMPLETE', pagesFetched: 1,
    });
    assert.equal(requests.length, index + 1);
  }
});

test('pagination accepts empty event collections and rejects a missing event collection', async (t) => {
  const source = fs.readFileSync(path.join(adminDir, 'analytics.js'), 'utf8');
  const extractEvents = loadFunction(source, 'normalizeEventList');
  const pages = [{ events: [], nextPageToken: 'next' }, [], {}];
  const requests = mockPages(t, pages);

  assert.deepEqual(await fetchAllPages('/admin/events', extractEvents), {
    pages: pages.slice(0, 2), items: [],
  });
  await assert.rejects(fetchAllPages('/admin/events', extractEvents), {
    code: 'PAGINATION_INCOMPLETE', pagesFetched: 1,
  });
  assert.equal(requests.length, 3);
});

test('pagination preserves the HTTP status when a failed request has no JSON body', async (t) => {
  mockPages(t, [new Response('upstream unavailable', { status: 503 })]);
  await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
    status: 503, message: 'Request failed (503)',
  });
});

test('pagination defaults to 250 requests when no valid limit is set', async (t) => {
  const pages = Array.from({ length: 250 }, (_, index) => ({ members: [], nextPageToken: String(index) }));
  const requests = mockPages(t, pages, 'invalid');
  await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
    code: 'PAGINATION_LIMIT_REACHED', pagesFetched: 250,
  });
  assert.equal(requests.length, 250);
});

test('pagination enforces the saved limit but succeeds on a terminal page at the explicit limit', async (t) => {
  const first = { members: [1], nextPageToken: 'continue' };
  const last = { members: [2], hasMore: false };
  const requests = mockPages(t, [first, first, last], '1');

  await assert.rejects(fetchAllPages(memberListPath, getPageMembers), {
    code: 'PAGINATION_LIMIT_REACHED', path: memberListPath, pagesFetched: 1,
  });
  assert.equal(requests.length, 1);
  assert.deepEqual(await fetchAllPages(memberListPath, getPageMembers, { maxPages: 2 }), {
    pages: [first, last], items: [1, 2],
  });
  assert.equal(requests.length, 3);
});

test('check-in preserves the nonmember guest star', () => {
  const source = fs.readFileSync(path.join(adminDir, 'checkin.js'), 'utf8');
  const node = (tag, options) => ({ tag, ...options, children: [], appendChild(child) { this.children.push(child); } });
  const render = loadFunction(source, 'renderPlusOne', { node, checkedInPlusOnes: new Set() });
  const guest = { phone: '+15025550123', plusOneName: 'Guest Name' };
  assert.equal(render({ ...guest, plusOneIsMember: false }).children[0].children[0].attrs.title, 'Not a member');
  assert.equal(render({ ...guest, plusOneIsMember: true }).children[0].children.length, 0);
});

function mockAdminDom(t) {
  const node = () => ({
    children: [], value: '', classList: { add() {}, remove() {}, toggle() {} },
    setAttribute() {}, scrollIntoView() {},
    appendChild(child) { this.children.push(child); },
    replaceChildren(...children) { this.children = children; },
  });
  const elements = Object.fromEntries([...adminIndexSource.matchAll(/id="([^"]+)"/g)].map(([, id]) => [id, node()]));
  globalThis.document = { getElementById: id => elements[id], createElement: node, createDocumentFragment: node };
  globalThis.window = { addEventListener() {}, setTimeout() {} };
  t.after(() => { delete globalThis.document; delete globalThis.window; });
  return elements;
}

test('event editor distinguishes new and saved defaults and resets archived controls', async (t) => {
  const el = mockAdminDom(t);
  t.mock.property(apiState, 'currentEvent', null);
  const archived = { eventSlug: 'old', event_status: 'ARCHIVED', revealVenue: true,
    reminderTiming: 'both', reminder_template: 'Reminder', jadeNotes: 'Notes' };
  const requests = mockPages(t, [{ ok: true, event: archived }, { events: [] },
    { ok: true, event: { eventSlug: 'next', expectedShowRate: 0.735 } }, { events: [] }]);
  const { loadCurrentEvent, startNewEvent } = await import('../../frontend/admin/event.js');
  await loadCurrentEvent();
  assert.equal(String(el['ev-show-rate'].value), '60');
  assert.equal(el['event-save-btn'].disabled, true);
  assert.equal(el['ev-venue-mode'].value, 'confirmation');
  assert.equal(el['ev-jade-notes'].value, 'Notes');
  assert.equal(el['jade-day-of-preview'].value, 'Reminder');
  startNewEvent();
  assert.equal(el['ev-show-rate'].value, '');
  assert.equal(el['ev-status'].value, 'DRAFT');
  assert.equal(el['event-save-btn'].disabled, false);
  assert.equal(el['event-save-active-btn'].disabled, false);
  assert.equal(el['ev-venue-mode'].value, '48_hours');
  assert.equal(el['ev-remind-day-before-time'].disabled, true);
  assert.equal(el['ev-remind-day-of'].checked, false);
  assert.equal(el['jade-preview-panel'].hidden, true);
  assert.equal(el['jade-day-of-preview'].value, '');
  await loadCurrentEvent();
  assert.equal(String(el['ev-show-rate'].value), '74');
  assert.equal(apiState.currentEvent.eventSlug, 'next');
  assert.equal(requests.filter(r => r.url.pathname === '/admin/events').length, 2);
});

test('event analytics preserves zero rates, legacy counts, rounding and pending attendance', async (t) => {
  const el = mockAdminDom(t);
  const { loadEventAnalytics } = await import('../../frontend/admin/analytics.js');
  const totals = { invited: 6, confirmed: 4, expected_headcount: 0, checked_in_headcount: 0,
    attended: 2, no_show_headcount: 0, no_show: 1, no_response: 1 };
  const by_gender = { F: { invited: 2 }, M: { invited: 1 }, O: { invited: 3 } };
  const rates = { confirm_rate: 0, show_rate: 0, no_show_rate: 12.5 };
  mockPages(t, [
    { totals, rates, by_gender }, { totals },
    { totals: { ...totals, expected_headcount: 3 } }, { totals, rates, attendanceSettled: false },
  ].map(analytics => ({ event: { eventSlug: 'gala' }, analytics })));
  const texts = (cls, root = el['event-analytics-body']) => [
    ...(root.className?.split(' ').includes(cls) ? [root.textContent] : []),
    ...root.children.flatMap(child => texts(cls, child)),
  ];
  await loadEventAnalytics('gala');
  assert.deepEqual(texts('funnel-value'), ['6', '4', '4', '2', '1']);
  assert.deepEqual(texts('analytics-rate-value'), ['0%', '0%', '17%', '13%']);
  assert.deepEqual(texts('analytics-stat-value'), ['2 · 33%', '1 · 17%', '3', '0 · 0%', '0 · 0%', '0']);
  await loadEventAnalytics('gala');
  assert.deepEqual(texts('analytics-rate-value'), ['67%', '0%', '17%', '0%']);
  await loadEventAnalytics('gala');
  assert.deepEqual(texts('analytics-rate-value'), ['67%', '67%', '17%', '33%']);
  await loadEventAnalytics('gala');
  assert.deepEqual(texts('analytics-rate-value'), ['0%', 'Pending', '17%', 'Pending']);
  assert.deepEqual(texts('funnel-rate'), ['', '0%', '', 'Pending', 'Pending']);
});
