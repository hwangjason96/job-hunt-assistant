/* Job Hunt Assistant UI. Plain JavaScript, no build step. */
'use strict';

// ---------- helpers ----------
const main = document.getElementById('main');

// Let replaceChildren accept nested arrays and skip null/false, like h() does.
const nativeReplace = Element.prototype.replaceChildren;
Element.prototype.replaceChildren = function (...kids) {
  return nativeReplace.apply(this, kids.flat(Infinity).filter(k => k != null && k !== false));
};

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(method, url, body) {
  const opt = { method, headers: {} };
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(url, opt); }
  catch (e) { throw new Error('The app is not responding. Is it still running?'); }
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new Error((data && data.detail) || `Request failed (${r.status})`);
  return data;
}

let toastTimer;
function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('show'), 3800);
}

function modal(title, body, buttons) {
  return new Promise(resolve => {
    const bg = h('div', { class: 'modal-bg' });
    const close = v => { bg.remove(); resolve(v); };
    bg.append(h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true' },
      h('h2', {}, title), h('div', {}, body),
      h('div', { class: 'row', style: 'justify-content:flex-end;margin-top:16px' },
        buttons.map(b => h('button', { class: 'btn ' + (b.cls || ''), onclick: () => close(b.value) }, b.label)))));
    document.body.append(bg);
    bg.querySelector('button:last-child').focus();
  });
}
const confirmBox = (title, text, ok = 'Continue') =>
  modal(title, h('p', {}, text), [{ label: 'Cancel', value: false }, { label: ok, value: true, cls: 'primary' }]);

async function busy(btn, label, fn) {
  const old = btn.textContent;
  btn.disabled = true; btn.replaceChildren(h('span', { class: 'spinner' }), label);
  try { return await fn(); }
  catch (e) { toast(e.message); throw e; }
  finally { btn.disabled = false; btn.textContent = old; }
}

const page = (...kids) => { const p = h('div', { class: 'page' }, kids); main.replaceChildren(p); main.scrollTop = 0; window.scrollTo(0, 0); return p; };
const money = v => v ? '$' + Math.round(v).toLocaleString() : '';
const field = (label, input) => h('div', {}, h('label', { class: 'f' }, label), input);

// ---------- app state and navigation ----------
const S = { state: null, view: 'today', setupStep: 0, undecided: 0, quitting: false };
const SETUP = [
  ['llm', 'Choose your LLM'], ['keys', 'API keys'], ['prefs', 'Preferences'],
  ['examples', 'Example jobs'], ['resume', 'Master resume'],
];

function setNav() {
  const ready = S.state && S.state.setup_complete;
  document.querySelectorAll('#nav button').forEach(b => {
    b.disabled = !ready;
    b.classList.toggle('active', ready && b.dataset.view === NAV_GROUP[S.view]);
  });
}
document.querySelectorAll('#nav button').forEach(b => b.addEventListener('click', () => show(b.dataset.view)));
document.getElementById('hired-btn').addEventListener('click', gotTheJob);
document.getElementById('quit-btn').addEventListener('click', quit);

async function refreshState() { S.state = await api('GET', '/api/state'); setNav(); return S.state; }

const VIEWS = { today: viewToday, jobs: viewJobs, unsure: () => viewList('unsure'), history: () => viewList('history'),
  library: viewLibrary, people: viewPeople, specs: viewSpecs, settings: () => viewSpecs('settings') };
// Which of the side panel's entries each page belongs to.
const NAV_GROUP = { today: 'today', jobs: 'jobs', unsure: 'jobs', library: 'jobs', history: 'jobs', people: 'people', specs: 'specs', settings: 'specs' };
function show(view, arg) { S.view = view; S.tab = null; if (view !== 'specs') S.returnJob = null; setNav(); drawTabs(); VIEWS[view](arg); }

// ---------- tabs: pages opened lately, listed under the options (like editor tabs) ----------
// A tab is a job, a person or a resume in the editor. Clicking one goes back to
// it; the × closes it. The list is kept in this browser between visits.
const TAB_ICON = { job: '▣', person: '☺', editor: '✎' };
const TAB_MAX = 8;
const TABS = (() => { try { const t = JSON.parse(localStorage.getItem('jha-tabs') || '[]'); return Array.isArray(t) ? t.filter(x => x && TAB_ICON[x.type] && Number.isInteger(x.id)).slice(0, TAB_MAX) : []; } catch (e) { return []; } })();
const saveTabs = () => { try { localStorage.setItem('jha-tabs', JSON.stringify(TABS)); } catch (e) { /* private window: tabs last for this visit only */ } };
const tabKey = t => `${t.type}:${t.id}`;
function openTab(type, id, label, sub) {
  const key = `${type}:${id}`, at = TABS.findIndex(t => tabKey(t) === key);
  const tab = { type, id, label: String(label || '(untitled)').slice(0, 80), sub: String(sub || '').slice(0, 60) };
  if (at >= 0) TABS[at] = tab; else { TABS.unshift(tab); TABS.length = Math.min(TABS.length, TAB_MAX); }
  S.tab = key; saveTabs(); drawTabs();
}
function closeTab(key) {
  const at = TABS.findIndex(t => tabKey(t) === key);
  if (at < 0) return;
  TABS.splice(at, 1); saveTabs();
  if (S.tab === key) show(S.view); else drawTabs();
}
function goToTab(t) {
  if (t.type === 'job') viewJob(t.id, NAV_GROUP[S.view] === 'jobs' ? S.view : 'jobs');
  else if (t.type === 'person') viewPerson(t.id, 'people');
  else viewEditor(t.id, () => show('library'));
}
function drawTabs() {
  const box = document.getElementById('tabs');
  if (!box) return;
  const ready = S.state && S.state.setup_complete;
  box.replaceChildren(ready && TABS.length ? [h('div', { class: 'tabs-head lbl' }, 'Recently opened'),
    TABS.map(t => h('div', { class: 'tab' + (S.tab === tabKey(t) ? ' active' : '') },
      h('button', { class: 'tab-open', title: t.sub ? `${t.label} · ${t.sub}` : t.label, onclick: () => goToTab(t) },
        h('span', { class: 'ico' }, TAB_ICON[t.type]), h('span', { class: 'lbl' }, t.label)),
      h('button', { class: 'tab-x lbl', title: 'Close this tab', 'aria-label': `Close ${t.label}`, onclick: () => closeTab(tabKey(t)) }, '×')))] : null);
}

// Every change to the specs makes the server look again at what each stored
// posting asks for that you lack. This says what that did to Today's openings.
function recheckText(c) {
  if (!c) return '';
  if (!c.today) return c.rescored ? `${c.rescored} stored job${c.rescored === 1 ? '' : 's'} checked against your specs again.` : '';
  const bits = [];
  if (c.now_qualify) bits.push(`${c.now_qualify} more now count${c.now_qualify === 1 ? 's' : ''} as jobs you qualify for`);
  if (c.no_longer_qualify) bits.push(`${c.no_longer_qualify} moved to jobs asking for more than you have`);
  if (c.skills_now_met.length) bits.push('no longer missing: ' + c.skills_now_met.join(', '));
  return `Today’s ${c.today} opening${c.today === 1 ? ' was' : 's were'} checked against your specs again` +
    (bits.length ? ': ' + bits.join('; ') + '.' : '. What they ask for beyond your specs is unchanged.');
}
function noteRecheck(c) {
  const text = recheckText(c), slot = document.getElementById('recheck-slot');
  if (!text) return;
  if (!slot) return toast(text);
  const job = S.returnJob;
  slot.replaceChildren(h('div', { class: 'banner ok row' }, h('span', { class: 'grow' }, text),
    job && h('button', { class: 'btn sm', onclick: () => viewJob(job, 'jobs') }, 'Back to the job'),
    h('button', { class: 'btn sm', onclick: () => show('jobs') }, 'Show openings')));
}

async function boot() {
  try { await refreshState(); drawTabs(); }
  catch (e) { page(h('div', { class: 'banner bad' }, e.message)); return; }
  if (!S.state.setup_complete) {
    const firstOpen = SETUP.findIndex(([k]) => !S.state.steps[k]);
    S.setupStep = firstOpen < 0 ? 0 : firstOpen;
    viewSetup();
  } else show('today');
}

function embedBanner() {
  const e = S.state && S.state.embedding;
  if (!e || e.status === 'ready' || e.status === 'idle') return null;
  if (e.status === 'error') return h('div', { class: 'banner bad' }, 'The text-matching model could not be loaded: ' + e.error);
  const el = h('div', { class: 'banner info' }, h('span', { class: 'spinner' }),
    'Preparing the small text-matching model (a one-time download of about 90 MB)…');
  const t = setInterval(async () => {
    if (!el.isConnected) return clearInterval(t);
    const s = await refreshState().catch(() => null);
    if (s && s.embedding.status !== 'loading') { clearInterval(t); el.className = 'banner ok'; el.textContent = 'Text-matching model is ready.'; }
  }, 2000);
  return el;
}

// ---------- first-run setup ----------
function viewSetup() {
  setNav();
  const [key, title] = SETUP[S.setupStep];
  const body = h('div', {});
  page(
    h('h1', {}, 'Welcome. Let’s set things up.'),
    h('p', { class: 'muted' }, 'Everything you enter stays on this machine unless you choose a hosted service.'),
    h('div', { class: 'steps' }, SETUP.map(([k, t], i) =>
      h('span', { class: i === S.setupStep ? 'cur' : (S.state.steps[k] ? 'done' : '') }, `${i + 1}. ${t}`))),
    embedBanner(),
    h('h2', { style: 'margin-top:18px' }, title), body);
  const next = async () => {
    await refreshState();
    if (S.setupStep < SETUP.length - 1) { S.setupStep++; viewSetup(); }
    else if (S.state.setup_complete) { toast('Setup complete.'); show('today'); }
    else { S.setupStep = SETUP.findIndex(([k]) => !S.state.steps[k]); toast('One step still needs finishing.'); viewSetup(); }
  };
  const cont = (enabled, label = 'Continue') => h('div', { class: 'row', style: 'margin-top:16px' },
    S.setupStep > 0 && h('button', { class: 'btn', onclick: () => { S.setupStep--; viewSetup(); } }, 'Back'),
    h('button', { class: 'btn primary right', disabled: !enabled, onclick: next }, label));
  if (key === 'llm') llmChooser(body, next);
  else if (key === 'keys') keysEditor(body, next, true);
  else if (key === 'prefs') prefsEditor(body, () => { refreshState().then(() => contSlot.replaceChildren(cont(S.state.steps.prefs))); });
  else if (key === 'examples') examplesEditor(body, () => { refreshState().then(() => contSlot.replaceChildren(cont(S.state.steps.examples))); });
  else if (key === 'resume') resumeEditor(body, { firstRun: true, onSaved: () => { refreshState().then(() => contSlot.replaceChildren(cont(S.state.steps.resume, 'Finish setup'))); } });
  const contSlot = h('div', {});
  if (key !== 'llm' && key !== 'keys') { contSlot.append(cont(S.state.steps[key], key === 'resume' ? 'Finish setup' : 'Continue')); main.firstChild.append(contSlot); }
}

