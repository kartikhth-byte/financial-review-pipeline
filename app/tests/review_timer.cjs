// Run with Node from any directory. Synthetic clock and DOM events, no server.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const html = fs.readFileSync(path.join(__dirname, '../pipeline/ui.html'), 'utf8');
const start = html.indexOf('function reviewTimer(');
const end = html.indexOf('async function reviewAttachments(');
assert.ok(start >= 0 && end > start);

let now = 0;
const document = new EventTarget(), window = new EventTarget(), dialog = new EventTarget();
const memory = new Map();
const sessionStorage = {
  setItem(k,v) { memory.set(k,v); },
  getItem(k) { return memory.get(k); },
  removeItem(k) { memory.delete(k); }
};
const makeTimer = new Function('document', 'window', 'sessionStorage', 'performance',
  html.slice(start,end) + ';return reviewTimer;')(document,window,sessionStorage,{now:()=>now});

function hide(hidden) {
  document.hidden = hidden;
  document.dispatchEvent(new Event('visibilitychange'));
}
dialog.open = true;
hide(false);
const timer = makeTimer(dialog,'abc');
timer.resume();
now += 200;
hide(true);
now += 2000;
hide(false);
now += 100;
dialog.open = false;
dialog.dispatchEvent(new Event('close'));
now += 1500;
dialog.open = true;
timer.resume();
now += 30;
assert.equal(timer.stop(),330);
now += 400;
timer.resume();
now += 10;
assert.equal(timer.stop(),340);
timer.done();
assert.equal(memory.size,0);
console.log('PASS. Counted 340 ms visible. Excluded hidden, deferred and submission time.');
