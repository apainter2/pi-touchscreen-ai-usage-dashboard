'use strict';

const POLL_MS = 15000;
const TIMEOUT_MS = 10000;
const MIN_BRIGHTNESS = 10; // Percent. Keeps the page readable enough to change it back.
const DASH = '—';
const PROVIDERS = { codex: 'Codex', claude: 'Claude Code', litellm: 'LiteLLM' };
const CATEGORIES = [
  ['input', 'Input'], ['cached_input', 'Cached input'], ['cache_write', 'Cache write'],
  ['output', 'Output'], ['reasoning_output', 'Reasoning (part of output)'],
];
const PANEL_STATES = {
  normal: 'Normal brightness', dimmed: 'Dimmed', off: 'Off', waking: 'Waking',
  fault: 'Touch input fault: the panel stays lit',
};

const SYMBOLS = { USD: '$', GBP: '£' };

const $ = (id) => document.getElementById(id);

const dayFormat = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', day: '2-digit', month: '2-digit', year: 'numeric' });
const timeFormat = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const minuteFormat = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const weekdayFormat = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', weekday: 'short' });
const compact = new Intl.NumberFormat('en-US', { notation: 'compact', maximumSignificantDigits: 3 });
const grouped = new Intl.NumberFormat('en-US');

let selected = 24;
const cache = {};           // window hours -> last response
let latest = null;          // newest response of either window
let serverAt = 0;           // latest.now_ms
let receivedAt = 0;         // performance.now() when it arrived
let disconnected = false;
let loading = false;
let again = false;
let timer = 0;
let display = null;         // last /api/display response
let draft = null;           // unsaved display settings
const countdowns = new Map();
const refetched = new Set();

function serverNow() {
  return latest ? serverAt + (performance.now() - receivedAt) : Date.now();
}

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function age(ms) {
  const minutes = Math.max(0, Math.floor(ms / 60000));
  if (minutes < 1) return 'under 1m';
  if (minutes < 60) return minutes + 'm';
  if (minutes < 1440) return Math.floor(minutes / 60) + 'h';
  return Math.floor(minutes / 1440) + 'd';
}

function remaining(ms) {
  const total = Math.ceil(ms / 60000);
  const days = Math.floor(total / 1440);
  const hours = Math.floor(total / 60) % 24;
  return 'in ' + (days ? days + 'd ' : '') + (days || hours ? hours + 'h ' : '') + (total % 60) + 'm';
}

function stamp(ms) {
  return ms === null || ms === undefined ? 'never' : dayFormat.format(ms) + ' ' + minuteFormat.format(ms);
}

function money(value, partial, places = 2) {
  if (value === null || value === undefined) return DASH;
  const { code, rate } = latest?.currency ?? { code: 'USD', rate: 1 };
  return (partial ? '≥ ' : '') + SYMBOLS[code] + (Number(value) * Number(rate)).toFixed(places);
}

function count(value, formatter = compact) {
  return value === null || value === undefined ? DASH : formatter.format(value);
}

function modelName(item) {
  return item.model || 'Unknown model';
}

function byTokens(models) {
  return [...models].sort((a, b) => (b.total_tokens ?? -1) - (a.total_tokens ?? -1));
}

/* Data for one model panel, in a shape shared by the three providers. */
function panelData(provider) {
  const data = cache[selected];
  if (!data) return null;
  if (provider === 'litellm') {
    const gateway = data.litellm;
    const partial = gateway.partial || gateway.coverage === 'partial';
    return {
      coverage: gateway.coverage,
      partial,
      total: gateway.spend_usd,
      models: byTokens(gateway.models).map((item) => ({ ...item, cost: item.spend_usd, partial })),
    };
  }
  const usage = data.providers[provider]?.usage;
  if (!usage) return null;
  const incomplete = usage.coverage === 'partial';
  return {
    coverage: usage.coverage,
    partial: usage.cost_partial || incomplete,
    total: usage.estimated_cost_usd,
    models: byTokens(usage.models).map((item) => ({
      ...item, cost: item.estimated_cost_usd, partial: item.cost_partial || incomplete,
    })),
  };
}

