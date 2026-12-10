'use strict';

const ui = Object.fromEntries(
  Array.from(document.querySelectorAll('[id]'), (element) => [element.id, element]),
);
const seenStorageKey = 'nj-campus-vlogs-pages-seen-v1';
const playerReadyTimeout = 12000;
const feedTimeout = 12000;
const refreshInterval = 5 * 60 * 1000;
const cohortLabels = Object.freeze({ 'year-1': '大一', 'year-2': '大二', 'age-18-20': '18–20 岁' });
const updateTimeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  month: 'numeric',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});
const state = {
  library: new Map(),
  queue: [],
  cursor: 0,
  seen: new Set(),
};

let loadingLibrary = false;
let embedTimer;
let toastTimer;
let lastWheelAt = 0;
let touchStart = null;

try {
  const saved = JSON.parse(localStorage.getItem(seenStorageKey));
  if (Array.isArray(saved)) state.seen = new Set(saved);
} catch {
  // Viewing is available when browser storage is disabled.
}

function prepareVideo(video) {
  if (!Object.hasOwn(cohortLabels, video?.cohort)) return null;
  try {
    const url = new URL(video?.url);
    const isDouyin = /^(?:(?:www|m|v)\.)?(?:ies)?douyin\.com$/i.test(url.hostname);
    if (url.protocol !== 'https:' || !isDouyin || url.username || url.password) return null;
    const videoId = url.pathname.match(/^\/(?:share\/)?(?:video|note)\/(\d{15,22})\/?$/)?.[1]
      || url.searchParams.get('modal_id')
      || url.searchParams.get('vid');
    const embedId = /^\d{15,22}$/.test(videoId ?? '') ? videoId : null;
    const autoAddedAt = video.source === 'auto' ? Date.parse(video.addedAt) || 0 : 0;
    return { ...video, key: embedId || url.href, url: url.href, embedId, autoAddedAt };
  } catch {
    return null;
  }
}

function shuffle(items) {
  const copy = [...items];
  for (let index = copy.length - 1; index > 0; index--) {
    const otherIndex = Math.floor(Math.random() * (index + 1));
    [copy[index], copy[otherIndex]] = [copy[otherIndex], copy[index]];
  }
  return copy;
}

function comparePriority(first, second) {
  return Number(Boolean(second.pinned)) - Number(Boolean(first.pinned))
    || second.autoAddedAt - first.autoAddedAt;
}

function makeQueue(previousKey) {
  const shuffled = shuffle(state.library.values()).sort((first, second) => (
    Number(state.seen.has(first.key)) - Number(state.seen.has(second.key))
    || comparePriority(first, second)
  ));
  if (shuffled.length > 1 && shuffled[0].key === previousKey) shuffled.push(shuffled.shift());
  return shuffled;
}

function showToast(message) {
  clearTimeout(toastTimer);
  ui.toast.textContent = message;
  ui.toast.classList.add('show');
  toastTimer = setTimeout(() => ui.toast.classList.remove('show'), 2200);
}

function showPlayerMessage(message, { loading = false, fallback = '', retry = false } = {}) {
  ui.playerStatus.textContent = message;
  ui.spinner.hidden = !loading;
  ui.retryButton.hidden = !retry;
  ui.fallbackLink.hidden = !fallback;
  if (fallback) ui.fallbackLink.href = fallback;
  else ui.fallbackLink.removeAttribute('href');
  ui.playerMessage.hidden = false;
}

function updateNavigation() {
  const current = state.queue[state.cursor];
  const count = state.library.size;
  ui.feedCounter.textContent = count ? `第 ${(state.cursor % count) + 1} / ${count} 条` : '片库为空';
  ui.prevBtn.disabled = state.cursor === 0;
  ui.nextBtn.disabled = count === 0 || (count === 1 && state.library.has(current?.key));
}

