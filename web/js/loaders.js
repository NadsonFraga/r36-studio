/* R36Studio — Design System v2.0 · Pixel Art & Minimalist ABXY Loader Engine */

const MANIFEST_URL = "/assets/loaders/pixel/manifest.json";
const SPRITE_BASE_URL = "/assets/loaders/pixel/";

let _manifestCache = null;
let _manifestFailed = false;
let _manifestPromise = null;
let _blockingDepth = 0;

export function selectNextCharacterIndex(currentIdx, total) {
  const count = Number(total);
  if (!Number.isFinite(count) || count <= 0) return -1;
  if (count === 1) return 0;
  const cur = Number(currentIdx);
  if (!Number.isFinite(cur) || cur < 0) return 0;
  return (Math.floor(cur) + 1) % Math.floor(count);
}

export function buildSpriteStyle(character) {
  const frameWidth = Math.max(1, Number(character?.frameWidth) || 64);
  const frameHeight = Math.max(1, Number(character?.frameHeight) || 64);
  const frames = Math.max(1, Number(character?.frames) || 1);
  const fps = Math.max(1, Number(character?.fps) || 8);
  const totalWidth = frameWidth * frames;
  const durationSeconds = Number((frames / fps).toFixed(3));
  const spriteFile = typeof character?.sprite === "string" ? character.sprite.trim() : "";
  const spriteUrl = spriteFile ? `${SPRITE_BASE_URL}${spriteFile}` : "";

  return {
    backgroundImage: spriteUrl ? `url("${spriteUrl}")` : "none",
    backgroundSize: `${totalWidth}px ${frameHeight}px`,
    width: `${frameWidth}px`,
    height: `${frameHeight}px`,
    frames,
    fps,
    duration: `${durationSeconds}s`,
    cssVars: {
      "--sprite-frame-w": `${frameWidth}px`,
      "--sprite-frame-h": `${frameHeight}px`,
      "--sprite-width": `${totalWidth}px`,
      "--sprite-frames": String(frames),
      "--sprite-duration": `${durationSeconds}s`,
    },
  };
}

export async function loadPixelManifest() {
  if (_manifestCache) return _manifestCache;
  if (_manifestFailed) return null;
  if (_manifestPromise) return _manifestPromise;

  _manifestPromise = (async () => {
    try {
      const resp = await fetch(MANIFEST_URL, { cache: "force-cache" });
      if (!resp.ok) {
        _manifestFailed = true;
        return null;
      }
      const data = await resp.json();
      const chars = Array.isArray(data?.characters)
        ? data.characters.filter((c) => c && c.enabled !== false && c.sprite)
        : [];
      if (!chars.length) {
        _manifestFailed = true;
        return null;
      }
      _manifestCache = {
        version: data.version || 1,
        cellSize: Number(data.cellSize) || 64,
        characters: chars,
      };
      return _manifestCache;
    } catch {
      _manifestFailed = true;
      return null;
    } finally {
      _manifestPromise = null;
    }
  })();

  return _manifestPromise;
}

export function preloadPixelManifest() {
  loadPixelManifest().then((manifest) => {
    if (!manifest || typeof Image === "undefined") return;
    // Warm the first sprite silently so Level 3 appears instantaneously
    const first = manifest.characters[0];
    if (first?.sprite) {
      const img = new Image();
      img.src = `${SPRITE_BASE_URL}${first.sprite}`;
    }
  });
}

export function createAbxyLoaderElement({ small = false, abxyColors = "accent" } = {}) {
  const el = document.createElement("div");
  el.className = "abxy-loader";
  if (small) el.classList.add("small");
  if (abxyColors === "classic") el.classList.add("abxy-classic");
  el.setAttribute("role", "status");
  el.setAttribute("aria-label", "Carregando");
  el.innerHTML =
    '<span class="abxy-btn" data-pos="x">X</span>' +
    '<span class="abxy-btn" data-pos="a">A</span>' +
    '<span class="abxy-btn" data-pos="b">B</span>' +
    '<span class="abxy-btn" data-pos="y">Y</span>';
  return el;
}

export function createAbxyMiniElement() {
  const el = document.createElement("span");
  el.className = "abxy-mini";
  el.setAttribute("aria-hidden", "true");
  el.innerHTML = "<span></span><span></span><span></span><span></span>";
  return el;
}