function renderPanel(provider) {
  const panel = $('models-' + provider);
  const data = panelData(provider);
  const prefix = provider === 'litellm' ? 'Recorded ' : 'API est. ';
  const total = prefix + money(data?.total, data?.partial);
  setText(panel.querySelector('.total'), total);
  const models = data?.models ?? [];
  const more = panel.querySelector('.more');
  more.hidden = models.length <= 2;
  setText(more, '+' + (models.length - 2) + ' more');
  let empty = 'No data';
  if (data) empty = data.coverage === 'none' ? 'No observations' : 'No usage recorded';
  const spoken = [];
  panel.querySelectorAll('.model').forEach((row, index) => {
    const item = models[index];
    const label = item ? modelName(item) : (index === 0 ? empty : '');
    setText(row.querySelector('.label'), label);
    setText(row.querySelector('b'), item ? count(item.total_tokens) : '');
    setText(row.querySelector('em'), item ? money(item.cost, item.partial) : '');
    if (item) spoken.push(label + ' ' + count(item.total_tokens) + ' tokens');
  });
  panel.setAttribute('aria-label', [PROVIDERS[provider] + ' details', total, ...spoken].join(', '));
}

function renderCard(provider) {
  const card = $('card-' + provider);
  const data = latest?.providers[provider];
  const plan = data?.plan ? data.plan.charAt(0).toUpperCase() + data.plan.slice(1) : '';
  const fallback = provider === 'codex' ? 'ChatGPT' : 'Claude Pro';
  const prefix = provider === 'codex' ? 'ChatGPT ' : 'Claude ';
  setText(card.querySelector('.plan'), plan ? prefix + plan : fallback);

  card.querySelectorAll('.meter').forEach((meter) => {
    const item = data?.[meter.dataset.allowance] ?? null;
    const used = item?.percent_used ?? null;
    setText(meter.querySelector('.percent'), used === null ? DASH : Math.round(used) + '%');
    meter.querySelector('.fill').style.width = used === null ? '0' : Math.max(0, Math.min(100, used)) + '%';
    const marker = meter.querySelector('.elapsed');
    const elapsed = used === null || item.awaiting_update ? null : item.marker_percent;
    marker.hidden = elapsed === null;
    if (elapsed !== null) {
      marker.style.left = elapsed + '%';
      marker.setAttribute('aria-label', Math.round(elapsed) + '% of period elapsed');
    }
    const reset = item?.resets_at_ms ?? null;
    setText(meter.querySelector('.resets'), reset === null ? 'Resets ' + DASH : 'Resets ' + weekdayFormat.format(reset) + ' ' + minuteFormat.format(reset));
    countdowns.set(meter.querySelector('.countdown'), { reset, awaiting: Boolean(item?.awaiting_update) });
  });

  card.querySelectorAll('[data-balance]').forEach((cell) => {
    const balance = data?.[cell.dataset.balance] ?? null;
    setText(cell.querySelector('b'), balance ? balance.value : DASH);
    cell.querySelector('.tag').hidden = !balance?.manual;
  });
}

function renderGatewayCard() {
  const gateway = cache[selected]?.litellm;
  const partial = Boolean(gateway) && (gateway.partial || gateway.coverage === 'partial');
  setText($('range'), selected === 24 ? 'Last 24 hours' : 'Last 5 days');
  setText($('sum'), money(gateway?.spend_usd, partial));
  const converted = Boolean(latest) && latest.currency.code !== 'USD' && gateway?.spend_usd != null;
  setText($('sum-usd'), converted ? '$' + Number(gateway.spend_usd).toFixed(2) : latest?.currency.code ?? 'USD');
  setText($('tokens'), count(gateway?.total_tokens, grouped));
  setText($('requests'), count(gateway?.requests, grouped));
  setText($('average'), money(gateway?.average_cost_usd, false, 4));
  const series = (gateway?.series ?? []).map(Number);
  const top = Math.max(0, ...series) || 1;
  const points = series.map((value, index) => (index * 110 / (series.length - 1)).toFixed(1) + ',' + (44 - 40 * value / top).toFixed(1)).join(' ');
  $('spark-line').setAttribute('points', points);
  $('spark-area').setAttribute('points', points ? '0,46 ' + points + ' 110,46' : '');
}

