import assert from 'node:assert/strict';
import { getEventListeners } from 'node:events';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test, { after } from 'node:test';
import { setImmediate } from 'node:timers/promises';
import { runInThisContext } from 'node:vm';

// Match chat_runtime.mjs: transpile the installed app's TypeScript in memory.
// Inject dummy credentials, timers, responses and environment; never read real keys.
// Even an accidental default fetch cannot make a live request.
const appRequire = createRequire(new URL('../../package.json', import.meta.url));
const ts = appRequire('typescript');
const originalFetch = globalThis.fetch;
const noNetwork = async () => { throw new Error('Live network is forbidden in this harness'); };
globalThis.fetch = noNetwork;
after(() => { globalThis.fetch = originalFetch; });

function load(relativePath, overrides = {}, runtime = {}) {
  const filename = new URL(relativePath, import.meta.url);
  const compiled = ts.transpileModule(readFileSync(filename, 'utf8'), {
    fileName: filename.pathname,
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, esModuleInterop: true },
    reportDiagnostics: true,
  });
  const errors = compiled.diagnostics?.filter(d => d.category === ts.DiagnosticCategory.Error) ?? [];
  assert.deepEqual(errors.map(d => ts.flattenDiagnosticMessageText(d.messageText, '\n')), []);
  const module = { exports: {} };
  const require = name => Object.hasOwn(overrides, name) ? overrides[name] : appRequire(name);
  const wrapper = runInThisContext(`(function(module, exports, require, setTimeout, clearTimeout, performance, JSON, process, console) {\n${compiled.outputText}\n})`, { filename: filename.pathname });
  wrapper(module, module.exports, require, runtime.setTimeout ?? globalThis.setTimeout,
    runtime.clearTimeout ?? globalThis.clearTimeout, runtime.performance ?? globalThis.performance,
    runtime.JSON ?? JSON, runtime.process ?? { env: {} }, runtime.console ?? console);
  return module.exports;
}
const knowledge = load('../../lib/chat-knowledge.ts', { 'server-only': {} });
const loadNews = (runtime = {}) => load('../../lib/chat-web-search.ts', {
  'server-only': {}, './chat-knowledge': knowledge,
}, runtime);
const { searchPublicNews } = loadNews();
const KEYS = { clientId: 'DUMMY_NAVER_CLIENT_ID', clientSecret: 'DUMMY_NAVER_CLIENT_SECRET' };
const search = (query, signal, fetcher, credentials = KEYS) => searchPublicNews(query, signal, fetcher, credentials);
const PUBLICATION = 'Sun, 05 Jan 2020 12:34:56 GMT';
const MAX_BYTES = 256 * 1024;
const encode = value => new TextEncoder().encode(value);
function item(title = 'Public headline', url = 'https://publisher.example.org/story', date = PUBLICATION, extra = {}) {
  return {
    title, originallink: url, link: 'https://news.naver.com/story', pubDate: date,
    description: 'PRIVATE_DESCRIPTION_SENTINEL', body: 'PRIVATE_BODY_SENTINEL', ...extra,
  };
}
function feed(items = [item()]) {
  return { lastBuildDate: PUBLICATION, total: 100, start: 1, display: 6, items, private: 'PRIVATE_ROOT_SENTINEL' };
}
function response(value = feed(), options = {}) {
  return new Response(JSON.stringify(value), { headers: { 'content-type': 'application/json' }, ...options });
}
function rawResponse(body, options = {}) {
  return new Response(body, { headers: { 'content-type': 'application/json' }, ...options });
}
function streamChunks(chunks, cancel = () => {}) {
  let offset = 0;
  return new ReadableStream({
    pull(controller) {
      if (offset === chunks.length) controller.close();
      else controller.enqueue(chunks[offset++]);
    }, cancel,
  }, { highWaterMark: 0 });
}
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
function clock() {
  const timers = new Map();
  const scheduled = [];
  let now = 0;
  let id = 0;
  return {
    scheduled, timers,
    setTimeout(callback, milliseconds) {
      scheduled.push(milliseconds);
      timers.set(++id, callback);
      return id;
    },
    clearTimeout(timer) { timers.delete(timer); },
    performance: { now: () => now },
    elapse(milliseconds) { now += milliseconds; },
    expire() {
      now += 4000;
      for (const [timer, callback] of [...timers]) {
        timers.delete(timer);
        callback();
      }
    },
  };
}
async function searchFeed(value) {
  return search('art exhibition', new AbortController().signal, async () => response(value));
}