// ---------- LLM chooser (SPEC 4.3) ----------
async function llmChooser(box, onDone) {
  box.replaceChildren(h('p', { class: 'muted' }, h('span', { class: 'spinner' }), 'Checking this machine…'));
  let data;
  try { data = await api('GET', '/api/llm/options'); }
  catch (e) { box.replaceChildren(h('div', { class: 'banner bad' }, e.message)); return; }
  const cur = data.current;
  let sel = (cur && data.options.find(o => o.key === cur.option && o.available)) || data.options.find(o => o.available);
  const status = h('div', {});
  const custom = { base_url: cur && !cur.local ? cur.base_url : '', model: cur && !cur.local ? cur.model : '', api_key: '' };
  let installedPick = (data.options.find(o => o.key === 'installed').models[0] || {}).tag;
  if (cur && cur.option === 'installed') installedPick = cur.model;
  const providers = (data.options.find(o => o.key === 'preset') || {}).providers || [];
  const curPreset = cur && cur.option === 'preset' && providers.find(p => p.base_url === cur.base_url);
  const preset = { provider: (curPreset || providers[0] || {}).key, api_key: '', model: curPreset ? cur.model : ((providers[0] || {}).model || ''), loaded: {} };
  const provider = () => providers.find(p => p.key === preset.provider);

  const render = () => {
    const cards = data.options.map(o => {
      const meta = h('div', { class: 'tags' },
        h('span', { class: 'tag' }, o.local ? (o.downloaded ? 'No download needed' : `Download: ${o.download_gb} GB`) : 'No download'),
        h('span', { class: 'tag ' + (o.leaves_machine ? 'leave' : 'stay') },
          o.leaves_machine ? 'Resume text is sent off this machine' : 'Data stays on this machine'),
        h('span', { class: 'tag' }, 'Cost: ' + (o.local ? 'free' : 'billed by the provider to your own account')),
        h('span', { class: 'tag' }, 'Quality: ' + o.quality));
      let extra = null;
      if (o.key === 'installed' && o.available) {
        extra = h('select', { style: 'margin-top:8px;max-width:340px', 'aria-label': 'Installed model',
          onchange: e => { installedPick = e.target.value; }, onclick: e => e.stopPropagation() },
          o.models.map(m => h('option', { value: m.tag, selected: m.tag === installedPick }, `${m.tag} (${m.size_gb} GB)`)));
      }
      if (o.key === 'custom' && sel === o) {
        const inp = (k, ph, type = 'text') => h('input', { type, placeholder: ph, value: custom[k], autocomplete: 'off',
          oninput: e => { custom[k] = e.target.value; }, onclick: e => e.stopPropagation() });
        extra = h('div', { class: 'fields', style: 'margin-top:10px' },
          field('Base URL', inp('base_url', 'https://openrouter.ai/api/v1')),
          field('Model name', inp('model', 'provider/model-name')),
          field('API key (saved to your system keychain)', inp('api_key', cur && !cur.local ? 'leave blank to keep the saved key' : 'paste key', 'password')));
      }
      if (o.key === 'preset' && sel === o && provider()) {
        const p = provider(), stop = e => e.stopPropagation();
        const names = [...new Set([...(p.models || []), ...(preset.loaded[p.key] || [])])];
        const loadNote = h('span', { class: 'small muted' });
        extra = h('div', { style: 'margin-top:10px', onclick: stop },
          h('div', { class: 'fields' },
            field('Service', h('select', { 'aria-label': 'Hosted service', onchange: e => {
              preset.provider = e.target.value; preset.model = provider().model || ''; preset.api_key = ''; render(); } },
              providers.map(x => h('option', { value: x.key, selected: x.key === p.key }, x.name)))),
            field('API key (saved to your system keychain)', h('input', { type: 'password', autocomplete: 'off', value: preset.api_key,
              placeholder: p.has_key ? 'leave blank to keep the saved key' : 'paste key', oninput: e => { preset.api_key = e.target.value; } })),
            field('Model', [h('input', { type: 'text', list: 'preset-models', value: preset.model, autocomplete: 'off',
              placeholder: names.length ? 'pick or type a model name' : 'press “Load the model list”', oninput: e => { preset.model = e.target.value; } }),
              h('datalist', { id: 'preset-models' }, names.map(n => h('option', { value: n })))])),
          h('div', { class: 'row small', style: 'margin-top:8px' },
            h('button', { class: 'btn sm', onclick: async e => {
              e.preventDefault();
              if (!preset.api_key.trim() && !p.has_key) return toast('Paste your API key first.');
              try {
                const r = await busy(e.target, 'Asking the service…', () => api('POST', '/api/llm/models', { adapter: p.adapter, base_url: p.base_url, api_key: preset.api_key.trim() }));
                preset.loaded[p.key] = r.models; render();
                toast(`${r.models.length} models listed. Pick one in the Model box.`);
              } catch (err) { loadNote.textContent = err.message; }
            } }, 'Load the model list'),
            p.key_url && h('a', { href: p.key_url, target: '_blank', rel: 'noopener' }, `Get a ${p.name} key`), loadNote),
          h('p', { class: 'small muted', style: 'margin:8px 0 0' }, `Your resume text and the job descriptions you tailor for are sent to ${p.name}, and each request is billed to your own account with them.`));
      }
      return h('label', { class: 'opt' + (sel === o ? ' sel' : '') + (o.available ? '' : ' off') },
        h('input', { type: 'radio', name: 'llmopt', checked: sel === o, disabled: !o.available,
          onchange: () => { sel = o; status.replaceChildren(); render(); } }),
        h('div', { class: 'grow' },
          h('div', { class: 't' }, o.title, o.model_name ? ` — ${o.model_name}` : ''),
          meta, o.reason && h('div', { class: 'small muted', style: 'margin-top:6px' }, o.reason), extra));
    });
    box.replaceChildren(
      h('p', {}, `This machine has ${Math.round(data.memory_gb)} GB of memory. `,
        data.ollama_running ? 'Ollama is running.' : data.ollama_installed ? 'Ollama is installed but not running. ' : 'Ollama (the program that runs local models) is not installed. ',
        data.ollama_installed && !data.ollama_running && h('button', { class: 'btn sm', onclick: async e => {
          await busy(e.target, 'Starting…', () => api('POST', '/api/llm/start-ollama')); llmChooser(box, onDone); } }, 'Start Ollama')),
      cur && h('p', { class: 'small muted' }, `Currently using: ${cur.model} (${cur.local ? 'local' : cur.base_url})`),
      cards, status,
      h('div', { class: 'row', style: 'margin-top:14px' },
        h('button', { class: 'btn', onclick: () => llmChooser(box, onDone) }, 'Refresh list'),
        h('button', { class: 'btn primary right', disabled: !sel, onclick: go }, 'Continue')));
  };

  async function pull(tag) {
    const bar = h('div', {}), line = h('div', { class: 'small muted' });
    status.replaceChildren(h('div', { class: 'card' }, h('strong', {}, `Downloading ${tag}`),
      h('div', { class: 'progress', style: 'margin:8px 0' }, bar), line));
    await api('POST', '/api/llm/pull', { tag });
    for (;;) {
      await new Promise(r => setTimeout(r, 1000));
      const p = await api('GET', '/api/llm/pull');
      const pct = p.total ? Math.min(100, p.completed / p.total * 100) : 0;
      bar.style.width = pct + '%';
      line.textContent = `${p.status || ''}  ${(p.completed / 1e9).toFixed(2)} of ${(p.total / 1e9).toFixed(2)} GB (${pct.toFixed(0)}%)`;
      if (p.error) throw new Error(p.error);
      if (p.done) return;
    }
  }

  async function go() {
    const o = sel;
    const cfg = { adapter: o.adapter, option: o.key, local: !!o.local, base_url: o.base_url, model: o.model };
    if (o.key === 'installed') cfg.model = installedPick;
    if (o.key === 'custom') {
      Object.assign(cfg, { base_url: custom.base_url.trim(), model: custom.model.trim(), api_key: custom.api_key.trim() });
      if (!cfg.base_url || !cfg.model) return toast('Enter the base URL and the model name.');
    }
    if (o.key === 'preset') {
      const p = provider();
      Object.assign(cfg, { adapter: p.adapter, base_url: p.base_url, model: preset.model.trim(), api_key: preset.api_key.trim() });
      if (!cfg.api_key && !p.has_key) return toast('Paste your API key first.');
      if (!cfg.model) return toast('Pick a model: press “Load the model list”, or type its name.');
    }
    try {
      if (o.local && o.key !== 'installed' && !o.downloaded) {
        if (!await confirmBox('Download this model?', `${o.model_name} is a ${o.download_gb} GB download. It is free and runs entirely on this machine.`, 'Download')) return;
        await pull(o.model);
        o.downloaded = true;
      }
      status.replaceChildren(h('div', { class: 'card' }, h('span', { class: 'spinner' }),
        'Testing the model with a short question that must come back as structured data…'));
      const t = await api('POST', '/api/llm/test', cfg);
      if (!t.ok) {
        status.replaceChildren(h('div', { class: 'banner bad' }, h('strong', {}, 'This option cannot be used. '), t.error,
          ' Please pick another option from the list.'));
        return;
      }
      status.replaceChildren(h('div', { class: 'card' },
        h('strong', {}, `The model passed the test in ${t.seconds} seconds.`),
        h('pre', { class: 'out' }, JSON.stringify(t.answer, null, 2)),
        t.slow && h('div', { class: 'banner warn' }, `That is slow (over ${t.slow_limit} seconds for a tiny request). Resume tailoring will take several minutes per job. You can keep it or pick a smaller model.`),
        h('div', { class: 'row' },
          h('button', { class: 'btn', onclick: () => status.replaceChildren() }, 'Pick another'),
          h('button', { class: 'btn primary', onclick: async e => {
            await busy(e.target, 'Saving…', () => api('POST', '/api/llm/choose', cfg));
            toast('LLM saved.'); onDone();
          } }, 'Use this model'))));
    } catch (e) {
      status.replaceChildren(h('div', { class: 'banner bad' }, e.message));
    }
  }
  render();
}

// ---------- API keys ----------
async function keysEditor(box, onDone, firstRun) {
  const keys = await api('GET', '/api/keys');
  const vals = {};
  const keyCard = k => h('div', { class: 'card' },
    h('div', { class: 'row' }, h('strong', {}, k.label), k.present && h('span', { class: 'tag stay' }, 'saved'),
      h('a', { class: 'right small', href: k.signup, target: '_blank', rel: 'noopener' }, k.optional ? 'Get a key' : 'Get a free key')),
    h('div', { class: 'small muted' }, k.enables),
    h('input', { type: 'password', autocomplete: 'off', style: 'margin-top:8px', 'aria-label': k.label,
      placeholder: k.present ? 'leave blank to keep the saved key' : 'paste key, or leave blank to skip',
      oninput: e => { vals[k.key] = e.target.value; } }));
  box.replaceChildren(
    h('p', { class: 'muted' }, 'These free keys let the app search online. Skip any you do not have yet; that source is simply turned off. Keys are saved in the .env file in the app folder.'),
    keys.filter(k => !k.optional).map(keyCard),
    h('details', { class: 'card' }, h('summary', {}, h('strong', {}, 'Optional keys'), h('span', { class: 'small muted' }, '  The app works fully without these.')),
      h('div', { style: 'margin-top:10px' }, keys.filter(k => k.optional).map(keyCard))),
    h('div', { class: 'row', style: 'margin-top:14px' },
      firstRun && h('button', { class: 'btn', onclick: () => { S.setupStep--; viewSetup(); } }, 'Back'),
      h('button', { class: 'btn primary right', onclick: async e => {
        await busy(e.target, 'Saving…', () => api('POST', '/api/keys', vals)); toast('Saved.'); onDone();
      } }, firstRun ? 'Save and continue' : 'Save keys')));
}

// ---------- preferences ----------
function rankedList(title, hint, items, sub) {
  const list = items.slice();
  const wrap = h('div', { class: 'card' });
  const pts = i => Math.max(1000 - 100 * i, 100);
  const draw = () => {
    const add = h('input', { type: 'text', placeholder: 'Add…', 'aria-label': 'Add to ' + title,
      onkeydown: e => { if (e.key === 'Enter') { e.preventDefault(); push(); } } });
    const push = () => { const v = add.value.trim(); if (v) { list.push(v); draw(); wrap.querySelector('.addrow input').focus(); } };
    wrap.replaceChildren(h('h3', { style: 'margin-top:0' }, title), h('p', { class: 'small muted' }, hint),
      list.map((v, i) => [h('div', { class: 'rank-row' },
        h('span', { class: 'n' }, i + 1 + '.'),
        h('input', { type: 'text', value: v, 'aria-label': `${title} ${i + 1}`, oninput: e => { list[i] = e.target.value; } }),
        h('span', { class: 'pts' }, pts(i) + ' pts'),
        h('button', { class: 'btn sm', title: 'Move up', disabled: i === 0, onclick: () => { [list[i - 1], list[i]] = [list[i], list[i - 1]]; draw(); } }, '↑'),
        h('button', { class: 'btn sm', title: 'Move down', disabled: i === list.length - 1, onclick: () => { [list[i + 1], list[i]] = [list[i], list[i + 1]]; draw(); } }, '↓'),
        h('button', { class: 'btn sm', title: 'Remove', onclick: () => { list.splice(i, 1); draw(); } }, '✕')),
        sub && sub(v) && h('div', { class: 'resolved' }, sub(v))]),
      h('div', { class: 'rank-row addrow' }, h('span', { class: 'n' }), add, h('button', { class: 'btn sm', onclick: push }, 'Add')));
  };
  draw();
  return { el: wrap, get: () => { const pending = wrap.querySelector('.addrow input').value.trim(); return list.concat(pending ? [pending] : []).map(s => s.trim()).filter(Boolean); } };
}

async function prefsEditor(box, onSaved) {
  const p = await api('GET', '/api/preferences');
  const resolved = Object.fromEntries(p.areas.map(a => [a.value, a.resolved ? 'Matched to: ' + a.resolved : 'Could not find this place on the map, so it will not score. Try a fuller name (for example "Newark, NJ") and save again.']));
  const areas = rankedList('Job areas', 'Most preferred first. A job scores the area’s points minus one point per mile from its center.', p.areas.map(a => a.value), v => resolved[v]);
  const titles = rankedList('Job titles', 'Most preferred first. Similar titles earn partial credit.', p.titles.map(t => t.value));
  const companies = rankedList('Target companies', 'Most preferred first. Other companies score 0 here.', p.companies.map(c => c.value));
  const income = h('input', { type: 'number', min: 0, step: 1000, value: p.income || '', placeholder: 'e.g. 120000', style: 'max-width:220px' });
  box.replaceChildren(areas.el, titles.el, companies.el,
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Threshold income'),
      h('p', { class: 'small muted' }, 'Yearly, in dollars. Jobs at or above it score 1000 on income; the score falls to 0 at half of it.'), income),
    h('button', { class: 'btn primary', onclick: async e => {
      const body = { areas: areas.get(), titles: titles.get(), companies: companies.get(), income: income.value || null };
      const r = await busy(e.target, 'Saving and looking up places…', () => api('PUT', '/api/preferences', body));
      toast(`Preferences saved.${r.rescored ? ` ${r.rescored} stored job${r.rescored > 1 ? 's' : ''} rescored.` : ''}`);
      await prefsEditor(box, onSaved); onSaved && onSaved(r); noteRecheck(r.recheck);
    } }, 'Save preferences'));
}

// ---------- example descriptions and key phrases ----------
async function examplesEditor(box, onChange) {
  const d = await api('GET', '/api/examples');
  const ta = h('textarea', { placeholder: 'Paste a job description you consider ideal…', style: 'min-height:130px', 'aria-label': 'Example job description' });
  const file = h('input', { type: 'file', accept: '.pdf,.docx,.txt,.md' });
  let phrases = d.phrases.map(x => ({ ...x }));
  const pbox = h('div', {});
  const drawPhrases = () => pbox.replaceChildren(
    phrases.length ? h('div', {}, phrases.map((ph, i) => h('div', { class: 'rank-row' },
      h('input', { type: 'text', value: ph.phrase, 'aria-label': 'Key phrase', oninput: e => { ph.phrase = e.target.value; } }),
      h('input', { type: 'number', min: 1, max: 10, step: 1, value: ph.weight, style: 'width:76px', 'aria-label': 'Importance 1 to 10', oninput: e => { ph.weight = +e.target.value; } }),
      h('button', { class: 'btn sm', title: 'Remove', onclick: () => { phrases.splice(i, 1); drawPhrases(); } }, '✕'))))
      : h('p', { class: 'small muted' }, 'No key phrases yet.'),
    h('div', { class: 'row', style: 'margin-top:10px' },
      h('button', { class: 'btn', disabled: !d.examples.length, onclick: async e => {
        phrases = await busy(e.target, 'Reading your examples…', () => api('POST', '/api/phrases/extract'));
        toast('Key phrases extracted. Review and adjust them.'); drawPhrases(); onChange && onChange();
      } }, phrases.length ? 'Extract again with the LLM' : 'Extract key phrases with the LLM'),
      h('button', { class: 'btn', onclick: () => { phrases.push({ phrase: '', weight: 5 }); drawPhrases(); } }, 'Add a phrase'),
      h('button', { class: 'btn primary', onclick: async e => {
        phrases = await busy(e.target, 'Saving…', () => api('PUT', '/api/phrases', phrases)); toast('Key phrases saved; jobs rescored.'); drawPhrases(); onChange && onChange();
      } }, 'Save phrases')));
  box.replaceChildren(
    h('div', { class: 'card' },
      h('h3', { style: 'margin-top:0' }, `Saved examples (${d.examples.length})`),
      d.examples.length ? d.examples.map(ex => h('div', { class: 'row', style: 'border-top:1px solid var(--line);padding:8px 0;flex-wrap:nowrap' },
        h('div', { class: 'grow small' }, ex.text.slice(0, 220) + (ex.text.length > 220 ? '…' : '')),
        h('button', { class: 'btn sm', onclick: async () => { const r = await api('DELETE', '/api/examples/' + ex.id); await examplesEditor(box, onChange); onChange && onChange(); noteRecheck(r.recheck); } }, 'Remove')))
        : h('p', { class: 'small muted' }, 'None yet. Add at least one; these are what every job description is compared against.')),
    h('div', { class: 'card stack' }, h('h3', { style: 'margin-top:0' }, 'Add an example'), ta,
      h('div', { class: 'row' }, h('span', { class: 'small muted' }, 'or load a file:'), file,
        h('button', { class: 'btn primary right', onclick: async e => {
          const fd = new FormData(); fd.append('text', ta.value); if (file.files[0]) fd.append('file', file.files[0]);
          const r = await busy(e.target, 'Adding…', () => api('POST', '/api/examples', fd));
          toast('Example added.'); await examplesEditor(box, onChange); onChange && onChange(); noteRecheck(r.recheck);
        } }, 'Add example'))),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Key phrases'),
      h('p', { class: 'small muted' }, 'The LLM lists what defines your ideal job and how much each phrase matters (1 to 10). Half of a job’s description score is the weighted share of these phrases it contains.'), pbox));
  drawPhrases();
}