function gatewayWording(gateway) {
  if (!gateway) return ['LiteLLM: checking', ''];
  const readiness = {
    disabled: 'LiteLLM not set up', checking: 'LiteLLM: checking', offline: 'LiteLLM offline',
    invalid_address: 'LiteLLM address invalid', unsupported: 'LiteLLM health check unsupported',
  };
  if (gateway.readiness !== 'online') return [readiness[gateway.readiness] ?? 'LiteLLM unavailable', 'warn'];
  const spend = {
    online: 'LiteLLM online', checking: 'LiteLLM: reading spend', key_missing: 'LiteLLM: key missing',
    key_rejected: 'LiteLLM: key rejected', unsupported: 'LiteLLM: spend logs unsupported',
    incomplete: 'LiteLLM: spend incomplete', offline: 'LiteLLM: spend unreachable',
    invalid_address: 'LiteLLM: spend address invalid',
  };
  return [spend[gateway.spend_state] ?? 'LiteLLM: spend unavailable', gateway.spend_state === 'online' ? 'ok' : 'warn'];
}

function render() {
  const visible = Boolean(latest?.litellm.visible);
  $('dash').classList.toggle('two', !visible);
  $('card-litellm').hidden = !visible;
  $('models-litellm').hidden = !visible;
  $('scope-gateway').hidden = !visible;
  const currency = latest?.currency;
  setText($('currency'), currency?.rate_date ? currency.code + ' at ' + Number(currency.rate).toFixed(2) : 'USD');
  renderCard('codex');
  renderCard('claude');
  renderGatewayCard();
  Object.keys(PROVIDERS).forEach(renderPanel);
  const [wording, tone] = gatewayWording(latest?.litellm);
  setText($('gateway-state'), wording);
  $('dot').className = 'dot ' + (latest?.litellm.readiness === 'disabled' ? '' : tone);
  renderRefresh(visible);
  const success = latest?.last_success_ms ?? null;
  setText($('updated'), 'Updated ' + (success === null ? DASH : minuteFormat.format(success)));
  $('updated').title = 'Last successful update: ' + stamp(success);
  setText($('device'), latest?.device_label ?? DASH);
  tick();
}

function every(seconds) {
  return seconds % 60 ? seconds + 's' : seconds / 60 + 'm';
}

/* How often each kind of figure is updated. */
function renderRefresh(gatewayVisible) {
  const times = latest?.refresh_seconds ?? {};
  const parts = [['Limits', times.limits], ['Tokens', times.usage], ['LiteLLM', gatewayVisible && times.litellm]]
    .filter(([, seconds]) => seconds).map(([name, seconds]) => name + ' ' + every(seconds));
  $('refresh').hidden = !parts.length;
  setText($('refresh-times'), parts.join(' · '));
}