test('Naver JSON search sends dummy keys only in fixed-host headers and returns title/date/link metadata', async () => {
  const controller = new AbortController();
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  const calls = [];
  const query = `  호크니 전시 & query=https://private.invalid/\n${'x'.repeat(400)}  `;
  const body = JSON.stringify(feed([
    item('  <b>미술</b> &amp; artists &quot;today&quot; &apos;new&apos; &#169; &#x1F3A8;  ', 'https://publisher.example.org/story?a=1&b=2#fragment'),
    item('00123', 'https://publisher.example.org/numeric'),
    item('R&amp;D&nbsp;headlines', '', PUBLICATION, { link: 'https://news.naver.com/fallback' }),
  ]));
  const bytes = encode(body);
  const split = bytes.findIndex(value => value >= 128) + 1;
  const result = await isolated(query, controller.signal, async (url, init) => {
    calls.push({ url, init });
    return rawResponse(streamChunks([bytes.slice(0, split), bytes.slice(split)]));
  }, KEYS);
  assert.deepEqual(result, [
    { title: '미술 & artists "today" \'new\' © 🎨', type: '웹 뉴스 제목', date: '2020-01-05', url: 'https://publisher.example.org/story?a=1&b=2' },
    { title: '00123', type: '웹 뉴스 제목', date: '2020-01-05', url: 'https://publisher.example.org/numeric' },
    { title: 'R&D headlines', type: '웹 뉴스 제목', date: '2020-01-05', url: 'https://news.naver.com/fallback' },
  ]);
  assert.equal(calls.length, 1);
  const endpoint = new URL(calls[0].url);
  assert.equal(endpoint.origin, 'https://openapi.naver.com');
  assert.equal(endpoint.pathname, '/v1/search/news.json');
  assert.deepEqual([...endpoint.searchParams.keys()], ['query', 'display', 'sort']);
  assert.equal(endpoint.searchParams.get('query'), query.replace(/[\p{Cc}\p{Cf}]/gu, ' ').trim().slice(0, 250).trim());
  assert.equal(endpoint.searchParams.get('query').length, 250);
  assert.equal(endpoint.searchParams.get('display'), '6');
  assert.equal(endpoint.searchParams.get('sort'), 'date');
  assert.ok(!calls[0].url.includes(KEYS.clientId) && !calls[0].url.includes(KEYS.clientSecret));
  const init = calls[0].init;
  assert.equal(init.method, 'GET');
  assert.equal(init.redirect, 'error');
  assert.equal(init.credentials, 'omit');
  assert.equal(init.cache, 'no-store');
  assert.equal(init.body, undefined);
  assert.deepEqual(init.headers, {
    Accept: 'application/json', 'X-Naver-Client-Id': KEYS.clientId, 'X-Naver-Client-Secret': KEYS.clientSecret,
  });
  assert.equal(init.signal.aborted, false);
  assert.ok(!JSON.stringify(result).includes('PRIVATE_'));
  assert.deepEqual(time.scheduled, [4000]);
  assert.equal(time.timers.size, 0);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
  assert.equal(getEventListeners(init.signal, 'abort').length, 0);
  controller.abort();
  assert.equal(init.signal.aborted, false);
});

test('the default fetch argument works using an injected dummy environment, never real keys or network', async () => {
  const { searchPublicNews: isolated } = loadNews({ process: { env: {
    NAVER_CLIENT_ID: KEYS.clientId, NAVER_CLIENT_SECRET: KEYS.clientSecret,
  } } });
  const calls = [];
  globalThis.fetch = async (...args) => { calls.push(args); return response(); };
  try {
    assert.equal((await isolated('art', new AbortController().signal)).length, 1);
    assert.equal(calls.length, 1);
    assert.equal(calls[0][1].headers['X-Naver-Client-Id'], KEYS.clientId);
    assert.equal(calls[0][1].headers['X-Naver-Client-Secret'], KEYS.clientSecret);
  } finally {
    globalThis.fetch = noNetwork;
  }
});