// ---------- example resumes: style references for tailoring ----------
async function exampleResumesEditor(box) {
  const d = await api('GET', '/api/example-resumes');
  const ta = h('textarea', { placeholder: 'Paste the text of a resume whose style you like…', style: 'min-height:130px', 'aria-label': 'Example resume text' });
  const file = h('input', { type: 'file', multiple: true, accept: '.pdf,.docx,.txt,.md', 'aria-label': 'Example resume files' });
  box.replaceChildren(
    h('div', { class: 'card' },
      h('p', { class: 'small muted', style: 'margin-top:0' }, 'Upload resumes whose writing you want yours to sound like. When the LLM (local or hosted) tailors your resume or offers other wordings, it copies their tone, structure and bullet style. It never takes facts from them: every line still has to come from your master resume.'),
      h('h3', {}, `Saved example resumes (${d.examples.length})`),
      d.examples.length ? d.examples.map(ex => h('div', { class: 'row', style: 'border-top:1px solid var(--line);padding:8px 0;flex-wrap:nowrap' },
        h('div', { class: 'grow small' }, h('strong', {}, ex.name || 'Pasted resume'), ' — ', ex.text.slice(0, 160).replace(/\s+/g, ' ') + (ex.text.length > 160 ? '…' : '')),
        h('button', { class: 'btn sm', onclick: async () => { await api('DELETE', '/api/example-resumes/' + ex.id); toast('Example resume removed.'); exampleResumesEditor(box); } }, 'Remove')))
        : h('p', { class: 'small muted' }, 'None yet. Tailoring uses its default style until you add one.')),
    h('div', { class: 'card stack' }, h('h3', { style: 'margin-top:0' }, 'Upload example resumes'),
      h('div', { class: 'row' }, file, h('span', { class: 'small muted' }, 'PDF, DOCX or text; choose several at once.')),
      ta,
      h('button', { class: 'btn primary', onclick: async e => {
        if (!file.files.length && !ta.value.trim()) return toast('Choose a file or paste a resume first.');
        const fd = new FormData(); fd.append('text', ta.value); for (const f of file.files) fd.append('files', f);
        const r = await busy(e.target, 'Reading…', () => api('POST', '/api/example-resumes', fd));
        toast(`${r.added.length} example resume${r.added.length === 1 ? '' : 's'} added.`); exampleResumesEditor(box);
      } }, 'Upload example resumes')));
}

// ---------- master resume ----------
async function resumeEditor(box, { firstRun, onSaved, prefill }) {
  let R = await api('GET', '/api/resume');
  let warnings = [];
  const empty = r => !r.experience.length && !r.education.length && !r.projects.length && !r.contact.name && !Object.values(r.skills).some(a => a.length);
  const form = h('div', {});
  const ta = h('textarea', { placeholder: firstRun ? 'Paste your full resume text here…' : 'Paste another resume here to add what it has that yours does not…', 'aria-label': 'Resume text' });
  const file = h('input', { type: 'file', accept: '.pdf,.docx,.txt,.md' });
  const addTa = h('textarea', { placeholder: 'e.g. "From March 2023 to now I was a data analyst at Acme, where I built weekly sales dashboards in Tableau and cut report time from 3 days to 4 hours."', 'aria-label': 'New experience in plain language', value: prefill || '' });

  // Both ways of bringing text in only ever add: the server compares what the
  // LLM read with the resume on screen and returns that resume plus what is new.
  const parse = async (btn, addition) => {
    const fd = new FormData(), had = !empty(R);
    fd.append('text', addition ? addTa.value : ta.value); fd.append('addition', addition ? 'true' : 'false');
    if (!addition && file.files[0]) fd.append('file', file.files[0]);
    if (had) fd.append('merge_into', JSON.stringify(R));
    const out = await busy(btn, 'The LLM is reading it. This can take a minute…', () => api('POST', '/api/resume/parse', fd));
    warnings = out.warnings;
    R = out.resume;
    draw();
    if (!had) return toast('Parsed. Check every section below, then save.');
    const a = out.added, parts = [[a.roles, 'role'], [a.projects, 'project'], [a.bullets, 'bullet'], [a.education, 'education entry'],
      [a.courses, 'course'], [a.activities, 'activity line'], [a.skills, 'skill'], [a.certifications, 'certification'], [a.contact, 'contact detail']]
      .filter(([n]) => n).map(([n, w]) => `${n} ${n === 1 ? w : w.replace(/y$/, 'ie') + 's'}`);
    summary.replaceChildren(h('div', { class: 'banner ' + (parts.length ? 'ok' : 'info') }, parts.length
      ? [h('strong', {}, 'Added, highlighted below: '), parts.join(', '), '. Nothing you already had was changed or removed. Check the new items, then press Save master resume.']
      : 'That text has nothing your master resume does not already have, so nothing was added.'));
    summary.scrollIntoView({ block: 'nearest' });
  };
  const summary = h('div', {});

  const inp = (obj, k, label, ph) => field(label, h('input', { type: 'text', value: obj[k] || '', placeholder: ph || '', oninput: e => { obj[k] = e.target.value; } }));
  const rm = (arr, i) => h('button', { class: 'btn sm', title: 'Remove', onclick: () => { arr.splice(i, 1); draw(); } }, '✕');
  const skillBox = (cat, label) => {
    const add = h('input', { type: 'text', placeholder: 'Add (commas separate several)', style: 'max-width:300px', 'aria-label': 'Add ' + label,
      onkeydown: e => { if (e.key === 'Enter') { e.preventDefault(); e.target.value.split(',').map(s => s.trim()).filter(Boolean).forEach(t => R.skills[cat].push({ text: t })); draw(); } } });
    return h('div', {}, h('h3', {}, label),
      h('div', { class: 'chips' }, R.skills[cat].map((s, i) => h('span', { class: 'chip' + (s._new ? ' new' : '') }, s.text,
        h('button', { title: 'Remove ' + s.text, onclick: () => { R.skills[cat].splice(i, 1); draw(); } }, '✕')))), add);
  };
  // A list of short lines shown as removable chips, with a box to add more.
  const chipList = (arr, label, ph) => {
    const add = h('input', { type: 'text', placeholder: ph, style: 'max-width:340px', 'aria-label': 'Add ' + label,
      onkeydown: e => { if (e.key === 'Enter') { e.preventDefault(); e.target.value.split(',').map(s => s.trim()).filter(Boolean).forEach(t => arr.push({ text: t })); draw(); } } });
    return h('div', {}, h('label', { class: 'f', style: 'margin-top:8px' }, label),
      h('div', { class: 'chips' }, arr.map((s, i) => h('span', { class: 'chip' + (s._new ? ' new' : '') }, s.text,
        h('button', { title: 'Remove ' + s.text, onclick: () => { arr.splice(i, 1); draw(); } }, '✕')))), add);
  };
  const bulletList = g => [h('label', { class: 'f', style: 'margin-top:8px' }, 'Bullets'),
    g.bullets.map((b, j) => h('div', { class: 'bullet' + (b._new ? ' new' : '') },
      h('textarea', { value: b.text, 'aria-label': 'Bullet', oninput: ev => { b.text = ev.target.value; } }), rm(g.bullets, j)))];
  const draw = () => form.replaceChildren(
    warnings.length ? h('div', { class: 'banner warn' }, h('strong', {}, 'Please check these lines. '),
      'They contain numbers the app could not find in your original text:', h('ul', {}, warnings.map(w => h('li', {}, w)))) : null,
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Contact'),
      h('div', { class: 'fields' }, inp(R.contact, 'name', 'Name'), inp(R.contact, 'email', 'Email'), inp(R.contact, 'phone', 'Phone'), inp(R.contact, 'location', 'Location')),
      field('Links (one per line)', h('textarea', { style: 'min-height:54px;margin-top:2px', value: R.contact.links.join('\n'),
        oninput: e => { R.contact.links = e.target.value.split('\n').map(s => s.trim()).filter(Boolean); } }))),
    h('div', { class: 'card' }, h('div', { class: 'row' }, h('h3', { style: 'margin:0' }, 'Experience'),
      h('button', { class: 'btn sm right', onclick: () => { R.experience.unshift({ employer: '', title: '', start: '', end: '', location: '', bullets: [{ text: '' }] }); draw(); } }, 'Add a role')),
      R.experience.map((e, i) => h('div', { class: 'role' + (e._new ? ' new' : '') },
        h('div', { class: 'fields' }, inp(e, 'title', 'Title'), inp(e, 'employer', 'Employer'), inp(e, 'start', 'Start'), inp(e, 'end', 'End'), inp(e, 'location', 'Location')),
        h('label', { class: 'f', style: 'margin-top:8px' }, 'Bullets'),
        e.bullets.map((b, j) => h('div', { class: 'bullet' + (b._new ? ' new' : '') },
          h('textarea', { value: b.text, 'aria-label': 'Bullet', oninput: ev => { b.text = ev.target.value; } }), rm(e.bullets, j))),
        h('div', { class: 'row', style: 'margin-top:6px' },
          h('button', { class: 'btn sm', onclick: () => { e.bullets.push({ text: '' }); draw(); } }, 'Add bullet'),
          h('button', { class: 'btn sm', disabled: i === 0, onclick: () => { [R.experience[i - 1], R.experience[i]] = [R.experience[i], R.experience[i - 1]]; draw(); } }, '↑'),
          h('button', { class: 'btn sm', disabled: i === R.experience.length - 1, onclick: () => { [R.experience[i + 1], R.experience[i]] = [R.experience[i], R.experience[i + 1]]; draw(); } }, '↓'),
          h('button', { class: 'btn sm discard right', onclick: () => { R.experience.splice(i, 1); draw(); } }, 'Remove role'))))),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Skills'),
      skillBox('technical', 'Technical'), skillBox('languages', 'Languages (spoken)'), skillBox('professional', 'Professional')),
    h('div', { class: 'card' }, h('div', { class: 'row' }, h('h3', { style: 'margin:0' }, 'Education'),
      h('button', { class: 'btn sm right', onclick: () => { R.education.push({ school: '', location: '', degree: '', field: '', start: '', end: '', gpa: '', details: '', coursework: [] }); draw(); } }, 'Add')),
      R.education.map((e, i) => h('div', { class: 'role' + (e._new ? ' new' : '') }, h('div', { class: 'fields' },
        inp(e, 'school', 'School'), inp(e, 'location', 'Location'), inp(e, 'degree', 'Degree', 'e.g. B.S., M.S.'), inp(e, 'field', 'Field'), inp(e, 'start', 'Start'), inp(e, 'end', 'End'), inp(e, 'gpa', 'GPA'), inp(e, 'details', 'Other details')),
        chipList(e.coursework, 'Coursework (one course each, so the relevant ones can be picked per job)', 'Add a course (commas separate several), then Enter'),
        h('div', { class: 'row', style: 'margin-top:6px' }, h('span', { class: 'right' }), rm(R.education, i))))),
    h('div', { class: 'card' }, h('div', { class: 'row' }, h('h3', { style: 'margin:0' }, 'Projects'),
      h('button', { class: 'btn sm right', onclick: () => { R.projects.unshift({ name: '', tech: '', context: '', start: '', end: '', link: '', bullets: [{ text: '' }] }); draw(); } }, 'Add a project')),
      h('p', { class: 'small muted', style: 'margin:6px 0 0' }, 'Personal, class and team projects. For a new graduate these carry the resume: give each one bullets saying what you built, with what, and what happened.'),
      R.projects.map((p, i) => h('div', { class: 'role' + (p._new ? ' new' : '') },
        h('div', { class: 'fields' }, inp(p, 'name', 'Project name'), inp(p, 'tech', 'Languages and tools', 'e.g. C, Linux Kernel, gdb'), inp(p, 'context', 'Course or setting', 'e.g. Operating Systems I, Personal'), inp(p, 'start', 'Start'), inp(p, 'end', 'End'), inp(p, 'link', 'Link')),
        bulletList(p),
        h('div', { class: 'row', style: 'margin-top:6px' },
          h('button', { class: 'btn sm', onclick: () => { p.bullets.push({ text: '' }); draw(); } }, 'Add bullet'),
          h('button', { class: 'btn sm discard right', onclick: () => { R.projects.splice(i, 1); draw(); } }, 'Remove project'))))),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Leadership and activities'),
      h('p', { class: 'small muted' }, 'Clubs, committees, honor societies, volunteering. One role per line.'),
      R.activities.map((a, i) => h('div', { class: 'bullet' + (a._new ? ' new' : '') },
        h('textarea', { value: a.text, 'aria-label': 'Activity', oninput: ev => { a.text = ev.target.value; } }), rm(R.activities, i))),
      h('button', { class: 'btn sm', style: 'margin-top:6px', onclick: () => { R.activities.push({ text: '' }); draw(); } }, 'Add a line')),
    h('div', { class: 'card' }, h('div', { class: 'row' }, h('h3', { style: 'margin:0' }, 'Certifications'),
      h('button', { class: 'btn sm right', onclick: () => { R.certifications.push({ name: '', issuer: '', date: '' }); draw(); } }, 'Add')),
      R.certifications.map((e, i) => h('div', { class: 'role' + (e._new ? ' new' : '') }, h('div', { class: 'fields' },
        inp(e, 'name', 'Name'), inp(e, 'issuer', 'Issuer'), inp(e, 'date', 'Date')),
        h('div', { class: 'row', style: 'margin-top:6px' }, h('span', { class: 'right' }), rm(R.certifications, i))))),
    h('button', { class: 'btn primary', disabled: empty(R), onclick: async e => {
      R = await busy(e.target, 'Saving…', () => api('PUT', '/api/resume', R)); warnings = []; draw();
      const check = R.recheck; delete R.recheck;
      summary.replaceChildren();
      toast('Master resume saved.'); onSaved && onSaved(); noteRecheck(firstRun ? null : check);
    } }, 'Save master resume'));

  const fresh = empty(R);
  const readCard = h('details', { class: 'card', open: fresh },
    h('summary', {}, h('strong', {}, fresh ? 'Load your resume' : 'Add a resume')),
    h('div', { class: 'stack', style: 'margin-top:10px' },
      h('p', { class: 'small muted' }, fresh
        ? 'Choose a PDF or DOCX file, or paste the text. The LLM sorts it into sections; nothing is saved until you check it and press Save.'
        : 'Have another version of your resume? Choose the PDF or DOCX file, or paste its text. The app compares it with your master resume and adds only what is missing: new roles, bullets, projects, courses, skills and so on, highlighted for you to check. Nothing you already have is replaced, reworded or removed, and nothing is saved until you press Save.'),
      h('div', {}, file), ta,
      h('button', { class: 'btn primary', onclick: e => parse(e.target, false) }, fresh ? 'Read my resume' : 'Compare and add what is new')));
  const addCard = !firstRun && h('div', { class: 'card stack' + (prefill ? ' new' : '') }, h('strong', {}, 'Add something in plain language'),
    h('p', { class: 'small muted' }, 'Describe a new job, project, course, activity, skill, certification, or degree. The LLM turns it into resume items, highlighted below for you to correct. It is saved only when you press Save.'),
    addTa, h('button', { class: 'btn', onclick: e => parse(e.target, true) }, 'Turn into resume items'));
  box.replaceChildren(readCard, addCard, summary, form);
  draw();
}

// ---------- jobs ----------
const scoreCls = t => t >= 650 ? 'hi' : t >= 400 ? 'mid' : 'lo';
const salaryText = j => {
  if (!j.salary_min && !j.salary_max) return 'salary not listed';
  const s = j.salary_min && j.salary_max && j.salary_min !== j.salary_max ? `${money(j.salary_min)}–${money(j.salary_max)}` : money(j.salary_max || j.salary_min);
  return s + (j.salary_is_estimated ? ' (estimate)' : '');
};

async function decide(job, status, after, back) {
  if (status === 'apply') {
    // SPEC section 8: Apply produces the resume for this job, shown on its page.
    try { await api('POST', `/api/jobs/${job.id}/apply`, {}); }
    catch (e) { toast(e.message); return; }
    syncUndecided();
    return viewJob(job.id, back || S.view);
  }
  await api('POST', `/api/jobs/${job.id}/status`, { status });
  syncUndecided();
  toast({ unsure: 'Moved to the Unsure bucket.', discarded: 'Discarded. It will not be shown again.' }[status]);
  after();
}
const choiceButtons = (job, after, back) => h('div', { class: 'row', style: 'flex-wrap:nowrap', onclick: e => e.stopPropagation() },
  h('button', { class: 'btn sm apply', onclick: () => decide(job, 'apply', after, back) }, 'Apply'),
  h('button', { class: 'btn sm', onclick: () => decide(job, 'unsure', after) }, 'Unsure'),
  h('button', { class: 'btn sm discard', onclick: () => decide(job, 'discarded', after) }, 'Discard'));