function renderVideo() {
  const video = state.queue[state.cursor];
  if (!video) return;

  updateNavigation();
  ui.copyCurrentBtn.disabled = false;
  ui.openDouyinLink.href = video.url;
  ui.openDouyinLink.removeAttribute('aria-disabled');

  const needsReview = video.review === 'metadata';
  ui.captionTitle.textContent = needsReview ? '片名待核对' : video.title || '校园日常 Vlog';
  const tag = needsReview ? '视频信息以抖音原片为准' : [video.tag, cohortLabels[video.cohort]].filter(Boolean).join(' · ');
  ui.captionTag.textContent = tag || '';
  ui.captionTag.hidden = !tag;
  const author = video.author === '@抖音女大博主' ? '作者待核实' : video.author;
  ui.captionAuthor.textContent = needsReview ? '' : [author, video.duration].filter(Boolean).join(' · ');
  const fans = String(video.fans ?? '').trim();
  const showFans = !needsReview && /\d/.test(fans);
  ui.captionFans.hidden = !showFans;
  ui.captionFans.textContent = showFans ? `粉丝 ${fans}` : '';
  ui.captionFans.classList.toggle('low', Boolean(video.under1k));

  if (!state.seen.has(video.key) && state.seen.size >= state.library.size) state.seen.clear();
  state.seen.add(video.key);
  try {
    localStorage.setItem(seenStorageKey, JSON.stringify([...state.seen]));
  } catch {
    // Viewing is available when browser storage is disabled.
  }

  clearTimeout(embedTimer);
  ui.iframeMount.replaceChildren();
  if (!video.embedId) {
    showPlayerMessage('这条链接需在抖音打开。', { fallback: video.url });
    return;
  }

  showPlayerMessage('正在加载视频画面…', { loading: true, fallback: video.url });
  const playerUrl = new URL('https://open.douyin.com/player/video');
  playerUrl.searchParams.set('vid', video.embedId);
  playerUrl.searchParams.set('autoplay', '1');

  const iframe = document.createElement('iframe');
  iframe.className = 'player-iframe';
  iframe.title = `抖音视频 · ${ui.captionTitle.textContent}`;
  iframe.allow = 'autoplay; fullscreen; encrypted-media; picture-in-picture';
  iframe.allowFullscreen = true;
  iframe.referrerPolicy = 'strict-origin-when-cross-origin';
  iframe.src = playerUrl.href;
  iframe.addEventListener('load', () => {
    if (iframe.parentElement !== ui.iframeMount) return;
    clearTimeout(embedTimer);
    ui.playerMessage.hidden = true;
  }, { once: true });

  embedTimer = setTimeout(() => {
    showPlayerMessage('播放器加载较慢，可以在抖音打开原片。', { fallback: video.url });
  }, playerReadyTimeout);
  ui.iframeMount.append(iframe);
}

function move(direction) {
  const current = state.queue[state.cursor];
  if (!current) return;
  let destination = state.cursor + direction;
  if (destination < 0) return;
  if (destination === state.queue.length) {
    if (ui.nextBtn.disabled) return;
    state.seen.clear();
    state.queue.push(...makeQueue(current.key));
  }
  if (!state.library.has(current.key)) {
    state.queue.splice(state.cursor, 1);
    if (direction > 0) destination--;
  }
  state.cursor = destination;
  renderVideo();
}

function updateLibraryTime(value) {
  const date = new Date(typeof value === 'string' ? value : NaN);
  if (Number.isNaN(date.getTime())) {
    ui.libraryUpdatedAt.hidden = true;
    return;
  }
  ui.libraryUpdatedAt.dateTime = date.toISOString();
  ui.libraryUpdatedAt.textContent = `更新 ${updateTimeFormat.format(date)}`;
  ui.libraryUpdatedAt.hidden = false;
}

