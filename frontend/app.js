/* AuraAI's deliberately small, dependency-free frontend. */
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = {
  user: null, conversationId: null, conversations: [], streaming: false,
  settings: {}, profile: {}, voices: [], currentCall: null,
  recognition: null, listening: false, voiceWanted: false, voiceSession: null,
  speaking: false, speechGeneration: 0, speechResolver: null,
  speak: true, socket: null, confirmationId: null, codePatchId: null, codePatchSeen: new Set(),
  activity: [],
};

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function toast(message, duration = 4500) {
  const node = $('#toast');
  node.textContent = message;
  node.classList.remove('hidden');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => node.classList.add('hidden'), duration);
}

async function api(path, options = {}) {
  const config = { credentials: 'same-origin', ...options };
  if (config.body && typeof config.body !== 'string') {
    config.headers = { 'Content-Type': 'application/json', ...(config.headers || {}) };
    config.body = JSON.stringify(config.body);
  }
  const response = await fetch(path, config);
  if (response.status === 401) {
    showAuth();
    throw new Error('Please sign in again.');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || data.error || `Request failed (${response.status})`);
  return data;
}

function showAuth() {
  state.user = null;
  stopListening(); stopSpeaking();
  $('#app-shell').classList.add('hidden');
  $('#auth-screen').classList.remove('hidden');
  closeAllModals();
}

function showApp(user) {
  state.user = user;
  $('#auth-screen').classList.add('hidden');
  $('#app-shell').classList.remove('hidden');
  $('#profile-name').textContent = user.name || 'Aura user';
  $('#profile-email').textContent = user.email || 'Signed in';
  $('#profile-avatar').textContent = (user.name || user.email || 'A').charAt(0).toUpperCase();
  loadConversations();
  loadGeneral();
  connectSocket();
  const tab = new URLSearchParams(location.search).get('tab');
  if (tab) openSettings(tab);
}

async function init() {
  bindEvents();
  try {
    const config = await api('/api/config');
    if (!config.google_login_configured) {
      $('#auth-note').textContent = 'Google sign-in needs server OAuth credentials. You can still explore the demo.';
    }
  } catch (_) { /* auth screen remains usable */ }
  try {
    const user = await api('/api/auth/me');
    showApp(user);
  } catch (_) {
    showAuth();
  }
  if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
}

// ---------- Conversations and chat ----------
async function loadConversations() {
  try {
    state.conversations = await api('/api/conversations');
    renderConversationList();
    if (!state.conversationId && state.conversations.length) {
      await selectConversation(state.conversations[0].id);
    }
  } catch (error) { toast(error.message); }
}

function renderConversationList() {
  const list = $('#conversation-list');
  list.replaceChildren();
  if (!state.conversations.length) list.append(el('p', 'fine-print', 'Your conversations will appear here.'));
  state.conversations.forEach(conversation => {
    const button = el('button', `conversation-item${conversation.id === state.conversationId ? ' active' : ''}`);
    button.append(el('span', '', conversation.title || 'New conversation'));
    button.addEventListener('click', () => selectConversation(conversation.id));
    list.append(button);
  });
}

async function selectConversation(id) {
  state.conversationId = id;
  resetActivity();
  $('#sidebar').classList.remove('open');
  renderConversationList();
  $('#messages').replaceChildren();
  $('#welcome').classList.add('hidden');
  try {
    const messages = await api(`/api/conversations/${id}/messages`);
    if (!messages.length) $('#welcome').classList.remove('hidden');
    messages.forEach(message => addMessage(message.role, message.content));
    scrollChat();
  } catch (error) { toast(error.message); }
}

function newConversation() {
  state.conversationId = null;
  resetActivity();
  $('#messages').replaceChildren();
  $('#welcome').classList.remove('hidden');
  renderConversationList();
  $('#message-input').focus();
  $('#sidebar').classList.remove('open');
}

function addMessage(role, content = '', typing = false) {
  $('#welcome').classList.add('hidden');
  const row = el('div', `message ${role === 'user' ? 'user' : 'assistant'}`);
  const avatar = el('div', 'message-avatar', role === 'user' ? 'You' : 'A');
  avatar.style.fontSize = role === 'user' ? '9px' : '';
  const contentNode = el('div', 'message-content');
  const bubble = el('div', 'message-bubble');
  if (typing) {
    const dots = el('span', 'typing');
    dots.append(el('i'), el('i'), el('i'));
    bubble.append(dots);
  } else bubble.textContent = content;
  contentNode.append(bubble);
  row.append(avatar, contentNode);
  $('#messages').append(row);
  scrollChat();
  return { row, bubble };
}

let scrollFrame = null;
function scrollChat() {
  const area = $('#chat-area');
  if (scrollFrame) cancelAnimationFrame(scrollFrame);
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = null;
    area.scrollTop = area.scrollHeight;
  });
}

function resetActivity() {
  state.activity = [];
  $('#activity-list').replaceChildren();
  $('#activity-panel').classList.add('hidden');
}

function updateActivity(activity) {
  if (!activity?.step) return;
  const index = state.activity.findIndex(item => item.step === activity.step);
  if (index === -1) state.activity.push(activity);
  else state.activity[index] = activity;
  $('#activity-panel').classList.remove('hidden');
  renderActivity();
}

function renderActivity() {
  const list = $('#activity-list');
  list.replaceChildren();
  state.activity.forEach(item => {
    const status = ['running', 'error', 'awaiting_approval', 'completed'].includes(item.status) ? item.status : 'completed';
    const row = el('li', `activity-item ${status}`);
    row.append(el('span', 'activity-dot'));
    const copy = el('div', 'activity-copy');
    copy.append(el('strong', '', item.title || 'Agent step'));
    const note = item.detail || ({ running: 'In progress', error: 'Needs attention', awaiting_approval: 'Approval needed' }[status] || '');
    if (note) copy.append(el('small', '', note));
    row.append(copy);
    list.append(row);
  });
}

async function ensureConversation(message) {
  if (state.conversationId) return state.conversationId;
  const created = await api('/api/conversations', { method: 'POST', body: { title: message.slice(0, 60) } });
  state.conversationId = created.conversation_id;
  return state.conversationId;
}