const SOURCE_LABEL = { adzuna: 'Adzuna', greenhouse: 'company feed', lever: 'company feed', ashby: 'company feed',
  page: 'careers page', search: 'web search, may be stale', manual: 'pasted by you', google_jobs: 'Google jobs panel' };
const shortDate = iso => iso ? new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : '';
const jobTags = j => [
  h('span', { class: 'tag' }, SOURCE_LABEL[j.source] || j.source),
  j.carried_over && h('span', { class: 'tag warn' }, 'carried over, still undecided'),
  j.qual && !j.qual.qualifies && j.qual.gaps.map(g => h('span', { class: 'tag leave' }, g)),
  j.qual && j.qual.partial && h('span', { class: 'tag warn' }, 'requirements not read yet'),
  j.status === 'unsure' && (j.availability === 'open' ? h('span', { class: 'tag stay' }, `still open, checked ${shortDate(j.last_checked)}`)
    : j.availability === 'not_found' ? h('span', { class: 'tag leave' }, `could not find this posting, checked ${shortDate(j.last_checked)}`)
    : j.availability === 'unconfirmed' ? h('span', { class: 'tag warn' }, `could not confirm it is still open, checked ${shortDate(j.last_checked)}`)
    : h('span', { class: 'tag' }, j.last_checked ? 'no link to check against' : 'not checked yet'))];

// SPEC 7.1: for a posting that could not be found, suggest a manual search.
const notFoundHelp = j => j.status === 'unsure' && (j.availability === 'not_found' || j.availability === 'unconfirmed') && j.search_query &&
  h('div', { class: 'help small', onclick: e => e.stopPropagation() },
    j.availability === 'unconfirmed'
      ? 'Adzuna did not show it in a fresh search, which can happen while it is still open. Open the job link, or search for it yourself: '
      : 'It may have closed, or the site may be having trouble. Search for it yourself: ',
    h('code', {}, j.search_query), ' ',
    h('button', { class: 'btn sm', onclick: () => navigator.clipboard.writeText(j.search_query).then(() => toast('Search copied.'), () => toast('Could not copy; select the text instead.')) }, 'Copy'), ' ',
    h('a', { href: 'https://duckduckgo.com/?q=' + encodeURIComponent(j.search_query), target: '_blank', rel: 'noopener' }, 'Search the web'),
    j.careers_url && [' · ', h('a', { href: j.careers_url, target: '_blank', rel: 'noopener' }, `${j.company} careers page`)]);

const jobRow = (j, back, showStatus) => h('div', { class: 'job', tabindex: 0, role: 'button',
  onclick: () => viewJob(j.id, back), onkeydown: e => { if (e.key === 'Enter' && e.target === e.currentTarget) viewJob(j.id, back); } },
  h('div', { class: 'score ' + scoreCls(j.total) }, j.total),
  h('div', { class: 'grow' }, h('div', { class: 'ti' }, j.title || '(no title)'),
    h('div', { class: 'small muted' }, [j.company || 'company unknown', j.location || 'location unknown', salaryText(j)].join(' · ')),
    h('div', { class: 'tags' }, jobTags(j)), notFoundHelp(j)),
  showStatus ? h('span', { class: 'status' }, j.status) : choiceButtons(j, () => show(back), back));

async function syncUndecided() {
  const d = await api('GET', '/api/discover').catch(() => null);
  if (d) S.undecided = d.undecided;
}
window.addEventListener('beforeunload', e => {
  if (!S.quitting && S.undecided > 0) { e.preventDefault(); e.returnValue = ''; }
});

// Progress of the online run, shown at the top of Today while it works.
function discoveryCard(onChange) {
  const el = h('div', {});
  let lastNew = null, wasRunning = false, timer = null;
  const again = () => null;   // searches are started by the two buttons under the labor statistics
  const draw = d => {
    if (d.running) {
      const pct = d.total ? Math.round(d.done / d.total * 100) : 0;
      el.replaceChildren(h('div', { class: 'card' },
        h('div', { class: 'row' }, h('strong', {}, h('span', { class: 'spinner' }), d.stopping ? 'Stopping the search…' : d.what === 'people' ? 'Searching for people to contact' : d.what === 'friends' ? 'Looking for people with a background like yours' : 'Searching online for new openings'),
          h('span', { class: 'right small muted' }, d.what === 'jobs' ? `${d.new} new so far` : ''),
          h('button', { class: 'btn sm discard', disabled: d.stopping, onclick: async e => {
            e.target.disabled = true;
            try { await api('POST', '/api/discover/stop'); } catch (err) { toast(err.message); }
            tick();
          } }, d.stopping ? 'Stopping…' : 'Stop search')),
        h('div', { class: 'progress', style: 'margin:10px 0 6px', role: 'progressbar', 'aria-valuenow': pct, 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('div', { style: `width:${pct}%` })),
        h('div', { class: 'small muted' }, d.stopping ? 'Finishing the request in progress, then stopping. Openings already found are kept.' : (d.message || 'Working…'))));
    } else {
      el.replaceChildren(h('div', { class: 'card' },
        h('div', { class: 'row' },
          h('span', { class: 'grow' }, d.finished
            ? `Last ${d.what === 'people' ? 'people search' : d.what === 'friends' ? 'friend search' : 'job search'} ${d.stopped ? 'was stopped' : 'finished'} at ${new Date(d.finished).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}: ` +
              (d.what === 'people' ? `${d.people_new} new ${d.people_new === 1 ? 'person' : 'people'} to contact.`
                : d.what === 'friends' ? `${d.people_new} new ${d.people_new === 1 ? 'person' : 'people'} with a background like yours.`
                : `${d.found} posting${d.found === 1 ? '' : 's'} read, ${d.new} new.`) +
              (d.rechecked ? ` Unsure bucket rechecked (${d.rechecked}).` : '')
            : 'No search has run yet in this session. Nothing goes online or loads the LLM until you press one of the buttons above.'), again()),
        d.notes.length ? h('ul', { class: 'small muted', style: 'margin:8px 0 0;padding-left:18px' }, d.notes.map(n => h('li', {}, n))) : null));
    }
  };
  const tick = async () => {
    if (!el.isConnected) { clearInterval(timer); return; }
    const d = await api('GET', '/api/discover').catch(() => null);
    if (!d) return;
    S.undecided = d.undecided;
    draw(d);
    const count = d.new + d.people_new;
    if (lastNew !== null && count !== lastNew) onChange();
    else if (wasRunning && !d.running) onChange();
    lastNew = count; wasRunning = d.running;
    if (!d.running) { clearInterval(timer); timer = null; }
  };
  const begin = () => { if (!timer) timer = setInterval(tick, 1500); tick(); };
  setTimeout(begin, 0);
  el.begin = begin;
  return el;
}

async function viewJob(id, back) {
  let j;
  try { j = await api('GET', '/api/jobs/' + id); }
  catch (e) { toast(e.message === 'Job not found' ? 'That job is no longer stored.' : e.message); closeTab('job:' + id); return; }
  if (!VIEWS[back] || back === 'today') back = 'jobs';
  openTab('job', id, j.title || '(no title)', j.company);
  page(
    h('button', { class: 'btn ghost', onclick: () => show(back) }, '← Back'),
    h('div', { class: 'row', style: 'align-items:flex-start;margin-top:6px' },
      h('div', { class: 'score ' + scoreCls(j.total), style: 'width:70px;height:70px;font-size:20px' }, j.total),
      h('div', { class: 'grow' }, h('h1', {}, j.title || '(no title)'),
        h('div', { class: 'muted' }, [j.company || 'company unknown', j.location || 'location unknown', salaryText(j)].join(' · ')),
        h('div', { class: 'small', style: 'margin-top:4px' }, j.url ? h('a', { href: j.url, target: '_blank', rel: 'noopener' }, 'Open the job posting') : h('span', { class: 'muted' }, 'No posting link saved'),
          '  ', h('span', { class: 'status' }, j.status)),
        h('div', { class: 'tags' }, jobTags(j)), notFoundHelp(j))),
    h('div', { style: 'margin-top:12px' }, choiceButtons(j, () => show(back), back)),
    (j.status === 'apply' || j.status === 'hired' || j.resume_id) && applyCard(j, back),
    qualCard(j),
    h('div', { class: 'card' }, h('h2', {}, 'Why it scored ', j.total, ' out of 1000'),
      h('table', { class: 'bd' }, Object.entries(j.components).map(([k, c]) => h('tr', {},
        h('td', { class: 'c' }, k), h('td', { class: 's' }, c.score),
        h('td', { class: 'b' }, h('div', { class: 'bar' }, h('div', { style: `width:${c.score / 10}%` }))),
        h('td', { class: 'muted' }, c.note)))),
      h('p', { class: 'small muted', style: 'margin:10px 0 0' }, 'The total is the weighted average of the five parts (equal weights unless changed in config/scoring.yaml).')),
    descriptionCard(j, () => viewJob(id, back)));
}

// The description, plus (for Adzuna jobs) a button that reads the whole posting
// from its page. Adzuna's data feed carries only the opening of each posting.
function descriptionCard(j, reload) {
  const card = h('div', { class: 'card' }, h('h2', {}, 'Description'));
  if (j.source === 'adzuna') {
    const len = (j.description || '').length;
    const short = len < 1200;
    const note = h('div', { class: 'small muted', style: 'margin-top:6px' });
    const pasteBox = h('div', { class: 'stack', style: 'margin-top:8px', hidden: true });
    const ta = h('textarea', { style: 'min-height:140px', placeholder: 'Paste the full posting text here…', 'aria-label': 'Full posting text' });
    pasteBox.append(ta, h('div', {}, h('button', { class: 'btn sm', onclick: async e => {
      await busy(e.target, 'Saving…', () => api('PUT', `/api/jobs/${j.id}/description`, { description: ta.value }));
      toast('Saved and rescored.'); reload();
    } }, 'Save pasted text')));
    const fetchBtn = h('button', { class: 'btn sm' + (short ? ' primary' : ''), onclick: async e => {
      try {
        const r = await busy(e.target, 'Reading the posting…', () => api('POST', `/api/jobs/${j.id}/fetch-full`));
        toast(`Full posting saved (${r.before.toLocaleString()} to ${r.after.toLocaleString()} characters) and rescored.`);
        reload();
      } catch (err) {
        note.textContent = err.message + ' You can open the posting and paste its text below instead.';
        pasteBox.hidden = false;
      }
    } }, 'Fetch the full posting');
    card.append(h('div', { class: 'help small' },
      short ? 'Adzuna supplied only the opening of this posting. ' : 'This description came from Adzuna. ',
      fetchBtn, ' ',
      j.url && h('a', { href: j.url, target: '_blank', rel: 'noopener' }, 'Open the job posting'),
      note, pasteBox));
  }
  card.append(h('div', { class: 'desc', style: 'margin-top:10px' }, j.description || 'No description.'));
  return card;
}

// ---------- Today: labor statistics and news, nothing else ----------
function viewToday() {
  page(h('h1', {}, 'Today'),
    h('p', { class: 'muted' }, 'Refreshed once a day, the first time you open this page. Searching for jobs and people is under Jobs and People on the right.'),
    laborCard(), newsCards());
}

// Two cards filled by one request: target companies, then the topics set in
// sources.yaml (OPT, CPT and immigration). Refreshed once a day by the server.
function newsCards() {
  const companyCard = h('div', { class: 'card' }), topicCard = h('div', { class: 'card' });
  const TITLES = ['News about your target companies', 'OPT, CPT and immigration news'];
  const loading = t => [h('h2', {}, t), h('p', { class: 'muted small', style: 'margin:0' }, h('span', { class: 'spinner' }), 'Loading…')];
  companyCard.replaceChildren(loading(TITLES[0])); topicCard.replaceChildren(loading(TITLES[1]));
  const when = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); };
  const safe = url => /^https?:\/\//i.test(url || '');
  let timer = null;
  const fill = (el, title, groups, d, emptyAll, footer) => {
    const shown = groups.filter(g => g.items.length), quiet = groups.filter(g => !g.items.length).map(g => g.company);
    el.replaceChildren(
      h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, title),
        d.loading ? h('span', { class: 'small muted' }, h('span', { class: 'spinner' }), 'Fetching today’s headlines…')
          : d.fetched_at ? h('span', { class: 'small muted' }, `Fetched ${when(d.fetched_at)}. Next refresh tomorrow.`) : null),
      d.error ? h('div', { class: 'banner warn', style: 'margin:10px 0 0' }, d.error) : null,
      shown.map(g => h('div', { class: 'news-group' }, h('h3', {}, g.company),
        g.items.map(n => h('div', { class: 'news-item' },
          safe(n.url) ? h('a', { href: n.url, target: '_blank', rel: 'noopener' }, n.title) : h('span', {}, n.title),
          h('div', { class: 'small muted' }, n.outlet ? h('strong', {}, n.outlet) : n.source, n.age ? ` · ${n.age}` : ''),
          n.snippet ? h('div', { class: 'small' }, n.snippet) : null)))),
      !d.loading && !d.error && !shown.length ? h('p', { class: 'muted small', style: 'margin:10px 0 0' }, groups.length ? emptyAll : 'Nothing fetched yet.') : null,
      quiet.length && shown.length ? h('p', { class: 'small muted', style: 'margin:12px 0 0' }, 'No recent headlines for: ' + quiet.join(', ') + '.') : null,
      h('p', { class: 'small muted', style: 'margin:10px 0 0' }, footer));
  };
  const draw = d => {
    const tried = d.outlets && d.outlets.length ? `Tried first: ${d.outlets.join(', ')}. Other sources fill in when those have too little. ` : '';
    fill(companyCard, TITLES[0], d.groups, d, 'No headlines about your target companies in the past week.',
      tried + 'Only the headline and a short summary are stored (headline only for The Wall Street Journal); the links open the publisher’s page.');
    fill(topicCard, TITLES[1], d.topics || [], d, 'No recent headlines on these topics.',
      tried + 'OPT and CPT stories are rare in national outlets, so those two look back a month and often come from education and immigration-law sites. This is news, not legal advice.');
  };
  const tick = async () => {
    if (!companyCard.isConnected) { clearInterval(timer); return; }
    let d;
    try { d = await api('GET', '/api/news'); }
    catch (e) { clearInterval(timer); [companyCard, topicCard].forEach((c, i) => c.replaceChildren(h('h2', {}, TITLES[i]), h('div', { class: 'banner bad', style: 'margin-bottom:0' }, e.message))); return; }
    draw(d);
    if (!d.loading) { clearInterval(timer); timer = null; }
  };
  setTimeout(() => { timer = setInterval(tick, 2000); tick(); }, 0);
  return [companyCard, topicCard];
}

// ---------- Jobs: openings, Unsure bucket, resume library, history ----------
const JOB_TABS = [['jobs', 'Openings'], ['unsure', 'Unsure bucket'], ['library', 'Resume library'], ['history', 'History']];
const jobsTabs = active => h('div', { class: 'tabs' }, JOB_TABS.map(([k, t]) => h('button', { class: k === active ? 'active' : '', onclick: () => show(k) }, t)));