test('missing or invalid credentials and empty, control-only or credential-bearing queries do no work', async () => {
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  for (const keys of [{}, { clientId: KEYS.clientId }, { clientSecret: KEYS.clientSecret },
    { ...KEYS, clientSecret: 'invalid\nheader' }, { ...KEYS, clientId: 'x'.repeat(1025) }]) {
    assert.deepEqual(await isolated('art', new AbortController().signal, () => assert.fail('unexpected fetch'), keys), []);
  }
  assert.deepEqual(await isolated('art', new AbortController().signal, () => assert.fail('unexpected fetch')), []);
  for (const query of ['', '  \n\t ', '\u0000\u202e', `art ${KEYS.clientId}`, `art ${KEYS.clientSecret}`]) {
    assert.deepEqual(await isolated(query, new AbortController().signal, () => assert.fail('unexpected fetch'), KEYS), []);
  }
  assert.deepEqual(time.scheduled, []);
});

test('unsafe links are rejected and safe normalized URLs are deduplicated before the six-entry cap', async () => {
  const unsafe = [
    'http://publisher.example.org/story', 'https://127.0.0.1/story', 'https://[::1]/story',
    'https://localhost/story', 'https://museum.internal/story', 'https://museum.example.org:444/story',
    'https://user:password@publisher.example.org/story', 'https://publisher.example.org/story?api_key=private',
    'javascript:alert(1)', 'https://publisher.example.org/white space', 'https://publisher.example.org/\\path',
  ];
  const result = await searchFeed(feed([
    ...unsafe.map(url => item('Unsafe headline', url)),
    item('First safe headline', 'https://PUBLISHER.example.org/story#one'),
    item('Duplicate headline', 'https://publisher.example.org/story#two'),
    ...Array.from({ length: 9 }, (_, i) => item(`Headline ${i}`, `https://publisher.example.org/story/${i}`)),
  ]));
  assert.equal(result.length, 6);
  assert.equal(new Set(result.map(entry => entry.url)).size, 6);
  assert.deepEqual(result.map(entry => entry.title), ['First safe headline', 'Headline 0', 'Headline 1', 'Headline 2', 'Headline 3', 'Headline 4']);
});

test('only originallink or its empty-value link fallback is considered, never description, body or other fields', async () => {
  const result = await searchFeed(feed([
    item('Preferred original', 'https://publisher.example.org/original', PUBLICATION, { link: 'https://news.naver.com/other' }),
    item('Empty original fallback', '', PUBLICATION, { link: 'https://news.naver.com/fallback' }),
    item('Unsafe original cannot downgrade to link', 'http://publisher.example.org/unsafe'),
    item('No links', null, PUBLICATION, { link: null, url: 'https://publisher.example.org/wrong-field' }),
    item('Missing original fallback', undefined, PUBLICATION, { originallink: undefined, link: 'https://news.naver.com/missing' }),
    item('Missing pubDate', 'https://publisher.example.org/undated', undefined, { pubDate: undefined, date: '2020-01-05' }),
  ]));
  assert.deepEqual(result.map(entry => [entry.title, entry.url]), [
    ['Preferred original', 'https://publisher.example.org/original'],
    ['Empty original fallback', 'https://news.naver.com/fallback'],
    ['Missing original fallback', 'https://news.naver.com/missing'],
  ]);
  assert.ok(result.every(entry => Object.keys(entry).join(',') === 'title,type,date,url'));
  assert.ok(!JSON.stringify(result).includes('PRIVATE_'));
});