async function sendMessage(overrideText) {
  if (state.streaming) return;
  const input = $('#message-input');
  const text = (overrideText || input.value).trim();
  if (!text) return;
  resetActivity();
  let speechDone = null;
  state.streaming = true;
  $('#send-button').disabled = true;
  input.value = '';
  input.style.height = 'auto';
  try {
    const conversationId = await ensureConversation(text);
    addMessage('user', text);
    const typing = addMessage('assistant', '', true);
    const response = await fetch('/api/chat/stream', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, conversation_id: conversationId,
        provider: $('#routing-mode').value === 'manual' ? $('#routing-provider').value : null,
        task: null }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `Chat failed (${response.status})`);
    }
    typing.row.remove();
    const assistant = addMessage('assistant');
    let fullText = '';
    let buffer = '';
    let renderFrame = null;
    const renderAssistant = () => {
      if (renderFrame) cancelAnimationFrame(renderFrame);
      renderFrame = null;
      assistant.bubble.textContent = fullText;
      scrollChat();
    };
    const scheduleAssistantRender = () => {
      if (renderFrame) return;
      renderFrame = requestAnimationFrame(renderAssistant);
    };
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    const processEvent = event => {
      if (event === '[DONE]') return;
      let data;
      try { data = JSON.parse(event); } catch (_) { return; }
      if (data.type === 'activity' && data.activity) {
        updateActivity(data.activity);
      } else if (data.type === 'route' && data.provider_name) {
        $('#agent-status').textContent = `${data.provider_name} · ${data.route?.task || 'general'}`;
      } else if (data.type === 'code_patch_requested' && data.patch) {
        showCodePatch(data.patch);
      } else if (data.type === 'token') {
        fullText += data.content || '';
        scheduleAssistantRender();
      } else if (data.type === 'done') {
        fullText = data.message || fullText;
        renderAssistant();
      } else if (data.type === 'error') {
        fullText = data.content || 'Something went wrong.';
        renderAssistant();
      }
    };
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split('\n\n');
      buffer = parts.pop();
      parts.forEach(part => {
        part.split('\n').filter(line => line.startsWith('data:')).forEach(line => processEvent(line.slice(5).trim()));
      });
    }
    if (buffer.trim()) {
      buffer.split('\n').filter(line => line.startsWith('data:')).forEach(line => processEvent(line.slice(5).trim()));
    }
    if (!fullText) {
      fullText = 'Aura returned an empty response. Please try another provider.';
      renderAssistant();
    }
    if (renderFrame) renderAssistant();
    speechDone = speak(fullText);
    await loadConversations();
  } catch (error) {
    toast(error.message);
    const existing = $$('.message.assistant').at(-1);
    if (existing && !existing.querySelector('.message-bubble').textContent) existing.remove();
  } finally {
    state.streaming = false;
    $('#send-button').disabled = false;
    input.focus();
    if (speechDone && typeof speechDone.finally === 'function') {
      speechDone.finally(() => resumeVoiceAfterResponse());
    } else {
      resumeVoiceAfterResponse();
    }
  }
}

// ---------- Settings ----------
function openSettings(tab = 'general') {
  $('#settings-modal').classList.remove('hidden');
  switchTab(tab);
  loadGeneral();
  if (tab === 'plugins') loadPlugins();
  if (tab === 'agents') loadAgents();
  if (tab === 'skills') loadSkills();
}

function closeModal(name) {
  const map = { settings: '#settings-modal', agent: '#agent-modal', provider: '#provider-modal', skill: '#skill-modal', call: '#call-modal', confirmation: '#confirmation-modal', 'code-patch': '#code-patch-modal' };
  if (map[name]) $(map[name]).classList.add('hidden');
  if (name === 'call') state.currentCall = null;
  if (name === 'confirmation') state.confirmationId = null;
  if (name === 'code-patch') state.codePatchId = null;
}

function closeAllModals() {
  $$('.modal').forEach(modal => modal.classList.add('hidden'));
  state.confirmationId = null;
  state.codePatchId = null;
}

function switchTab(tab) {
  $$('.tab').forEach(button => button.classList.toggle('active', button.dataset.tab === tab));
  $$('.tab-panel').forEach(panel => panel.classList.add('hidden'));
  $(`#tab-${tab}`)?.classList.remove('hidden');
}

async function loadGeneral() {
  try {
    const data = await api('/api/settings');
    state.settings = data.settings || {};
    state.profile = data.profile || {};
    const savedSpeak = state.settings.speak_replies !== undefined
      ? state.settings.speak_replies : state.settings.voice?.speak_replies;
    if (typeof savedSpeak === 'boolean') state.speak = savedSpeak;
    const ui = state.settings.ui || {};
    $('#accent-select').value = ui.accent || state.profile.accent || 'violet';
    $('#compact-toggle').checked = Boolean(ui.compact_mode || state.profile.compact_mode);
    $('#speak-toggle').checked = state.speak;
    populateVoices();
    const selectedVoice = state.settings.voice?.selected;
    if (selectedVoice && [...$('#voice-select').options].some(option => option.value === selectedVoice)) {
      $('#voice-select').value = selectedVoice;
    }
    applyPreferences();
  } catch (error) { toast(error.message); }
}

function populateVoices() {
  if (!('speechSynthesis' in window)) return;
  state.voices = speechSynthesis.getVoices();
  const select = $('#voice-select');
  const selected = select.value;
  select.replaceChildren(new Option('Automatic (best available en-IN voice)', 'auto'));
  state.voices.filter(voice => voice.lang.toLowerCase().startsWith('en')).forEach(voice => {
    select.append(new Option(`${voice.name} (${voice.lang})`, voice.name));
  });
  if ([...select.options].some(option => option.value === selected)) select.value = selected;
}

function applyPreferences() {
  const ui = state.settings.ui || {};
  const accent = ui.accent || state.profile.accent || 'violet';
  document.body.dataset.accent = accent;
  document.body.classList.toggle('compact', Boolean(ui.compact_mode || state.profile.compact_mode));
}

async function saveGeneral() {
  const payload = {
    ui: { accent: $('#accent-select').value, compact_mode: $('#compact-toggle').checked },
    voice: { ...(state.settings.voice || {}), selected: $('#voice-select').value },
    speak_replies: $('#speak-toggle').checked,
  };
  state.settings = { ...state.settings, ...payload };
  state.speak = payload.speak_replies;
  applyPreferences();
  try {
    await api('/api/settings', { method: 'PUT', body: { payload: state.settings } });
    toast('Preferences saved.');
  } catch (error) { toast(error.message); }
}