function healthBanner(retry) {
  const slot = h('div', {});
  api('GET', '/api/llm/health').then(hc => {
    if (hc.ok) return;
    slot.replaceChildren(h('div', { class: 'banner bad row' }, h('span', { class: 'grow' }, h('strong', {}, 'The LLM is unavailable. '), hc.problem, ' Job discovery, scoring and Find a friend still run; reading resumes, careers pages without a feed and team pages does not.'),
      hc.fix === 'start_ollama'
        ? h('button', { class: 'btn', onclick: async e => { const r = await busy(e.target, 'Starting…', () => api('POST', '/api/llm/start-ollama')); r.running ? retry() : toast('Ollama did not start. Run “ollama serve” in a terminal, then reload.'); } }, 'Start Ollama')
        : h('button', { class: 'btn', onclick: () => show('specs', 'settings') }, 'Open Settings')));
  }).catch(() => {});
  return slot;
}

// A row of search buttons wired to a progress card.
function searchRow(progress, buttons, hint) {
  const start = what => async e => {
    try {
      const r = await busy(e.target, 'Starting…', () => api('POST', '/api/discover', { what }));
      if (!r.began) toast('A search is already running. Wait for it to finish, or press Stop search.');
    } catch (err) { /* busy() already showed the reason */ }
    progress.begin();
  };
  return h('div', { class: 'card' }, h('div', { class: 'row' },
    buttons.map(([what, label]) => h('button', { class: 'btn primary', onclick: start(what) }, label)),
    h('span', { class: 'small muted grow' }, hint)));
}

async function viewJobs() {
  const list = h('div', {}), marketSlot = h('div', {});
  const f = {};
  const inp = (k, label, type = 'text', ph = '') => field(label, f[k] = h('input', { type, placeholder: ph }));
  const desc = h('textarea', { style: 'min-height:140px', placeholder: 'Paste a job description…', 'aria-label': 'Job description' });
  const loadList = async () => {
    if (!list.isConnected) return;
    const jobs = await api('GET', '/api/jobs?view=today');
    S.undecided = jobs.length;
    // Two lists: postings whose requirements you meet, and postings asking for more.
    const fits = jobs.filter(j => !j.qual || j.qual.qualifies), over = jobs.filter(j => j.qual && !j.qual.qualifies);
    const section = (title, hint, rows, empty) => h('div', { class: 'card' },
      h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, title),
        h('span', { class: 'small muted' }, rows.length ? `${rows.length} waiting for a choice, best match first` : '')),
      h('p', { class: 'small muted', style: 'margin:6px 0 4px' }, hint),
      rows.length ? rows.map(j => jobRow(j, 'jobs')) : h('p', { class: 'muted small', style: 'margin:0' }, empty));
    list.replaceChildren(
      section('Jobs you qualify for', 'The education, years of experience and skills these postings require are at or below yours.', fits,
        jobs.length ? 'None of the current openings fit your qualifications.' : 'Nothing new right now. Press Search jobs above; new openings appear here as the search finds them. You can also paste a job below to score it.'),
      section('Jobs asking for more than you have', 'Each one shows what it asks for beyond your resume. You can still apply.', over,
        'No openings are asking for more than you have.'));
  };
  const loadMarket = async () => {
    if (!marketSlot.isConnected) return;
    const m = await api('GET', '/api/market').catch(() => null);
    if (!m || !m.today) return marketSlot.replaceChildren();
    const day = iso => new Date(iso + 'T12:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    const diff = m.change;
    marketSlot.replaceChildren(h('div', { class: 'card' }, h('strong', {}, 'Market count: '),
      `${m.today.count} open posting${m.today.count === 1 ? '' : 's'} matched your target titles in the latest search (${day(m.today.date)}). `,
      m.previous ? h('span', { class: 'muted' }, `The run before (${day(m.previous.date)}) found ${m.previous.count}: ` +
        (diff === 0 ? 'no change.' : `${Math.abs(diff)} ${diff > 0 ? 'more' : 'fewer'} now.`))
        : h('span', { class: 'muted' }, 'This is the first count; later runs are compared with it.')));
  };
  const progress = discoveryCard(() => { loadList(); loadMarket(); });
  page(
    h('h1', {}, 'Jobs'), jobsTabs('jobs'), healthBanner(viewJobs), embedBanner(),
    searchRow(progress, [['jobs', 'Search jobs']], 'Reads every job source and rechecks your Unsure bucket. Nothing is searched until you press it.'),
    progress, marketSlot, list,
    h('details', { class: 'card' }, h('summary', {}, h('strong', {}, 'Score a pasted job')),
      h('div', { class: 'stack', style: 'margin-top:10px' }, desc,
        h('p', { class: 'small muted' }, 'Optional. Leave the title blank and the LLM reads the title, company, location and salary from the text.'),
        h('div', { class: 'fields' }, inp('title', 'Job title'), inp('company', 'Company'), inp('location', 'Location'),
          inp('salary_min', 'Salary from ($/yr)', 'number'), inp('salary_max', 'Salary to ($/yr)', 'number'), inp('url', 'Posting link', 'url')),
        h('button', { class: 'btn primary', onclick: async e => {
          const body = { description: desc.value };
          for (const [k, el] of Object.entries(f)) body[k] = el.type === 'number' ? (el.value ? +el.value : null) : el.value.trim();
          const r = await busy(e.target, 'Scoring…', () => api('POST', '/api/jobs/manual', body));
          if (r.note) toast(r.note);
          viewJob(r.job.id, 'jobs');
        } }, 'Score this job'))));
  loadMarket();
  await loadList();
}

// ---------- People: contacts at target companies, and friends ----------
async function viewPeople(tab = 'new') {
  const all = tab === 'all';
  const contactSlot = h('div', {}), friendSlot = h('div', {});
  const q = kind => `/api/people?kind=${kind}` + (all ? '&view=history' : '');
  const loadPeople = async () => {
    if (!contactSlot.isConnected) return;
    const people = await api('GET', q('contact')).catch(() => []);
    contactSlot.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, all ? 'People at your target companies' : 'New people to cold-contact'),
        h('span', { class: 'small muted' }, people.length ? `${people.length}${all ? '' : ' new'}, each confirmed on a second page` : '')),
      h('p', { class: 'small muted', style: 'margin:6px 0 4px' }, 'People who hold the kind of job you want at your target companies. The app never contacts anyone: it drafts, you send.'),
      people.length ? people.map(p => personRow(p, 'people'))
        : h('p', { class: 'muted small', style: 'margin:0' }, all ? 'Nobody found yet. Press Search people above.' : 'Nobody new right now. Each press of Search people looks at the next few of your target companies. Earlier finds are under Everyone found.')));
  };
  const loadFriends = async () => {
    if (!friendSlot.isConnected) return;
    const friends = await api('GET', q('friend')).catch(() => []);
    const hits = friends.filter(p => p.category === 'has_job').length;
    friendSlot.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, 'Friends: people with a background like yours'),
        h('span', { class: 'small muted' }, friends.length ? `${friends.length}${all ? '' : ' new'}` + (hits ? `, ${hits} with the job you want (highlighted)` : '') : '')),
      h('p', { class: 'small muted', style: 'margin:6px 0 4px' }, 'Found through GitHub’s people search from your schools, skills and target titles. People who hold the job you want come first; people looking for work and people in another field are listed after them. Each is one public profile, not checked on a second page.'),
      friends.length ? friends.map(p => personRow(p, 'people'))
        : h('p', { class: 'muted small', style: 'margin:0' }, all ? 'Nobody found yet. Press Find a friend above.' : 'Nobody new right now. Press Find a friend above to look. Earlier finds are under Everyone found.')));
  };
  const progress = discoveryCard(() => { loadPeople(); loadFriends(); });
  page(
    h('h1', {}, 'People'),
    h('div', { class: 'tabs' }, [['new', 'New'], ['all', 'Everyone found']].map(([k, t]) => h('button', { class: k === tab ? 'active' : '', onclick: () => show('people', k) }, t))),
    healthBanner(() => viewPeople(tab)),
    searchRow(progress, [['people', 'Search people'], ['friends', 'Find a friend']], 'Search people reads team pages with the LLM. Find a friend searches GitHub (and the web, with a search key) for people from your school or schools near your areas, and uses the LLM only to read their personal sites.'),
    progress, contactSlot, friendSlot);
  loadFriends();
  await loadPeople();
}

// ---------- labor statistics (SPEC section 10) ----------
const longDate = iso => iso ? new Date(iso + 'T12:00:00').toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : '';

// The industry picker, used on Today (first boot) and in Edit specs.
function industryPicker(d, onSaved, label = 'Confirm industry') {
  const pick = h('select', { 'aria-label': 'Industry', style: 'max-width:520px' },
    d.industries.map(i => h('option', { value: i.code, selected: i.code === (d.industry || (d.suggestion || {}).code || '000000') }, i.name)));
  const why = h('div', { class: 'small muted', style: 'margin-top:6px' });
  const showSuggestion = s => { why.textContent = s ? `The LLM suggests “${s.name}”${s.reason ? ': ' + s.reason : '.'}` : ''; };
  showSuggestion(d.suggestion);
  const ask = h('button', { class: 'btn sm', onclick: async e => {
    try {
      const sug = await busy(e.target, 'Asking the LLM…', () => api('POST', '/api/labor/suggest'));
      pick.value = sug.code; showSuggestion(sug);
    } catch (err) { /* busy() already showed the reason */ }
  } }, d.suggestion ? 'Ask the LLM again' : 'Ask the LLM to suggest one');
  const el = h('div', {}, h('div', { class: 'row' }, pick,
    h('button', { class: 'btn sm primary', onclick: async e => {
      const r = await busy(e.target, 'Fetching the figures…', () => api('PUT', '/api/labor/industry', { code: pick.value }));
      onSaved(r);
    } }, label), ask), why);
  return el;
}

function laborCard(footer = null) {
  const el = h('div', {}, h('h2', {}, 'Labor statistics'), h('p', { class: 'muted small', style: 'margin:0' }, h('span', { class: 'spinner' }), 'Loading…'));
  const card = h('div', { class: 'card' }, el, footer);
  const draw = d => {
    const head = h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, 'Labor statistics'),
      d.industry && h('span', { class: 'small muted' }, d.industry_name),
      d.industry && h('button', { class: 'btn sm ghost right', onclick: () => show('specs', 'labor') }, 'Change industry'));
    if (!d.industry) {
      return el.replaceChildren(head,
        h('p', { class: 'small muted', style: 'margin:6px 0 8px' }, 'The Bureau of Labor Statistics counts hires by industry, not by job title. Confirm the industry closest to the jobs you want, and this panel shows how many people it hired each month.'),
        industryPicker(d, draw));
    }
    if (!d.latest) {
      return el.replaceChildren(head, h('div', { class: 'banner warn', style: 'margin-bottom:0' },
        d.error || 'No figures are stored yet.', ' ',
        h('button', { class: 'btn sm', onclick: async e => draw(await busy(e.target, 'Fetching…', () => api('PUT', '/api/labor/industry', { code: d.industry }))) }, 'Try again')));
    }
    const L = d.latest, top = Math.max(...d.trend.map(t => t.value)), low = Math.min(...d.trend.map(t => t.value));
    const pct = L.change_pct;
    el.replaceChildren(head,
      h('div', { class: 'labor' },
        h('div', {},
          h('div', { class: 'small muted' }, `Hires, ${L.label}`),
          h('div', { class: 'labor-big' }, L.hires_text, ' ', h('span', { class: 'small muted' }, 'people')),
          L.change_text && h('div', { class: 'small', style: `color:var(--${pct > 0.5 ? 'good' : pct < -0.5 ? 'bad' : 'muted'})` },
            `${pct > 0.5 ? '▲' : pct < -0.5 ? '▼' : '■'} ${L.change_text} (${L.previous_text})`),
          L.separations_text && h('div', { class: 'small muted' }, `Separations the same month: ${L.separations_text}`)),
        h('div', { class: 'grow' },
          h('div', { class: 'spark', role: 'img', 'aria-label': `Hires per month, ${d.trend[0].label} to ${L.label}: lowest ${Math.round(low).toLocaleString()} thousand, highest ${Math.round(top).toLocaleString()} thousand` },
            d.trend.map((t, i) => h('div', { class: 'spark-bar' + (i === d.trend.length - 1 ? ' last' : ''), title: `${t.label}: ${t.text}`,
              style: `height:${Math.max(6, Math.round((t.value - low * 0.9) / (top - low * 0.9 || 1) * 100))}%` }))),
          h('div', { class: 'row small muted', style: 'justify-content:space-between' }, h('span', {}, d.trend[0].label), h('span', {}, L.label)))),
      h('div', { class: 'small', style: 'margin-top:8px' },
        d.error ? h('span', { style: 'color:var(--bad)' }, `The last check failed (${d.error}) The stored figures are shown. `)
          : d.first ? 'First figures stored. '
          : d.changes.length ? h('span', {}, h('strong', {}, 'Changed at the last check: '), d.changes.join('; ') + '. ')
          : 'No change since the last check. ',
        h('span', { class: 'muted' }, `Last checked ${longDate(d.last_check)}; next check on the first start on or after ${longDate(d.next_check)}. The Bureau publishes each month about two months later, so this is the latest month available.`)));
  };
  api('GET', '/api/labor').then(draw).catch(e => el.replaceChildren(h('h2', {}, 'Labor statistics'), h('div', { class: 'banner bad', style: 'margin-bottom:0' }, e.message)));
  return card;
}

async function laborEditor(box) {
  const d = await api('GET', '/api/labor');
  box.replaceChildren(h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Industry for labor statistics'),
    h('p', { class: 'small muted' }, 'The Today page shows monthly hires for this industry. Changing it fetches the new industry’s figures straight away; figures already stored for other industries are kept.'),
    d.industry && h('p', {}, 'Currently: ', h('strong', {}, d.industry_name)),
    industryPicker(d, r => { toast(r.latest ? `Saved. Latest figure: ${r.latest.hires_text} hires in ${r.latest.label}.` : 'Saved, but the figures could not be fetched yet.'); laborEditor(box); }, 'Save industry')));
}

// ---------- people to cold-contact (SPEC section 10) ----------
const contactText = p => p.contact.email ? 'email found' : p.contact.form ? 'contact form found' : p.contact.phone ? 'phone number found' : 'no contact method found';
const CATEGORY = { has_job: ['has the job you want', 'stay'], looking: ['looking for work', 'warn'], other: ['works in another field', ''] };
const roleText = p => [p.title ? p.title + (p.details.title_assumed ? ' (title not confirmed)' : '') : null, p.company || null].filter(Boolean).join(' · ')
  || (p.kind === 'friend' ? 'no job title on their profile' : 'title unknown');
const personRow = (p, back) => h('div', { class: 'job' + (p.kind === 'friend' && p.category === 'has_job' ? ' hit' : ''), tabindex: 0, role: 'button',
  onclick: () => viewPerson(p.id, back), onkeydown: e => { if (e.key === 'Enter') viewPerson(p.id, back); } },
  h('div', { class: 'grow' }, h('div', { class: 'ti' }, p.name),
    h('div', { class: 'small muted' }, roleText(p)),
    h('div', { class: 'tags' },
      p.kind === 'friend'
        ? [h('span', { class: 'tag ' + (CATEGORY[p.category] || CATEGORY.other)[1] }, (CATEGORY[p.category] || CATEGORY.other)[0]),
           p.details.looking && p.category !== 'looking' ? h('span', { class: 'tag warn' }, 'looking for work') : null,
           (p.details.confirmed || []).filter(x => !x.startsWith('has the job') && !x.startsWith('says they')).slice(0, 2).map(x => h('span', { class: 'tag' }, clipText(x, 60)))]
        : h('span', { class: 'tag ' + (p.confidence === 'high' ? 'stay' : 'warn') }, `${p.confidence} confidence`),
      h('span', { class: 'tag' }, contactText(p)),
      p.drafts.length ? h('span', { class: 'tag stay' }, p.details.draft_edited ? 'message written' : 'message drafted') : null,
      (p.details.edited || []).length ? h('span', { class: 'tag' }, 'edited by you') : null,
      h('span', { class: 'tag' }, `pages read ${shortDate(p.fetched_at)}`))));
