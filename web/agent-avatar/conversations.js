const semanticUser = '[data-message-author-role="user"], [data-message-role="user"], [data-role="user"]';
const semanticAssistant = '[data-message-author-role="assistant"], [data-message-role="assistant"], [data-role="assistant"]';
const send = 'button[aria-label="发送"], button[aria-label="Send message"], button[data-testid="send-button"]';
const stop = 'button[aria-label*="停止生成"], button[aria-label*="停止回复"], button[aria-label*="Stop generating"], button[data-testid="stop-button"], button[title="停止"]';
const sentences = new Intl.Segmenter('zh-CN', { granularity: 'sentence' });

const known = [
  {
    host: /^finclaw\.chat$/,
    name: 'FinClaw',
    page: /^\/chat(?:\/|$)/,
    composer: 'textarea[placeholder^="输入您的问题"]',
    send,
    stop: stop + ', button[aria-label="停止"], button[aria-label="中止回复"], button[aria-label="中断当前回复"]',
    user: 'div.flex.flex-col.gap-4 > .justify-end .whitespace-pre-wrap',
    body: 'div.flex.flex-col.gap-4 > .justify-start .markdown-body',
    cancel: 'button[aria-label="新对话"], button[aria-label="关闭对话"], button[aria-label="历史记录"]',
  },
  {
    host: /^(?:www\.)?chatgpt\.com$/,
    name: 'ChatGPT',
    page: /^\/(?:$|c\/|g\/)/,
    composer: '#prompt-textarea, [contenteditable="true"][aria-label*="ChatGPT"], textarea[placeholder*="ChatGPT"]',
    send: send + ', button[aria-label="发送提示"]',
    stop,
    user: semanticUser + ', [data-user-message-bubble="true"] [data-thread-reading-passage], [data-user-message-bubble="true"] .whitespace-pre-wrap',
    body: ':is([data-talvt-turn-state="complete"], [data-talvt-turn-state="streaming"]) [data-response-body], [data-message-author-role="assistant"] .markdown, [data-message-author-role="assistant"] .prose',
    complete: '[data-talvt-turn-state="complete"]',
    streaming: '[data-talvt-turn-state="streaming"]',
    ignore: '[data-message-author-role="tool"], [data-message-role="reasoning"]',
    cancel: 'a[href="/"], a[href^="/c/"], button[data-testid="create-new-chat-button"]',
  },
  {
    host: /^chat\.deepseek\.com$/,
    name: 'DeepSeek',
    page: /^\/(?:$|a\/chat(?:\/|$))/,
    composer: '#chat-input, textarea[placeholder*="DeepSeek"], textarea[placeholder*="发消息"]',
    send: send + ', div[role="button"][aria-label="发送"], [role="button"]._52c986b:not(.ds-button--disabled), button[aria-label="Send"]',
    stop: stop + ', [role="button"][aria-label*="停止"], [data-testid="stop-response"]',
    user: semanticUser + ', .ds-message--user, .fbb737a4',
    body: '[data-message-author-role="assistant"] .ds-markdown, [data-message-role="assistant"] .ds-markdown, .ds-message--assistant .ds-markdown, .ds-assistant-message-main-content .ds-markdown, .ds-assistant-message-main-content',
    ignore: '.ds-think-content, [data-message-role="reasoning"]',
    cancel: 'a[href*="/a/chat/"], button[aria-label="新对话"]',
  },
];

function isVisible(element) {
  return Boolean(element && element.getClientRects().length);
}

function firstVisible(doc, selector) {
  return selector ? Array.from(doc.querySelectorAll(selector)).find(isVisible) : undefined;
}

export function detectConversation(doc = document, address = location) {
  const entry = known.find((item) => item.host.test(address.hostname));
  if (entry) return entry.page.test(address.pathname) && firstVisible(doc, entry.composer) ? entry : null;
  const composer = 'textarea, [contenteditable="true"][role="textbox"]';
  if (firstVisible(doc, composer) && firstVisible(doc, send)
      && firstVisible(doc, semanticUser) && firstVisible(doc, semanticAssistant)) {
    return { name: address.hostname, composer, send, stop, user: semanticUser, body: semanticAssistant };
  }
  return null;
}