// ---------- Plugins ----------
async function loadPlugins() {
  try {
    const plugins = await api('/api/plugins');
    const list = $('#plugin-list');
    list.replaceChildren();
    plugins.forEach(plugin => {
      const card = el('article', 'plugin-card');
      const top = el('div', 'plugin-card-top');
      top.append(el('div', 'plugin-icon', plugin.icon), el('div', '', plugin.name));
      top.lastChild.append(el('small', '', plugin.enabled ? `Connected${plugin.account ? ` · ${plugin.account}` : ''}` : 'Not connected'));
      card.append(top, el('p', '', plugin.description));
      if (plugin.key === 'supabase') {
        const fields = el('div', 'supabase-fields');
        const url = el('input', 'input'); url.placeholder = 'https://your-project.supabase.co'; url.id = 'supabase-url';
        const key = el('input', 'input'); key.type = 'password'; key.placeholder = 'Anon or service key'; key.id = 'supabase-key';
        fields.append(url, key); card.append(fields);
      }
      const button = el('button', plugin.enabled ? 'secondary' : 'primary', plugin.enabled ? 'Disconnect' : 'Connect');
      button.addEventListener('click', async () => {
        try {
          if (plugin.enabled) {
            if (!confirm(`Disconnect ${plugin.name}? Aura will no longer be able to use it.`)) return;
            await api(`/api/plugins/${plugin.key}/disconnect`, { method: 'POST' });
            toast(`${plugin.name} disconnected.`);
          } else if (plugin.key === 'supabase') {
            const url = $('#supabase-url').value.trim(), key = $('#supabase-key').value.trim();
            if (!url || !key) throw new Error('Enter both the Supabase URL and key.');
            await api('/api/plugins/supabase/connect', { method: 'POST', body: { url, api_key: key } });
            toast('Supabase connected.');
          } else {
            const data = await api(`/api/plugins/${plugin.key}/connect`, { method: 'POST', body: {} });
            if (!data.url) throw new Error('OAuth is not configured for this plugin.');
            location.assign(data.url);
            return;
          }
          loadPlugins();
        } catch (error) { toast(error.message); }
      });
      card.append(button);
      list.append(card);
    });
  } catch (error) { toast(error.message); }
}

async function saveMainModel() {
  const previous = state.settings.llm || {};
  const llm = {
    base_url: $('#main-model-url').value.trim(),
    model: $('#main-model-name').value.trim() || 'qwen3-8b',
    api_key: $('#main-model-key').value,
    enabled: $('#main-model-enabled').checked,
    allow_no_key: $('#main-model-allow-no-key').checked,
  };
  state.settings.llm = llm;
  try {
    await api('/api/settings', { method: 'PUT', body: { payload: state.settings } });
    if (llm.base_url) await api('/api/providers/custom_main', { method: 'PUT', body: {
      name: 'Custom main endpoint', base_url: llm.base_url, model: llm.model, api_key: llm.api_key,
      enabled: llm.enabled, anonymous: false, allow_no_key: llm.allow_no_key, supports_tools: true } });
    toast(llm.enabled && !llm.base_url ? 'Saved. Add a base URL to activate the custom endpoint.' : 'Custom endpoint saved.');
  } catch (error) { toast(error.message); }
}

// ---------- Smart providers ----------
async function loadProviders() {
  try {
    const data = await api('/api/providers');
    state.settings.routing = { ...(state.settings.routing || {}), ...(data.routing || {}) };
    const routing = state.settings.routing;
    $('#routing-mode').value = routing.mode === 'manual' ? 'manual' : 'auto';
    $('#routing-fallback').checked = routing.fallback !== false;
    $('#routing-demo').checked = Boolean(routing.allow_offline_demo);
    const providerSelect = $('#routing-provider');
    providerSelect.replaceChildren(new Option('Automatic for each task', 'auto'));
    data.providers.forEach(provider => {
      if (provider.key !== 'auto') providerSelect.append(new Option(provider.name, provider.key));
    });
    providerSelect.value = routing.provider && data.providers.some(p => p.key === routing.provider) ? routing.provider : 'auto';
    const fallbackLabel = routing.fallback === false ? 'fallback off' : 'fallback on';
    $('#routing-status').textContent = routing.mode === 'manual' ? `manual · ${fallbackLabel}` : `auto · ${fallbackLabel}`;
    const list = $('#provider-list'); list.replaceChildren();
    data.providers.filter(p => p.key !== 'auto').forEach(provider => {
      const row = el('article', 'provider-row');
      const top = el('div', 'provider-row-top');
      const dotClass = !provider.enabled || !provider.configured ? '' :
        provider.status === 'error' ? 'error' :
        provider.status === 'cooling_down' ? 'warn' :
        provider.status === 'ready' ? 'good' : '';
      top.append(el('span', `provider-status-dot ${dotClass}`));
      const copy = el('div', 'provider-row-copy');
      copy.append(el('strong', '', provider.name));
      const status = !provider.enabled ? 'Disabled' : !provider.configured ? 'Not configured' :
        provider.status === 'error' ? 'Last test failed' : provider.status === 'cooling_down' ? `Cooling down · ${provider.cooldown_seconds}s` :
        provider.status === 'ready' ? 'Tested · responding' : provider.anonymous ? 'Configured · keyless route; limits may apply' : provider.has_api_key ? 'Configured · saved key hidden' : 'Configured · not yet tested';
      copy.append(el('small', '', `${status} · ${provider.base_url || 'custom endpoint'} · model: ${provider.model || 'default'}`));
      if (provider.last_error) copy.append(el('small', '', `Last check: ${provider.last_error}`));
      top.append(copy); row.append(top);
      const actions = el('div', 'provider-actions');
      const edit = el('button', 'secondary', 'Edit');
      edit.addEventListener('click', () => openProviderModal(provider));
      const test = el('button', 'secondary', 'Test');
      test.disabled = !provider.enabled || !provider.configured;
      test.addEventListener('click', async () => {
        test.disabled = true; test.textContent = 'Testing…';
        try { const result = await api(`/api/providers/${provider.key}/test`, { method: 'POST', body: {} }); toast(`${provider.name}: ${result.response}`); }
        catch (error) { toast(error.message); }
        finally {
          test.disabled = false; test.textContent = 'Test';
          await loadProviders();
        }
      });
      const use = el('button', 'secondary', 'Use manually');
      use.addEventListener('click', async () => {
        try {
          $('#routing-mode').value = 'manual';
          $('#routing-provider').value = provider.key;
          $('#routing-fallback').checked = false;
          state.settings.routing = { ...(state.settings.routing || {}), mode: 'manual', provider: provider.key, fallback: false };
          await saveRouting(); await loadProviders();
        } catch (error) { toast(error.message); }
      });
      actions.append(edit, test, use); row.append(actions); list.append(row);
    });
  } catch (error) { toast(error.message); }
}