const clipText = (t, n) => (t.length > n ? t.slice(0, n - 1) + '…' : t);

async function viewPerson(id, back, editing) {
  let p;
  try { p = await api('GET', '/api/people/' + id); }
  catch (e) { toast(e.message === 'Person not found' ? 'That person is no longer stored.' : e.message); closeTab('person:' + id); return; }
  if (!VIEWS[back] || back !== 'people') back = 'people';
  openTab('person', id, p.name, p.company || (p.kind === 'friend' ? 'friend' : ''));
  const c = p.contact, friend = p.kind === 'friend', edited = new Set(p.details.edited || []);
  const copy = (text, what) => navigator.clipboard.writeText(text).then(() => toast(what + ' copied.'), () => toast('Could not copy; select the text instead.'));
  const safe = url => /^https?:\/\//i.test(url || '');
  const link = (url, text) => safe(url) ? h('a', { href: url, target: '_blank', rel: 'noopener' }, text || url) : h('span', {}, text || url);
  const mine = k => edited.has(k) ? h('span', { class: 'tag', style: 'margin-left:6px' }, 'edited by you') : null;
  const reload = edit => viewPerson(id, back, edit);

  // ---- contact details: shown, or (after "Edit details") a form ----
  let contactCard;
  if (editing) {
    const f = {};
    const inp = (k, label, value, type = 'text', ph = '') => field(label, f[k] = h('input', { type, value: value || '', placeholder: ph, autocomplete: 'off' }));
    const notes = h('textarea', { style: 'min-height:90px', placeholder: 'Anything you found out yourself: how you know of them, what to mention, when you wrote…', 'aria-label': 'Your notes' });
    notes.value = p.details.notes || '';
    const err = h('div', { class: 'small', style: 'color:var(--bad)', role: 'alert' });
    contactCard = h('div', { class: 'card' }, h('h2', {}, 'Edit details'),
      h('p', { class: 'small muted' }, 'Correct or add what your own research turned up. Leave a box empty to remove that detail. What you save here is kept even if a later search reads something different.'),
      h('div', { class: 'fields' }, inp('title', 'Job title', p.title), inp('company', 'Company', p.company),
        inp('email', 'Email', c.email, 'text', 'name@example.com'), inp('phone', 'Phone', c.phone, 'text'),
        inp('form', 'Contact form link', c.form, 'text', 'https://…'), inp('github', 'GitHub profile link', c.github, 'text', 'https://github.com/…'),
        inp('site', 'Personal site link', c.site, 'text', 'https://…')),
      h('div', { style: 'margin-top:10px' }, h('label', { class: 'f' }, 'Your notes'), notes), err,
      h('div', { class: 'row', style: 'margin-top:12px' },
        h('button', { class: 'btn primary', onclick: async e => {
          // Send only what changed, so untouched details are not marked as edited.
          const was = { title: p.title || '', company: p.company || '', email: c.email || '', phone: c.phone || '', form: c.form || '', github: c.github || '', site: c.site || '' };
          const body = {};
          for (const [k, el] of Object.entries(f)) if (el.value.trim() !== was[k]) body[k] = el.value.trim();
          if (notes.value.trim() !== (p.details.notes || '')) body.notes = notes.value;
          if (!Object.keys(body).length) return reload(false);
          err.textContent = '';
          try { await busy(e.target, 'Saving…', () => api('PUT', '/api/people/' + id, body)); }
          catch (x) { err.textContent = x.message; return; }
          toast('Details saved.'); reload(false);
        } }, 'Save details'),
        h('button', { class: 'btn', onclick: () => reload(false) }, 'Cancel')));
  } else {
    contactCard = h('div', { class: 'card' },
      h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, 'Contact'),
        h('button', { class: 'btn sm right', onclick: () => reload(true) }, 'Edit details')),
      h('div', { style: 'margin-top:10px' },
        c.email ? h('p', {}, 'Email: ', h('strong', {}, c.email), ' ', h('button', { class: 'btn sm', onclick: () => copy(c.email, 'Email address') }, 'Copy'), mine('email')) : null,
        c.form ? h('p', {}, 'Contact form: ', link(c.form), mine('form')) : null,
        c.phone ? h('p', {}, 'Phone: ', h('strong', {}, c.phone), mine('phone')) : null,
        !c.email && !c.form && !c.phone ? h('p', { class: 'muted', style: 'margin:0 0 6px' }, 'No contact method is saved for this person. If you find one yourself, press Edit details to add it.') : null,
        h('p', { class: 'small', style: 'margin:0' }, c.github ? [link(c.github, 'GitHub profile'), mine('github'), c.site ? ' · ' : ''] : null, c.site ? [link(c.site, 'Personal site'), mine('site')] : null)),
      p.details.notes ? [h('h3', {}, 'Your notes'), h('div', { class: 'desc' }, p.details.notes)] : null);
  }

  // ---- the message: always editable ----
  const dr = p.drafts[0];
  const msg = h('textarea', { style: 'min-height:210px;margin-top:8px', 'aria-label': 'Message to send', placeholder: 'Write your message here, or have the LLM draft one.' });
  msg.value = dr ? dr.text : '';
  const messageCard = h('div', { class: 'card' },
    h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, dr ? (p.details.draft_edited ? 'Your message' : 'Drafted message') : 'Message'),
      dr && h('button', { class: 'btn sm primary right', onclick: () => copy(msg.value, 'Message') }, 'Copy message')),
    h('p', { class: 'small muted', style: 'margin:6px 0 0' }, dr && !p.details.draft_edited
      ? 'A starting point written by the LLM from this person’s pages, your notes and your master resume. Check every statement and reword it; the app never sends anything.'
      : 'Edit freely. The app never sends anything: copy the text and send it yourself.'),
    msg,
    h('div', { class: 'row', style: 'margin-top:8px' },
      h('button', { class: 'btn', onclick: async e => {
        await busy(e.target, 'Saving…', () => api('PUT', `/api/people/${id}/draft`, { text: msg.value }));
        toast(msg.value.trim() ? 'Message saved.' : 'Message removed.'); reload(false);
      } }, 'Save message'),
      h('button', { class: 'btn', onclick: async e => {
        if (msg.value.trim() && !await confirmBox('Replace this message?', 'The LLM will write a new draft from the details and notes saved now, replacing the text in the box.', 'Write a new draft')) return;
        try { await busy(e.target, 'The LLM is writing…', () => api('POST', `/api/people/${id}/draft`)); } catch (x) { return; }
        toast('New draft written. Check it before sending.'); reload(false);
      } }, dr ? 'Write a new draft with the LLM' : 'Draft a message with the LLM'),
      h('span', { class: 'small muted' }, 'Drafting loads the LLM.')));

  page(
    h('button', { class: 'btn ghost', onclick: () => show(back) }, '← Back'),
    h('h1', { style: 'margin-top:6px' }, p.name),
    h('div', { class: 'muted' }, roleText(p).replace('(title not confirmed)', '(the title you searched for; their page did not confirm it)'), mine('title'), p.details.location ? ` · ${p.details.location}` : ''),
    h('div', { class: 'tags' },
      friend ? h('span', { class: 'tag ' + (CATEGORY[p.category] || CATEGORY.other)[1] }, (CATEGORY[p.category] || CATEGORY.other)[0])
        : h('span', { class: 'tag ' + (p.confidence === 'high' ? 'stay' : 'warn') }, `${p.confidence} confidence`),
      friend && p.details.looking && p.category !== 'looking' ? h('span', { class: 'tag warn' }, 'looking for work') : null,
      h('span', { class: 'tag' }, `pages read ${longDate((p.fetched_at || '').slice(0, 10))}` + (friend ? '' : '; team pages are often out of date'))),
    h('div', { class: 'card' }, h('h2', {}, friend ? 'From their profile' : 'Summary'),
      h('p', { style: p.summary ? '' : 'margin:0', class: p.summary ? '' : 'muted small' }, p.summary || 'Their pages gave no summary.'),
      (p.details.experience || []).length ? [h('h3', {}, 'Experience, from their page'), h('ul', { style: 'margin:0;padding-left:20px' }, p.details.experience.map(x => h('li', {}, x)))] : null,
      (p.details.qualifications || []).length ? [h('h3', {}, 'Qualifications, from their page'), h('ul', { style: 'margin:0;padding-left:20px' }, p.details.qualifications.map(x => h('li', {}, x)))] : null),
    h('div', { class: 'card' }, h('h2', {}, friend ? 'What you have in common' : ['Why this is ', p.confidence, ' confidence']),
      h('ul', { style: 'margin:0 0 8px;padding-left:20px' }, (p.details.confirmed || []).map(x => h('li', {}, x))),
      h('p', { class: 'small muted', style: 'margin:0 0 4px' }, friend ? 'Read from one public GitHub profile. Nothing here was checked on a second page, so look at the profile before writing.'
        : p.confidence === 'high' ? 'Two separate checks agree.' : 'One second page agrees. Read the sources before writing.'),
      h('h3', {}, 'Sources'), h('ul', { style: 'margin:0;padding-left:20px' }, p.source_urls.map(u => h('li', {}, link(u))))),
    contactCard, messageCard);
}

async function viewList(kind) {
  const titles = { unsure: 'Jobs you set aside. Each is rechecked by the first job search after the app starts, and stays here until you choose Apply or Discard.', history: 'Every job the app has stored, with your choice.' };
  const jobs = await api('GET', '/api/jobs?view=' + kind);
  syncUndecided();
  page(h('h1', {}, 'Jobs'), jobsTabs(kind), h('p', { class: 'muted' }, titles[kind]),
    h('div', { class: 'card' }, jobs.length ? jobs.map(j => jobRow(j, kind, kind === 'history')) : h('p', { class: 'muted small', style: 'margin:0' }, 'Nothing here yet.')));
}

// ---------- qualifications: what a posting asks for against what you have ----------
function qualCard(j) {
  const q = j.qual;
  if (!q) return null;
  const mark = m => h('span', { class: 'tag ' + (m >= 1 ? 'stay' : m > 0 ? 'warn' : 'leave') }, m >= 1 ? 'met' : m > 0 ? 'partly met' : 'not met');
  const yrs = n => `${n} year${n === 1 ? '' : 's'}`;
  // partial: only the opening of the posting is saved, so "nothing found" is not "nothing asked".
  const unread = 'not in the part that was read';
  const none = q.partial ? unread : 'nothing stated';
  const row = (name, asked, yours, m) => h('tr', {}, h('td', { class: 'c' }, name), h('td', {}, asked), h('td', {}, yours),
    h('td', {}, q.partial && asked === unread ? h('span', { class: 'tag warn' }, 'not known yet') : mark(m)));
  return h('div', { class: 'card' },
    h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, 'Do you qualify?'),
      h('span', { class: 'tag ' + (!q.qualifies ? 'leave' : q.partial ? 'warn' : 'stay') },
        !q.qualifies ? 'Asks for more than you have' : q.partial ? 'Not known yet: only the opening was read' : 'You qualify'),
      h('span', { class: 'small muted' }, `match ${Math.round(q.score * 100)}%, the line is ${Math.round(q.line * 100)}%`)),
    q.partial && h('div', { class: 'help small', style: 'cursor:default' },
      'Adzuna supplied only the first lines of this posting, which stop before its requirements, so the education and experience it asks for could not be read. Press “Fetch the full posting” under Description below and this check runs again on the whole text.'),
    !q.partial && !q.found_requirements && h('p', { class: 'small muted', style: 'margin:8px 0 0' }, 'No requirements were found in this posting’s text, so nothing counts against you. Short descriptions (Adzuna’s especially) often leave them out; fetch the full posting to check again.'),
    h('table', { class: 'bd qual', style: 'margin-top:10px' },
      h('tr', {}, h('th', {}), h('th', {}, 'The posting requires'), h('th', {}, 'You have'), h('th', {})),
      row('Education', q.education.asked_label || none, q.education.yours_label, q.education.match),
      row('Experience', q.experience.asked == null ? none : (q.experience.asked === 0 ? 'none (new graduate role)' : `${q.experience.asked}+ years` + (q.experience.from_title ? ', going by the job title' : '')),
        yrs(q.experience.yours) + ' in this field', q.experience.match),
      row('Skills', q.skills.asked.length ? q.skills.asked.join(', ') : 'none recognized',
        q.skills.asked.length ? (q.skills.missing.length ? 'missing: ' + q.skills.missing.join(', ') : 'all of them') : '', q.skills.match)),
    q.skills.missing.length ? h('div', { class: 'help small', style: 'cursor:default' },
      'Have you used one of the missing skills in a class, lab or project? Add it to your master resume and it can appear on the resume for this job: ',
      q.skills.missing.map(s => [h('button', { class: 'btn sm', style: 'margin:2px 0', onclick: () => show('specs', { tab: 'resume', jobId: j.id,
        prefill: `I have used ${s}. Where and how: ` }) }, 'I have used ' + s), ' '])) : null,
    h('p', { class: 'small muted', style: 'margin:10px 0 0' }, 'Only requirements count; lines marked preferred, bonus or “a plus” are ignored. Education weighs most, then skills, then years. Change what you have in Edit specs, Qualifications.'));
}

async function qualEditor(box) {
  const q = await api('GET', '/api/qualifications');
  const c = q.computed, o = q.overrides;
  const level = h('select', { style: 'max-width:260px' },
    h('option', { value: '' }, `From my resume: ${q.levels[c.education_level]}`),
    q.levels.map((l, i) => i > 0 && h('option', { value: i, selected: o.education_level === i }, l)));
  const years = h('input', { type: 'number', min: 0, max: 60, step: 0.5, style: 'max-width:160px',
    value: o.years != null ? o.years : '', placeholder: `from my resume: ${c.years}` });
  const pct = w => Math.round(w / (q.weights.education + q.weights.skills + q.weights.experience) * 100) + '%';
  box.replaceChildren(
    h('p', { class: 'muted', style: 'margin-top:12px' }, 'These three values are read from your master resume and compared with what each posting requires. A posting that asks for more goes under “Jobs asking for more than you have” on the Today page.'),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, `Education (weighs ${pct(q.weights.education)})`),
      h('p', { class: 'small muted' }, c.education_source ? `Read from your resume: ${q.levels[c.education_level]}, from ${c.education_source}. A degree you are still working on counts as earned, so you are treated as a new graduate.` : 'No education entry was found on your resume.'),
      level),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, `Years of experience (weighs ${pct(q.weights.experience)})`),
      h('p', { class: 'small muted' }, `Only roles close to your preferred job titles count: ${c.years} of the ${c.years_all_roles} years on your resume. Postings asking for up to ${q.grace_years} year${q.grace_years === 1 ? '' : 's'} are treated as open to new graduates.`),
      c.roles.length ? h('ul', { class: 'small muted', style: 'margin:0 0 10px;padding-left:18px' }, c.roles.map(r => h('li', {}, `${r.title}: ${(r.months / 12).toFixed(1)} years, ${r.counts ? 'counted' : 'not counted (a different field)'}`))) : null,
      years),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, `Skills (weighs ${pct(q.weights.skills)})`),
      h('p', { class: 'small muted' }, 'Found anywhere on your master resume: the skills list, bullets, coursework and certifications. To add one, add it to your master resume. The list of skills the app looks for is in config/qualifications.yaml.'),
      h('div', { class: 'chips' }, q.skills.length ? q.skills.map(s => h('span', { class: 'chip' }, s)) : h('span', { class: 'small muted' }, 'None found.'))),
    h('button', { class: 'btn primary', onclick: async e => {
      const body = { education_level: level.value === '' ? null : +level.value, years: years.value === '' ? null : +years.value };
      const r = await busy(e.target, 'Saving…', () => api('PUT', '/api/qualifications', body));
      toast('Saved.'); await qualEditor(box); noteRecheck(r.recheck);
    } }, 'Save qualifications'));
}

