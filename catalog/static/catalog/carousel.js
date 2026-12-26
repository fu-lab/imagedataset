(() => {
  const dataElement = document.getElementById('carousel-data');
  const viewport = document.getElementById('color-carousel-viewport');
  if (!dataElement || !viewport) return;

  const images = JSON.parse(dataElement.textContent);
  if (!images.length) return;

  const rowCount = 5;
  const tileDuration = 2600;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let step = 0;
  let visibleColumns = 0;
  let direction = 1;
  let hovered = false;
  let focused = false;
  let initialized = false;

  const states = Array.from({length: rowCount}, (_, row) => {
    const lane = document.createElement('div');
    lane.className = 'color-carousel-row';
    const track = document.createElement('div');
    track.className = 'color-carousel-track';
    lane.append(track);
    return {row, lane, track, items: images.filter((_, index) => index % rowCount === row),
      firstVisible: 0, maxFirstVisible: 0, enabled: false, finished: false,
      firstStepPending: true, animating: false, timer: null};
  });
  viewport.replaceChildren(...states.map(state => state.lane));

  function makeTile(item) {
    if (!item) {
      const spacer = document.createElement('span');
      spacer.className = 'color-carousel-tile color-carousel-spacer';
      spacer.setAttribute('aria-hidden', 'true');
      return spacer;
    }
    const link = document.createElement('a');
    link.className = 'color-carousel-tile';
    link.href = item.target;
    link.title = item.label;
    const image = document.createElement('img');
    image.src = item.thumbnail;
    image.alt = item.label;
    image.decoding = 'async';
    link.append(image);
    return link;
  }

  function canMove() {
    return !reducedMotion && !hovered && !focused && !document.hidden;
  }

  function atBoundary(state) {
    return direction === 1 ? state.firstVisible === 0 :
      state.firstVisible === state.maxFirstVisible;
  }

  function draw(state) {
    state.track.replaceChildren(...Array.from({length: visibleColumns + 2}, (_, offset) =>
      makeTile(state.items[state.firstVisible + offset - 1])));
    state.track.style.transition = 'none';
    state.track.style.transform = `translateX(-${step}px)`;
  }

  function schedule(state) {
    clearTimeout(state.timer);
    if (!state.enabled || state.finished || state.animating || !canMove()) return;
    state.timer = setTimeout(() => advance(state), 30);
  }

  function enableRow(row) {
    const state = states[row];
    if (!state || state.enabled) return;
    state.enabled = true;
    if (state.finished) enableRow(row + 1);
    else schedule(state);
  }

  function startPhase() {
    states.forEach(state => {
      clearTimeout(state.timer);
      state.enabled = false;
      state.finished = atBoundary(state);
      state.firstStepPending = true;
    });
    enableRow(0);
  }

  function reverseIfFinished() {
    if (!states.every(state => state.finished) ||
        !states.some(state => state.maxFirstVisible > 0)) return;
    direction *= -1;
    startPhase();
  }

  function render() {
    const style = getComputedStyle(viewport);
    const nextStep = parseFloat(style.getPropertyValue('--carousel-tile-width')) +
      parseFloat(style.getPropertyValue('--carousel-gap'));
    const nextVisibleColumns = Math.max(1, Math.ceil(viewport.clientWidth / nextStep));
    // Mobile browser chrome changes the window height while scrolling. Keep the
    // current animation unless the carousel's actual layout has changed.
    if (initialized && nextStep === step && nextVisibleColumns === visibleColumns) return;
    step = nextStep;
    visibleColumns = nextVisibleColumns;
    states.forEach(state => {
      clearTimeout(state.timer);
      state.animating = false;
      state.maxFirstVisible = Math.max(0, state.items.length - visibleColumns);
      state.firstVisible = initialized ? Math.min(state.firstVisible, state.maxFirstVisible) :
        state.maxFirstVisible;
      state.finished = atBoundary(state);
      draw(state);
    });
    if (!initialized) {
      initialized = true;
      startPhase();
    } else {
      states.forEach(state => {
        if (state.enabled && state.finished && state.firstStepPending) enableRow(state.row + 1);
        else schedule(state);
      });
      reverseIfFinished();
    }
  }

  function advance(state) {
    if (state.animating || state.finished || !canMove()) return;
    state.animating = true;
    state.track.getBoundingClientRect();
    state.track.style.transition = `transform ${tileDuration}ms linear`;
    state.track.style.transform = direction === 1 ? 'translateX(0px)' :
      `translateX(-${2 * step}px)`;
  }

  states.forEach(state => state.track.addEventListener('transitionend', event => {
    if (event.target !== state.track || event.propertyName !== 'transform' || !state.animating) return;
    state.firstVisible += direction === 1 ? -1 : 1;
    state.animating = false;
    state.finished = atBoundary(state);
    draw(state);
    if (state.firstStepPending) {
      state.firstStepPending = false;
      enableRow(state.row + 1);
    }
    if (state.finished) reverseIfFinished();
    else schedule(state);
  }));

  viewport.addEventListener('pointerenter', event => {
    if (event.pointerType !== 'mouse') return;
    hovered = true;
    states.forEach(state => clearTimeout(state.timer));
  });
  viewport.addEventListener('pointerleave', event => {
    if (event.pointerType !== 'mouse') return;
    hovered = false;
    states.forEach(schedule);
  });
  viewport.addEventListener('focusin', event => {
    // Tapping a link on a touch screen can focus it without a matching blur.
    // Pause for visible keyboard focus only.
    if (!event.target.matches(':focus-visible')) return;
    focused = true;
    states.forEach(state => clearTimeout(state.timer));
  });
  viewport.addEventListener('focusout', () => {
    focused = viewport.contains(document.activeElement) &&
      document.activeElement.matches(':focus-visible');
    states.forEach(schedule);
  });
  document.addEventListener('visibilitychange', () => states.forEach(schedule));
  window.addEventListener('resize', render);
  render();
})();
