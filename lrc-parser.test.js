'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  parseLrc,
  findActiveLineIndex,
  sanitizeTrackInfo
} = require('./lrc-parser.js');

test('parseLrc parses timestamps, multi-timestamps, metadata, and sorts ascending', () => {
  const sample = [
    '[ar: Yoasobi]',
    '[ti: Idol]',
    '[al: The Book 3]',
    '[offset: -250]',
    '[01:05.500][00:12.00]Reff line',
    '[00:05]First line',
    '[00:30.25]Middle line'
  ].join('\n');

  const parsed = parseLrc(sample);
  assert.equal(parsed.hasSynced, true);
  assert.equal(parsed.metadata.ar, 'Yoasobi');
  assert.equal(parsed.metadata.ti, 'Idol');
  assert.equal(parsed.metadata.al, 'The Book 3');
  assert.equal(parsed.metadata.offsetMs, -250);

  assert.equal(parsed.lines.length, 4);
  assert.deepEqual(parsed.lines[0], { time: 5, text: 'First line' });
  assert.deepEqual(parsed.lines[1], { time: 12, text: 'Reff line' });
  assert.deepEqual(parsed.lines[2], { time: 30.25, text: 'Middle line' });
  assert.deepEqual(parsed.lines[3], { time: 65.5, text: 'Reff line' });
});

test('parseLrc returns hasSynced false for plain text or empty input', () => {
  assert.deepEqual(parseLrc(''), { lines: [], metadata: { offsetMs: 0 }, hasSynced: false });
  assert.deepEqual(parseLrc('Just plain lyrics\nLine two'), {
    lines: [],
    metadata: { offsetMs: 0 },
    hasSynced: false
  });
});

test('findActiveLineIndex locates active line via binary search', () => {
  const lines = [
    { time: 5, text: 'A' },
    { time: 10, text: 'B' },
    { time: 20, text: 'C' }
  ];

  assert.equal(findActiveLineIndex([], 10), -1);
  assert.equal(findActiveLineIndex(lines, 4.99), -1);
  assert.equal(findActiveLineIndex(lines, 5), 0);
  assert.equal(findActiveLineIndex(lines, 9.99), 0);
  assert.equal(findActiveLineIndex(lines, 10), 1);
  assert.equal(findActiveLineIndex(lines, 19.5), 1);
  assert.equal(findActiveLineIndex(lines, 20), 2);
  assert.equal(findActiveLineIndex(lines, 99), 2);
});

test('sanitizeTrackInfo cleans YouTube noise tags and splits Artist - Track', () => {
  const res1 = sanitizeTrackInfo(
    'Daft Punk - Instant Crush (Official Video) [4K] (feat. Julian Casablancas)',
    'DaftPunkVEVO'
  );
  assert.equal(res1.artist, 'Daft Punk');
  assert.equal(res1.title, 'Instant Crush (feat. Julian Casablancas)');
  assert.equal(res1.fallbackTitle, 'Instant Crush');
  assert.equal(res1.fallbackArtist, 'Daft Punk');

  const res2 = sanitizeTrackInfo(
    'Night Dancer [MV] (Lyrics)',
    'imase - Topic'
  );
  assert.equal(res2.artist, 'imase');
  assert.equal(res2.title, 'Night Dancer');
  assert.equal(res2.fallbackTitle, 'Night Dancer');
  assert.equal(res2.swapped, null);
  assert.equal(res2.combinedQuery, 'imase Night Dancer');
});

test('sanitizeTrackInfo strips emojis, Indonesian lyric tags, and provides swapped Track - Artist info', () => {
  const res1 = sanitizeTrackInfo(
    'Ghost - Skinnyfabs 🇮🇩🇮🇩 (Lirik Lagu Terjemahan)',
    'DeLirik'
  );
  assert.equal(res1.artist, 'Ghost');
  assert.equal(res1.title, 'Skinnyfabs');
  assert.deepEqual(res1.swapped, { title: 'Ghost', artist: 'Skinnyfabs' });
  assert.equal(res1.combinedQuery, 'Ghost Skinnyfabs');

  const res2 = sanitizeTrackInfo(
    'Hati-Hati di Jalan 🔥 (Lirik & Terjemahan) [Sub Indo] [OST Film]',
    'Channel Musik'
  );
  assert.equal(res2.title, 'Hati-Hati di Jalan');
  assert.equal(res2.artist, 'Channel Musik');
  assert.equal(res2.swapped, null);
  assert.equal(res2.combinedQuery, 'Channel Musik Hati-Hati di Jalan');

  const res3 = sanitizeTrackInfo(
    'Until I Found You - Stephen Sanchez (Slowed + Reverb) [Cover] (Karaoke)',
    'RandomUploader'
  );
  assert.equal(res3.artist, 'Until I Found You');
  assert.equal(res3.title, 'Stephen Sanchez');
  assert.deepEqual(res3.swapped, { title: 'Until I Found You', artist: 'Stephen Sanchez' });
  assert.equal(res3.combinedQuery, 'Until I Found You Stephen Sanchez');
});