function openProviderModal(provider = null) {
  $('#provider-modal').classList.remove('hidden');
  $('#provider-modal-title').textContent = provider ? `Edit ${provider.name}` : 'Add a provider';
  $('#provider-key').value = provider?.key || '';
  $('#provider-name').value = provider?.name || '';
  $('#provider-url').value = provider?.base_url || '';
  $('#provider-model').value = provider?.model || '';
  $('#provider-key-value').value = '';
  $('#provider-key-value').placeholder = provider?.has_api_key ? 'Saved key — enter a new key to replace it' : 'Optional for keyless routes';
  $('#provider-clear-key').checked = false;
  $('#provider-enabled').checked = provider ? Boolean(provider.enabled) : true;
  $('#provider-anonymous').checked = provider ? Boolean(provider.anonymous) : false;
  $('#provider-allow-no-key').checked = provider ? Boolean(provider.allow_no_key) : true;
  $('#provider-tools').checked = provider ? provider.supports_tools !== false : true;
}

async function saveRouting() {
  const selected = $('#routing-provider').value;
  const fallback = $('#routing-fallback').checked;
  if ($('#routing-mode').value === 'manual' && selected === 'auto') {
    throw new Error('Choose a specific provider for manual mode.');
  }
  const routing = { ...(state.settings.routing || {}), mode: $('#routing-mode').value,
    provider: selected, selected, fallback, auto_fallback: fallback,
    allow_offline_demo: $('#routing-demo').checked };
  state.settings.routing = routing;
  await api('/api/settings', { method: 'PUT', body: { payload: state.settings } });
  toast('Routing preferences saved.');
}

async function saveProvider(event) {
  event.preventDefault();
  const key = $('#provider-key').value || `custom_${Date.now()}`;
  const body = { name: $('#provider-name').value.trim(), base_url: $('#provider-url').value.trim(),
    model: $('#provider-model').value.trim(), api_key: $('#provider-key-value').value,
    enabled: $('#provider-enabled').checked, anonymous: $('#provider-anonymous').checked,
    allow_no_key: $('#provider-allow-no-key').checked, supports_tools: $('#provider-tools').checked,
    clear_api_key: $('#provider-clear-key').checked };
  try {
    await api(`/api/providers/${encodeURIComponent(key)}`, { method: 'PUT', body });
    closeModal('provider'); await loadProviders(); toast('Provider saved.');
  } catch (error) { toast(error.message); }
}

async function testProvider() {
  let key = $('#provider-key').value;
  const button = $('#test-provider'); button.disabled = true; button.textContent = 'Testing…';
  try {
    const name = $('#provider-name').value.trim(), url = $('#provider-url').value.trim(), model = $('#provider-model').value.trim();
    if (!name || !url || !model) throw new Error('Enter a name, base URL, and model before testing.');
    if (!key) { key = `custom_${Date.now()}`; $('#provider-key').value = key; }
    await api(`/api/providers/${encodeURIComponent(key)}`, { method: 'PUT', body: {
      name, base_url: url, model, api_key: $('#provider-key-value').value, enabled: true,
      anonymous: $('#provider-anonymous').checked, allow_no_key: $('#provider-allow-no-key').checked,
      supports_tools: $('#provider-tools').checked, clear_api_key: $('#provider-clear-key').checked } });
    const result = await api(`/api/providers/${encodeURIComponent(key)}/test`, { method: 'POST', body: {} });
    toast(`${result.provider}: ${result.response}`);
  } catch (error) { toast(error.message); }
  finally {
    button.disabled = false; button.textContent = 'Test provider';
    await loadProviders();
  }
}

// ---------- Agents ----------
async function loadAgents() {
  try {
    const [agents, settingsData] = await Promise.all([api('/api/agents'), api('/api/settings')]);
    state.settings = settingsData.settings || {};
    const mainModel = state.settings.llm || {};
    $('#main-model-url').value = mainModel.base_url || '';
    $('#main-model-name').value = mainModel.model || '';
    $('#main-model-key').value = '';
    $('#main-model-key').placeholder = mainModel.has_api_key ? 'Saved key — enter a new key to replace it' : 'If your endpoint requires one';
    $('#main-model-enabled').checked = Boolean(mainModel.enabled);
    $('#main-model-allow-no-key').checked = Boolean(mainModel.allow_no_key);
    const list = $('#agent-list'); list.replaceChildren();
    await loadProviders();
    agents.forEach(agent => {
      const row = el('div', 'agent-row');
      const copy = el('div', 'agent-row-copy');
      copy.append(el('strong', '', `${agent.name}${agent.enabled ? '' : ' (disabled)'}`));
      copy.append(el('small', '', `${agent.kind} · ${agent.model || 'default model'}${agent.base_url ? ` · ${agent.base_url}` : ' · not configured'}`));
      const edit = el('button', 'secondary', 'Edit');
      edit.addEventListener('click', () => openAgentModal(agent));
      row.append(copy, edit); list.append(row);
    });
  } catch (error) { toast(error.message); }
}