/* Runs every second and only changes text. */
function tick() {
  const now = serverNow();
  setText($('day'), dayFormat.format(now));
  setText($('clock'), timeFormat.format(now));

  countdowns.forEach(({ reset, awaiting }, node) => {
    const passed = reset !== null && now >= reset;
    let text = DASH;
    if (awaiting || passed) text = 'Awaiting update';
    else if (reset !== null) text = remaining(reset - now);
    setText(node, text);
    if (passed && !awaiting && !refetched.has(reset)) {
      refetched.add(reset);
      setTimeout(load, 2000);
    }
  });

  for (const provider of ['codex', 'claude']) {
    const data = latest?.providers[provider];
    const chip = $('card-' + provider).querySelector('.chip');
    const stale = [data?.five_hour, data?.weekly].filter((item) => item?.stale);
    chip.hidden = !data || (stale.length === 0 && data.last_observed_ms !== null);
    if (!chip.hidden) {
      setText(chip, stale.length ? age(now - Math.min(...stale.map((item) => item.observed_at_ms))) + ' old' : 'No data');
    }
  }

  const freshness = $('freshness');
  let text = 'Connecting';
  let warn = false;
  if (disconnected) {
    text = 'Disconnected' + (latest ? ' · data ' + age(performance.now() - receivedAt) + ' old' : '');
    warn = true;
  } else if (latest) {
    warn = latest.stale;
    if (!latest.stale) text = 'Up to date';
    else text = latest.last_success_ms === null ? 'No data yet' : 'Stale · ' + age(now - latest.last_success_ms) + ' old';
  }
  setText(freshness, text);
  freshness.classList.toggle('warn', warn);
}

async function request(path, options = {}) {
  const controller = new AbortController();
  const limit = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const response = await fetch(path, { cache: 'no-store', ...options, signal: controller.signal });
    if (!response.ok) throw new Error('request failed');
    return await response.json();
  } finally {
    clearTimeout(limit);
  }
}