function visibleText(element) {
  return element.innerText.trim();
}

function normalized(text) {
  return String(text).replace(/\s+/g, ' ').trim();
}

function orderedAfter(first, second) {
  return Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);
}

function unreadReply(source, turn, final = false) {
  if (source.startsWith(turn.spoken)) return { source, offset: turn.spoken.length };

  // Markdown can replace a node or change its whitespace during rendering.
  const plain = normalized(source);
  const prefix = normalized(turn.spoken);
  if (plain.startsWith(prefix)) return { source: plain, offset: prefix.length };
  if (!final) return null;

  // A final render can add content before the last segment we have read.
  const anchor = normalized(turn.lastSegment);
  const position = plain.indexOf(anchor);
  if (position !== -1 && position === plain.lastIndexOf(anchor)) {
    return { source: plain, offset: position + anchor.length };
  }

  // Read a revised part from its first changed sentence, keeping the common introduction.
  let common = 0;
  while (common < plain.length && plain[common] === prefix[common]) common++;
  let offset = 0;
  for (const { segment, index } of sentences.segment(plain)) {
    const end = index + segment.trimEnd().length;
    if (end > common) break;
    offset = end;
  }
  return { source: plain, offset };
}

function firstCompleteSegment(text) {
  for (const { segment, index } of sentences.segment(text)) {
    const sentence = segment.trimEnd();
    const end = index + sentence.length;
    const mark = /([。！？!?.])["'”’）】」』》)\]]*$/u.exec(sentence)?.[1];
    if (end >= 12 && mark && (mark !== '.' || index + segment.length < text.length)) {
      return text.slice(0, end);
    }
  }
  return '';
}

export function watchReplies(doc, adapter, onReply, timing = {}) {
  const streamSettle = timing.streamSettle ?? 320;
  const settledAfterComplete = timing.settledAfterComplete ?? 180;
  const settle = timing.settle ?? 650;
  const quietWithoutStop = timing.quietWithoutStop ?? 2400;
  const lifetime = timing.lifetime ?? 300_000;
  const eventState = new AbortController();
  let turn;
  let timer;
  let closed = false;
  let serial = 0;
  const existingUsers = () => {
    const rows = Array.from(doc.querySelectorAll(adapter.user)).filter(isVisible);
    return rows.filter((row) => !rows.some((child) => child !== row && row.contains(child)));
  };
  const currentComposer = () => firstVisible(doc, adapter.composer);

  const forget = (cancelled = false) => {
    const previous = turn;
    clearTimeout(timer);
    timer = undefined;
    turn = undefined;
    if (cancelled && previous?.spoken) onReply({ id: previous.id, cancelled: true });
  };

  function startTurn(composer = currentComposer()) {
    const value = normalized(composer?.value ?? composer?.innerText ?? '');
    if (!value || /^\/stop\b/i.test(value)) {
      if (/^\/stop\b/i.test(value)) forget(true);
      return;
    }
    forget(true);
    const before = new Set(existingUsers());
    turn = {
      id: ++serial, before, prompt: value, started: performance.now(),
      changed: 0, text: '', busy: false, spoken: '', lastSegment: '', candidate: '', candidateSince: 0,
    };
    schedule();
  }

  function click(event) {
    if (!event.isTrusted || !(event.target instanceof Element)) return;
    if (event.target.closest(adapter.stop) || (adapter.cancel && event.target.closest(adapter.cancel))) {
      forget(true);
      return;
    }
    const button = event.target.closest(adapter.send);
    if (!button || button.disabled || button.getAttribute('aria-disabled') === 'true') return;
    const form = button.closest('form');
    const composer = (form && firstVisible(form, adapter.composer))
      || Array.from(doc.querySelectorAll(adapter.composer)).find((input) =>
        isVisible(input) && normalized(input.value ?? input.innerText));
    startTurn(composer);
  }

  function key(event) {
    if (!event.isTrusted || event.key !== 'Enter' || event.shiftKey || event.isComposing
        || !(event.target instanceof Element)) return;
    const composer = event.target.closest(adapter.composer);
    if (composer) startTurn(composer);
  }

  function schedule() {
    if (closed || !turn || timer !== undefined) return;
    timer = setTimeout(scan, 120);
  }

  function stream(text, now) {
    const unread = unreadReply(text, turn);
    const rest = unread?.source.slice(unread.offset) || '';
    const tail = rest.trimStart();
    const candidate = firstCompleteSegment(tail);
    if (turn.candidate !== candidate) {
      turn.candidate = candidate;
      turn.candidateSince = now;
      return;
    }
    if (!candidate || now - turn.candidateSince < streamSettle) return;
    turn.spoken = unread.source.slice(0, unread.offset + rest.length - tail.length + candidate.length);
    turn.lastSegment = candidate;
    turn.candidate = '';
    onReply({ id: turn.id, text: candidate });
  }

  function scan() {
    timer = undefined;
    if (!turn) return;
    const now = performance.now();
    if (now - turn.started > lifetime) {
      forget(true);
      return;
    }
    const userRows = existingUsers();
    if (!turn.anchor) {
      turn.anchor = userRows.find((row) => !turn.before.has(row) && normalized(visibleText(row)) === turn.prompt);
    }
    if (!turn.anchor) {
      schedule();
      return;
    }
    if (!turn.anchor.isConnected || normalized(visibleText(turn.anchor)) !== turn.prompt
        || userRows.some((row) => row !== turn.anchor && orderedAfter(turn.anchor, row))) {
      forget(true);
      return;
    }
    const candidates = Array.from(doc.querySelectorAll(adapter.body)).filter((body) => isVisible(body)
      && orderedAfter(turn.anchor, body) && !userRows.some((row) => row.contains(body))
      && (!adapter.ignore || (!body.closest(adapter.ignore) && !body.querySelector(adapter.ignore))));
    const bodies = candidates.filter((body) => !candidates.some((parent) => parent !== body && parent.contains(body)));
    const text = bodies.map(visibleText).filter(Boolean).join('\n\n');
    const streaming = adapter.streaming ? Array.from(doc.querySelectorAll(adapter.streaming))
      .filter((row) => isVisible(row) && orderedAfter(turn.anchor, row)) : [];
    const busy = Boolean(firstVisible(doc, adapter.stop)) || streaming.length > 0 || bodies.some((body) =>
      body.closest('[data-is-streaming="true"], [aria-busy="true"]'));
    if (text !== turn.text || busy) {
      turn.text = text;
      turn.changed = now;
    }
    if (busy) {
      turn.busy = true;
      const activeBodies = streaming.length ? bodies.filter((body) => streaming.some((row) => row.contains(body))) : bodies;
      stream(activeBodies.map(visibleText).filter(Boolean).join('\n\n'), now);
    } else {
      turn.candidate = '';
    }
    const complete = adapter.complete && bodies.length && bodies.every((body) => body.closest(adapter.complete));
    const quiet = complete ? settledAfterComplete : turn.busy ? settle : quietWithoutStop;
    if (text && !busy && now - turn.changed >= quiet) {
      const id = turn.id;
      const unread = unreadReply(text, turn, true);
      const remaining = unread?.source.slice(unread.offset).trim() || '';
      forget();
      onReply({ id, text: remaining, done: true });
      return;
    }
    schedule();
  }

  doc.addEventListener('click', click, { capture: true, signal: eventState.signal });
  doc.addEventListener('keydown', key, { capture: true, signal: eventState.signal });
  return () => {
    closed = true;
    forget(true);
    eventState.abort();
  };
}