test('titles strip only bold highlighting, decode common entities, and reject remaining markup or controls', async () => {
  const result = await searchFeed(feed([
    item('  '), item('<i>Other markup</i>'), item('&lt;b&gt;Encoded markup&lt;/b&gt;'),
    item('<b class="x">Attributes</b>'), item('<script>alert(1)</script>'), item('Hidden&#x202e;override'),
    item('Embedded&#9;tab'), item('Invalid&#0;null'), item('Invalid&#xD800;surrogate'), item('Invalid&#x110000;range'),
    item('Raw \u0000 control'), item('\ud800'), item(123),
    item(' <B>Headline</B> &ldquo;news&rdquo;&nbsp;&mdash;&nbsp;art ', 'https://publisher.example.org/highlight'),
    item(`  ${'A'.repeat(350)}  `, 'https://publisher.example.org/long'),
    item(`${'B'.repeat(299)}🎨`, 'https://publisher.example.org/surrogate'),
  ]));
  assert.deepEqual(result.map(entry => entry.title), ['Headline “news” — art', 'A'.repeat(300), 'B'.repeat(299)]);
  assert.ok(result.every(entry => entry.title.length <= 300 && !/[\p{Cc}\p{Cf}\p{Cs}<>]/u.test(entry.title)));
});

test('neither credential can escape via raw, highlighted or entity-encoded titles or percent-encoded links', async () => {
  const numeric = value => [...value].map(char => `&#${char.codePointAt(0)};`).join('');
  const percent = value => [...value].map(char => `%${char.codePointAt(0).toString(16)}`).join('');
  const items = [];
  for (const key of [KEYS.clientId, KEYS.clientSecret]) {
    items.push(
      item(`Echo ${key}`), item(`${key.slice(0, 6)}<b>${key.slice(6)}</b>`), item(numeric(key)),
      item('Echo link', `https://publisher.example.org/${key}`),
      item('Echo encoded link', `https://publisher.example.org/${percent(key)}`),
      item('Echo encoded link with unrelated bad encoding', `https://publisher.example.org/${percent(key)}%zz`),
      item(`${'A'.repeat(350)} ${key}`),
    );
  }
  items.push(item('Safe headline', 'https://publisher.example.org/safe', PUBLICATION, { description: KEYS.clientSecret }));
  const result = await searchFeed(feed(items));
  assert.deepEqual(result.map(entry => entry.title), ['Safe headline']);
  assert.ok(!JSON.stringify(result).includes(KEYS.clientId));
  assert.ok(!JSON.stringify(result).includes(KEYS.clientSecret));
});

test('undated, invalid, calendar-rollover and beyond-tomorrow items are excluded', async () => {
  const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
  const dayAfterTomorrow = new Date(Date.now() + 2 * 86400000).toISOString().slice(0, 10);
  const invalid = [null, '', 'invalid', '0', '31 Feb 2020 12:00:00 GMT', '2021-02-29', '2020-01-05T25:00:00Z', dayAfterTomorrow, '2999-01-01'];
  const result = await searchFeed(feed([
    ...invalid.map((date, i) => item(`Bad date ${i}`, `https://publisher.example.org/bad/${i}`, date)),
    item('Timezone date', 'https://publisher.example.org/timezone', 'Mon, 06 Jan 2020 00:30:00 +0900'),
    item('ISO timestamp', 'https://publisher.example.org/iso', '2020-01-05T23:30:00-02:00'),
    item('Tomorrow', 'https://publisher.example.org/tomorrow', tomorrow),
  ]));
  assert.deepEqual(result.map(entry => [entry.title, entry.date]), [
    ['Timezone date', '2020-01-05'], ['ISO timestamp', '2020-01-06'], ['Tomorrow', tomorrow],
  ]);
});

