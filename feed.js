'use strict';

const ui = Object.fromEntries(
  Array.from(document.querySelectorAll('[id]'), (element) => [element.id, element]),
);
const seenStorageKey = 'nj-campus-vlogs-pages-seen-v1';
const playerReadyTimeout = 12000;
const feedTimeout = 12000;
const state = {
  library: [],
  queue: [],
  cursor: 0,
  seen: new Set(),
};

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
  if (video?.review === 'hidden') return null;
  try {
    const url = new URL(video?.url);
    const isDouyin = /^(?:(?:www|m|v)\.)?(?:ies)?douyin\.com$/i.test(url.hostname);
    if (url.protocol !== 'https:' || !isDouyin || url.username || url.password) return null;
    const videoId = url.pathname.match(/^\/(?:share\/)?(?:video|note)\/(\d{15,22})\/?$/)?.[1]
      || url.searchParams.get('modal_id')
      || url.searchParams.get('vid');
    const embedId = /^\d{15,22}$/.test(videoId ?? '') ? videoId : null;
    return { ...video, key: embedId || url.href, url: url.href, embedId };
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

function makeQueue(previousKey) {
  const shuffled = shuffle(state.library).sort((first, second) => (
    Number(state.seen.has(first.key)) - Number(state.seen.has(second.key))
    || Number(Boolean(second.pinned)) - Number(Boolean(first.pinned))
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

function renderVideo() {
  const video = state.queue[state.cursor];
  if (!video) return;

  const index = (state.cursor % state.library.length) + 1;
  ui.feedCounter.textContent = `第 ${index} / ${state.library.length} 条`;
  ui.prevBtn.disabled = state.cursor === 0;
  ui.nextBtn.disabled = state.library.length < 2;
  ui.copyCurrentBtn.disabled = false;
  ui.openDouyinLink.href = video.url;
  ui.openDouyinLink.removeAttribute('aria-disabled');

  const needsReview = video.review === 'metadata';
  ui.captionTitle.textContent = needsReview ? '片名待核对' : video.title || '校园日常 Vlog';
  ui.captionTag.textContent = needsReview ? '视频信息以抖音原片为准' : video.tag || '南京高校 · 校园日常';
  const author = video.author === '@抖音女大博主' ? '作者待核实' : video.author;
  ui.captionAuthor.textContent = needsReview ? '' : [author, video.duration].filter(Boolean).join(' · ');
  const fans = String(video.fans ?? '').trim();
  const showFans = !needsReview && /\d/.test(fans);
  ui.captionFans.hidden = !showFans;
  ui.captionFans.textContent = showFans ? `粉丝 ${fans}` : '';
  ui.captionFans.classList.toggle('low', Boolean(video.under1k));

  if (!state.seen.has(video.key) && state.seen.size >= state.library.length) state.seen.clear();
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
  if (state.library.length < 2) return;
  const destination = state.cursor + direction;
  if (destination < 0) return;
  if (destination === state.queue.length) {
    state.seen.clear();
    state.queue.push(...makeQueue(state.queue[state.cursor].key));
  }
  state.cursor = destination;
  renderVideo();
}

async function loadLibrary() {
  showPlayerMessage('正在加载片库…', { loading: true });
  ui.feedCounter.textContent = '正在准备视频…';
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), feedTimeout);
  try {
    const response = await fetch('./videos.json', { signal: controller.signal });
    if (!response.ok) throw new Error('片库请求失败');
    const data = await response.json();
    if (!Array.isArray(data.videos)) throw new Error('片库格式无效');
    const uniqueVideos = new Map();
    for (const item of data.videos) {
      const video = prepareVideo(item);
      if (video && !uniqueVideos.has(video.key)) uniqueVideos.set(video.key, video);
    }
    state.library = [...uniqueVideos.values()];
    if (!state.library.length) {
      ui.feedCounter.textContent = '片库为空';
      showPlayerMessage('片库暂时没有可用视频。', { retry: true });
      return;
    }
    state.seen = new Set([...state.seen].filter((key) => uniqueVideos.has(key)));
    if (state.seen.size === state.library.length) state.seen.clear();
    state.queue = makeQueue();
    state.cursor = 0;
    renderVideo();
  } catch {
    ui.feedCounter.textContent = '片库加载失败';
    showPlayerMessage('暂时无法加载片库，请重试。', { retry: true });
  } finally {
    clearTimeout(timer);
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
void loadLibrary();