function openAgentModal(agent = null) {
  $('#agent-modal').classList.remove('hidden');
  $('#agent-modal-title').textContent = agent ? `Edit ${agent.name}` : 'Add an agent';
  $('#agent-id').value = agent?.id || '';
  $('#agent-name').value = agent?.name || '';
  $('#agent-kind').value = agent?.kind || 'model';
  $('#agent-url').value = agent?.base_url || '';
  $('#agent-model').value = agent?.model || '';
  $('#agent-key').value = '';
  $('#agent-key').placeholder = agent?.has_api_key ? 'Saved key — enter a new key to replace it' : 'Optional for local servers';
  $('#agent-enabled').checked = agent ? Boolean(agent.enabled) : true;
  $('#delete-agent').classList.toggle('hidden', !agent || agent.id.includes(':'));
}

async function saveAgent(event) {
  event.preventDefault();
  const id = $('#agent-id').value;
  const body = { name: $('#agent-name').value.trim(), kind: $('#agent-kind').value,
    base_url: $('#agent-url').value.trim(), model: $('#agent-model').value.trim(),
    api_key: $('#agent-key').value, enabled: $('#agent-enabled').checked };
  try {
    await api(id ? `/api/agents/${encodeURIComponent(id)}` : '/api/agents', { method: id ? 'PUT' : 'POST', body });
    closeModal('agent'); await loadAgents(); toast('Agent saved.');
  } catch (error) { toast(error.message); }
}

// ---------- Skills and self-modification ----------
async function loadSkills() {
  try {
    const data = await api('/api/skills');
    state.profile = data.profile || {};
    $('#persona-input').value = state.profile.persona || '';
    const list = $('#skill-list'); list.replaceChildren();
    if (!data.skills.length) list.append(el('p', 'muted', 'No saved skills yet. Create one or ask Aura to learn a skill.'));
    data.skills.forEach(skill => {
      const row = el('div', 'skill-row');
      const copy = el('div', 'skill-row-copy');
      copy.append(el('strong', '', skill.name), el('small', '', skill.content.slice(0, 180)));
      const edit = el('button', 'secondary', 'Edit');
      edit.addEventListener('click', () => openSkillModal(skill));
      row.append(copy, edit); list.append(row);
    });
  } catch (error) { toast(error.message); }
}

function openSkillModal(skill = null) {
  $('#skill-modal').classList.remove('hidden');
  $('#skill-original-name').value = skill?.name || '';
  $('#skill-name').value = skill?.name || '';
  $('#skill-content').value = skill?.content || '';
}

async function saveSkill(event) {
  event.preventDefault();
  try {
    await api('/api/skills', { method: 'POST', body: { name: $('#skill-name').value.trim(), content: $('#skill-content').value } });
    closeModal('skill'); await loadSkills(); toast('Skill saved.');
  } catch (error) { toast(error.message); }
}

// ---------- Explicit external-write confirmation ----------
function showPluginConfirmation(confirmation) {
  if (!confirmation) return;
  state.confirmationId = confirmation.id;
  $('#confirmation-plugin').textContent = `${confirmation.plugin_name} · ${confirmation.action}`;
  $('#confirmation-summary').textContent = confirmation.summary || 'Review the requested change before approving.';
  $('#confirmation-modal').classList.remove('hidden');
}

async function approveConfirmation() {
  if (!state.confirmationId) return;
  const id = state.confirmationId;
  try {
    const result = await api(`/api/plugins/confirmations/${id}/approve`, { method: 'POST', body: {} });
    closeModal('confirmation');
    if (result.error) toast(result.error);
    else { toast('Approved and completed.'); loadPlugins(); }
  } catch (error) { toast(error.message); }
}

async function declineConfirmation() {
  if (!state.confirmationId) return closeModal('confirmation');
  const id = state.confirmationId;
  try { await api(`/api/plugins/confirmations/${id}/decline`, { method: 'POST', body: {} }); }
  catch (error) { toast(error.message); }
  closeModal('confirmation');
  toast('Action declined. Nothing was sent.');
}

// ---------- Review-only source-code patches ----------
function showCodePatch(patch) {
  if (!patch || !patch.id || state.codePatchSeen.has(patch.id)) return;
  state.codePatchSeen.add(patch.id);
  state.codePatchId = patch.id;
  $('#code-patch-path').textContent = patch.path || 'Source file';
  $('#code-patch-summary').textContent = patch.summary || 'Aura proposes the following unified diff.';
  $('#code-patch-diff').textContent = patch.diff || '';
  $('#code-patch-modal').classList.remove('hidden');
}

async function approveCodePatch() {
  if (!state.codePatchId) return;
  const id = state.codePatchId;
  const button = $('#approve-code-patch');
  button.disabled = true;
  try {
    const result = await api(`/api/agent/code-patches/${encodeURIComponent(id)}/approve`, { method: 'POST', body: {} });
    closeModal('code-patch');
    toast(result.error || 'Approved and applied. Restart AuraAI for backend changes or refresh for frontend changes.');
  } catch (error) { toast(error.message); }
  finally { button.disabled = false; }
}

async function declineCodePatch() {
  if (!state.codePatchId) return closeModal('code-patch');
  const id = state.codePatchId;
  try {
    await api(`/api/agent/code-patches/${encodeURIComponent(id)}/decline`, { method: 'POST', body: {} });
    closeModal('code-patch');
    toast('Code change declined. The source file was not modified.');
  } catch (error) { toast(error.message); }
}

// ---------- Voice and in-app calls ----------
function connectSocket() {
  if (state.socket && state.socket.readyState < 2) return;
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const socket = new WebSocket(`${protocol}//${location.host}/api/ws/events`);
  state.socket = socket;
  socket.onmessage = event => {
    let data; try { data = JSON.parse(event.data); } catch (_) { return; }
    if (data.type === 'activity' && data.activity) updateActivity(data.activity);
    if (data.type === 'incoming_call') showCall(data.call);
    if (data.type === 'call_updated') showCall(data.call);
    if (data.type === 'plugin_confirmation') showPluginConfirmation(data.confirmation);
    if (data.type === 'code_patch_requested') showCodePatch(data.patch);
    if (data.type === 'code_patch_complete') {
      if (data.patch?.id === state.codePatchId) closeModal('code-patch');
      const result = data.result || {};
      toast(result.error || (result.status === 'declined' ? 'Code change declined. Nothing was modified.' : 'Approved code change applied. Restart AuraAI for backend changes or refresh for frontend changes.'));
    }
    if (data.type === 'plugin_write_complete') {
      closeModal('confirmation');
      const result = data.result || {};
      toast(result.error || 'The approved app action is complete.');
      if (!$('#settings-modal').classList.contains('hidden')) loadPlugins();
    }
    if (data.type === 'profile_updated') { state.profile = data.profile; applyPreferences(); loadGeneral(); }
  };
  socket.onclose = () => { if (state.user) setTimeout(connectSocket, 4000); };
  socket.onerror = () => socket.close();
}