// ---------- applying: the resume for a job (SPEC section 8) ----------
const MODE_LABEL = { tailored: 'Tailored for this job', reused: 'Reused from a similar job', master: 'Master resume, as is' };
const pdfLinks = (r, jobUrl, edit) => h('div', { class: 'row' },
  r.editable && edit && h('button', { class: 'btn primary', onclick: edit }, 'Edit this resume'),
  h('a', { class: 'btn' + (r.editable && edit ? '' : ' primary'), href: r.pdf_url, target: '_blank', rel: 'noopener' }, 'Open the resume PDF'),
  h('a', { class: 'btn', href: r.pdf_url + '?download=true' }, 'Download'),
  jobUrl ? h('a', { class: 'btn', href: jobUrl, target: '_blank', rel: 'noopener' }, 'Open the job posting')
    : h('span', { class: 'small muted' }, 'No posting link saved for this job.'));
const keptOriginal = r => r.kept_original.length ? h('details', { class: 'small', style: 'margin-top:8px' },
  h('summary', {}, `${r.kept_original.length} bullet${r.kept_original.length === 1 ? '' : 's'} kept the original wording (the rewrite added something not in your resume)`),
  r.kept_original.map(k => h('div', { class: 'kept' },
    h('div', {}, h('strong', {}, 'Kept: '), k.original),
    h('div', { class: 'muted' }, h('strong', {}, 'Rejected rewrite: '), k.rewrite),
    h('div', { class: 'muted' }, 'Why: it ', k.problems.join('; '), '.')))) : null;

// "Generate new resume" runs the tailoring once more for a job that already has
// a resume. replaces=true when the resume it would overwrite was made for this job.
const confirmGenerate = (r, replaces) => confirmBox('Generate a new resume for this job?',
  (replaces ? 'The app tailors a fresh resume from your master resume and puts it in place of this one. '
            : 'The app tailors a fresh resume from your master resume for this job. The one shown now stays in the library for the job it was made for. ') +
  (replaces && r.edited ? `The ${r.edited} line${r.edited === 1 ? '' : 's'} you reworded ${r.edited === 1 ? 'is' : 'are'} remembered and offered to the LLM as preferred wording.` : ''),
  'Generate');

// Progress while the resume is being made, then the file and the job link.
function applyCard(j, back) {
  const el = h('div', { class: 'card' });
  let timer = null;
  const again = body => async e => {
    await busy(e.target, 'Starting…', () => api('POST', `/api/jobs/${j.id}/apply`, body));
    begin();
  };
  const draw = d => {
    if (d.running) {
      el.replaceChildren(h('h2', {}, 'Your resume for this job'),
        h('p', {}, h('span', { class: 'spinner' }), d.message || 'Working…'),
        h('p', { class: 'small muted', style: 'margin:0' }, 'A local model can take a few minutes. You can keep using the app; the resume will be here and in the Resume library when it is done.'));
      return;
    }
    if (d.error) {
      el.replaceChildren(h('h2', {}, 'Your resume for this job'),
        h('div', { class: 'banner bad' }, h('strong', {}, 'The resume could not be made. '), d.error),
        h('button', { class: 'btn', onclick: again({ again: true }) }, 'Try again'));
      return;
    }
    if (!d.result) {
      el.replaceChildren(h('h2', {}, 'Your resume for this job'),
        h('p', { class: 'muted' }, 'No resume has been made for this job yet.'),
        h('button', { class: 'btn primary', onclick: again({}) }, 'Make the resume'));
      return;
    }
    const r = d.result.resume;
    el.replaceChildren(
      h('div', { class: 'row' }, h('h2', { style: 'margin:0' }, 'Your resume for this job'),
        h('span', { class: 'tag ' + (d.result.mode === 'tailored' ? 'stay' : 'warn') }, MODE_LABEL[d.result.mode] || d.result.mode),
        r.pages > 1 && h('span', { class: 'tag warn' }, `${r.pages} pages`)),
      h('p', { class: 'small muted', style: 'margin:8px 0 10px' }, d.result.note,
        d.result.mode === 'tailored' ? ` ${r.reworded} bullet${r.reworded === 1 ? '' : 's'} reworded toward the posting.` : ''),
      pdfLinks(r, d.result.job_url, () => viewEditor(r.id, () => viewJob(j.id, back))),
      r.editable && h('p', { class: 'small muted', style: 'margin:8px 0 0' },
        r.edited ? `${r.edited} line${r.edited === 1 ? ' is' : 's are'} in your own words. ` : '',
        'In the editor you can reword, reorder, hide and restore lines; your wording is remembered for the next resume.'),
      r.notes.length ? h('ul', { class: 'small muted', style: 'margin:10px 0 0;padding-left:18px' }, r.notes.map(n => h('li', {}, n))) : null,
      d.result.mode === 'tailored' ? keptOriginal(r) : null,
      h('iframe', { class: 'pdf', src: r.pdf_url + '#view=FitH', title: 'Resume preview' }),
      h('div', { class: 'row', style: 'margin-top:10px' },
        h('button', { class: 'btn sm', onclick: async e => {
          if (!await confirmGenerate(r, d.result.mode === 'tailored')) return;
          again({ tailor: true })(e);
        } }, 'Generate new resume'),
        h('span', { class: 'small muted' }, 'The app never sends anything: submit the PDF yourself through the posting.')));
  };
  const tick = async () => {
    if (!el.isConnected) { clearInterval(timer); timer = null; return; }
    const d = await api('GET', `/api/jobs/${j.id}/apply`).catch(() => null);
    if (!d) return;
    draw(d);
    if (!d.running) { clearInterval(timer); timer = null; }
  };
  const begin = () => { if (!timer) timer = setInterval(tick, 1500); tick(); };
  setTimeout(begin, 0);
  return el;
}

// ---------- the interactive resume editor (SPEC 8.2 steps 4 and 5) ----------
const PAGE_SIZES = { Letter: ['8.5in', '11in'], A4: ['210mm', '297mm'] };
const SECTION_NAMES = { experience: 'Experience', projects: 'Projects', skills: 'Skills', education: 'Education',
  activities: 'Leadership & Activities', certifications: 'Certifications' };
const KIND_NAMES = { bullet: 'Bullet', activity: 'Activity line', role: 'Role', project: 'Project', skill: 'Skill',
  course: 'Course', school: 'Education entry', cert: 'Certification' };
const clip = (t, n = 120) => (t.length > n ? t.slice(0, n - 1) + '…' : t);

// Every line of a resume with what it is, the list it sits in, and a label.
function resumeLines(c) {
  const out = [];
  const add = (kind, line, list, text, under, group) => out.push({ kind, line, list, text, under: under || '', group });
  for (const e of c.experience || []) {
    const label = [e.title, e.employer].filter(Boolean).join(', ');
    add('role', e, c.experience, label);
    for (const b of e.bullets || []) add('bullet', b, e.bullets, b.text, label, e);
  }
  for (const p of c.projects || []) {
    add('project', p, c.projects, p.name);
    for (const b of p.bullets || []) add('bullet', b, p.bullets, b.text, p.name, p);
  }
  for (const [cat, items] of Object.entries(c.skills || {})) for (const s of items) add('skill', s, items, s.text, cat + ' skills');
  for (const e of c.education || []) {
    add('school', e, c.education, e.school || [e.degree, e.field].filter(Boolean).join(', '));
    for (const k of e.coursework || []) add('course', k, e.coursework, k.text, 'coursework', e);
  }
  for (const a of c.activities || []) add('activity', a, c.activities, a.text);
  for (const x of c.certifications || []) add('cert', x, c.certifications, x.name);
  return out;
}