function applyLibrary(videos) {
  const library = new Map();
  const hidden = new Set();
  for (const item of videos) {
    const video = prepareVideo(item);
    if (!video) continue;
    if (video.review === 'hidden') hidden.add(video.key);
    else if (!library.has(video.key)) library.set(video.key, video);
  }
  for (const key of hidden) library.delete(key);

  const current = state.queue[state.cursor];
  const additions = [...library.values()]
    .filter((video) => video.key !== current?.key && !state.library.has(video.key) && !state.seen.has(video.key))
    .sort(comparePriority);
  state.library = library;
  state.seen = new Set([...state.seen].filter((key) => library.has(key)));

  if (!current) {
    if (!library.size) {
      ui.feedCounter.textContent = '片库为空';
      showPlayerMessage('暂时没有符合收录条件的视频。', { retry: true });
      return;
    }
    if (state.seen.size === library.size) state.seen.clear();
    state.queue = makeQueue();
    state.cursor = 0;
    renderVideo();
    return;
  }

  const keepAvailable = (items) => items.map((video) => library.get(video.key)).filter(Boolean);
  const history = keepAvailable(state.queue.slice(0, state.cursor));
  const upcoming = keepAvailable(state.queue.slice(state.cursor + 1));
  state.queue = [...history, library.get(current.key) ?? current, ...additions, ...upcoming];
  state.cursor = history.length;
  updateNavigation();
  if (additions.length) showToast(`片库新增 ${additions.length} 条`);
}

async function loadLibrary() {
  if (loadingLibrary) return;
  loadingLibrary = true;
  if (!state.queue.length) {
    showPlayerMessage('正在加载片库…', { loading: true });
    ui.feedCounter.textContent = '正在准备视频…';
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), feedTimeout);
  try {
    const response = await fetch('./videos.json', { cache: 'no-cache', signal: controller.signal });
    if (!response.ok) throw new Error('片库请求失败');
    const data = await response.json();
    if (!Array.isArray(data.videos)) throw new Error('片库格式无效');
    applyLibrary(data.videos);
    updateLibraryTime(data.updatedAt);
  } catch {
    if (!state.queue.length) {
      ui.feedCounter.textContent = '片库加载失败';
      showPlayerMessage('暂时无法加载片库，请重试。', { retry: true });
    }
  } finally {
    clearTimeout(timer);
    loadingLibrary = false;
  }
}

ui.nextBtn.addEventListener('click', () => move(1));
ui.prevBtn.addEventListener('click', () => move(-1));
ui.retryButton.addEventListener('click', loadLibrary);

ui.copyCurrentBtn.addEventListener('click', async () => {
  const video = state.queue[state.cursor];
  if (!video) return;
  try {
    await navigator.clipboard.writeText(video.url);
    showToast('视频链接已复制');
  } catch {
    showToast('复制失败，可打开原片后复制链接');
  }
});

window.addEventListener('wheel', (event) => {
  if (event.ctrlKey || Math.abs(event.deltaY) < 28 || Date.now() - lastWheelAt < 520) return;
  lastWheelAt = Date.now();
  move(Math.sign(event.deltaY));
}, { passive: true });

window.addEventListener('keydown', (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.repeat) return;
  if (['ArrowDown', 'PageDown', 'j', 'J'].includes(event.key)) {
    event.preventDefault();
    move(1);
  } else if (['ArrowUp', 'PageUp', 'k', 'K'].includes(event.key)) {
    event.preventDefault();
    move(-1);
  }
});

ui.captionBar.addEventListener('touchstart', (event) => {
  const touch = event.touches.length === 1 && event.touches[0];
  touchStart = touch ? { x: touch.clientX, y: touch.clientY } : null;
}, { passive: true });

ui.captionBar.addEventListener('touchend', (event) => {
  if (!touchStart) return;
  const start = touchStart;
  touchStart = null;
  const touch = event.changedTouches[0];
  if (!touch) return;
  const vertical = start.y - touch.clientY;
  const horizontal = Math.abs(start.x - touch.clientX);
  if (Math.abs(vertical) > 42 && Math.abs(vertical) > horizontal * 1.2) move(Math.sign(vertical));
}, { passive: true });

ui.captionBar.addEventListener('touchcancel', () => { touchStart = null; });

function refreshVisibleLibrary() {
  if (document.visibilityState === 'visible') void loadLibrary();
}

document.addEventListener('visibilitychange', refreshVisibleLibrary);
setInterval(refreshVisibleLibrary, refreshInterval);
void loadLibrary();