function showCall(call) {
  if (!call) return;
  if (call.status === 'ended' || call.status === 'declined') {
    stopListening();
    stopSpeaking();
    closeModal('call');
    toast(`Call ${call.status}.`);
    return;
  }
  state.currentCall = call;
  $('#call-modal').classList.remove('hidden');
  const active = call.status === 'active';
  $('#call-title').textContent = active ? 'Voice call with Aura' : call.status === 'ringing' ? 'Incoming call' : `Call ${call.status}`;
  $('#call-reason').textContent = call.reason || (active ? 'Speak naturally. Aura is listening.' : 'Aura would like to talk with you.');
  $('#call-actions').classList.toggle('hidden', call.status !== 'ringing');
  $('#end-call').classList.toggle('hidden', !active);
  if (active) startListening();
}

async function callMe() {
  try {
    const data = await api('/api/agent/call', { method: 'POST', body: { reason: 'You asked Aura to call you.' } });
    showCall(data.call);
  } catch (error) { toast(error.message); }
}

async function acceptCall() {
  if (!state.currentCall) return;
  try {
    const data = await api(`/api/agent/calls/${state.currentCall.id}/accept`, { method: 'POST', body: {} });
    showCall(data.call);
  } catch (error) { toast(error.message); }
}

async function declineCall() {
  if (!state.currentCall) return closeModal('call');
  try { await api(`/api/agent/calls/${state.currentCall.id}/decline`, { method: 'POST', body: {} }); }
  catch (error) { toast(error.message); }
  stopListening(); stopSpeaking(); closeModal('call');
}

async function endCall() {
  if (state.currentCall) {
    try { await api(`/api/agent/calls/${state.currentCall.id}/end`, { method: 'POST', body: {} }); }
    catch (error) { toast(error.message); }
  }
  stopListening(); stopSpeaking(); closeModal('call');
}

function joinVoiceText(...parts) {
  return parts.map(part => String(part || '').trim()).filter(Boolean).join(' ');
}

function updateVoiceControls() {
  const active = state.listening || state.voiceWanted;
  const label = $('#voice-toggle .button-label');
  if (label) label.textContent = active ? 'Stop mic' : 'Voice';
  $('#voice-toggle').title = active ? 'Stop microphone' : 'Start voice conversation';
  $('#voice-toggle').setAttribute('aria-pressed', String(active));
  const stop = $('#stop-speaking');
  if (stop) stop.classList.toggle('hidden', !state.speaking);
}

function clearVoiceTimer(session, key) {
  if (session && session[key]) {
    clearTimeout(session[key]);
    session[key] = null;
  }
}

function scheduleVoiceSend(session, delay = 1400) {
  if (!state.voiceWanted || session.paused || session.sending || state.streaming || state.speaking) return;
  if (!session.finalText.trim() || session.interimText.trim()) return;
  clearVoiceTimer(session, 'sendTimer');
  session.sendTimer = setTimeout(() => {
    session.sendTimer = null;
    if (state.voiceSession !== session || !state.voiceWanted || session.paused || session.sending || state.streaming || state.speaking) return;
    if (session.interimText.trim()) return;
    sendVoiceTranscript(session);
  }, delay);
}

function sendVoiceTranscript(session) {
  if (state.voiceSession !== session || session.sending || state.streaming) return;
  const text = session.finalText.trim();
  if (!text) return;
  session.sending = true;
  clearVoiceTimer(session, 'sendTimer');
  clearVoiceTimer(session, 'restartTimer');
  session.finalText = '';
  session.interimText = '';
  $('#message-input').value = '';
  session.paused = true;
  const recognition = session.recognition;
  if (recognition) {
    try { recognition.abort(); } catch (_) { try { recognition.stop(); } catch (_) {} }
  }
  if (state.voiceSession === session) state.voiceSession = null;
  if (state.recognition === recognition) state.recognition = null;
  state.listening = false;
  $('#voice-listening').classList.add('hidden');
  updateVoiceControls();
  sendMessage(text);
}

function scheduleVoiceRestart(session) {
  if (session.restartTimer || session.paused || session.sending || !state.voiceWanted || state.streaming || state.speaking) return;
  session.restartTimer = setTimeout(() => {
    session.restartTimer = null;
    if (!state.voiceWanted || state.streaming || state.speaking || session.paused || session.sending) return;
    if (state.voiceSession && state.voiceSession !== session) return;
    state.voiceSession = null;
    state.recognition = null;
    startListening();
  }, 350);
}

function resumeVoiceAfterResponse() {
  if (!state.voiceWanted || state.streaming || state.speaking || state.listening) return;
  if (state.currentCall && state.currentCall.status !== 'active') return;
  const pending = state.voiceSession;
  if (pending && pending.finalText.trim() && !pending.interimText.trim()) {
    sendVoiceTranscript(pending);
    return;
  }
  if (pending && !pending.paused && !pending.sending) return;
  state.voiceSession = null;
  state.recognition = null;
  startListening();
}