test('HTTP errors, redirects and transport failures return no metadata without retries, body reads or logs', async () => {
  const logs = [];
  const { searchPublicNews: isolated } = loadNews({ console: {
    log: (...args) => logs.push(args), warn: (...args) => logs.push(args), error: (...args) => logs.push(args),
  } });
  for (const status of [301, 302, 307, 400, 403, 429, 500, 503]) {
    let calls = 0;
    let cancelled = false;
    const body = new ReadableStream({ pull() { assert.fail('error body must not be read'); }, cancel() { cancelled = true; } }, { highWaterMark: 0 });
    const result = await isolated('art', new AbortController().signal, async () => {
      calls++;
      return rawResponse(body, { status });
    }, KEYS);
    assert.deepEqual(result, []);
    assert.equal(calls, 1);
    assert.equal(cancelled, true);
  }
  const redirected = response();
  Object.defineProperty(redirected, 'redirected', { value: true });
  assert.deepEqual(await isolated('art', new AbortController().signal, async () => redirected, KEYS), []);
  let calls = 0;
  assert.deepEqual(await isolated('art', new AbortController().signal, async () => {
    calls++;
    throw new Error(`PRIVATE_TRANSPORT_ERROR ${KEYS.clientId} ${KEYS.clientSecret}`);
  }, KEYS), []);
  assert.equal(calls, 1);
  assert.deepEqual(await isolated('art', new AbortController().signal, async () => rawResponse(null), KEYS), []);
  assert.deepEqual(logs, []);
});

test('256 KiB is accepted exactly, and declared or streamed oversize bodies are cancelled', async () => {
  const valid = JSON.stringify(feed());
  const exact = valid + ' '.repeat(MAX_BYTES - encode(valid).byteLength);
  assert.equal(encode(exact).byteLength, MAX_BYTES);
  assert.equal((await search('art', new AbortController().signal, async () => rawResponse(exact))).length, 1);
  for (const contentLength of [undefined, '1']) {
    let cancelled = false;
    const bytes = encode(exact + ' ');
    const body = streamChunks([bytes.slice(0, 5000), bytes.slice(5000)], () => { cancelled = true; });
    const headers = contentLength ? { 'content-length': contentLength } : {};
    assert.deepEqual(await search('art', new AbortController().signal, async () => rawResponse(body, { headers })), []);
    assert.equal(cancelled, true);
    assert.equal(body.locked, false);
  }
  let cancelled = false;
  let pulls = 0;
  const body = new ReadableStream({ pull() { pulls++; }, cancel() { cancelled = true; } }, { highWaterMark: 0 });
  assert.deepEqual(await search('art', new AbortController().signal, async () => rawResponse(body, { headers: { 'content-length': String(MAX_BYTES + 1) } })), []);
  assert.equal(cancelled, true);
  assert.equal(pulls, 0);
  const unicode = JSON.stringify(feed([item('Headline', 'https://publisher.example.org/story', PUBLICATION, { description: '한'.repeat(90000) })]));
  assert.ok(unicode.length < MAX_BYTES && encode(unicode).byteLength > MAX_BYTES);
  assert.deepEqual(await search('art', new AbortController().signal, async () => rawResponse(unicode)), []);
});

test('malformed JSON, XML, invalid UTF-8, invalid result shapes and failed streams fail closed', async () => {
  for (const text of ['', 'not JSON', '{', '{"items": [}', '<rss><channel></channel></rss>', '<!DOCTYPE rss><rss/>']) {
    assert.deepEqual(await search('art', new AbortController().signal, async () => rawResponse(text)), []);
  }
  for (const value of [null, [], {}, { items: null }, { items: {} }, { items: [null, 1, [], {}] }]) {
    assert.deepEqual(await searchFeed(value), []);
  }
  assert.deepEqual(await search('art', new AbortController().signal, async () => rawResponse(new Uint8Array([0xc3, 0x28]))), []);
  const failedStream = new ReadableStream({ pull(controller) { controller.error(new Error('PRIVATE_STREAM_ERROR')); } });
  assert.deepEqual(await search('art', new AbortController().signal, async () => rawResponse(failedStream)), []);
  assert.equal(failedStream.locked, false);
});

test('pre-aborted requests propagate their reason without creating work', async () => {
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  const controller = new AbortController();
  const reason = new Error('outer cancellation');
  controller.abort(reason);
  await assert.rejects(isolated('art', controller.signal, () => assert.fail('unexpected fetch'), KEYS), error => error === reason);
  assert.deepEqual(time.scheduled, []);
});