async function viewEditor(resumeId, back) {
  let st;
  try { st = await api('GET', `/api/resumes/${resumeId}/editor`); }
  catch (e) { toast(e.message); closeTab('editor:' + resumeId); return; }
  openTab('editor', resumeId, 'Resume: ' + (st.job_title || 'editor'), st.company || '');
  let sel = null;                 // { sid } for a line, { section } for a heading
  let alts = null;                // { source_id, alternatives, rejected } from "Suggest alternatives"
  let ver = 0, sent = 0, timer = null, chain = Promise.resolve();
  let doc = null, warnSlot = null;

  const find = sid => resumeLines(st.content).find(x => x.line.source_id === sid);
  const cur = () => (sel && sel.sid != null ? find(sel.sid) : null);
  const isText = x => x.kind === 'bullet' || x.kind === 'activity';
  const original = x => (x.line.original != null ? x.line.original : x.line.text);

  // ----- saving: every change goes to the server, which answers with the redrawn page -----
  const status = h('span', { class: 'small muted' }, 'All changes saved');
  const meta = h('span', { class: 'row' });
  const touch = () => { ver++; status.textContent = 'Unsaved changes'; clearTimeout(timer); timer = setTimeout(saveNow, 1200); };
  function saveNow() {
    clearTimeout(timer);
    chain = chain.then(async () => {
      if (sent === ver) return;
      const v = ver;
      status.textContent = 'Saving…';
      try {
        const r = await api('PUT', `/api/resumes/${resumeId}/content`, { content: st.content });
        sent = v;
        if (v === ver) await adopt(r);
      } catch (e) { status.textContent = 'Not saved yet'; toast(e.message); }
    });
    return chain;
  }
  const change = () => { touch(); return saveNow(); };
  async function adopt(r) {
    st = r;
    status.textContent = 'All changes saved';
    drawMeta(); drawPreview();
    const typing = document.activeElement && document.activeElement.classList.contains('ed-text');
    if (typing) drawWarn(); else drawPanel();
    for (const o of r.offers || []) {
      if (!root.isConnected) break;
      const yes = await modal('Update your master resume?', h('div', {},
        h('p', {}, 'You have now given this line the same wording on two resumes:'),
        h('p', { class: 'ed-quote' }, o.wording),
        h('p', {}, 'Your master resume still says:'),
        h('p', { class: 'ed-quote muted' }, o.master),
        h('p', { class: 'small muted' }, 'Updating it makes this the starting wording for every future resume.')),
        [{ label: 'Not now', value: false }, { label: 'Update master resume', value: true, cls: 'primary' }]);
      try {
        st = await api('POST', `/api/resumes/${resumeId}/master-offer`, { source_id: o.source_id, wording: o.wording, accept: yes });
        if (yes) toast('Master resume updated. ' + recheckText(st.recheck));
        drawPanel();
      } catch (e) { toast(e.message); }
    }
  }

  // ----- the page -----
  const frame = h('iframe', { title: 'Resume, click a line to edit it' });
  const [pw, ph] = PAGE_SIZES[st.page.size] || PAGE_SIZES.Letter;
  const mark = () => {
    if (!doc) return;
    doc.querySelectorAll('.jha-sel').forEach(el => el.classList.remove('jha-sel'));
    const el = sel && doc.querySelector(sel.sid != null ? `[data-source-id="${sel.sid}"]` : `h2[data-section="${sel.section}"]`);
    if (el) el.classList.add('jha-sel');
  };
  // A window too narrow for the page shows it smaller rather than cut off.
  const fitFrame = () => {
    if (!doc || !frame.isConnected) return;
    const sheet = doc.body.offsetWidth + 28, room = frame.parentElement.clientWidth;
    const zoom = Math.min(1, room / sheet);
    doc.documentElement.style.zoom = zoom;
    frame.style.height = Math.ceil((doc.body.offsetHeight + 28) * zoom) + 'px';
  };
  window.addEventListener('resize', function onResize() {
    if (!frame.isConnected) return window.removeEventListener('resize', onResize);
    fitFrame();
  });
  function drawPreview() {
    if (!doc) return;
    doc.body.innerHTML = new DOMParser().parseFromString(st.html, 'text/html').body.innerHTML;
    mark(); fitFrame();
  }
  frame.addEventListener('load', () => {
    doc = frame.contentDocument;
    doc.head.append(Object.assign(doc.createElement('style'), { textContent: `
      html { background: #e9e7df; }
      body { width: ${pw}; min-height: ${ph}; margin: 14px auto; padding: ${st.page.margin}; background: #fff;
             box-shadow: 0 1px 6px rgba(0,0,0,.2); }
      [data-source-id], h2[data-section] { cursor: pointer; border-radius: 3px; outline: 1px dashed transparent; outline-offset: 1px; }
      li[data-source-id]:hover, span[data-source-id]:hover, p[data-source-id]:hover, h2[data-section]:hover,
      .role:hover:not(:has([data-source-id]:hover)) { outline-color: #7fa2f5; background: #f2f6ff; }
      .jha-sel { outline: 2px solid #2f5fd0 !important; background: #eaf0fd !important; }` }));
    doc.addEventListener('click', e => {
      const el = e.target.closest && e.target.closest('[data-source-id], h2[data-section]');
      select(!el ? null : el.dataset.sourceId ? { sid: +el.dataset.sourceId } : { section: el.dataset.section });
    });
    mark(); fitFrame();
  });
  frame.srcdoc = st.html;

  function select(s) {
    if (sent !== ver) saveNow();
    sel = s; alts = null;
    drawPanel(); mark();
    const ta = panel.querySelector('.ed-text');
    if (ta) ta.focus({ preventScroll: true });
  }

  // ----- moving, hiding, rewording -----
  const stepTo = (list, line, dir) => { let k = list.indexOf(line) + dir; while (list[k] && list[k].hidden) k += dir; return list[k] ? k : -1; };
  const move = (list, line, dir) => { const k = stepTo(list, line, dir); if (k < 0) return; list.splice(list.indexOf(line), 1); list.splice(k, 0, line); change(); };
  const shownSections = () => (st.content.section_order || []).filter(s => doc && doc.querySelector(`h2[data-section="${s}"]`));
  const moveSection = (sec, dir) => {
    const order = st.content.section_order, shown = shownSections(), other = shown[shown.indexOf(sec) + dir];
    if (!other) return;
    order.splice(order.indexOf(sec), 1); order.splice(order.indexOf(other) + (dir > 0 ? 1 : 0), 0, sec);
    change();
  };
  const setHidden = (x, hidden) => {
    x.line.hidden = hidden;
    if (!hidden && x.group) x.group.hidden = false;      // a restored bullet brings its role back
    if (hidden && sel && sel.sid === x.line.source_id) sel = null;
    change(); drawPanel();
  };
  const setText = text => { const x = cur(); if (!x) return; x.line.text = text; alts = null; change(); drawPanel(); };

  function drawMeta() {
    const max = st.page.max_pages || 1;
    meta.replaceChildren(
      st.pages ? h('span', { class: 'tag ' + (st.pages <= max ? 'stay' : 'warn') },
        st.pages <= max ? `Fits on ${st.pages} page${st.pages === 1 ? '' : 's'}` : `${st.pages} pages: hide a few lines to get back to ${max}`) : null,
      st.edited ? h('span', { class: 'tag' }, `${st.edited} line${st.edited === 1 ? '' : 's'} in your own words`) : null,
      status);
  }
  function drawWarn() {
    const x = cur();
    if (!warnSlot || !x) return;
    const flags = x.line.user_flags || [];
    warnSlot.replaceChildren(flags.length ? h('div', { class: 'banner warn small', style: 'margin:8px 0 0' },
      'This wording ', flags.join('; '), ', which the line in your master resume does not say. Keep it only if it is true.') : null);
  }

  const panel = h('div', { class: 'card ed-panel' });
  const done = () => h('button', { class: 'btn sm right', onclick: () => select(null) }, 'Done');
  const moveRow = (x, back, fwd) => [
    h('button', { class: 'btn sm', disabled: stepTo(x.list, x.line, -1) < 0, onclick: () => { move(x.list, x.line, -1); drawPanel(); } }, back),
    h('button', { class: 'btn sm', disabled: stepTo(x.list, x.line, 1) < 0, onclick: () => { move(x.list, x.line, 1); drawPanel(); } }, fwd)];

  function drawPanel() {
    warnSlot = null;
    if (sel && sel.section) {
      const shown = shownSections(), i = shown.indexOf(sel.section);
      panel.replaceChildren(h('div', { class: 'small muted' }, 'Section'), h('h2', {}, SECTION_NAMES[sel.section]),
        h('p', { class: 'small muted' }, 'Move the whole section up or down the page.'),
        h('div', { class: 'row' },
          h('button', { class: 'btn sm', disabled: i <= 0, onclick: () => { moveSection(sel.section, -1); } }, '↑ Move up'),
          h('button', { class: 'btn sm', disabled: i < 0 || i >= shown.length - 1, onclick: () => { moveSection(sel.section, 1); } }, '↓ Move down'),
          done()));
      return;
    }
    const x = cur();
    if (!x) return drawOverview();
    const inline = x.kind === 'skill' || x.kind === 'course';
    const tools = h('div', { class: 'row', style: 'margin-top:12px' },
      moveRow(x, inline ? '← Earlier' : '↑ Move up', inline ? 'Later →' : '↓ Move down'),
      h('button', { class: 'btn sm discard', onclick: () => setHidden(x, true) },
        x.kind === 'role' || x.kind === 'project' || x.kind === 'school' ? 'Hide all of it' : 'Hide'),
      done());
    const head = [h('div', { class: 'small muted' }, KIND_NAMES[x.kind] + (x.under ? ' · ' + x.under : '')),
      x.line.remembered && x.line.text === x.line.llm_text && h('div', { class: 'tags' }, h('span', { class: 'tag stay' }, 'wording you chose on an earlier resume'))];
    if (!isText(x)) {
      panel.replaceChildren(head, h('h2', { style: 'margin-top:4px' }, x.text),
        h('p', { class: 'small muted' }, x.kind === 'role' || x.kind === 'project'
          ? 'Titles, employers and dates come straight from your master resume and are changed there (Edit specs). Click one of its bullets to reword it.'
          : 'This comes straight from your master resume. You can move it or hide it here.'), tools);
      return;
    }
    const orig = original(x), sid = x.line.source_id;
    const ta = h('textarea', { class: 'ed-text', 'aria-label': 'Wording of this line', value: x.line.text.replace(/\s+/g, ' '),
      oninput: e => {
        const now = cur(); if (!now) return;
        now.line.text = e.target.value;
        const li = doc && doc.querySelector(`[data-source-id="${sid}"]`);
        if (li) { li.textContent = e.target.value; fitFrame(); }   // the page follows as you type
        touch();
      } });
    const option = (label, text, extra) => h('div', { class: 'ed-opt' },
      h('div', { class: 'small muted' }, label), h('div', { class: 'small' }, text, extra),
      h('button', { class: 'btn sm', onclick: () => setText(text) }, 'Use this'));
    const past = st.memory[sid] || [];
    const rejected = x.line.llm_text && (x.line.flags || []).length;
    warnSlot = h('div', {});
    panel.replaceChildren(head, ta, warnSlot,
      option('Original, from your master resume', orig),
      x.line.llm_text && !rejected && x.line.llm_text !== orig ? option('The app’s wording for this job', x.line.llm_text) : null,
      rejected ? h('div', { class: 'ed-opt' }, h('div', { class: 'small muted' }, 'A rewrite the app threw away because it ', x.line.flags.join('; ')),
        h('div', { class: 'small muted' }, h('s', {}, x.line.llm_text))) : null,
      past.map(m => option(`You wrote this ${m.job_title ? 'for ' + m.job_title : 'on an earlier resume'}, ${shortDate(m.created)}`, m.text)),
      h('div', { class: 'ed-opt' },
        h('button', { class: 'btn sm', onclick: async e => {
          await saveNow();
          try { alts = await busy(e.target, 'Asking the LLM. A local model can take a minute…', () => api('POST', `/api/resumes/${resumeId}/alternatives`, { source_id: sid })); }
          catch (err) { return; }
          if (sel && sel.sid === sid) drawPanel();
        } }, alts && alts.source_id === sid ? 'Suggest more alternatives' : 'Suggest alternatives'),
        alts && alts.source_id === sid && [
          alts.alternatives.map(a => h('div', { class: 'ed-alt' }, h('div', { class: 'small grow' }, a),
            h('button', { class: 'btn sm', onclick: () => setText(a) }, 'Use this'))),
          !alts.alternatives.length && h('p', { class: 'small muted', style: 'margin:8px 0 0' }, 'The LLM had nothing new that stays true to this line.'),
          alts.rejected ? h('p', { class: 'small muted', style: 'margin:6px 0 0' }, `${alts.rejected} suggestion${alts.rejected === 1 ? ' was' : 's were'} thrown away for adding something your master resume does not say.`) : null]),
      tools);
    drawWarn();
  }

  function drawOverview() {
    const hidden = resumeLines(st.content).filter(x => x.line.hidden);
    const notes = st.notes || [];
    panel.replaceChildren(h('h2', {}, 'Edit this resume'),
      h('p', { class: 'small' }, 'Click any line on the page to reword it, move it or hide it. Click a section heading to move the whole section.'),
      h('p', { class: 'small muted' }, 'Changes are saved as you make them and the PDF is redrawn. Your rewordings are remembered and offered to the LLM as preferred wording on the next resume.'),
      notes.length ? h('ul', { class: 'small muted', style: 'margin:0 0 10px;padding-left:18px' }, notes.map(n => h('li', {}, n))) : null,
      h('details', { open: hidden.length > 0 && hidden.length <= 12 },
        h('summary', {}, h('strong', {}, `Hidden lines (${hidden.length})`)),
        hidden.length ? hidden.map(x => h('div', { class: 'ed-alt' },
          h('div', { class: 'small grow' }, h('span', { class: 'muted' }, KIND_NAMES[x.kind] + (x.under ? ' · ' + x.under : '') + ': '), clip(x.text || '')),
          h('button', { class: 'btn sm', onclick: () => setHidden(x, false) }, 'Restore')))
          : h('p', { class: 'small muted', style: 'margin:8px 0 0' }, 'Nothing is hidden.')));
  }

  const job = st.content.job || {};
  const root = page(
    h('button', { class: 'btn ghost', onclick: async () => { await saveNow(); back(); } }, '← Back'),
    h('h1', { style: 'margin-top:6px' }, 'Resume for ', st.job_title || job.title || 'this job'),
    h('div', { class: 'muted' }, st.company || job.company || ''),
    h('div', { class: 'row', style: 'margin-top:10px' },
      h('a', { class: 'btn primary', href: st.pdf_url, target: '_blank', rel: 'noopener', onclick: async e => {
        if (sent === ver) return;                       // make sure the PDF has the last change
        e.preventDefault(); await saveNow(); window.open(st.pdf_url, '_blank', 'noopener');
      } }, 'Open the resume PDF'),
      h('a', { class: 'btn', href: st.pdf_url + '?download=true' }, 'Download'),
      st.job_url && h('a', { class: 'btn', href: st.job_url, target: '_blank', rel: 'noopener' }, 'Open the job posting'),
      meta),
    st.used_by ? h('p', { class: 'small muted', style: 'margin:8px 0 0' }, `This resume is also used for ${st.used_by} other job${st.used_by === 1 ? '' : 's'}; edits show up there too.`) : null,
    h('div', { class: 'ed' }, h('div', { class: 'ed-preview' }, frame), panel));
  root.classList.add('wide');
  drawMeta(); drawPanel();
}

async function viewLibrary() {
  const list = await api('GET', '/api/resumes');
  const when = iso => new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  page(h('h1', {}, 'Jobs'), jobsTabs('library'),
    h('p', { class: 'muted' }, 'Every resume the app has made, newest first. The files are in the data/resumes folder.'),
    h('div', { class: 'card' }, list.length ? list.map(r => h('div', { class: 'job', style: 'cursor:default' },
      h('div', { class: 'grow' },
        h('div', { class: 'ti' }, r.kind === 'master' ? 'Master resume, as is' : (r.job_title || '(job removed)')),
        h('div', { class: 'small muted' }, [r.kind === 'master' ? 'used for weak matches when nothing tailored is saved' : (r.company || 'company unknown'),
          when(r.created), r.pages ? `${r.pages} page${r.pages === 1 ? '' : 's'}` : null,
          r.used_by ? `${r.kind === 'master' ? 'used' : 'also reused'} for ${r.used_by} ${r.kind === 'master' ? '' : 'other '}job${r.used_by === 1 ? '' : 's'}` : null].filter(Boolean).join(' · ')),
        keptOriginal(r)),
      h('div', { class: 'row', style: 'flex-wrap:nowrap' },
        r.editable && h('button', { class: 'btn sm', onclick: () => viewEditor(r.id, () => show('library')) }, 'Edit'),
        h('a', { class: 'btn sm', href: r.pdf_url, target: '_blank', rel: 'noopener' }, 'Open PDF'),
        r.job_url && h('a', { class: 'btn sm', href: r.job_url, target: '_blank', rel: 'noopener' }, 'Job posting'),
        r.job_id && h('button', { class: 'btn sm', onclick: () => viewJob(r.job_id, 'library') }, 'Job details'),
        r.job_id && r.kind === 'tailored' && h('button', { class: 'btn sm', onclick: async e => {
          if (!await confirmGenerate(r, true)) return;
          await busy(e.target, 'Starting…', () => api('POST', `/api/jobs/${r.job_id}/apply`, { tailor: true }));
          viewJob(r.job_id, 'library');      // its page shows the progress, then the new resume
        } }, 'Generate new resume'))))
      : h('p', { class: 'muted', style: 'margin:0' }, 'Nothing here yet. Press Apply on a job and its resume is saved here.')));
}

function viewSpecs(arg = 'prefs') {
  const tab = typeof arg === 'string' ? arg : arg.tab, prefill = typeof arg === 'string' ? '' : arg.prefill;
  if (typeof arg !== 'string' && arg.jobId) S.returnJob = arg.jobId;
  const body = h('div', {});
  const tabs = [['prefs', 'Preferences'], ['examples', 'Example job descriptions'], ['resume', 'Master resume'], ['exresumes', 'Example resumes'], ['qual', 'Qualifications'], ['labor', 'Labor industry'], ['settings', 'Settings']];
  S.view = tab === 'settings' ? 'settings' : 'specs'; setNav();
  page(h('h1', {}, 'Specs'),
    h('p', { class: 'muted' }, 'Every change you save here rescores each stored job that is not discarded and checks again what it asks for that your specs do not have, so the Today page is always up to date.'),
    h('div', { id: 'recheck-slot' }),
    h('div', { class: 'row' }, h('button', { class: 'btn', onclick: async () => { await api('POST', '/api/discover', { what: 'jobs' }); show('jobs'); } }, 'Search again now'),
      h('span', { class: 'small muted' }, 'Runs the online search with your current specs, without restarting.')),
    h('div', { class: 'tabs' }, tabs.map(([k, t]) => h('button', { class: k === tab ? 'active' : '', onclick: () => viewSpecs(k) }, t))), body);
  if (tab === 'prefs') prefsEditor(body);
  else if (tab === 'examples') examplesEditor(body);
  else if (tab === 'exresumes') exampleResumesEditor(body);
  else if (tab === 'qual') qualEditor(body);
  else if (tab === 'labor') laborEditor(body);
  else if (tab === 'settings') settingsEditor(body);
  else resumeEditor(body, { prefill });
}

// Settings live under Specs: the LLM provider, and the keys for online sources.
function settingsEditor(box) {
  const llmBox = h('div', {}), keyBox = h('div', {});
  box.replaceChildren(
    h('h2', { style: 'margin-top:6px' }, 'LLM provider'),
    h('p', { class: 'muted' }, 'Switching never affects your saved data.'), llmBox,
    h('h2', { style: 'margin-top:26px' }, 'Search and job-source keys'), keyBox);
  llmChooser(llmBox, async () => { await refreshState(); show('specs', 'settings'); });
  keysEditor(keyBox, () => show('specs', 'settings'), false);
}

// ---------- "I got the job!" (SPEC 5.2) ----------
async function gotTheJob() {
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const end = Date.now() + 3200;
  if (window.confetti && !reduce) (function burst() {
    confetti({ particleCount: 70, spread: 100, startVelocity: 50, origin: { x: Math.random(), y: Math.random() * 0.5 } });
    confetti({ particleCount: 8, angle: 60, spread: 70, origin: { x: 0, y: 0.8 } });
    confetti({ particleCount: 8, angle: 120, spread: 70, origin: { x: 1, y: 0.8 } });
    if (Date.now() < end) setTimeout(burst, 260);
  })();
  const pick = h('div', {});
  const ov = h('div', { class: 'congrats' }, h('h1', {}, 'Congratulations!'), pick);
  document.body.append(ov);
  const close = () => { ov.remove(); if (window.confetti) confetti.reset(); };
  await new Promise(r => setTimeout(r, reduce ? 300 : 3000));
  const applied = S.state && S.state.setup_complete ? await api('GET', '/api/jobs?view=applied').catch(() => []) : [];
  pick.replaceChildren(
    applied.length ? h('p', {}, 'Which opening was it? (optional)') : null,
    h('div', { class: 'stack', style: 'max-width:520px' }, applied.map(j => h('button', { class: 'btn', style: 'display:block;width:100%', onclick: async () => {
      await api('POST', `/api/jobs/${j.id}/status`, { status: 'hired' }); close(); toast(`Recorded: hired at ${j.company || 'that company'}.`);
      if (S.state.setup_complete) show(S.view);
    } }, `${j.title} — ${j.company}`))),
    h('button', { class: 'btn ghost', style: 'margin-top:14px', onclick: close }, applied.length ? 'Skip' : 'Close'));
}

// ---------- quit ----------
async function quit() {
  await syncUndecided();
  const n = S.undecided || 0;
  let discard = false;
  if (n > 0) {
    // SPEC 7.1: warn before discarding openings that never got a choice.
    const answer = await modal('Before you go',
      h('p', {}, `${n} opening${n === 1 ? ' has' : 's have'} no choice and will be discarded.`),
      [{ label: 'Exit anyway', value: 'exit' }, { label: 'Review', value: 'review', cls: 'primary' }]);
    if (answer !== 'exit') { show('jobs'); return; }
    discard = true;
  } else if (!await confirmBox('Quit Job Hunt Assistant?', 'This stops the app. Your data stays saved on this machine.', 'Quit')) return;
  S.quitting = true;
  await api('POST', '/api/quit', { discard }).catch(() => {});
  document.getElementById('side').remove();
  main.style.marginRight = 0;
  page(h('h1', {}, 'The app has shut down.'), h('p', { class: 'muted' }, 'You can close this tab. Run ./run.sh to start it again.'));
}

boot();
