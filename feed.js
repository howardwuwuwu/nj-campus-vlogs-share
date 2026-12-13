'use strict';

const ui = Object.fromEntries(
  Array.from(document.querySelectorAll('[id]'), (element) => [element.id, element]),
);
const viewName = new URLSearchParams(location.search).get('view');
const pageView = ['campus', 'dating'].includes(viewName) ? viewName : 'preferred';
const preferredFeed = pageView === 'preferred';
const seenStorageKey = 'nj-campus-vlogs-pages-seen-v1';
const seenAuthorsKey = 'nj-campus-vlogs-seen-authors-v1';
const playerReadyTimeout = 12000;
const feedTimeout = 12000;
const refreshInterval = 5 * 60 * 1000;
const exhaustedRefreshInterval = 60 * 1000;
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
  history: [],
  historyIndex: -1,
  current: null,
  seen: new Set(),
  seenAuthors: new Set(),
  ageOnly: false,
  replaying: false,
  replayQueue: [],
};

let loadingLibrary = false;
let lastLibraryCheck = 0;
let libraryCheckFailed = false;
let embedTimer;
let toastTimer;
let lastWheelAt = 0;
let touchStart = null;
let authorDatabase;
let pendingSelection = Promise.resolve();

function readHistory(storageName, key, target) {
  try {
    const saved = JSON.parse(window[storageName].getItem(key));
    if (Array.isArray(saved)) {
      for (const value of saved) if (typeof value === 'string') target.add(value);
    }
  } catch {
    // Continue with the current tab's history when storage is unavailable.
  }
}

function readSeen() {
  readHistory('localStorage', seenStorageKey, state.seen);
  if (preferredFeed) {
    readHistory('localStorage', 'nj-dating-opened-v1', state.seen);
    readHistory('localStorage', seenAuthorsKey, state.seenAuthors);
    readHistory('sessionStorage', seenAuthorsKey, state.seenAuthors);
  }
}

function saveHistory(storageName, key, values) {
  try { window[storageName].setItem(key, JSON.stringify([...values])); }
  catch { /* Keep the in-memory record if storage is unavailable. */ }
}