function prefersReducedMotion() {
  try {
    return typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  } catch {
    return false;
  }
}

function createPixelSlot(character, showShadow) {
  const slot = document.createElement("div");
  slot.className = "pixel-slot";

  const sprite = document.createElement("div");
  sprite.className = "pixel-sprite";
  const spec = buildSpriteStyle(character);
  sprite.style.backgroundImage = spec.backgroundImage;
  sprite.style.backgroundSize = spec.backgroundSize;
  for (const [k, v] of Object.entries(spec.cssVars)) {
    sprite.style.setProperty(k, v);
  }
  if (character?.name) {
    sprite.setAttribute("aria-label", character.name);
  }
  slot.appendChild(sprite);

  if (showShadow) {
    const shadow = document.createElement("div");
    shadow.className = "pixel-ground-shadow";
    slot.appendChild(shadow);
  }
  return slot;
}

export function mountPixelCarousel(
  hostEl,
  { small = false, shadow = true, rotateMs = 4500, style = "pixel", abxyColors = "accent" } = {}
) {
  let destroyed = false;
  let intervalId = null;
  const timeouts = new Set();
  let characters = [];
  let currentIndex = 0;
  let activeSlot = null;

  const scheduleTimeout = (fn, ms) => {
    const id = setTimeout(() => {
      timeouts.delete(id);
      if (!destroyed) fn();
    }, ms);
    timeouts.add(id);
    return id;
  };

  const renderFallbackAbxy = () => {
    if (destroyed || !hostEl) return;
    hostEl.innerHTML = "";
    hostEl.appendChild(createAbxyLoaderElement({ small, abxyColors }));
  };

  const showCharacter = (idx, animateTransition = true) => {
    if (destroyed || !hostEl || !characters.length) return;
    const safeIdx = ((idx % characters.length) + characters.length) % characters.length;
    currentIndex = safeIdx;
    const character = characters[safeIdx];
    const nextSlot = createPixelSlot(character, shadow);

    const stage = hostEl.querySelector(".pixel-stage-host") || hostEl;
    const prevSlot = activeSlot;
    activeSlot = nextSlot;

    if (!animateTransition || !prevSlot) {
      stage.innerHTML = "";
      nextSlot.classList.add("is-active");
      stage.appendChild(nextSlot);
      return;
    }

    prevSlot.classList.remove("is-active");
    prevSlot.classList.add("is-leaving");
    stage.appendChild(nextSlot);

    scheduleTimeout(() => {
      nextSlot.classList.add("is-active");
    }, 45);

    scheduleTimeout(() => {
      if (prevSlot.parentNode) prevSlot.remove();
    }, 360);
  };

  const next = () => {
    if (destroyed || characters.length <= 1) return;
    const nextIdx = selectNextCharacterIndex(currentIndex, characters.length);
    if (nextIdx >= 0) showCharacter(nextIdx, true);
  };

  const setCharacter = (index) => {
    if (destroyed || !characters.length) return;
    showCharacter(Number(index) || 0, true);
  };

  const destroy = () => {
    destroyed = true;
    if (intervalId !== null) {
      clearInterval(intervalId);
      intervalId = null;
    }
    for (const id of timeouts) {
      clearTimeout(id);
    }
    timeouts.clear();
    if (hostEl) hostEl.innerHTML = "";
  };

  if (!hostEl) {
    return { next, setCharacter, destroy };
  }

  if (style === "abxy") {
    renderFallbackAbxy();
    return { next, setCharacter, destroy };
  }

  (async () => {
    const manifest = await loadPixelManifest();
    if (destroyed) return;
    if (!manifest || !manifest.characters.length) {
      renderFallbackAbxy();
      return;
    }

    // Verify first sprite loads cleanly; otherwise fall back silently to ABXY
    const firstSprite = manifest.characters[0]?.sprite;
    if (firstSprite && typeof Image !== "undefined") {
      const ok = await new Promise((resolve) => {
        const probe = new Image();
        probe.onload = () => resolve(true);
        probe.onerror = () => resolve(false);
        probe.src = `${SPRITE_BASE_URL}${firstSprite}`;
      });
      if (destroyed) return;
      if (!ok) {
        renderFallbackAbxy();
        return;
      }
    }

    characters = manifest.characters;
    hostEl.innerHTML = "";
    const stage = document.createElement("div");
    stage.className = small ? "pixel-stage-host small" : "pixel-stage-host";
    hostEl.appendChild(stage);

    showCharacter(0, false);

    if (!prefersReducedMotion() && characters.length > 1 && rotateMs > 0) {
      intervalId = setInterval(() => {
        if (!destroyed) next();
      }, rotateMs);
    }
  })();

  return { next, setCharacter, destroy };
}

