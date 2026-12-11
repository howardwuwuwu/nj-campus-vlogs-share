// Read the original video's visible public author card in a fresh, unauthenticated browser.
const { spawn } = require('node:child_process');
const { setTimeout: delay } = require('node:timers/promises');

const [binary, directory, id] = process.argv.slice(2);
if (!/^\d{19}$/.test(id)) process.exit(1);

const url = 'https://www.douyin.com/video/' + id;
const browser = spawn(binary, [
  '--headless', '--no-first-run', '--no-default-browser-check', '--disable-dev-shm-usage',
  '--remote-debugging-pipe', '--user-data-dir=' + directory, 'about:blank',
], { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
const pending = new Map();
let nextId = 0;
let buffer = '';
function command(method, params = {}, sessionId) {
  const id = ++nextId;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0');
  });
}
browser.stdio[4].setEncoding('utf8');
browser.stdio[4].on('data', data => {
  buffer += data;
  let end;
  while ((end = buffer.indexOf('\0')) >= 0) {
    const message = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    const waiter = pending.get(message.id);
    if (!waiter) continue;
    pending.delete(message.id);
    if (message.error) waiter.reject(new Error(message.error.message));
    else waiter.resolve(message.result);
  }
});
function stop(error) {
  for (const { reject } of pending.values()) reject(error);
  pending.clear();
}
browser.on('error', stop);
browser.on('exit', () => stop(new Error('Browser closed')));
browser.stdio[3].on('error', stop);

function readCard() {
  const root = document.querySelector('[data-e2e="video-detail"]');
  const card = root?.querySelector('[data-e2e="related-video"] [data-e2e="user-info"]');
  if (!card) return null;
  const links = [...card.querySelectorAll('a[href]')].filter(a => {
    const url = new URL(a.href);
    return url.origin === 'https://www.douyin.com' && /^\/user\/[\w-]{8,160}\/?$/.test(url.pathname);
  });
  if (new Set(links.map(a => a.href.replace(/\/$/, ''))).size !== 1) return null;
  const name = links.map(a => a.innerText.trim()).find(Boolean);
  const stat = card.innerText.match(/粉丝\s*[：:]?\s*([\d,.]+[万亿]?)\s*获赞/);
  if (!name || !stat) return null;
  const time = root.querySelector('[data-e2e="video-publish-time"]')?.innerText || '';
  const date = time.match(/(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})/);
  return {
    url: location.href, title: document.title, name, count: stat[1],
    profile: links[0].href.replace(/\/$/, ''),
    date: date ? [date[1], date[2].padStart(2, '0'), date[3].padStart(2, '0')].join('-') : null,
  };
}

async function read() {
  const { targetId } = await command('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await command('Target.attachToTarget', { targetId, flatten: true });
  await command('Page.navigate', { url }, sessionId);
  const end = Date.now() + 13000;
  while (Date.now() < end) {
    try {
      const { result } = await command('Runtime.evaluate', {
        expression: '(' + readCard.toString() + ')()', returnByValue: true,
      }, sessionId);
      if (result.value) return result.value;
    } catch { /* Normal navigations can replace the evaluation context. */ }
    await delay(300);
  }
  return null;
}

const deadline = setTimeout(() => browser.kill('SIGKILL'), 17500);
read().then(result => { if (result) process.stdout.write(JSON.stringify(result)); })
  .catch(() => {}).finally(() => {
    clearTimeout(deadline);
    browser.kill('SIGKILL');
  });