function post(path, body) {
  return request(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

/* One dashboard request at a time. A call during a request runs one more after it. */
async function load() {
  if (loading) {
    again = true;
    return;
  }
  loading = true;
  clearTimeout(timer);
  const hours = selected;
  try {
    const data = await request('/api/dashboard?window=' + hours);
    cache[hours] = data;
    latest = data;
    serverAt = data.now_ms;
    receivedAt = performance.now();
    disconnected = false;
  } catch {
    disconnected = true;
  }
  loading = false;
  render();
  if (!display) loadDisplay();
  if (again) {
    again = false;
    load();
  } else {
    timer = setTimeout(load, POLL_MS);
  }
}

function choose(hours) {
  if (selected === hours) return;
  selected = hours;
  $('hours').setAttribute('aria-pressed', String(hours === 24));
  $('days').setAttribute('aria-pressed', String(hours === 120));
  render();
  load();
}

function add(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
}

function openDetail(title, fill) {
  const body = $('detail-body');
  setText($('detail-title'), title);
  body.replaceChildren();
  fill(body);
  $('detail').showModal();
  body.scrollTop = 0;
}

function openModels(provider) {
  const data = panelData(provider);
  const span = selected === 24 ? 'last 24 hours' : 'last 5 days';
  openDetail(PROVIDERS[provider] + ' · ' + span, (body) => {
    if (!data || data.coverage === 'none') {
      add(body, 'p', 'No observations for this period.');
      return;
    }
    const label = provider === 'litellm' ? 'Recorded spend' : 'API cost estimate';
    add(body, 'p', label + ': ' + (data.total === null ? 'unknown' : money(data.total, data.partial, 4)));
    if (data.coverage === 'partial') add(body, 'p', 'Coverage is partial: part of this period was not observed, so totals are lower bounds (≥).');
    if (data.partial) add(body, 'p', 'Cost is partial: some usage is unobserved or has no known price or recorded cost.');
    if (data.models.length === 0) add(body, 'p', 'No usage recorded.');
    for (const item of data.models) {
      add(body, 'h3', modelName(item));
      add(body, 'p', 'Total tokens: ' + count(item.total_tokens, grouped) + ' · Cost: ' + (item.cost === null ? 'unknown' : money(item.cost, item.partial, 4)));
      if (provider === 'litellm') {
        add(body, 'p', 'Requests: ' + count(item.requests, grouped) + ' · Average cost: ' + money(item.average_cost_usd, false, 4));
      } else {
        add(body, 'p', CATEGORIES.map(([key, name]) => name + ': ' + count(item.tokens?.[key], grouped)).join(' · '));
      }
    }
    if (provider === 'litellm') add(body, 'p', 'The gateway records do not split tokens by category.');
  });
}

function openInfo() {
  openDetail('About this data', (body) => {
    add(body, 'p', 'Dashboard version ' + (latest?.version ?? 'unknown'));
    add(body, 'h3', 'Scope');
    add(body, 'p', 'Allowances are account limits. Token totals cover Codex and Claude Code sessions on this device and on the computers connected to it. Other devices, web and mobile chats, and sessions from before a computer was connected are not included. LiteLLM figures cover one configured key or user.');
    add(body, 'h3', 'Sources, last observation and coverage');
    for (const [provider, source] of [['codex', 'account limits read on this device, and token counts from Codex sessions'], ['claude', 'account limits read on this device, and token counts from Claude Code sessions']]) {
      const item = latest?.providers[provider];
      add(body, 'p', PROVIDERS[provider] + ': ' + source + '. Last observation ' + stamp(item?.last_observed_ms) + '. Coverage ' + (cache[selected]?.providers[provider]?.usage.coverage ?? 'unknown') + '.');
    }
    const reports = ['codex', 'claude'].map((provider) => [provider, latest?.providers[provider]?.last_report_ms]);
    if (reports.some(([, at]) => at)) {
      add(body, 'p', 'Last report from a connected computer: ' + reports.map(([provider, at]) => PROVIDERS[provider] + ' ' + (at ? stamp(at) : 'none yet')).join(', ') + '. A program reports only while it is used.');
    }
    const gateway = cache[selected]?.litellm;
    add(body, 'p', 'LiteLLM: gateway spend logs. Last check ' + stamp(latest?.litellm.checked_at_ms) + '. Coverage ' + (gateway?.coverage ?? 'unknown') + '.');
    add(body, 'h3', 'Cost caveats');
    add(body, 'p', 'Codex and Claude Code amounts are estimates at standard API list prices in USD. They are not subscription charges or deductions from purchased credits, and they exclude tool fees and discounts. A cost reported by the source is used when present.');
    const currency = latest?.currency;
    if (currency?.rate_date) {
      add(body, 'p', 'Costs are recorded in USD and shown in ' + currency.code + ' at $1 = ' + SYMBOLS[currency.code] + Number(currency.rate).toFixed(4) + ', the European Central Bank reference rate of ' + currency.rate_date.split('-').reverse().join('/') + '. Older usage is converted at the same rate, so amounts are approximate.');
    }
    add(body, 'p', 'Rate sources: the OpenAI API pricing page and the Claude Platform pricing page.');
    add(body, 'p', 'LiteLLM amounts are the spend recorded by the gateway. A ≥ mark means part of the usage or cost is missing. A dash means unavailable.');
  });
}

async function loadDisplay() {
  try {
    display = await request('/api/display');
  } catch {
    if (!display) $('panel-state').hidden = false;
    return;
  }
  $('full').hidden = !(document.fullscreenEnabled && display.editable === false);
  renderDisplay();
}

function renderDisplay() {
  const values = draft ?? display;
  const editable = Boolean(display?.editable);
  let state = 'Panel state unknown';
  if (display) state = display.state ? 'Panel: ' + (PANEL_STATES[display.state.state] ?? 'unknown') : 'Display service not connected';
  setText($('panel-state'), state);
  // A touch wakes the panel, so on the kiosk only a problem is worth showing.
  const working = display?.state && display.state.state !== 'fault';
  $('panel-state').hidden = !display || (editable && Boolean(working));
  const always = Boolean(values?.always_on);
  $('always').setAttribute('aria-checked', String(always));
  setText($('always'), always ? 'On' : 'Off');
  $('always').disabled = !editable;
  setText($('dim-value'), values ? values.dim_after_minutes + ' min' : DASH);
  setText($('off-value'), values ? values.off_after_minutes + ' min' : DASH);
  setText($('bright-value'), values ? values.normal_percent + '%' : DASH);
  $('bright-less').disabled = !editable || values.normal_percent <= MIN_BRIGHTNESS;
  $('bright-more').disabled = !editable || values.normal_percent >= 100;
  const fixed = !editable || always;
  setText($('dimmed-value'), values ? values.dim_percent + '%' : DASH);
  $('dimmed-less').disabled = fixed || values.dim_percent <= MIN_BRIGHTNESS;
  $('dimmed-more').disabled = fixed || values.dim_percent >= 100;
  $('dim-less').disabled = fixed || values.dim_after_minutes <= 1;
  $('dim-more').disabled = fixed || stepUp(values.dim_after_minutes) >= values.off_after_minutes;
  $('off-less').disabled = fixed || stepDown(values.off_after_minutes) <= values.dim_after_minutes;
  $('off-more').disabled = fixed || stepUp(values.off_after_minutes) > 10080;
  $('save').hidden = !editable;
  $('save').disabled = !draft;
  if (display && !editable) setText($('display-note'), 'These settings can only be changed on the kiosk.');
}

/* Steps move between multiples of five, with a minimum of one minute. */
function stepUp(value) {
  return (Math.floor(value / 5) + 1) * 5;
}

function stepDown(value) {
  return Math.max(1, (Math.ceil(value / 5) - 1) * 5);
}

function change(key, next) {
  draft = draft ?? {
    always_on: display.always_on,
    dim_after_minutes: display.dim_after_minutes,
    off_after_minutes: display.off_after_minutes,
    normal_percent: display.normal_percent,
    dim_percent: display.dim_percent,
  };
  draft[key] = next(draft[key]);
  setText($('display-note'), 'Not saved yet.');
  renderDisplay();
}

async function save() {
  if (!draft) return;
  $('save').disabled = true;
  try {
    display = await post('/api/display', draft);
    draft = null;
    setText($('display-note'), 'Saved.');
  } catch {
    setText($('display-note'), 'Save failed. The settings were not changed.');
  }
  renderDisplay();
}

async function recheck() {
  setText($('gateway-state'), 'LiteLLM: checking');
  $('gateway').disabled = true;
  try {
    await post('/api/recheck', {});
  } catch {
    // The next load reports the connection state.
  }
  $('gateway').disabled = false;
  load();
}

$('hours').addEventListener('click', () => choose(24));
$('days').addEventListener('click', () => choose(120));
$('gateway').addEventListener('click', recheck);
$('info-button').addEventListener('click', openInfo);
document.querySelectorAll('.models').forEach((panel) => {
  panel.addEventListener('click', () => openModels(panel.dataset.provider));
});
document.querySelectorAll('dialog .close').forEach((button) => {
  button.addEventListener('click', () => button.closest('dialog').close());
});
$('display-button').addEventListener('click', () => {
  draft = null;
  setText($('display-note'), '');
  renderDisplay();
  $('display').showModal();
  loadDisplay();
});
$('always').addEventListener('click', () => change('always_on', (value) => !value));
$('bright-less').addEventListener('click', () => change('normal_percent', stepDown));
$('bright-more').addEventListener('click', () => change('normal_percent', stepUp));
$('dimmed-less').addEventListener('click', () => change('dim_percent', stepDown));
$('dimmed-more').addEventListener('click', () => change('dim_percent', stepUp));
$('dim-less').addEventListener('click', () => change('dim_after_minutes', stepDown));
$('dim-more').addEventListener('click', () => change('dim_after_minutes', stepUp));
$('off-less').addEventListener('click', () => change('off_after_minutes', stepDown));
$('off-more').addEventListener('click', () => change('off_after_minutes', stepUp));
$('save').addEventListener('click', save);
$('full').addEventListener('click', async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    $('full').hidden = true;
  }
});
document.addEventListener('fullscreenchange', () => {
  $('full').setAttribute('aria-label', document.fullscreenElement ? 'Exit fullscreen' : 'Enter fullscreen');
});

render();
load();
setInterval(tick, 1000);