function startListening() {
  state.voiceWanted = true;
  updateVoiceControls();
  if (state.speaking || state.streaming || state.listening || state.voiceSession) return;
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) {
    state.voiceWanted = false;
    updateVoiceControls();
    toast('This browser does not support voice input. You can still type your message.');
    return;
  }
  const session = { recognition: null, finalText: '', interimText: '', sendTimer: null, restartTimer: null, paused: false, sending: false };
  state.voiceSession = session;
  const recognition = new Recognition();
  session.recognition = recognition;
  state.recognition = recognition;
  recognition.lang = 'en-IN';
  recognition.interimResults = true;
  recognition.continuous = true;
  recognition.onstart = () => {
    if (state.voiceSession !== session || session.paused) return;
    state.listening = true;
    $('#voice-listening').classList.remove('hidden');
    $('#agent-status').textContent = 'listening…';
    updateVoiceControls();
  };
  recognition.onspeechstart = () => {
    if (state.voiceSession === session) clearVoiceTimer(session, 'sendTimer');
  };
  recognition.onspeechend = () => {
    if (state.voiceSession === session) scheduleVoiceSend(session, 900);
  };
  recognition.onresult = event => {
    if (state.voiceSession !== session || session.paused || !state.voiceWanted) return;
    clearVoiceTimer(session, 'sendTimer');
    let finalChunk = '', interimChunk = '';
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const result = event.results[i];
      const transcript = result && result[0] ? result[0].transcript || '' : '';
      if (result.isFinal) finalChunk += transcript;
      else interimChunk += transcript;
    }
    if (finalChunk.trim()) session.finalText = joinVoiceText(session.finalText, finalChunk);
    session.interimText = interimChunk;
    const display = joinVoiceText(session.finalText, interimChunk);
    if (display) $('#message-input').value = display;
    if (interimChunk.trim()) return;
    if (session.finalText.trim()) scheduleVoiceSend(session, 1400);
  };
  recognition.onerror = event => {
    if (state.voiceSession !== session) return;
    const fatal = ['not-allowed', 'service-not-allowed', 'audio-capture'].includes(event.error);
    if (fatal) {
      state.voiceWanted = false;
      session.paused = true;
      state.voiceSession = null;
      state.recognition = null;
      state.listening = false;
      $('#voice-listening').classList.add('hidden');
      updateVoiceControls();
      toast(`Microphone: ${event.error}. Check browser permission and try again.`);
    } else if (!['aborted', 'no-speech'].includes(event.error)) {
      toast(`Voice input: ${event.error}`);
    }
  };
  recognition.onend = () => {
    if (state.voiceSession !== session) return;
    clearVoiceTimer(session, 'restartTimer');
    state.listening = false;
    state.recognition = null;
    $('#voice-listening').classList.add('hidden');
    if (session.paused || session.sending || !state.voiceWanted) {
      if (state.voiceSession === session) state.voiceSession = null;
      updateVoiceControls();
      return;
    }
    if (session.finalText.trim() && !session.interimText.trim()) {
      if (!state.streaming && !state.speaking) sendVoiceTranscript(session);
      return;
    }
    if (state.voiceSession === session) state.voiceSession = null;
    updateVoiceControls();
    if (state.voiceWanted && !state.streaming && !state.speaking) scheduleVoiceRestart(session);
  };
  try { recognition.start(); } catch (_) {
    state.voiceSession = null;
    state.recognition = null;
    state.listening = false;
    state.voiceWanted = false;
    updateVoiceControls();
    toast('Voice input could not start. Check microphone permission and browser support.');
  }
}

function stopListening() {
  state.voiceWanted = false;
  const session = state.voiceSession;
  if (session) {
    session.paused = true;
    clearVoiceTimer(session, 'sendTimer');
    clearVoiceTimer(session, 'restartTimer');
  }
  const recognition = state.recognition || session?.recognition;
  if (recognition) {
    try { recognition.abort(); } catch (_) { try { recognition.stop(); } catch (_) {} }
  }
  state.voiceSession = null;
  state.recognition = null;
  state.listening = false;
  $('#voice-listening').classList.add('hidden');
  updateVoiceControls();
}