/* ==================== LEVEL 1: BUTTON MORPH LOADING ==================== */

export async function withButtonLoading(
  btn,
  asyncFn,
  { loadingText = "Processando...", doneText = "" } = {}
) {
  if (!btn) return asyncFn();
  if (btn.dataset.morphBusy === "1") return undefined;

  const originalHtml = btn.innerHTML;
  const originalDisabled = btn.disabled;
  btn.dataset.morphBusy = "1";
  btn.disabled = true;
  btn.classList.add("btn-morph", "is-loading");
  btn.innerHTML = "";
  btn.appendChild(createAbxyMiniElement());
  const label = document.createElement("span");
  label.textContent = loadingText;
  btn.appendChild(label);

  let succeeded = false;
  try {
    const result = await asyncFn();
    succeeded = true;
    return result;
  } finally {
    btn.classList.remove("is-loading");
    if (succeeded && doneText) {
      btn.classList.add("is-done");
      btn.innerHTML =
        '<svg class="morph-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 13l4 4L19 7"/></svg>' +
        `<span></span>`;
      btn.querySelector("span").textContent = doneText;
      await new Promise((resolve) => setTimeout(resolve, 900));
      btn.classList.remove("is-done");
    }
    btn.innerHTML = originalHtml;
    btn.disabled = originalDisabled;
    delete btn.dataset.morphBusy;
  }
}

/* ==================== LEVEL 2: BLOCKING SOBER MODAL (ABXY 52px) ==================== */

export async function runBlockingOperation(
  {
    title = "Processando operação",
    message = "Aguarde enquanto a tarefa é concluída.",
    hint = "Aguardando resposta do Windows (UAC). Não remova o cartão SD.",
    abxyColors = "accent",
  } = {},
  asyncFn
) {
  const modal = document.getElementById("blocking-op-modal");
  const titleEl = document.getElementById("blocking-op-title");
  const msgEl = document.getElementById("blocking-op-message");
  const hintEl = document.getElementById("blocking-op-hint-text");
  const loaderSlot = document.getElementById("blocking-op-loader");

  _blockingDepth += 1;
  if (modal) {
    if (titleEl) titleEl.textContent = title;
    if (msgEl) msgEl.textContent = message;
    if (hintEl) hintEl.textContent = hint;
    if (loaderSlot) {
      loaderSlot.innerHTML = "";
      loaderSlot.appendChild(createAbxyLoaderElement({ small: false, abxyColors }));
    }
    modal.dataset.blockingActive = "1";
    modal.classList.remove("hidden");
  }

  try {
    return await asyncFn();
  } finally {
    _blockingDepth = Math.max(0, _blockingDepth - 1);
    if (modal && _blockingDepth === 0) {
      delete modal.dataset.blockingActive;
      modal.classList.add("hidden");
    }
  }
}

/* ==================== LEVEL 3: DELAYED SCREEN LOADER ==================== */

export function createDelayedLoader(
  containerEl,
  { message = "Carregando...", delayMs = 250, style = "pixel", abxyColors = "accent", hero = false } = {}
) {
  let stopped = false;
  let carousel = null;
  let timerId = null;

  if (containerEl) {
    timerId = setTimeout(() => {
      timerId = null;
      if (stopped || !containerEl) return;
      containerEl.innerHTML = "";
      const block = document.createElement("div");
      block.className = hero ? "loader-block hero-surface" : "loader-block";

      const stageWrap = document.createElement("div");
      block.appendChild(stageWrap);

      if (message) {
        const msg = document.createElement("div");
        msg.className = "loader-block-msg";
        msg.textContent = message;
        block.appendChild(msg);
      }

      containerEl.appendChild(block);
      carousel = mountPixelCarousel(stageWrap, { style, abxyColors });
    }, Math.max(0, Number(delayMs) || 0));
  }

  return {
    stop() {
      stopped = true;
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      if (carousel) {
        carousel.destroy();
        carousel = null;
      }
    },
  };
}
