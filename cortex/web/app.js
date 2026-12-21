/* Cortex Workshop's browser client. All API values enter the DOM as text nodes. */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const ui = Object.fromEntries(
    [
      'connection',
      'health-button',
      'lock-button',
      'unlock-view',
      'workspace',
      'key-form',
      'api-key',
      'key-error',
      'project-name',
      'search-form',
      'query',
      'source',
      'history-control',
      'history',
      'history-state',
      'coverage',
      'scope-note',
      'content-grid',
      'results-heading',
      'result-count',
      'result-meta',
      'results',
      'reader',
      'reader-back',
      'reader-close',
      'reader-heading',
      'reader-meta',
      'reader-messages',
      'copy-citation',
      'copy-feedback',
      'previous-page',
      'next-page',
      'page-position',
      'health-dialog',
      'health-close',
      'health-summary',
      'health-sources',
    ].map((id) => [id, $(id)]),
  );
  let key = null;
  let status = null;
  let hits = [];
  let selected = null;
  let thread = null;
  let selectedHistory = false;
  let searchSerial = 0;
  let threadSerial = 0;
  let unlockSerial = 0;
  let healthSerial = 0;

  function node(tag, className, content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined && content !== null) element.textContent = String(content);
    return element;
  }
  function clear(element) {
    element.replaceChildren();
  }
  function readable(value, fallback = 'Unknown') {
    return value === undefined || value === null || value === '' ? fallback : String(value);
  }
  function date(value) {
    if (!value) return 'Date unknown';
    const parsed = new Date(value);
    return Number.isNaN(parsed.valueOf())
      ? String(value)
      : parsed.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  }
  function terms(query) {
    return [
      ...new Set(
        (query.toLocaleLowerCase().match(/[\p{L}\p{N}]+/gu) || []).filter(
          (part) => part.length > 1,
        ),
      ),
    ].sort((a, b) => b.length - a.length);
  }
  function highlight(element, value) {
    const source = String(value ?? '');
    const needles = terms(ui.query.value);
    if (!needles.length) {
      element.textContent = source;
      return;
    }
    const lower = source.toLocaleLowerCase();
    let from = 0;
    while (from < source.length) {
      let best = -1,
        length = 0;
      for (const word of needles) {
        const index = lower.indexOf(word, from);
        if (index >= 0 && (best < 0 || index < best)) {
          best = index;
          length = word.length;
        }
      }
      if (best < 0) {
        element.append(document.createTextNode(source.slice(from)));
        break;
      }
      if (best > from) element.append(document.createTextNode(source.slice(from, best)));
      element.append(node('mark', '', source.slice(best, best + length)));
      from = best + length;
    }
  }
  function messageState(container, title, description, error = false) {
    clear(container);
    const box = node('div', `state-box${error ? ' error-state' : ''}`);
    box.append(node('h3', '', title), node('p', '', description));
    container.append(box);
  }
  async function post(path, body = {}) {
    const response = await fetch(path, {
      method: 'POST',
      headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      cache: 'no-store',
    });
    let payload;
    try {
      payload = await response.json();
    } catch {
      throw new Error(`The server returned an unreadable response (${response.status}).`);
    }
    if (!response.ok)
      throw new Error(readable(payload?.error, `Request failed (${response.status}).`));
    return payload;
  }
  function resetReader() {
    threadSerial++;
    selected = null;
    thread = null;
    selectedHistory = false;
    ui.reader.hidden = true;
    ui['content-grid'].classList.remove('with-reader');
    ui['reader-heading'].textContent = 'Conversation';
    ui['reader-meta'].textContent = '';
    ui['page-position'].textContent = '';
    ui['copy-feedback'].textContent = '';
    ui['previous-page'].disabled = true;
    ui['next-page'].disabled = true;
    clear(ui['reader-messages']);
    for (const card of ui.results.querySelectorAll('.result')) card.classList.remove('selected');
  }
  function clearResults() {
    searchSerial++;
    hits = [];
    ui['search-form'].querySelector('button[type="submit"]').disabled = false;
    ui['result-count'].textContent = '';
    ui['result-meta'].textContent = '';
    resetReader();
    messageState(ui.results, 'Search this scope.', 'Enter a phrase to see matching conversations.');
  }
  function lock(focus = true) {
    unlockSerial++;
    healthSerial++;
    clearResults();
    key = null;
    status = null;
    ui['api-key'].value = '';
    ui.query.value = '';
    ui.source.replaceChildren(node('option', '', 'All sources'));
    ui.source.firstChild.value = '';
    ui.history.checked = false;
    ui['history-state'].textContent = 'OFF';
    ui['history-control'].hidden = true;
    ui['project-name'].textContent = '';
    ui.coverage.textContent = '';
    ui['scope-note'].textContent = '';
    ui['health-summary'].textContent = '';
    ui['key-error'].textContent = '';
    ui['key-error'].hidden = true;
    const unlockButton = ui['key-form'].querySelector('button');
    unlockButton.disabled = false;
    unlockButton.textContent = 'Unlock →';
    ui.workspace.hidden = true;
    ui['unlock-view'].hidden = false;
    ui['health-button'].hidden = true;
    ui['lock-button'].hidden = true;
    ui.connection.textContent = 'Locked';
    ui.connection.classList.remove('connected');
    if (ui['health-dialog'].open) ui['health-dialog'].close();
    clear(ui['health-sources']);
    if (focus) ui['api-key'].focus();
  }
  function showStatus(data) {
    status = data;
    ui['project-name'].textContent = data.project ? `/ ${data.project}` : '';
    ui.connection.textContent = 'Connected · read only';
    ui.connection.classList.add('connected');
    ui['health-button'].hidden = false;
    ui['lock-button'].hidden = false;
    ui['unlock-view'].hidden = true;
    ui.workspace.hidden = false;
    clear(ui.source);
    ui.source.append(node('option', '', 'All sources'));
    ui.source.firstChild.value = '';
    const sources = Array.isArray(data.sources) ? data.sources : [];
    for (const source of sources) {
      const option = node('option', '', readable(source.source));
      option.value = String(source.source ?? '');
      ui.source.append(option);
    }
    ui['history-control'].hidden = !data.history;
    ui.history.checked = false;
    ui['history-state'].textContent = 'OFF';
    const hybrid = document.querySelector('input[name="mode"][value="hybrid"]');
    const text = document.querySelector('input[name="mode"][value="text"]');
    hybrid.disabled = !data.semantic;
    text.checked = !data.semantic;
    hybrid.checked = !!data.semantic;
    const count = sources.reduce((sum, source) => sum + (Number(source.current) || 0), 0);
    ui.coverage.textContent = `${count.toLocaleString()} current records across ${sources.length} ${sources.length === 1 ? 'source' : 'sources'} · ${data.semantic ? 'Semantic search configured' : 'Text search configured'}`;
    ui['scope-note'].textContent = data.history
      ? 'History OFF searches current records. Turn it on to search the separate archive.'
      : 'Searching current records. The history archive is unavailable.';
    messageState(
      ui.results,
      'A thought is waiting to be found.',
      'Enter a phrase above to explore your conversations.',
    );
    ui['result-count'].textContent = '';
    ui['result-meta'].textContent = '';
    ui.query.focus();
  }
  async function unlock(event) {
    event.preventDefault();
    const candidate = ui['api-key'].value;
    if (!candidate) return;
    const serial = ++unlockSerial;
    key = candidate;
    const button = ui['key-form'].querySelector('button');
    button.disabled = true;
    button.textContent = 'Connecting…';
    ui['key-error'].hidden = true;
    try {
      const data = await post('/api/status');
      if (serial === unlockSerial) {
        showStatus(data);
        ui['api-key'].value = '';
      }
    } catch (error) {
      if (serial === unlockSerial) {
        key = null;
        ui['key-error'].textContent = error.message;
        ui['key-error'].hidden = false;
      }
    } finally {
      if (serial === unlockSerial) {
        button.disabled = false;
        button.textContent = 'Unlock →';
      }
    }
  }
  function resultCard(hit, index) {
    const button = node(
      'button',
      `result${selected?.event_id === hit.event_id && selected?.revision === hit.revision ? ' selected' : ''}`,
    );
    button.type = 'button';
    button.dataset.resultIndex = String(index);
    const top = node('div', 'result-top');
    top.append(
      node('span', 'result-source', readable(hit.source, 'Source unknown')),
      node('span', 'result-at', date(hit.at)),
    );
    const title = node('h3', '', readable(hit.thread || hit.key, 'Conversation'));
    const excerpt = node('p', 'result-excerpt');
    highlight(excerpt, hit.text);
    const bottom = node('div', 'result-bottom');
    bottom.append(
      node('span', '', `${readable(hit.role, 'Message')} · ${readable(hit.project, 'Project')}`),
      node('span', '', 'Read thread →'),
    );
    button.append(top, title, excerpt, bottom);
    button.addEventListener('click', () => openThread(hit));
    return button;
  }
  async function search(event) {
    event.preventDefault();
    const query = ui.query.value.trim();
    if (!query || !key) return;
    const serial = ++searchSerial;
    const button = ui['search-form'].querySelector('button[type="submit"]');
    button.disabled = true;
    ui['result-count'].textContent = '';
    ui['result-meta'].textContent = '';
    messageState(
      ui.results,
      'Searching…',
      ui.history.checked
        ? 'Looking in the separate history archive.'
        : 'Looking in current records.',
    );
    closeReader();
    try {
      const data = await post('/api/search', {
        query,
        source: ui.source.value || null,
        mode: ui['search-form'].elements.mode.value,
        history: !!ui.history.checked,
      });
      if (serial !== searchSerial) return;
      hits = Array.isArray(data.hits) ? data.hits : [];
      ui['result-count'].textContent = `${hits.length} ${hits.length === 1 ? 'match' : 'matches'}`;
      const omitted = Number(data.omitted) || 0;
      const elapsed = Number.isFinite(Number(data.elapsed_ms))
        ? `${Math.round(Number(data.elapsed_ms))} ms`
        : 'Time unavailable';
      ui['result-meta'].textContent =
        `${omitted} omitted · ${elapsed}${data.ranking ? ` · ${String(data.ranking)}` : ''}`;
      clear(ui.results);
      if (!hits.length)
        messageState(
          ui.results,
          'No matches found.',
          'Try a different phrase, source, or search mode.',
        );
      else hits.forEach((hit, index) => ui.results.append(resultCard(hit, index)));
    } catch (error) {
      if (serial === searchSerial)
        messageState(ui.results, 'Search could not finish.', error.message, true);
    } finally {
      if (serial === searchSerial) button.disabled = false;
    }
  }
  function closeReader() {
    resetReader();
  }
  function provenanceText(value) {
    if (!value || typeof value !== 'object') return '';
    return Object.entries(value)
      .map(
        ([name, detail]) =>
          `${name}: ${typeof detail === 'object' ? JSON.stringify(detail) : String(detail)}`,
      )
      .join(' · ');
  }
  function renderThread(data) {
    thread = data;
    const messages = Array.isArray(data.messages) ? data.messages : [];
    ui['reader-heading'].textContent = readable(selected.thread || selected.key, 'Conversation');
    ui['reader-meta'].textContent =
      `${readable(selected.source, 'Source unknown')} · ${date(selected.at)} · revision ${readable(selected.revision)}`;
    clear(ui['reader-messages']);
    if (!messages.length)
      messageState(
        ui['reader-messages'],
        'No messages on this page.',
        'Try an earlier or later page.',
      );
    for (const message of messages) {
      const article = node(
        'article',
        `message${message.event_id === data.anchor ? ' anchor' : ''}`,
      );
      const head = node('div', 'message-head');
      head.append(node('strong', '', readable(message.role)), node('span', '', date(message.at)));
      const body = node('div', 'message-text');
      highlight(body, message.text);
      article.append(head, body);
      const provenance = provenanceText(message.provenance);
      if (provenance) article.append(node('p', 'provenance', provenance));
      ui['reader-messages'].append(article);
    }
    ui['previous-page'].disabled = data.previous === null || data.previous === undefined;
    ui['next-page'].disabled = data.next === null || data.next === undefined;
    const offset = Number(data.offset) || 0;
    ui['page-position'].textContent =
      `${messages.length ? offset + 1 : 0}–${offset + messages.length} of ${readable(data.total, '?')}`;
    requestAnimationFrame(() => {
      const anchor = ui['reader-messages'].querySelector('.anchor');
      if (anchor) anchor.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
  }
  async function loadThread(offset) {
    if (!selected) return;
    const serial = ++threadSerial;
    ui['reader-heading'].textContent = 'Conversation';
    ui['reader-meta'].textContent = '';
    ui['page-position'].textContent = '';
    messageState(
      ui['reader-messages'],
      'Opening transcript…',
      'Loading this part of the conversation.',
    );
    ui['previous-page'].disabled = true;
    ui['next-page'].disabled = true;
    const body = {
      event_id: selected.event_id,
      revision: selected.revision,
      history: selectedHistory,
    };
    if (offset !== undefined) body.offset = offset;
    try {
      const data = await post('/api/thread', body);
      if (serial === threadSerial) renderThread(data);
    } catch (error) {
      if (serial === threadSerial) {
        thread = null;
        messageState(ui['reader-messages'], 'Transcript unavailable.', error.message, true);
      }
    }
  }
  function openThread(hit) {
    selected = hit;
    thread = null;
    selectedHistory = !!ui.history.checked;
    ui.reader.hidden = false;
    ui['content-grid'].classList.add('with-reader');
    ui['copy-feedback'].textContent = '';
    for (const card of ui.results.querySelectorAll('.result'))
      card.classList.toggle('selected', hits[Number(card.dataset.resultIndex)] === hit);
    loadThread();
    if (matchMedia('(max-width: 1000px)').matches)
      ui.reader.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }
  async function copyCitation() {
    if (!selected) return;
    const citedHit = selected;
    const provenance = provenanceText(selected.provenance);
    const citation = `${readable(selected.project)} / ${readable(selected.source)} / ${readable(selected.thread || selected.key)} · event ${readable(selected.event_id)} · revision ${readable(selected.revision)} · archive ${selectedHistory ? 'ON' : 'OFF'}${provenance ? ` · provenance ${provenance}` : ''}`;
    try {
      await navigator.clipboard.writeText(citation);
      if (selected === citedHit) ui['copy-feedback'].textContent = 'Citation copied';
    } catch {
      if (selected === citedHit) ui['copy-feedback'].textContent = 'Clipboard unavailable';
    }
  }
  async function health() {
    const activeKey = key;
    const serial = ++healthSerial;
    ui['health-dialog'].showModal();
    ui['health-summary'].textContent = 'Checking source health…';
    clear(ui['health-sources']);
    try {
      const data = await post('/api/monitor');
      if (serial !== healthSerial || key !== activeKey || !ui['health-dialog'].open) return;
      ui['health-summary'].textContent = `Overall status: ${readable(data.status)}`;
      for (const source of Array.isArray(data.sources) ? data.sources : []) {
        const row = node('div', 'health-row');
        const head = node('div', 'health-row-head');
        head.append(
          node('span', '', readable(source.source)),
          node('span', `status-${source.status}`, readable(source.status)),
        );
        row.append(
          head,
          node(
            'p',
            '',
            `${Number(source.current || 0).toLocaleString()} current records${Array.isArray(source.issues) && source.issues.length ? ` · ${source.issues.join(' · ')}` : ''}`,
          ),
        );
        ui['health-sources'].append(row);
      }
      if (!ui['health-sources'].children.length)
        ui['health-sources'].append(node('p', 'card-note', 'No per-source details were returned.'));
    } catch (error) {
      if (serial === healthSerial && key === activeKey && ui['health-dialog'].open)
        ui['health-summary'].textContent = `Health check failed: ${error.message}`;
    }
  }

  ui['key-form'].addEventListener('submit', unlock);
  ui['lock-button'].addEventListener('click', () => lock());
  ui['search-form'].addEventListener('submit', search);
  ui.history.addEventListener('change', () => {
    ui['history-state'].textContent = ui.history.checked ? 'ON' : 'OFF';
    ui['scope-note'].textContent = ui.history.checked
      ? 'History ON searches the separate archive only. Current records are excluded.'
      : 'History OFF searches current records. Turn it on to search the separate archive.';
    clearResults();
  });
  ui.source.addEventListener('change', clearResults);
  ui['search-form']
    .querySelectorAll('input[name="mode"]')
    .forEach((input) => input.addEventListener('change', clearResults));
  ui['reader-close'].addEventListener('click', closeReader);
  ui['reader-back'].addEventListener('click', () => {
    closeReader();
    ui['results-heading'].scrollIntoView({ block: 'start' });
  });
  ui['copy-citation'].addEventListener('click', copyCitation);
  ui['previous-page'].addEventListener('click', () => {
    if (thread?.previous != null) loadThread(thread.previous);
  });
  ui['next-page'].addEventListener('click', () => {
    if (thread?.next != null) loadThread(thread.next);
  });
  ui['health-button'].addEventListener('click', health);
  ui['health-close'].addEventListener('click', () => ui['health-dialog'].close());
  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && key) {
      event.preventDefault();
      ui.query.focus();
      ui.query.select();
    }
  });
  window.addEventListener('pagehide', () => lock(false));
})();