function prepareVideo(video) {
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

function validAuthorKey(key) {
  return typeof key === 'string' && /^(?:profile:[\w-]{1,200}|work:\d{19})$/.test(key);
}

function profileAgeMatch(post) {
  const stamp = post.profileAgeCheckedAt;
  if (typeof post.profileAge18To20 !== 'boolean' || typeof stamp !== 'string'
      || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(stamp)) return null;
  const instant = Date.parse(stamp);
  if (!Number.isFinite(instant) || instant > Date.now()
      || new Date(instant).toISOString().replace('.000Z', 'Z') !== stamp) return null;
  return post.profileAge18To20;
}

function preparePreferredPost(post) {
  if (typeof post?.id !== 'string' || !/^\d{19}$/.test(post.id) || !validAuthorKey(post.authorKey)
      || !Number.isInteger(post.followers) || post.followers < 0 || post.followers >= 5000
      || !['archive', 'indexed', 'official'].includes(post.followersSource)) return null;
  const aliases = Array.isArray(post.authorAliases) ? post.authorAliases.filter(validAuthorKey) : [];
  return {
    ...post, key: post.id, embedId: post.id, url: 'https://www.douyin.com/video/' + post.id,
    age18To20Female: post.age18To20 === true,
    identities: [post.authorKey, 'work:' + post.id, ...aliases],
  };
}

// Keep every known work/profile alias when a creator's identifier is upgraded.
function groupByAuthor(library) {
  const byIdentity = new Map();
  for (const video of library.values()) {
    const existing = new Set(video.identities.map(key => byIdentity.get(key)).filter(Boolean));
    const group = existing.values().next().value || new Set();
    for (const previous of existing) {
      if (previous !== group) for (const key of previous) group.add(key);
    }
    for (const key of video.identities) group.add(key);
    for (const key of group) byIdentity.set(key, group);
  }
  for (const video of library.values()) video.authorGroup = byIdentity.get(video.authorKey);
}

function migrateAuthorHistory() {
  for (const group of new Set([...state.library.values()].map(video => video.authorGroup))) {
    if ([...group].some(key => state.seenAuthors.has(key)
        || (key.startsWith('work:') && state.seen.has(key.slice(5))))) {
      for (const key of group) state.seenAuthors.add(key);
    }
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
  if (preferredFeed) {
    const firstProfileAge = profileAgeMatch(first);
    const secondProfileAge = profileAgeMatch(second);
    const firstScore = Number(firstProfileAge ?? first.age18To20Female) + Number(first.student === true);
    const secondScore = Number(secondProfileAge ?? second.age18To20Female) + Number(second.student === true);
    return secondScore - firstScore || Number(secondProfileAge === true) - Number(firstProfileAge === true);
  }
  return Number(Boolean(second.pinned)) - Number(Boolean(first.pinned))
    || second.autoAddedAt - first.autoAddedAt;
}

function matchesFilter(video) {
  return Boolean(video) && (!state.ageOnly || video.age18To20Female === true);
}

function selectedVideos() {
  return [...state.library.values()].filter(matchesFilter);
}

function unseenVideos() {
  if (preferredFeed) {
    const representatives = new Map();
    for (const video of selectedVideos()) {
      if (state.seenAuthors.has(video.authorKey)) continue;
      const other = representatives.get(video.authorGroup);
      if (!other || comparePriority(video, other) < 0) representatives.set(video.authorGroup, video);
    }
    return [...representatives.values()];
  }
  return selectedVideos().filter((video) => !state.seen.has(video.key));
}

function previousIndex() {
  if (!state.current) return -1;
  let index = state.historyIndex - 1;
  while (index >= 0 && !matchesFilter(state.library.get(state.history[index]))) index--;
  return index;
}

function showToast(message) {
  clearTimeout(toastTimer);
  ui.toast.textContent = message;
  ui.toast.classList.add('show');
  toastTimer = setTimeout(() => ui.toast.classList.remove('show'), 2200);
}

function showPlayerMessage(message, { loading = false, fallback = '', retry = false, replay = false } = {}) {
  ui.playerStatus.textContent = message;
  ui.spinner.hidden = !loading;
  ui.retryButton.hidden = !retry;
  ui.replayStartBtn.hidden = !replay;
  ui.fallbackLink.hidden = !fallback;
  if (fallback) ui.fallbackLink.href = fallback;
  else ui.fallbackLink.removeAttribute('href');
  ui.playerMessage.hidden = false;
}

function updateNavigation() {
  const available = selectedVideos();
  const remaining = unseenVideos().length;
  const canReplay = !preferredFeed && available.length > 0;
  const replayOnly = state.replaying && remaining === 0;
  const singleReplay = replayOnly && available.length === 1;
  const nextLabel = preferredFeed ? '下一位' : singleReplay ? '重播' : '下一条';
  ui.feedCounter.textContent = preferredFeed ? `还有 ${remaining} 位未看作者`
    : `${state.replaying ? '回看中 · ' : ''}未看 ${remaining} 条`;
  ui.prevBtn.disabled = previousIndex() < 0;
  ui.nextBtn.disabled = remaining === 0 && !(state.replaying && canReplay);
  ui.nextBtn.setAttribute('aria-label', nextLabel);
  ui.nextBtn.title = `${nextLabel}（↓）`;
  ui.nextRailLabel.textContent = nextLabel;
  ui.feedNotice.hidden = !state.current || (remaining > 0 && !state.replaying);
  ui.checkNewBtn.disabled = loadingLibrary;
  ui.replayToggleBtn.hidden = !state.replaying && !canReplay;
  ui.replayToggleBtn.textContent = state.replaying ? '退出回看' : '回看已有视频';
  const status = loadingLibrary ? '正在检查新片…'
    : libraryCheckFailed ? '暂时无法检查新片。'
      : preferredFeed ? '符合偏好的作者都看过了。有新作者时可继续刷。'
      : state.replaying ? (remaining > 0 ? '有新片，下一条优先播放。' : '正在回看已有视频。')
        : state.ageOnly ? '已看完这个分类。' : '已看完当前片库。';
  if (ui.feedStatus.textContent !== status) ui.feedStatus.textContent = status;
}

function updateProfileLink(url) {
  const valid = preferredFeed && typeof url === 'string'
    && /^https:\/\/www\.douyin\.com\/user\/[A-Za-z0-9_-]{8,160}\/?$/.test(url);
  ui.preferredProfile.hidden = !valid;
  if (valid) ui.preferredProfile.href = url;
  else ui.preferredProfile.removeAttribute('href');
}

function updateCaption(video) {
  const needsReview = video.review === 'metadata';
  ui.captionTitle.textContent = needsReview ? '片名待核对' : video.title || '校园日常 Vlog';
  const tag = preferredFeed ? (video.student ? '南京 · 大学生' : '南京')
    : needsReview ? '视频信息以抖音原片为准' : video.tag;
  ui.captionTag.textContent = tag || '';
  ui.captionTag.hidden = !tag;
  ui.captionAgeLabel.hidden = video.age18To20Female !== true;
  if (preferredFeed) {
    const sources = [];
    if (profileAgeMatch(video) === true) {
      const date = new Date(video.profileAgeCheckedAt).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' });
      sources.push('主页核对时 18–20 岁 · ' + date);
    }
    if (video.age18To20Female) sources.push('发布时 18–20 岁');
    ui.captionAgeLabel.textContent = sources.join(' · ');
    ui.captionAgeLabel.hidden = sources.length === 0;
  }
  const author = video.author === '@抖音女大博主' ? '作者待核实' : video.author;
  ui.captionAuthor.textContent = needsReview ? '' : [author, video.duration].filter(Boolean).join(' · ');
  updateProfileLink(video.profileUrl);
  if (preferredFeed) {
    const date = typeof video.followersAsOf === 'string'
      ? video.followersAsOf.match(/^\d{4}-\d{2}-\d{2}/)?.[0] : '';
    const source = { archive: '片库记录', indexed: '公开页面记录', official: '抖音页面记录' }[video.followersSource];
    ui.captionFans.hidden = false;
    ui.captionFans.textContent = `粉丝 ${video.followers.toLocaleString('zh-CN')} · ${source}${date ? ' ' + date : '（日期未知）'}`;
    ui.captionFans.classList.toggle('low', video.followers < 1000);
    return;
  }
  const fans = String(video.fans ?? '').trim();
  const showFans = !needsReview && /\d/.test(fans);
  ui.captionFans.hidden = !showFans;
  ui.captionFans.textContent = showFans ? `粉丝 ${fans}` : '';
  ui.captionFans.classList.toggle('low', Boolean(video.under1k));
}

function renderVideo(video) {
  state.current = video;
  ui.captionBar.hidden = false;
  updateNavigation();
  ui.copyCurrentBtn.disabled = false;
  ui.openDouyinLink.href = video.url;
  ui.openDouyinLink.removeAttribute('aria-disabled');
  updateCaption(video);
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

function addToHistory(video) {
  state.historyIndex = state.history.push(video.key) - 1;
  renderVideo(video);
}

function stopReplay() {
  state.replaying = false;
  state.replayQueue = [];
}

function playReplay() {
  const keys = selectedVideos().map((video) => video.key);
  state.replayQueue = state.replayQueue.filter((key) => matchesFilter(state.library.get(key)));
  if (!state.replayQueue.length) state.replayQueue = shuffle(keys);
  if (keys.length > 1 && state.replayQueue[0] === state.current?.key) {
    if (state.replayQueue.length === 1) state.replayQueue = shuffle(keys);
    if (state.replayQueue[0] === state.current.key) state.replayQueue.push(state.replayQueue.shift());
  }
  const video = state.library.get(state.replayQueue.shift());
  if (video) addToHistory(video);
  return Boolean(video);
}

function chooseUnseen(whenIdle) {
  if (whenIdle && state.current) return null;
  readSeen();
  if (preferredFeed) migrateAuthorHistory();
  return shuffle(unseenVideos()).sort(comparePriority)[0];
}

// A read/write transaction reserves a creator atomically on browsers without
// Web Locks and preserves receipts if the localStorage quota becomes unavailable.
function openAuthorDatabase() {
  if (authorDatabase) return authorDatabase;
  authorDatabase = new Promise(resolve => {
    try {
      const request = window.indexedDB.open(seenAuthorsKey, 1);
      request.onupgradeneeded = () => request.result.createObjectStore('seen');
      request.onsuccess = () => resolve(request.result);
      request.onerror = request.onblocked = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
  return authorDatabase;
}

async function claimPreferred(whenIdle) {
  const database = await openAuthorDatabase();
  if (!database) return chooseUnseen(whenIdle);
  try {
    return await new Promise((resolve, reject) => {
      const transaction = database.transaction('seen', 'readwrite');
      const store = transaction.objectStore('seen');
      const request = store.getAllKeys();
      let selected;
      request.onsuccess = () => {
        const persisted = new Set(request.result);
        for (const key of persisted) state.seenAuthors.add(key);
        selected = chooseUnseen(whenIdle);
        const receipts = new Set(state.seenAuthors);
        if (selected) for (const key of selected.authorGroup) receipts.add(key);
        for (const key of receipts) if (!persisted.has(key)) store.put(1, key);
      };
      transaction.oncomplete = () => resolve(selected);
      transaction.onabort = transaction.onerror = () => reject(transaction.error);
    });
  } catch {
    return chooseUnseen(whenIdle);
  }
}

async function playUnseen(whenIdle = false) {
  async function pickVideo() {
    const video = preferredFeed ? await claimPreferred(whenIdle) : chooseUnseen(whenIdle);
    if (preferredFeed) {
      if (video) for (const key of video.authorGroup) state.seenAuthors.add(key);
      saveHistory('localStorage', seenAuthorsKey, state.seenAuthors);
      saveHistory('sessionStorage', seenAuthorsKey, state.seenAuthors);
    }
    if (!video) return false;
    state.seen.add(video.key);
    saveHistory('localStorage', seenStorageKey, state.seen);
    stopReplay();
    addToHistory(video);
    return true;
  }

  // Coordinate campus and preferred views because they share the played-video ledger.
  if (navigator.locks?.request) return navigator.locks.request(seenStorageKey, pickVideo);
  const selection = pendingSelection.then(pickVideo);
  pendingSelection = selection.catch(() => {});
  return selection;
}

async function move(direction) {
  if (direction < 0) {
    const index = previousIndex();
    if (index >= 0) {
      state.historyIndex = index;
      renderVideo(state.library.get(state.history[index]));
    }
    return;
  }

  if (!await playUnseen()) {
    if (!state.replaying || !playReplay()) updateNavigation();
    if (Date.now() - lastLibraryCheck >= exhaustedRefreshInterval) void loadLibrary();
  }
}

async function startReplay() {
  if (preferredFeed || !selectedVideos().length) return;
  state.replaying = true;
  await move(1);
}

function showEmptySelection() {
  if (preferredFeed) {
    const authorCount = new Set([...state.library.values()].map(video => video.authorGroup)).size;
    const message = authorCount
      ? `片库里符合偏好的 ${authorCount} 位作者，你都刷过了。新作者入库后会自动出现。`
      : '暂时没有符合偏好的新作者。可以稍后检查更新。';
    showPlayerMessage(message, { retry: true });
    return;
  }
  const canReplay = selectedVideos().length > 0;
  let message;
  if (canReplay) {
    message = state.ageOnly ? '已看完这个分类。新片入库后会自动出现。'
      : '已看完当前片库。新片入库后会自动出现。';
  } else {
    message = state.ageOnly ? '暂未收录年龄范围可核实的 18–20 岁女生视频。' : '暂时没有符合收录条件的视频。';
  }
  showPlayerMessage(message, { retry: true, replay: canReplay });
}

function clearCurrentVideo() {
  state.current = null;
  clearTimeout(embedTimer);
  ui.iframeMount.replaceChildren();
  ui.captionBar.hidden = true;
  ui.copyCurrentBtn.disabled = true;
  ui.openDouyinLink.removeAttribute('href');
  ui.openDouyinLink.setAttribute('aria-disabled', 'true');
  updateProfileLink(null);
}

async function selectFilter(ageOnly) {
  if (state.ageOnly === ageOnly) return;
  state.ageOnly = ageOnly;
  ui.allVideosBtn.setAttribute('aria-pressed', String(!ageOnly));
  ui.ageVideosBtn.setAttribute('aria-pressed', String(ageOnly));
  stopReplay();

  if (!matchesFilter(state.current)) {
    clearCurrentVideo();
    showEmptySelection();
    await playUnseen(true);
  }
  updateNavigation();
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

async function applyLibrary(videos) {
  const library = new Map();
  const hidden = new Set();
  for (const item of videos) {
    const video = preferredFeed ? preparePreferredPost(item) : prepareVideo(item);
    if (!video) continue;
    if (video.review === 'hidden') hidden.add(video.key);
    else if (!library.has(video.key)) library.set(video.key, video);
  }
  for (const key of hidden) library.delete(key);

  readSeen();
  const previousAuthors = preferredFeed ? new Set([...state.library.values()].map(video => video.authorKey)) : null;
  if (preferredFeed) groupByAuthor(library);
  const additions = [...library.values()].filter((video) => matchesFilter(video)
    && !state.library.has(video.key) && !state.seen.has(video.key));
  state.library = library;
  if (preferredFeed) migrateAuthorHistory();
  const updated = state.current && library.get(state.current.key);
  if (state.current && (preferredFeed || state.ageOnly) && !matchesFilter(updated)) {
    stopReplay();
    clearCurrentVideo();
  } else if (updated) {
    state.current = updated;
    updateCaption(updated);
  }
  if (!state.current) {
    await playUnseen(true);
    if (!state.current) showEmptySelection();
  } else if (preferredFeed) {
    const fresh = unseenVideos().filter(video => !previousAuthors.has(video.authorKey));
    if (fresh.length) showToast(`新增 ${fresh.length} 位未看作者`);
  } else if (additions.length) {
    showToast(`新增 ${additions.length} 条，往下刷查看`);
  }
}

async function loadLibrary() {
  if (loadingLibrary) return;
  loadingLibrary = true;
  lastLibraryCheck = Date.now();
  updateNavigation();
  if (!state.current) {
    const canReplay = !preferredFeed && selectedVideos().length > 0;
    showPlayerMessage(canReplay ? '正在检查新片…' : '正在加载片库…', { loading: true, replay: canReplay });
    if (!canReplay) ui.feedCounter.textContent = '正在准备视频…';
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), feedTimeout);
  try {
    const response = await fetch('./videos.json', { cache: 'no-cache', signal: controller.signal });
    if (!response.ok) throw new Error('片库请求失败');
    const data = await response.json();
    const videos = preferredFeed ? data.preferred?.posts : data.videos;
    if (!Array.isArray(videos)) throw new Error('片库格式无效');
    await applyLibrary(videos);
    updateLibraryTime(preferredFeed ? data.preferred.checkedAt : data.updatedAt);
    libraryCheckFailed = false;
  } catch {
    libraryCheckFailed = true;
    if (!state.current) {
      showPlayerMessage('暂时无法加载片库，请重试。', { retry: true, replay: !preferredFeed && selectedVideos().length > 0 });
    }
  } finally {
    clearTimeout(timer);
    loadingLibrary = false;
    updateNavigation();
    if (libraryCheckFailed && !state.current) ui.feedCounter.textContent = '片库加载失败';
  }
}

function startCampusPage() {
  ui.nextBtn.addEventListener('click', () => move(1));
  ui.prevBtn.addEventListener('click', () => move(-1));
  ui.allVideosBtn.addEventListener('click', () => selectFilter(false));
  ui.ageVideosBtn.addEventListener('click', () => selectFilter(true));
  ui.retryButton.addEventListener('click', loadLibrary);
  ui.checkNewBtn.addEventListener('click', loadLibrary);
  ui.replayStartBtn.addEventListener('click', startReplay);
  ui.replayToggleBtn.addEventListener('click', () => {
    if (!state.replaying) return startReplay();
    stopReplay();
    updateNavigation();
  });

  ui.copyCurrentBtn.addEventListener('click', async () => {
    const video = state.current;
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
    if (document.visibilityState !== 'visible') return;
    const interval = unseenVideos().length ? refreshInterval : exhaustedRefreshInterval;
    if (Date.now() - lastLibraryCheck >= interval) void loadLibrary();
  }

  window.addEventListener('storage', (event) => {
    if (event.key !== seenStorageKey && !(preferredFeed && event.key === seenAuthorsKey)) return;
    readSeen();
    if (preferredFeed) migrateAuthorHistory();
    updateNavigation();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && Date.now() - lastLibraryCheck >= 15000) void loadLibrary();
  });
  setInterval(refreshVisibleLibrary, exhaustedRefreshInterval);
  void loadLibrary();
}

function startDatingPage() {
  const openedKey = 'nj-dating-opened-v1';
  const groups = document.querySelectorAll('input[name="audience"]');
  let posts = [];
  let checkedAt;
  let campusWorks;
  let phase = 'loading';
  let opened = new Set();
  let loading = false;
  let lastRequest = 0;

  function readOpened() {
    try {
      const stored = JSON.parse(localStorage.getItem(openedKey));
      if (Array.isArray(stored)) stored.forEach(id => opened.add(id));
    } catch { /* Keep this tab's choices when storage is unavailable. */ }
  }

  function markOpened(id) {
    readOpened();
    opened.add(id);
    try { localStorage.setItem(openedKey, JSON.stringify([...opened])); }
    catch { /* Browsing still works without persistence. */ }
    render();
  }

  function externalLink(url, label) {
    const link = document.createElement('a');
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = label + ' ↗';
    return link;
  }

  function searchLinks(group) {
    const queries = [];
    if (group === 'all') queries.push(['南京 同城 本人 找对象', '搜南京同城征友']);
    if (group === 'preferred' || group === 'student') {
      queries.push(['南京 大学生 本人 想脱单', '搜大学生征友']);
    }
    if (group === 'preferred' || group === 'young') {
      for (const age of [18, 19, 20]) {
        queries.push([`南京 ${age}岁 女生 本人 找对象`, `搜 ${age} 岁女生征友`]);
      }
    }
    ui.douyinSearchLinks.replaceChildren(...queries.map(([query, label]) =>
      externalLink('https://www.douyin.com/search/' + encodeURIComponent(query) + '?type=video', label)));
  }

  function resultRow(post) {
    const item = document.createElement('li');
    const heading = document.createElement('strong');
    const tags = ['南京'];
    if (post.student === true) tags.push('大学生');
    if (post.woman18To20 === true) tags.push('18–20 岁女生');
    heading.textContent = tags.join(' · ') + ' · ' + (post.interest || '本人征友');
    const details = document.createElement('p');
    details.textContent = `发布于 ${post.publishedAt} · 年龄、身份以发布时自述为准` +
      (opened.has(post.id) ? ' · 已点开' : '');
    const links = document.createElement('div');
    links.className = 'dating-actions';
    links.append(externalLink('https://www.douyin.com/video/' + post.id, '看抖音原作'));
    if (/^https:\/\/www\.douyin\.com\/user\/[\w-]+$/.test(post.profileUrl || '')) {
      links.append(externalLink(post.profileUrl, '去作者主页'));
    }
    for (const link of links.children) {
      link.addEventListener('click', () => setTimeout(() => markOpened(post.id), 0));
      link.addEventListener('auxclick', event => {
        if (event.button === 1) setTimeout(() => markOpened(post.id), 0);
      });
    }
    item.append(heading, details, links);
    return item;
  }

  function render() {
    const group = document.querySelector('input[name="audience"]:checked').value;
    searchLinks(group);
    const young = group === 'young';
    ui.campusBrowse.href = young ? '?view=campus&group=young' : '?view=campus';
    const works = campusWorks?.filter(post => !young || post.age18To20Female === true);
    ui.campusShelfTitle.textContent = (young ? '浏览 18–20 岁女生的校园作品' : '浏览南京校园作品') +
      (works ? '（' + works.length + ' 条）' : '');
    if (ui.campusShelf.open) {
      ui.campusWorks.replaceChildren(...(works || []).map(post => {
        const li = document.createElement('li');
        li.append(externalLink(post.url, post.title || '在抖音看原作'));
        return li;
      }));
    }
    ui.retryDating.hidden = phase !== 'error';
    ui.datingChecked.textContent = Number.isFinite(Date.parse(checkedAt))
      ? '上次检索 ' + updateTimeFormat.format(new Date(checkedAt)) : '';
    if (phase !== 'ready') {
      ui.datingStatus.textContent = phase === 'error'
        ? '作品列表暂时无法加载。可以重试，或直接去抖音搜索。' : '正在读取作品…';
      ui.datingResults.replaceChildren();
      return;
    }
    const today = Date.parse(new Intl.DateTimeFormat('sv-SE', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    }).format(new Date()) + 'T00:00:00Z');
    const after = today - (Number(ui.datingPeriod.value) - 1) * 86400000;
    const selected = posts.filter(post => {
      const date = Date.parse(post.publishedAt + 'T00:00:00Z');
      if (!(date >= after && date <= today)) return false;
      if (group === 'student') return post.student === true;
      if (group === 'young') return post.woman18To20 === true;
      if (group === 'preferred') return post.student === true || post.woman18To20 === true;
      return true;
    });
    const visible = selected.filter(post => !ui.hideOpened.checked || !opened.has(post.id));
    const hidden = selected.length - visible.length;
    if (visible.length) {
      ui.datingStatus.textContent = `${visible.length} 条符合条件` + (hidden ? ` · 已隐藏 ${hidden} 条点开过的作品` : '');
    } else if (hidden) {
      ui.datingStatus.textContent = `符合条件的 ${hidden} 条作品你都点开过了。取消“隐藏我点开过的作品”即可回看。`;
    } else {
      ui.datingStatus.textContent = '站内暂时没有符合所选条件的征友作品。可以调整筛选，或用下面的入口去抖音找。';
    }
    ui.datingResults.replaceChildren(...visible.map(resultRow));
  }

  async function load() {
    if (loading) return;
    loading = true;
    lastRequest = Date.now();
    if (phase === 'error') { phase = 'loading'; render(); }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), feedTimeout);
    try {
      const res = await fetch('./videos.json', {cache: 'no-cache', signal: controller.signal});
      if (!res.ok) throw new Error('Could not load directory');
      const {dating, videos} = await res.json();
      if (Array.isArray(videos)) {
        campusWorks = videos.map(prepareVideo).filter(video => video && video.review !== 'hidden' && video.embedId);
      }
      if (!Array.isArray(dating?.posts)) throw new Error('Invalid directory');
      const unique = new Map();
      for (const post of dating.posts) {
        if (/^\d{19}$/.test(post?.id) && /^\d{4}-\d{2}-\d{2}$/.test(post.publishedAt)) {
          unique.set(post.id, post);
        }
      }
      posts = [...unique.values()].sort((a, b) => b.publishedAt.localeCompare(a.publishedAt) || b.id.localeCompare(a.id));
      checkedAt = dating.checkedAt;
      phase = 'ready';
    } catch {
      phase = 'error';
    } finally {
      clearTimeout(timer);
      loading = false;
      render();
    }
  }

  for (const input of [...groups, ui.datingPeriod, ui.hideOpened]) input.addEventListener('change', render);
  ui.campusShelf.addEventListener('toggle', render);
  ui.retryDating.addEventListener('click', load);
  window.addEventListener('storage', event => {
    if (event.key === openedKey) { readOpened(); render(); }
  });
  function refreshIfDue() {
    if (document.visibilityState === 'visible' && Date.now() - lastRequest >= exhaustedRefreshInterval) void load();
  }
  document.addEventListener('visibilitychange', refreshIfDue);
  setInterval(refreshIfDue, exhaustedRefreshInterval);
  readOpened();
  render();
  void load();
}

// BEGIN FRIEND VIEW
// The fragment stays in the browser. The shared collection contains no personal notes or saved state.
async function startJinlingShare() {
  const template = document.getElementById('jinlingShare');
  document.title = '金陵初见 · 好友分享';
  document.querySelector('link[rel=stylesheet]')?.remove();
  document.body.replaceChildren(template.content.cloneNode(true));
  const $ = selector => document.querySelector(selector);
  const unlock = $('#unlock');
  const form = $('form');
  const hint = $('#reason');
  const field = $('form input');
  const normalizeKey = input => {
    const match = input.match(/(?:^|#)([a-f0-9]{32})(?![a-f0-9])/i);
    return match ? match[1].toLowerCase() : '';
  };
  form.onsubmit = e => {
    e.preventDefault();
    const key = normalizeKey(field.value.trim());
    if (!key || key === normalizeKey(location.hash)) {
      hint.textContent = '链接无效，请重新复制朋友发来的完整链接。';
      return;
    }
    location.hash = key;
  };
  window.addEventListener('hashchange', () => location.reload());
  const key = normalizeKey(location.hash);
  if (!key || !window.crypto?.subtle) {
    unlock.hidden = false;
    hint.textContent = key ? '请在手机系统浏览器中打开完整链接。' : '请粘贴包含 # 后面内容的完整链接，或扫描朋友发来的二维码。';
    form.hidden = !!key;
    return;
  }
  const packet = JSON.parse($('#sharedBundle').textContent);
  let authors;
  try {
    const bytes = Uint8Array.from(key.match(/../g), part => parseInt(part, 16));
    const keyObject = await crypto.subtle.importKey('raw', bytes, 'AES-GCM', false, ['decrypt']);
    const binary = Uint8Array.from(atob(packet.blob), x => x.charCodeAt(0));
    const plain = await crypto.subtle.decrypt({name:'AES-GCM', iv:binary.subarray(0,12)}, keyObject, binary.subarray(12));
    authors = JSON.parse(new TextDecoder().decode(plain));
  } catch {
    unlock.hidden = false;
    hint.textContent = '这条链接不完整或已经失效，请重新复制朋友发来的完整链接。';
    return;
  }
  const shareURL = location.origin + location.pathname + '?view=jinling#' + key;
  $('#collection').hidden = false;
  $('#sharing').hidden = false;
  $('#totals').textContent = authors.length + ' 位博主　·　' + authors.reduce((n,item)=>n+item.works.length,0) + ' 条作品';
  const profiles = $('#profiles');
  const likesKey = 'jinling-favorites-' + packet.id;
  let likes = new Set(), mode = 'all', tag = '', timer;
  try {
    const saved = JSON.parse(localStorage.getItem(likesKey) || '[]');
    if (Array.isArray(saved)) likes = new Set(saved.filter(i=>authors[i]));
  } catch { /* The list still works without browser storage. */ }
  function notify(text) {
    const bar = $('.notice');
    bar.textContent = text;
    bar.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(()=>bar.hidden=true, 2600);
  }
  function copy() {
    Promise.resolve().then(()=>navigator.clipboard.writeText(shareURL)).then(()=>notify('完整链接已复制，可以发给朋友了')).catch(()=>{
      const modal = $('dialog'), box = $('dialog input');
      box.value = shareURL;
      modal.showModal();
      box.select();
    });
  }
  $('#copyList').onclick = copy;
  $('dialog button').onclick = ()=>$('dialog').close();
  if (navigator.share) {
    $('#shareList').hidden = false;
    $('#shareList').onclick = async () => {
      try { await navigator.share({title:'金陵初见 · 南京随拍', url:shareURL}); }
      catch (error) { if (error.name !== 'AbortError') copy(); }
    };
  }
  const search = $('.lookup input');
  const topics = ['', ...new Set(authors.flatMap(row=>row.tags))];
  const chips = topics.map(topic=>{
    const chip = document.createElement('button');
    chip.textContent = topic || '全部风格';
    chip.onclick = () => { tag = topic === tag ? '' : topic; render(); };
    $('#topics').append(chip);
    return chip;
  });
  const itemCards = authors.map((person,i)=>{
    const card = $('#authorCard').content.firstElementChild.cloneNode(true);
    const name = card.querySelector('.name');
    name.textContent = person.name;
    for (const a of card.querySelectorAll('a')) a.href = person.url;
    card.querySelector('.avatar').append($('#artwork').content.children[i].cloneNode(true));
    for (const trait of person.tags.slice(0,3)) {
      const span = document.createElement('span');
      span.textContent = trait;
      card.querySelector('.traits').append(span);
    }
    for (const work of person.works) {
      const anchor = document.createElement('a');
      anchor.href = work.url;
      anchor.target = '_blank';
      anchor.rel = 'noopener noreferrer';
      anchor.append($(work.url.includes('/video/') ? '#playIcon' : '#photoIcon').content.cloneNode(true), work.title);
      card.querySelector('.works').append(anchor);
    }
    const like = card.querySelector('.like');
    like.onclick = () => {
      if (likes.has(i)) likes.delete(i); else likes.add(i);
      try { localStorage.setItem(likesKey,JSON.stringify([...likes])); }
      catch { notify('当前浏览器只能临时保存收藏'); }
      render();
    };
    profiles.append(card);
    return card;
  });
  function render() {
    const query = search.value.trim().toLowerCase();
    let matches = 0;
    authors.forEach((person,i)=>{
      const card = itemCards[i], liked = likes.has(i);
      const content = [person.name,...person.tags,...person.works.map(w=>w.title)].join(' ').toLowerCase();
      card.hidden = (mode==='liked'&&!liked) || (!!tag&&!person.tags.includes(tag)) || !content.includes(query);
      if (!card.hidden) matches++;
      const heart = card.querySelector('.like');
      heart.setAttribute('aria-pressed',String(liked));
      heart.setAttribute('aria-label',(liked?'取消收藏 ':'收藏 ')+person.name);
    });
    $('#likedCount').textContent = likes.size;
    document.querySelectorAll('[data-mode]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.mode===mode)));
    chips.forEach((chip,i)=>chip.setAttribute('aria-pressed',String(tag===topics[i])));
    $('.empty').hidden = matches>0;
    $('.empty h2').textContent = mode==='liked'&&!likes.size ? '点一下爱心，把喜欢的博主收藏在这里' : '没有匹配的作品，换个风格试试';
  }
  document.querySelectorAll('[data-mode]').forEach(el=>el.onclick=()=>{
    mode=el.dataset.mode; tag=''; search.value=''; $('#topics').scrollLeft=0; render();
  });
  $('.empty button').onclick=()=>$('[data-mode="all"]').click();
  search.oninput=render;
  render();
}

if (viewName === 'jinling') {
  void startJinlingShare();
} else {
  document.documentElement.dataset.view = pageView;
  ui.campusPage.hidden = pageView === 'dating';
  ui.datingPage.hidden = pageView !== 'dating';
  if (pageView === 'dating') {
    document.title = '南京同城 · 找对象';
    startDatingPage();
  } else {
    document.title = preferredFeed ? '南京 · 我的推荐视频' : '南京高校校园日常';
    ui.playerBrand.textContent = preferredFeed ? '南京 · 我的推荐' : '南京高校校园日常';
    ui.campusFilters.hidden = preferredFeed;
    ui.preferredControls.hidden = !preferredFeed;
    state.ageOnly = !preferredFeed && new URLSearchParams(location.search).get('group') === 'young';
    ui.allVideosBtn.setAttribute('aria-pressed', String(!state.ageOnly));
    ui.ageVideosBtn.setAttribute('aria-pressed', String(state.ageOnly));
    startCampusPage();
  }
}
