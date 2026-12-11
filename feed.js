'use strict';

const ui = Object.fromEntries(
  Array.from(document.querySelectorAll('[id]'), (element) => [element.id, element]),
);
const seenStorageKey = 'nj-campus-vlogs-pages-seen-v1';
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

function readSeen() {
  try {
    const saved = JSON.parse(localStorage.getItem(seenStorageKey));
    if (Array.isArray(saved)) {
      for (const key of saved) if (typeof key === 'string') state.seen.add(key);
    }
  } catch {
    // Continue with the current tab's history when storage is unavailable.
  }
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

function matchesFilter(video) {
  return Boolean(video) && (!state.ageOnly || video.age18To20Female === true);
}

function selectedVideos() {
  return [...state.library.values()].filter(matchesFilter);
}

function unseenVideos() {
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
  const remaining = available.filter((video) => !state.seen.has(video.key)).length;
  const canReplay = available.length > 0;
  const replayOnly = state.replaying && remaining === 0;
  const singleReplay = replayOnly && available.length === 1;
  const nextLabel = singleReplay ? '重播' : '下一条';
  ui.feedCounter.textContent = `${state.replaying ? '回看中 · ' : ''}未看 ${remaining} 条`;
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
      : state.replaying ? (remaining > 0 ? '有新片，下一条优先播放。' : '正在回看已有视频。')
        : state.ageOnly ? '已看完这个分类。' : '已看完当前片库。';
  if (ui.feedStatus.textContent !== status) ui.feedStatus.textContent = status;
}

function renderVideo(video) {
  state.current = video;
  ui.captionBar.hidden = false;
  updateNavigation();
  ui.copyCurrentBtn.disabled = false;
  ui.openDouyinLink.href = video.url;
  ui.openDouyinLink.removeAttribute('aria-disabled');

  const needsReview = video.review === 'metadata';
  ui.captionTitle.textContent = needsReview ? '片名待核对' : video.title || '校园日常 Vlog';
  const tag = needsReview ? '视频信息以抖音原片为准' : video.tag;
  ui.captionTag.textContent = tag || '';
  ui.captionTag.hidden = !tag;
  ui.captionAgeLabel.hidden = video.age18To20Female !== true;
  const author = video.author === '@抖音女大博主' ? '作者待核实' : video.author;
  ui.captionAuthor.textContent = needsReview ? '' : [author, video.duration].filter(Boolean).join(' · ');
  const fans = String(video.fans ?? '').trim();
  const showFans = !needsReview && /\d/.test(fans);
  ui.captionFans.hidden = !showFans;
  ui.captionFans.textContent = showFans ? `粉丝 ${fans}` : '';
  ui.captionFans.classList.toggle('low', Boolean(video.under1k));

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

async function playUnseen(whenIdle = false) {
  function pickVideo() {
    if (whenIdle && state.current) return false;
    readSeen();
    const [video] = shuffle(unseenVideos()).sort(comparePriority);
    if (!video) return false;

    state.seen.add(video.key);
    try {
      localStorage.setItem(seenStorageKey, JSON.stringify([...state.seen]));
    } catch {
      // Keep the session's history if persistent storage is unavailable.
    }
    stopReplay();
    addToHistory(video);
    return true;
  }

  // Serialize read/pick/write across tabs where Web Locks are available.
  if (navigator.locks?.request) return navigator.locks.request(seenStorageKey, pickVideo);
  return pickVideo();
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
  if (!selectedVideos().length) return;
  state.replaying = true;
  await move(1);
}

function showEmptySelection() {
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
    const video = prepareVideo(item);
    if (!video) continue;
    if (video.review === 'hidden') hidden.add(video.key);
    else if (!library.has(video.key)) library.set(video.key, video);
  }
  for (const key of hidden) library.delete(key);

  readSeen();
  const additions = [...library.values()].filter((video) => matchesFilter(video)
    && !state.library.has(video.key) && !state.seen.has(video.key));
  state.library = library;
  const updated = state.current && library.get(state.current.key);
  if (state.current && state.ageOnly && !matchesFilter(updated)) {
    stopReplay();
    clearCurrentVideo();
  } else if (updated) {
    state.current = updated;
    ui.captionAgeLabel.hidden = updated.age18To20Female !== true;
  }
  if (!state.current) {
    await playUnseen(true);
    if (!state.current) showEmptySelection();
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
    const canReplay = selectedVideos().length > 0;
    showPlayerMessage(canReplay ? '正在检查新片…' : '正在加载片库…', { loading: true, replay: canReplay });
    if (!canReplay) ui.feedCounter.textContent = '正在准备视频…';
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), feedTimeout);
  try {
    const response = await fetch('./videos.json', { cache: 'no-cache', signal: controller.signal });
    if (!response.ok) throw new Error('片库请求失败');
    const data = await response.json();
    if (!Array.isArray(data.videos)) throw new Error('片库格式无效');
    await applyLibrary(data.videos);
    updateLibraryTime(data.updatedAt);
    libraryCheckFailed = false;
  } catch {
    libraryCheckFailed = true;
    if (!state.current) {
      showPlayerMessage('暂时无法加载片库，请重试。', { retry: true, replay: selectedVideos().length > 0 });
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
    if (event.key !== seenStorageKey) return;
    readSeen();
    if (state.current) updateNavigation();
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

if (new URLSearchParams(location.search).get('view') === 'campus') {
  ui.campusPage.hidden = false;
  ui.datingPage.hidden = true;
  document.title = '南京高校校园日常';
  state.ageOnly = new URLSearchParams(location.search).get('group') === 'young';
  ui.allVideosBtn.setAttribute('aria-pressed', String(!state.ageOnly));
  ui.ageVideosBtn.setAttribute('aria-pressed', String(state.ageOnly));
  startCampusPage();
} else {
  startDatingPage();
}