function speechFriendlyText(text) {
  let value = String(text || '');
  value = value.replace(/```[\s\S]*?```/g, ' ');
  value = value.replace(/`[^`\n]*`/g, ' ');
  value = value.replace(/!\[[^\]]*\]\([^)]*\)/g, ' ');
  value = value.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
  value = value.replace(/https?:\/\/\S+/gi, ' ');
  value = value.replace(/<[^>]*>/g, ' ');
  value = value.replace(/₹/g, ' rupees ');
  value = value.replace(/[#*_~|>]/g, ' ');
  value = value.replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}\u{200D}]/gu, ' ');
  value = value.replace(/[\u{2190}-\u{21FF}\u{2300}-\u{23FF}\u{2500}-\u{27BF}\u{2B00}-\u{2BFF}]/gu, ' ');
  value = value.replace(/[•·]/g, ' ');
  value = value.replace(/[—–]/g, ', ');
  return value.replace(/\s+/g, ' ').trim();
}

function speechChunks(text) {
  const clean = speechFriendlyText(text).slice(0, 1600);
  if (!clean) return ['I have shared the response in the chat.'];
  const sentences = clean.match(/[^.!?]+[.!?]+|[^.!?]+$/g) || [clean];
  const chunks = [];
  sentences.forEach(sentence => {
    let remaining = sentence.trim();
    while (remaining.length > 220) {
      let cut = remaining.lastIndexOf(' ', 220);
      if (cut < 80) cut = 220;
      chunks.push(remaining.slice(0, cut).trim());
      remaining = remaining.slice(cut).trim();
    }
    if (remaining) chunks.push(remaining);
  });
  return chunks.slice(0, 8);
}

function speak(text) {
  const previous = state.speechResolver;
  state.speechGeneration += 1;
  const generation = state.speechGeneration;
  if (previous) previous();
  if ('speechSynthesis' in window) speechSynthesis.cancel();
  if (!state.speak || !text || !('speechSynthesis' in window)) {
    state.speaking = false;
    updateVoiceControls();
    return Promise.resolve();
  }
  const chunks = speechChunks(text);
  state.speaking = true;
  updateVoiceControls();
  return new Promise(resolve => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      if (state.speechResolver === finish) state.speechResolver = null;
      if (generation === state.speechGeneration) {
        state.speaking = false;
        updateVoiceControls();
      }
      resolve();
    };
    state.speechResolver = finish;
    let index = 0;
    const next = () => {
      if (generation !== state.speechGeneration) { finish(); return; }
      if (index >= chunks.length) { finish(); return; }
      const utterance = new SpeechSynthesisUtterance(chunks[index++]);
      utterance.lang = 'en-IN';
      const selected = state.voices.find(voice => voice.name === $('#voice-select').value);
      const indian = selected || state.voices.find(voice => voice.lang.toLowerCase().startsWith('en-in')) ||
        state.voices.find(voice => voice.lang.toLowerCase().startsWith('en-gb')) || state.voices.find(voice => voice.lang.toLowerCase().startsWith('en'));
      if (indian) utterance.voice = indian;
      const rate = Number(state.profile.voice_rate) || Number(state.settings.voice?.voice_rate) || 0.98;
      utterance.rate = Math.max(0.5, Math.min(2, rate));
      utterance.pitch = 1.02;
      utterance.onend = next;
      utterance.onerror = event => {
        if (!['canceled', 'interrupted'].includes(event.error)) toast(`Voice output: ${event.error}`);
        next();
      };
      try { speechSynthesis.speak(utterance); } catch (_) { finish(); }
    };
    next();
  });
}

function stopSpeaking() {
  state.speechGeneration += 1;
  if ('speechSynthesis' in window) speechSynthesis.cancel();
  const finish = state.speechResolver;
  state.speechResolver = null;
  state.speaking = false;
  if (finish) finish();
  updateVoiceControls();
  resumeVoiceAfterResponse();
}

// ---------- Events ----------
function bindEvents() {
  $('#google-login').addEventListener('click', async () => {
    try { const data = await api('/api/auth/google/url'); location.assign(data.url); }
    catch (error) { $('#auth-note').textContent = error.message; }
  });
  $('#demo-login').addEventListener('click', async () => {
    try { const data = await api('/api/auth/demo', { method: 'POST', body: {} }); showApp(data.user); }
    catch (error) { toast(error.message); }
  });
  $('#new-chat').addEventListener('click', newConversation);
  $('#open-settings').addEventListener('click', () => openSettings());
  $('#top-settings').addEventListener('click', () => openSettings());
  $('#logout').addEventListener('click', async () => {
    if (!confirm('Log out of AuraAI on this device?')) return;
    try { await api('/api/auth/logout', { method: 'POST', body: {} }); }
    catch (_) { /* clear the local view even if the network is unavailable */ }
    state.socket?.close(); state.socket = null;
    stopListening(); stopSpeaking(); showAuth();
  });
  $('#open-sidebar').addEventListener('click', () => $('#sidebar').classList.add('open'));
  $('#close-sidebar').addEventListener('click', () => $('#sidebar').classList.remove('open'));
  $('#activity-hide').addEventListener('click', () => $('#activity-panel').classList.add('hidden'));
  $$('[data-close]').forEach(button => button.addEventListener('click', () => {
    if (button.dataset.close === 'code-patch' && state.codePatchId) declineCodePatch();
    else closeModal(button.dataset.close);
  }));
  $$('.tab').forEach(button => button.addEventListener('click', () => {
    switchTab(button.dataset.tab);
    if (button.dataset.tab === 'plugins') loadPlugins();
    if (button.dataset.tab === 'agents') loadAgents();
    if (button.dataset.tab === 'skills') loadSkills();
  }));
  $('#composer').addEventListener('submit', event => { event.preventDefault(); sendMessage(); });
  $('#message-input').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); sendMessage(); }
  });
  $('#message-input').addEventListener('input', event => {
    event.target.style.height = 'auto'; event.target.style.height = `${Math.min(event.target.scrollHeight, 140)}px`;
  });
  $$('.suggestions button').forEach(button => button.addEventListener('click', () => sendMessage(button.dataset.prompt)));
  $('#save-general').addEventListener('click', saveGeneral);
  $('#add-agent').addEventListener('click', () => openAgentModal());
  $('#save-main-model').addEventListener('click', saveMainModel);
  $('#save-routing').addEventListener('click', async () => { try { await saveRouting(); await loadProviders(); } catch (error) { toast(error.message); } });
  $('#routing-mode').addEventListener('change', () => { $('#routing-status').textContent = $('#routing-mode').value === 'manual' ? 'manual' : 'auto'; });
  $('#add-provider').addEventListener('click', () => openProviderModal());
  $('#provider-form').addEventListener('submit', saveProvider);
  $('#test-provider').addEventListener('click', testProvider);
  $('#agent-form').addEventListener('submit', saveAgent);
  $('#delete-agent').addEventListener('click', async () => {
    const id = $('#agent-id').value;
    if (!id || !confirm('Delete this custom agent?')) return;
    try { await api(`/api/agents/${encodeURIComponent(id)}`, { method: 'DELETE' }); closeModal('agent'); loadAgents(); }
    catch (error) { toast(error.message); }
  });
  $('#add-skill').addEventListener('click', () => openSkillModal());
  $('#skill-form').addEventListener('submit', saveSkill);
  $('#request-code-change').addEventListener('click', () => {
    if (state.streaming) { toast('Wait for Aura’s current response to finish first.'); return; }
    const request = $('#code-change-request').value.trim();
    if (!request) { toast('Describe the code change you want first.'); $('#code-change-request').focus(); return; }
    closeModal('settings');
    sendMessage(`Please propose a source-code change for this request: ${request}. Use the propose_code_change tool with an exact allowlisted path and a unified diff. Do not apply it; I will review and approve it.`);
    $('#code-change-request').value = '';
  });
  $('#save-persona').addEventListener('click', async () => {
    try {
      await api('/api/agent/self-modify', { method: 'POST', body: { kind: 'persona', value: $('#persona-input').value } });
      toast('Persona saved. Aura will use it in the next conversation.');
    } catch (error) { toast(error.message); }
  });
  $('#voice-toggle').addEventListener('click', () => state.listening || state.voiceWanted ? stopListening() : startListening());
  $('#composer-voice').addEventListener('click', () => state.listening || state.voiceWanted ? stopListening() : startListening());
  $('#stop-speaking').addEventListener('click', stopSpeaking);
  $('#call-me').addEventListener('click', callMe);
  $('#approve-confirmation').addEventListener('click', approveConfirmation);
  $('#decline-confirmation').addEventListener('click', declineConfirmation);
  $('#approve-code-patch').addEventListener('click', approveCodePatch);
  $('#decline-code-patch').addEventListener('click', declineCodePatch);
  $('#accept-call').addEventListener('click', acceptCall);
  $('#decline-call').addEventListener('click', declineCall);
  $('#end-call').addEventListener('click', endCall);
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    if (state.codePatchId && !$('#code-patch-modal').classList.contains('hidden')) declineCodePatch();
    else closeAllModals();
  });
  if ('speechSynthesis' in window) {
    populateVoices(); speechSynthesis.onvoiceschanged = populateVoices;
  }
}

init();
