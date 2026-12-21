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
  let selectedQuery = '';
  let submittedQuery = '';
  let searchSerial = 0;
  let threadSerial = 0;
  let unlockSerial = 0;
  let healthSerial = 0;
  let unlockController = null;
  let threadController = null;
  let healthController = null;
  const searchControllers = new Set();

  function isLocalHostname(hostname) {
    const host = String(hostname || '').toLowerCase();
    return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]';
  }
  function isSecureOrigin() {
    return window.location.protocol === 'https:' || isLocalHostname(window.location.hostname);
  }
  function isAbortError(error) {
    return error?.name === 'AbortError';
  }
  function abortController(controller) {
    if (controller) controller.abort();
    return null;
  }
  function abortSearches() {
    for (const controller of searchControllers) controller.abort();
    searchControllers.clear();
  }
  function sameHit(first, second) {
    return Boolean(
      first && second && first.event_id === second.event_id && first.revision === second.revision,
    );
  }
  function enforceOriginSecurity() {
    const unlockButton = ui['key-form'].querySelector('button');
    if (isSecureOrigin()) {
      ui['api-key'].disabled = false;
      unlockButton.disabled = false;
      return true;
    }
    ui['api-key'].value = '';
    ui['api-key'].disabled = true;
    unlockButton.disabled = true;
    ui.connection.textContent = 'Locked · HTTPS required';
    ui.connection.classList.remove('connected');
    ui['key-error'].textContent =
      'HTTPS is required before entering an access key on a non-local address.';
    ui['key-error'].hidden = false;
    return false;
  }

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
        (String(query || '').toLocaleLowerCase().match(/[\p{L}\p{N}]+/gu) || []).filter(
          (part) => part.length > 1,
        ),
      ),
    ]
      .sort((a, b) => b.length - a.length)
      .slice(0, 24);
  }
  function highlight(element, value, queryText) {
    clear(element);
    const source = String(value ?? '');
    const needles = terms(queryText);
    if (!needles.length) {
      element.textContent = source;
      return;
    }
    const lower = source.toLocaleLowerCase();
    let from = 0, marks = 0;
    while (from < source.length) {
      if (marks++ >= 100) {
        element.append(document.createTextNode(source.slice(from)));
        break;
      }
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
  function messageState(container, title, description, error = false, action = null) {
    clear(container);
    const box = node('div', `state-box${error ? ' error-state' : ''}`);
    box.append(node('h3', '', title), node('p', '', description));
    if (action && typeof action.onClick === 'function') {
      const button = node('button', 'quiet-button state-action', action.label);
      button.type = 'button';
      button.addEventListener('click', action.onClick);
      box.append(button);
    }
    container.append(box);
  }
  async function post(path, body = {}, signal) {
    const response = await fetch(path, {
      method: 'POST',
      headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      cache: 'no-store',
      credentials: 'omit',
      redirect: 'error',
      signal,
    });
    let payload;
    try {
      payload = await response.json();
    } catch {
      const error = new Error(`The server returned an unreadable response (${response.status}).`);
      error.status = response.status;
      throw error;
    }
    if (!response.ok) {
      const error = new Error(readable(payload?.error, `Request failed (${response.status}).`));
      error.status = response.status;
      throw error;
    }
    return payload;
  }
  function resetReader() {
    threadSerial++;
    threadController = abortController(threadController);
    selected = null;
    thread = null;
    selectedHistory = false;
    selectedQuery = '';
    ui.reader.hidden = true;
    ui['content-grid'].classList.remove('with-reader');
    ui['reader-heading'].textContent = 'Conversation';
    ui['reader-meta'].textContent = '';
    ui['page-position'].textContent = '';
    ui['copy-feedback'].textContent = '';
    ui['copy-citation'].disabled = true;
    ui['previous-page'].disabled = true;
    ui['next-page'].disabled = true;
    clear(ui['reader-messages']);
    for (const card of ui.results.querySelectorAll('.result')) card.classList.remove('selected');
  }
  function clearResults() {
    searchSerial++;
    abortSearches();
    submittedQuery = '';
    hits = [];
    ui['search-form'].querySelector('button[type="submit"]').disabled = false;
    ui['result-count'].textContent = '';
    ui['result-meta'].textContent = '';
    ui['result-meta'].classList.remove('refining');
    resetReader();
    messageState(ui.results, 'Search this scope.', 'Enter a phrase to see matching conversations.');
  }
  function lock(focus = true) {
    unlockSerial++;
    healthSerial++;
    unlockController = abortController(unlockController);
    healthController = abortController(healthController);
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
    if (!enforceOriginSecurity()) return;
    if (focus) ui['api-key'].focus();
  }
  function showStatus(data) {
    status = data;
    ui['project-name'].textContent = data.project ? `/ ${data.project}` : '';
    ui.connection.textContent = 'Connected · read only';
    ui.connection.classList.add('connected');
    ui['health-button'].hidden = !data.monitor;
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
    ui['result-meta'].classList.remove('refining');
    ui.query.focus();
  }
  async function unlock(event) {
    event.preventDefault();
    if (!enforceOriginSecurity()) return;
    const candidate = ui['api-key'].value;
    if (!candidate) return;
    const serial = ++unlockSerial;
    unlockController = abortController(unlockController);
    const controller = new AbortController();
    unlockController = controller;
    key = candidate;
    const button = ui['key-form'].querySelector('button');
    button.disabled = true;
    button.textContent = 'Connecting…';
    ui['key-error'].hidden = true;
    try {
      const data = await post('/api/status', {}, controller.signal);
      if (serial === unlockSerial && key === candidate) {
        showStatus(data);
        ui['api-key'].value = '';
      }
    } catch (error) {
      if (isAbortError(error)) return;
      if (serial === unlockSerial && key === candidate) {
        key = null;
        ui['key-error'].textContent = error.message;
        ui['key-error'].hidden = false;
      }
    } finally {
      if (unlockController === controller) unlockController = null;
      if (serial === unlockSerial) {
        button.disabled = !isSecureOrigin();
        button.textContent = 'Unlock →';
      }
    }
  }
  function formatResultMeta(data, extraNote = '') {
    const omitted = Number(data.omitted) || 0;
    const elapsed = Number.isFinite(Number(data.elapsed_ms))
      ? `${Math.round(Number(data.elapsed_ms))} ms`
      : 'Time unavailable';
    const parts = [`${omitted} omitted`, elapsed];
    if (data.ranking) parts.push(String(data.ranking));
    const proj = data.projection;
    if (proj && typeof proj === 'object') {
      const pending = Number(proj.pending_backlog);
      const hasPending = Number.isFinite(pending) && pending > 0;
      if (proj.lagging && hasPending) {
        parts.push(`index catching up (${Math.trunc(pending).toLocaleString()} pending)`);
      } else if (hasPending) {
        parts.push(`${Math.trunc(pending).toLocaleString()} pending`);
      } else if (proj.lagging) {
        parts.push('index catching up');
      }
    }
    if (extraNote) parts.push(extraNote);
    return parts.join(' · ');
  }
  function resultCard(hit, index, queryText, useHistory) {
    const button = node('button', `result${sameHit(selected, hit) ? ' selected' : ''}`);
    button.type = 'button';
    button.dataset.resultIndex = String(index);
    const top = node('div', 'result-top');
    top.append(
      node('span', 'result-source', readable(hit.source, 'Source unknown')),
      node('span', 'result-at', date(hit.at)),
    );
    const title = node('h3', '', readable(hit.thread || hit.key, 'Conversation'));
    const excerpt = node('p', 'result-excerpt');
    highlight(excerpt, hit.text, queryText);
    const bottom = node('div', 'result-bottom');
    bottom.append(
      node('span', '', `${readable(hit.role, 'Message')} · ${readable(hit.project, 'Project')}`),
      node('span', '', 'Read thread →'),
    );
    button.append(top, title, excerpt, bottom);
    button.addEventListener('click', () => openThread(hit, queryText, useHistory));
    return button;
  }
  function renderResults(data, queryText, useHistory, { preview = false, note = '' } = {}) {
    hits = Array.isArray(data.hits) ? data.hits : [];
    ui['result-count'].textContent = `${hits.length} ${hits.length === 1 ? 'match' : 'matches'}`;
    ui['result-meta'].textContent = formatResultMeta(data, note);
    ui['result-meta'].classList.toggle('refining', preview);
    clear(ui.results);
    if (!hits.length) {
      if (preview) {
        messageState(
          ui.results,
          'Refining with meaning + text…',
          'No exact text matches yet. Waiting for semantic ranking.',
        );
      } else {
        messageState(
          ui.results,
          'No matches found.',
          'Try a different phrase, source, or search mode.',
        );
      }
      return;
    }
    hits.forEach((hit, index) => ui.results.append(resultCard(hit, index, queryText, useHistory)));
  }
  async function executeSearch(queryOverride) {
    const query = (queryOverride !== undefined ? queryOverride : ui.query.value).trim();
    if (!query || !key) return;
    const activeKey = key;
    const serial = ++searchSerial;
    abortSearches();
    submittedQuery = query;
    const source = ui.source.value || null;
    const mode = ui['search-form'].elements.mode.value;
    const useHistory = !!ui.history.checked;
    const button = ui['search-form'].querySelector('button[type="submit"]');
    button.disabled = true;
    ui['result-count'].textContent = '';
    ui['result-meta'].textContent = '';
    ui['result-meta'].classList.remove('refining');
    messageState(
      ui.results,
      'Searching…',
      useHistory ? 'Looking in the separate history archive.' : 'Looking in current records.',
    );
    closeReader();

    const isCurrent = () => serial === searchSerial && key === activeKey;
    const requestSearch = async (requestMode, controller) => {
      searchControllers.add(controller);
      try {
        return await post(
          '/api/search',
          { query, source, mode: requestMode, history: useHistory },
          controller.signal,
        );
      } finally {
        searchControllers.delete(controller);
      }
    };

    if (mode !== 'hybrid' || !status?.semantic) {
      const controller = new AbortController();
      try {
        const data = await requestSearch(mode, controller);
        if (!isCurrent()) return;
        renderResults(data, query, useHistory);
      } catch (error) {
        if (!isAbortError(error) && isCurrent())
          messageState(ui.results, 'Search could not finish.', error.message, true);
      } finally {
        if (isCurrent()) button.disabled = false;
      }
      return;
    }

    const lexicalController = new AbortController();
    const hybridController = new AbortController();
    let hybridSucceeded = false;
    let hybridFailed = false;
    let previewData = null;

    const lexicalTask = requestSearch('text', lexicalController)
      .then((data) => {
        if (!isCurrent() || hybridSucceeded) return;
        previewData = data;
        if (!hybridFailed) {
          renderResults(data, query, useHistory, {
            preview: true,
            note: 'text preview · ranking meaning + text…',
          });
          button.disabled = false;
        }
      })
      .catch(() => {
        // Hybrid request determines final state if the fast lexical preview fails or aborts.
      });

    try {
      const data = await requestSearch('hybrid', hybridController);
      hybridSucceeded = true;
      lexicalController.abort();
      if (!isCurrent()) return;
      renderResults(data, query, useHistory);
    } catch (error) {
      hybridFailed = true;
      if (isAbortError(error)) return;
      if (error.status === 401 || error.status === 403) {
        lexicalController.abort();
        if (isCurrent()) messageState(ui.results, 'Search could not finish.', error.message, true);
        return;
      }
      await lexicalTask;
      if (!isCurrent()) return;
      if (previewData) {
        renderResults(previewData, query, useHistory, {
          preview: false,
          note: 'text results · meaning + text unavailable',
        });
      } else {
        messageState(ui.results, 'Search could not finish.', error.message, true);
      }
    } finally {
      if (isCurrent()) button.disabled = false;
    }
  }
  function search(event) {
    event.preventDefault();
    executeSearch();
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
  function revisionBadge(message) {
    if (message.withdrawn === true) return node('span', 'message-badge message-badge-withdrawn', 'Withdrawn');
    if (message.current === false || message.superseded === true || message.superseded_by)
      return node('span', 'message-badge message-badge-superseded', 'Superseded');
    if (message.original === true) return node('span', 'message-badge', 'Original');
    return null;
  }
  function renderThread(data) {
    thread = data;
    const messages = Array.isArray(data.messages) ? data.messages : [];
    ui['reader-heading'].textContent = readable(selected.thread || selected.key, 'Conversation');
    ui['reader-meta'].textContent =
      `${readable(selected.source, 'Source unknown')} · ${date(selected.at)} · revision ${readable(selected.revision)}`;
    ui['copy-citation'].disabled = false;
    clear(ui['reader-messages']);
    if (!messages.length)
      messageState(
        ui['reader-messages'],
        'No messages on this page.',
        'Try an earlier or later page.',
      );
    for (const message of messages) {
      const isAnchor =
        message.event_id === data.anchor &&
        (!data.anchor_revision || message.revision === data.anchor_revision);
      const article = node('article', `message${isAnchor ? ' anchor' : ''}`);
      const head = node('div', 'message-head');
      const roleGroup = node('span', 'message-role');
      roleGroup.append(node('strong', '', readable(message.role)));
      const badge = revisionBadge(message);
      if (badge) roleGroup.append(badge);
      head.append(roleGroup, node('span', '', date(message.at)));
      const body = node('div', 'message-text');
      highlight(body, message.text, selectedQuery);
      article.append(head, body);
      if (message.text_complete === false) {
        const controls = node('div', 'passage-controls');
        const start = message.text_offset;
        const end = message.next_offset ?? message.text_total;
        controls.append(node('span', '', `Characters ${start+1}–${end} of ${message.text_total}`));
        for (const [label, position] of [['Previous part', message.previous_offset], ['Next part', message.next_offset]]) {
          if (!Number.isInteger(position)) continue;
          const button = node('button', '', label);
          button.type = 'button';
          button.addEventListener('click', () => loadThread(data.offset, {
            event_id: message.event_id, revision: message.revision, offset: position,
          }));
          controls.append(button);
        }
        article.append(controls);
      }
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
  async function loadThread(offset, passage) {
    if (!selected || !key) return;
    const activeKey = key;
    const activeHit = selected;
    const activeHistory = selectedHistory;
    const serial = ++threadSerial;
    threadController = abortController(threadController);
    const controller = new AbortController();
    threadController = controller;
    thread = null;
    ui['reader-heading'].textContent = 'Conversation';
    ui['reader-meta'].textContent = '';
    ui['page-position'].textContent = '';
    ui['copy-feedback'].textContent = '';
    ui['copy-citation'].disabled = true;
    ui['previous-page'].disabled = true;
    ui['next-page'].disabled = true;
    messageState(
      ui['reader-messages'],
      'Opening transcript…',
      'Loading this part of the conversation.',
    );
    const body = {
      event_id: activeHit.event_id,
      revision: activeHit.revision,
      history: activeHistory,
    };
    if (offset !== undefined) body.offset = offset;
    if (passage) body.passage = passage;
    else if (offset === undefined && activeHit.text_total > 8192) {
      body.passage = { event_id: activeHit.event_id, revision: activeHit.revision,
        offset: Math.floor(activeHit.text_offset / 8192) * 8192 };
    }
    try {
      const data = await post('/api/thread', body, controller.signal);
      if (serial === threadSerial && key === activeKey) renderThread(data);
    } catch (error) {
      if (isAbortError(error) || serial !== threadSerial || key !== activeKey) return;
      thread = null;
      ui['reader-heading'].textContent = 'Transcript unavailable';
      ui['reader-meta'].textContent = '';
      ui['page-position'].textContent = '';
      ui['copy-citation'].disabled = true;
      ui['previous-page'].disabled = true;
      ui['next-page'].disabled = true;
      if (error.status === 404) {
        for (const card of ui.results.querySelectorAll('.result')) {
          if (sameHit(hits[Number(card.dataset.resultIndex)], activeHit)) {
            card.classList.remove('selected');
            card.classList.add('stale');
          }
        }
        messageState(
          ui['reader-messages'],
          'This result is no longer current.',
          'The message changed or was withdrawn after your search. Previous transcript quotes cannot be shown. Search again for current records.',
          true,
          submittedQuery
            ? {
                label: 'Search again',
                onClick: () => {
                  ui.query.value = submittedQuery;
                  executeSearch(submittedQuery);
                },
              }
            : null,
        );
      } else {
        messageState(ui['reader-messages'], 'Transcript unavailable.', error.message, true, {
          label: 'Try again',
          onClick: () => loadThread(offset, passage),
        });
      }
    } finally {
      if (threadController === controller) threadController = null;
    }
  }
  function openThread(hit, queryText = submittedQuery, useHistory = !!ui.history.checked) {
    selected = hit;
    thread = null;
    selectedHistory = useHistory;
    selectedQuery = queryText;
    ui.reader.hidden = false;
    ui['content-grid'].classList.add('with-reader');
    ui['copy-feedback'].textContent = '';
    for (const card of ui.results.querySelectorAll('.result'))
      card.classList.toggle('selected', sameHit(hits[Number(card.dataset.resultIndex)], hit));
    loadThread();
    if (matchMedia('(max-width: 1000px)').matches)
      ui.reader.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }
  async function copyCitation() {
    if (!selected || !thread) return;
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
    if (!key || !status?.monitor) return;
    const activeKey = key;
    const serial = ++healthSerial;
    healthController = abortController(healthController);
    const controller = new AbortController();
    healthController = controller;
    if (!ui['health-dialog'].open) ui['health-dialog'].showModal();
    ui['health-summary'].textContent = 'Checking source health…';
    clear(ui['health-sources']);
    try {
      const data = await post('/api/monitor', {}, controller.signal);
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
      if (isAbortError(error)) return;
      if (serial === healthSerial && key === activeKey && ui['health-dialog'].open)
        ui['health-summary'].textContent = `Health check failed: ${error.message}`;
    } finally {
      if (healthController === controller) healthController = null;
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
  ui['health-dialog'].addEventListener('close', () => {
    healthSerial++;
    healthController = abortController(healthController);
  });
  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && key) {
      event.preventDefault();
      ui.query.focus();
      ui.query.select();
    }
    if (event.key === 'Escape' && !ui.reader.hidden && !ui['health-dialog'].open) closeReader();
  });
  window.addEventListener('pagehide', () => lock(false));
  enforceOriginSecurity();
})();