test('outer cancellation wins over an abort-ignoring fetch and cancels any late response', async () => {
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  const controller = new AbortController();
  const pendingFetch = deferred();
  let outgoing;
  let calls = 0;
  const task = isolated('art', controller.signal, async (_url, init) => {
    outgoing = init.signal;
    calls++;
    return pendingFetch.promise;
  }, KEYS);
  const reason = new Error('outer cancellation');
  controller.abort(reason);
  await assert.rejects(task, error => error === reason);
  assert.equal(outgoing.aborted, true);
  assert.equal(outgoing.reason, reason);
  assert.equal(calls, 1);
  assert.equal(time.timers.size, 0);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
  assert.equal(getEventListeners(outgoing, 'abort').length, 0);
  let cancelled = false;
  pendingFetch.resolve(rawResponse(streamChunks([encode(JSON.stringify(feed()))], () => { cancelled = true; })));
  await setImmediate();
  assert.equal(cancelled, true);
});

test('outer cancellation stops a stalled body read and releases its reader', async () => {
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  const controller = new AbortController();
  const reading = deferred();
  let cancelled = false;
  const body = new ReadableStream({ pull() { reading.resolve(); }, cancel() { cancelled = true; } }, { highWaterMark: 0 });
  const task = isolated('art', controller.signal, async () => rawResponse(body), KEYS);
  await reading.promise;
  const reason = new Error('cancel body');
  controller.abort(reason);
  await assert.rejects(task, error => error === reason);
  await setImmediate();
  assert.equal(cancelled, true);
  assert.equal(body.locked, false);
  assert.equal(time.timers.size, 0);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
});

test('the 4000 ms deadline returns [] even when fetch ignores abort, clearing timers and listeners', async () => {
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  const controller = new AbortController();
  const pendingFetch = deferred();
  let outgoing;
  let calls = 0;
  const task = isolated('art', controller.signal, async (_url, init) => {
    outgoing = init.signal;
    calls++;
    return pendingFetch.promise;
  }, KEYS);
  assert.deepEqual(time.scheduled, [4000]);
  time.expire();
  assert.deepEqual(await task, []);
  assert.equal(calls, 1);
  assert.equal(outgoing.aborted, true);
  assert.equal(controller.signal.aborted, false);
  assert.equal(time.timers.size, 0);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
  assert.equal(getEventListeners(outgoing, 'abort').length, 0);
  let cancelled = false;
  pendingFetch.resolve(rawResponse(streamChunks([encode(JSON.stringify(feed()))], () => { cancelled = true; })));
  await setImmediate();
  assert.equal(cancelled, true);
});

test('the same deadline covers streaming bodies rather than just response headers', async () => {
  const time = clock();
  const { searchPublicNews: isolated } = loadNews(time);
  const controller = new AbortController();
  const reading = deferred();
  let cancelled = false;
  let outgoing;
  const body = new ReadableStream({ pull() { reading.resolve(); }, cancel() { cancelled = true; } }, { highWaterMark: 0 });
  const task = isolated('art', controller.signal, async (_url, init) => { outgoing = init.signal; return rawResponse(body); }, KEYS);
  await reading.promise;
  time.expire();
  assert.deepEqual(await task, []);
  await setImmediate();
  assert.equal(cancelled, true);
  assert.equal(body.locked, false);
  assert.equal(outgoing.aborted, true);
  assert.equal(time.timers.size, 0);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
  assert.equal(getEventListeners(outgoing, 'abort').length, 0);
});

test('synchronous JSON parsing cannot return evidence after its deadline or an outer cancellation', async () => {
  const time = clock();
  const controller = new AbortController();
  let outgoing;
  const slow = loadNews({ ...time, JSON: {
    parse(text) { const parsed = JSON.parse(text); time.elapse(4001); return parsed; },
  } });
  assert.deepEqual(await slow.searchPublicNews('art', controller.signal, async (_url, init) => { outgoing = init.signal; return response(); }, KEYS), []);
  assert.equal(outgoing.aborted, true);
  assert.equal(time.timers.size, 0);
  const reason = new Error('cancel during parse');
  const cancelled = loadNews({ JSON: {
    parse(text) { const parsed = JSON.parse(text); controller.abort(reason); return parsed; },
  } });
  await assert.rejects(cancelled.searchPublicNews('art', controller.signal, async () => response(), KEYS), error => error === reason);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
});
