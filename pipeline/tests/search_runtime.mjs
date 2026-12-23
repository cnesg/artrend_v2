import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';

const source = readFileSync(new URL('../../lib/search.ts', import.meta.url), 'utf8');
const js = stripTypeScriptTypes(source, { mode: 'transform' });
const { search } = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'));
const index = {
  asof: '2026-11-27', min_usd: 20000, lot_days: 730, docs: [],
  aliases: {
    '호크니': ['david hockney'], '데이비드호크니': ['david hockney'],
    '피카소': ['pablo picasso'], '파블로피카소': ['pablo picasso'],
    '바스키아': ['jean-michel basquiat', 'jeanmichel basquiat'],
  },
  lots: [
    ['David Hockney', 'Portrait of an Artist (Pool with Two Figures)', "Christie's", '2018-11-15', 90312500, 'USD', 90312500, 'P', 'New York'],
    ['David Hockney', 'Other premium lot', "Christie's", '2025-11-17', 44335000, 'USD', 44335000, 'P', 'New York'],
    ['David Hockney', 'Hammer-only lot', 'Phillips', '2026-11-17', 10000000, 'USD', 10000000, 'H', 'New York'],
    ['Pablo Picasso', "Les femmes d'Alger (Version 'O')", "Christie's", '2015-05-11', 179365000, 'USD', 179365000, 'P', 'New York'],
    ['Jean-Michel Basquiat', 'Untitled', "Sotheby's New York", '2017-05-18', 110487500, 'USD', 110487500, 'P', 'New York'],
    ['Jeanmichel Basquiat', 'Untitled', 'Phillips', '2022-05-18', 85000000, 'USD', 85000000, 'P', 'New York'],
  ],
};
const result = search(index, '호크니 최고가');
assert.equal(result.lots[0][1], 'Portrait of an Artist (Pool with Two Figures)');
assert.equal(search(index, '데이비드 호크니 최고가').lots[0][1], result.lots[0][1]);
assert.equal(result.stats.groups.length, 2);
const gross = result.stats.groups.find(g => g.basis === 'P');
const hammer = result.stats.groups.find(g => g.basis === 'H');
assert.equal(gross.value.n, 2);
assert.equal(gross.value.max, 90312500);
assert.equal(hammer.value.n, 1);
assert.equal(hammer.value.max, 10000000);
assert.ok(result.answer.some(line => line.includes('수집 자료 중 최고')));
assert.ok(result.answer.some(line => line.includes('역대 최고가를 보장하지 않습니다')));
const recent = search(index, '최근 호크니 경매');
assert.ok(recent.lots.every(l => l[3] !== '2018-11-15'));
assert.equal(search(index, '파블로 피카소 최고가').lots[0][6], 179365000);
const basquiat = search(index, '바스키아 최고가');
assert.equal(basquiat.lots[0][6], 110487500);
assert.equal(basquiat.lots.length, 2);
console.log('Auction search runtime checks passed: historical record, separate price bases, bounded coverage, explicit recent filter');
