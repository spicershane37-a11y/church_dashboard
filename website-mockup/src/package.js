#!/usr/bin/env node
// Publish only generated pages and their public assets, never source notes.
const fs = require('node:fs');
const path = require('node:path');
require('./build.js');
const root = path.resolve(__dirname, '..');
const output = path.join(root, 'dist');
fs.rmSync(output, { recursive: true, force: true });
fs.mkdirSync(output, { recursive: true });
for (const entry of fs.readdirSync(root)) {
  if (entry.endsWith('.html') || entry === 'robots.txt') {
    fs.copyFileSync(path.join(root, entry), path.join(output, entry));
  }
}
fs.cpSync(path.join(root, 'assets'), path.join(output, 'assets'), { recursive: true });
fs.cpSync(path.join(root, 'images'), path.join(output, 'images'), {
  recursive: true,
  filter: source => path.relative(root, source) !== 'images/staff/taino-santana.jpg',
});
console.log('Packaged website-mockup/dist; withheld portrait excluded.');

// Send previously shared explanation links to the church homepage.
fs.writeFileSync(path.join(output, 'demo.html'), '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=index.html"><title>Lakeland Family Church</title></head><body><a href="index.html">Lakeland Family Church</a></body></html>');
