const minAvatarScale = 0.5;
const maxAvatarScale = 2.5;

function clampAvatar(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

export function cleanAvatarLayout(value) {
  if (!value || ![value.x, value.y, value.scale].every(Number.isFinite)) return null;
  return {
    x: clampAvatar(value.x, 0, 1),
    y: clampAvatar(value.y, 0, 1),
    scale: clampAvatar(value.scale, minAvatarScale, maxAvatarScale),
  };
}

export function mountAvatarLayout(host, canvas, { initial, save, activate }) {
  const context = canvas.getContext('2d');
  let layout = cleanAvatarLayout(initial) || { scale: 1 };
  let drag;
  let swallowClick = false;
  let saveTimer;
  const capture = { capture: true, passive: false };

  function bounds(scale) {
    const { clientWidth, clientHeight } = document.documentElement;
    const margin = Math.max(0, Math.min(8, Math.floor((Math.min(clientWidth, clientHeight) - 1) / 2)));
    const availableWidth = Math.max(1, clientWidth - 2 * margin);
    const availableHeight = Math.max(1, clientHeight - 2 * margin);
    const aspect = canvas.width / canvas.height;
    const base = Math.min(232, availableWidth, availableHeight * aspect * 0.38);
    const width = Math.min(base * scale, availableWidth, availableHeight * aspect);
    return { margin, width, spanX: availableWidth - width, spanY: Math.max(0, availableHeight - width / aspect) };
  }

  function render() {
    const { margin, width, spanX, spanY } = bounds(layout.scale);
    const x = layout.x === undefined ? Math.max(0, spanX - 8) : layout.x * spanX;
    const y = layout.y === undefined ? Math.max(0, spanY - 132) : layout.y * spanY;
    host.style.width = width + 'px';
    host.style.left = margin + x + 'px';
    host.style.top = margin + y + 'px';
  }

  function move(left, top, scale = layout.scale) {
    const { margin, spanX, spanY } = bounds(scale);
    layout = {
      x: spanX > 0 ? clampAvatar((left - margin) / spanX, 0, 1) : (layout.x ?? 0),
      y: spanY > 0 ? clampAvatar((top - margin) / spanY, 0, 1) : (layout.y ?? 0),
      scale,
    };
    render();
  }

  function hit(clientX, clientY) {
    if (!context || host.hidden || !host.isConnected) return null;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height || clientX < rect.left || clientX >= rect.right
        || clientY < rect.top || clientY >= rect.bottom) return null;
    const x = Math.floor((clientX - rect.left) * canvas.width / rect.width);
    const y = Math.floor((clientY - rect.top) * canvas.height / rect.height);
    return context.getImageData(x, y, 1, 1).data[3] >= 16 ? rect : null;
  }

  function consume(event) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  function persist() {
    clearTimeout(saveTimer);
    saveTimer = undefined;
    save({ ...layout });
  }

  window.addEventListener('pointerdown', (event) => {
    if (!event.isTrusted || !event.isPrimary || event.button !== 0 || drag) return;
    swallowClick = false;
    const rect = hit(event.clientX, event.clientY);
    if (!rect) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: rect.left, top: rect.top, moved: false };
    swallowClick = true;
    canvas.setPointerCapture(event.pointerId);
    consume(event);
  }, capture);

  window.addEventListener('pointermove', (event) => {
    if (!drag || drag.id !== event.pointerId) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (drag.moved || Math.hypot(dx, dy) >= 4) {
      drag.moved = true;
      move(drag.left + dx, drag.top + dy);
    }
    consume(event);
  }, capture);

  function finishDrag(event) {
    if (!drag || drag.id !== event.pointerId) return;
    const moved = drag.moved;
    drag = undefined;
    if (moved) persist();
    if (event.type === 'pointerup') {
      consume(event);
      if (!moved) activate();
    }
  }

  window.addEventListener('pointerup', finishDrag, capture);
  window.addEventListener('pointercancel', finishDrag, capture);
  canvas.addEventListener('lostpointercapture', finishDrag);
  window.addEventListener('click', (event) => {
    if (swallowClick && event.isTrusted && event.detail > 0) {
      swallowClick = false;
      consume(event);
    }
  }, capture);

  window.addEventListener('wheel', (event) => {
    if (!event.isTrusted || event.ctrlKey || event.metaKey || !event.deltaY || drag) return;
    const rect = hit(event.clientX, event.clientY);
    if (!rect) return;
    consume(event);
    const pixels = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 100 : 1);
    const delta = clampAvatar(pixels, -160, 160);
    const scale = clampAvatar(layout.scale * Math.exp(-delta / 450), minAvatarScale, maxAvatarScale);
    if (scale === layout.scale) return;
    const ratio = bounds(scale).width / rect.width;
    const left = event.clientX - (event.clientX - rect.left) * ratio;
    const top = event.clientY - (event.clientY - rect.top) * ratio;
    move(left, top, scale);
    clearTimeout(saveTimer);
    saveTimer = setTimeout(persist, 160);
  }, capture);

  window.addEventListener('resize', render);
  window.addEventListener('pagehide', () => {
    if (saveTimer !== undefined || drag?.moved) persist();
  });
  new ResizeObserver(render).observe(canvas);
  render();
}
