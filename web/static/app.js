import { CloudViewer } from './viewer.js';

const byId = id => document.getElementById(id);
const form = byId('settings');
const fileInput = byId('video-file');
const dropzone = byId('dropzone');
const message = byId('viewport-message');
const countFormat = new Intl.NumberFormat('pt-BR');
const stages = [...byId('steps').children];
const statusLabel = {running:'Processando', cancelling:'Cancelando', completed:'Concluído',
  failed:'Falhou', interrupted:'Interrompido', cancelled:'Cancelado'};
const running = job => job && ['running','cancelling'].includes(job.status);
let file = null, videoURL = null, jobs = [], job = null, artifact = null, presets = {};
let activeStream = null, uploading = false, viewer = null, viewRequest = null, logRequest = null;
let lastLogAt = 0;

const format = value => value == null ? '—' : countFormat.format(value);
function clock(seconds) {
  if (seconds == null) return '—';
  const integer = Math.max(0, Math.floor(seconds));
  const two = value => String(value).padStart(2,'0');
  return (integer >= 3600 ? two(Math.floor(integer / 3600)) + ':' : '') +
    two(Math.floor(integer / 60) % 60) + ':' + two(integer % 60);
}

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const err = await response.json().catch(() => ({}));
    throw new Error(typeof err.detail === 'string' ? err.detail : `A solicitação falhou (HTTP ${response.status}).`);
  }
  return response;
}

function notify(text, error = false) {
  const note = byId('upload-status');
  note.hidden = !text;
  note.textContent = text;
  note.classList.toggle('error', error);
}

function metrics(values) {
  byId('metric-frames').textContent = format(values.frames);
  byId('metric-registered').textContent = format(values.registered);
  byId('metric-rate').textContent = values.frames && values.registered != null
    ? format(Math.round(values.registered / values.frames * 1000) / 10) + '%' : '—';
  byId('metric-points').textContent = format(values.points);
  byId('metric-time').textContent = clock(values.elapsed);
}

function refreshActions() {
  const busy = jobs.some(running) || running(job);
  byId('start').disabled = !file || busy || uploading;
  byId('cancel').hidden = !running(job);
  byId('cancel').disabled = job?.status === 'cancelling';
  byId('resume').hidden = !job || !['cancelled','interrupted','failed'].includes(job.status);
  byId('resume').disabled = busy || uploading;
}

function refreshJobPicker() {
  const select = byId('job-select');
  const visible = jobs.filter(item => item.status !== 'completed' || item.id === artifact?.id);
  byId('job-label').hidden = visible.length < 2;
  select.replaceChildren(...visible.map(item => new Option(`${item.name} · ${statusLabel[item.status]}`, item.id)));
  if (job) select.value = job.id;
}

async function refreshLogs(force = false) {
  const id = job?.id;
  if (!id || !byId('logs').open) return;
  if (!force && (logRequest?.id === id || performance.now() - lastLogAt < 1600)) return;
  const log = byId('log-content');
  logRequest?.controller.abort();
  const request = {id, controller:new AbortController()};
  logRequest = request;
  lastLogAt = performance.now();
  try {
    const response = await api(`/api/jobs/${id}/log`, {signal:request.controller.signal});
    const content = await response.text();
    if (id !== job?.id) return;
    const nearBottom = log.scrollHeight - log.clientHeight - log.scrollTop < 32;
    log.textContent = content || 'Aguardando saída do pipeline.';
    if (nearBottom) log.scrollTop = log.scrollHeight;
  } catch (error) {
    if (id === job?.id && error.name !== 'AbortError') log.textContent = error.message;
  } finally {
    if (logRequest === request) logRequest = null;
  }
}

function showJob(state) {
  job = state;
  const status = byId('state');
  status.textContent = statusLabel[state.status];
  status.dataset.state = state.status;
  byId('phase').textContent = state.phase || 'Aguardando processamento';
  byId('elapsed').textContent = clock(state.elapsed);
  byId('progress').value = state.progress * 100;
  for (const [i, li] of stages.entries()) {
    li.classList.toggle('done', state.stage > i + 1 || state.status === 'completed');
    if (state.stage === i + 1 && running(state)) li.setAttribute('aria-current','step');
    else li.removeAttribute('aria-current');
  }
  const error = byId('job-error');
  error.hidden = !state.error;
  error.textContent = state.error || '';
  byId('download-log').href = `/api/jobs/${state.id}/log?full=true`;
  if (running(state)) metrics({...state.metrics, elapsed:state.elapsed});
  refreshActions();
  refreshLogs(!running(state));
}

function track(state) {
  activeStream?.close();
  localStorage.setItem('fotogrametria-job', state.id);
  showJob(state);
  refreshJobPicker();
  if (!running(state)) return;
  const stream = new EventSource(`/api/jobs/${state.id}/events`);
  activeStream = stream;
  stream.onopen = () => { byId('connection').textContent = 'Sistema local'; };
  stream.onerror = () => {
    if (running(job) && job.id === state.id) byId('connection').textContent = 'Reconectando…';
  };
  stream.onmessage = async event => {
    if (activeStream !== stream) return;
    const update = JSON.parse(event.data);
    jobs = jobs.map(item => item.id === update.id ? update : item);
    showJob(update);
    if (!running(update)) {
      stream.close();
      refreshJobPicker();
      if (update.status === 'completed') {
        try {
          await refreshResult();
          refreshJobPicker();
          byId('viewer').focus({preventScroll:true});
          byId('viewer').scrollIntoView({behavior:'smooth', block:'nearest'});
        } catch (error) { notify(error.message, true); }
      }
    }
  };
}

function chooseFile(candidate) {
  if (!candidate) return;
  if (!candidate.name.toLowerCase().endsWith('.mp4') || candidate.size > 2 * 1024 ** 3) {
    notify('Selecione um MP4 de até 2 GiB.', true);
    return;
  }
  file = candidate;
  if (videoURL) URL.revokeObjectURL(videoURL);
  videoURL = URL.createObjectURL(file);
  byId('video').src = videoURL;
  byId('video-name').textContent = file.name;
  byId('video-name').title = file.name;
  dropzone.hidden = true;
  byId('video-preview').hidden = false;
  notify('');
  refreshActions();
}

function sendFile(settings) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', `/api/jobs?name=${encodeURIComponent(file.name)}`);
    request.setRequestHeader('Content-Type','application/octet-stream');
    request.setRequestHeader('X-Settings',JSON.stringify(settings));
    request.upload.onprogress = event => {
      if (event.lengthComputable) notify(`Enviando vídeo · ${Math.round(event.loaded / event.total * 100)}%`);
    };
    request.responseType = 'json';
    request.onload = () => {
      if (request.status === 202) resolve(request.response);
      else reject(new Error(request.response?.detail || 'O envio falhou.'));
    };
    request.onerror = () => reject(new Error('Falha de conexão durante o envio.'));
    request.send(file);
  });
}

function refreshDownload() {
  const selected = artifact;
  const link = byId('download');
  const type = byId('download-format').value;
  link.querySelector('span').textContent = type === 'ply' ? 'Baixar PLY' : 'Baixar XYZ';
  link.setAttribute('aria-disabled', String(!selected));
  if (selected) link.href = `/api/results/${selected.id}/download?format=${type}`;
  else link.removeAttribute('href');
}

async function refreshResult() {
  viewRequest?.abort();
  const controller = new AbortController();
  viewRequest = controller;
  try {
    artifact = await (await api('/api/result', {signal:controller.signal})).json();
    byId('scene-name').textContent = artifact?.name || 'Nenhuma reconstrução';
    if (artifact) byId('download-format').value = artifact.format;
    refreshDownload();
    metrics(artifact?.metrics || {});
    if (!viewer || !artifact) {
      viewer?.set(null);
      message.hidden = false;
      message.textContent = !viewer ? 'WebGL 2 indisponível neste navegador. Você ainda pode baixar o resultado.' :
        'Importe um MP4 e processe o vídeo para visualizar a nuvem.';
      return;
    }
    message.hidden = false;
    message.textContent = 'Carregando nuvem…';
    const response = await api(`/api/results/${artifact.id}/points`, {signal:controller.signal});
    const buffer = await response.arrayBuffer();
    if (controller.signal.aborted) return;
    viewer.set(buffer);
    viewer.reset();
    message.hidden = true;
  } catch (error) {
    if (error.name === 'AbortError') return;
    viewer?.set(null);
    message.hidden = false;
    message.textContent = error.message;
  }
}

function configureViewer() {
  const size = Number(byId('point-size').value);
  const opacity = Number(byId('opacity').value);
  const ratio = Number(byId('point-count').value);
  byId('size-value').textContent = size.toFixed(size * 2 % 1 ? 2 : 1) + ' px';
  byId('opacity-value').textContent = opacity + '%';
  byId('count-value').textContent = ratio + '%';
  viewer?.configure({size, opacity:opacity / 100, ratio:ratio / 100, grid:byId('grid').checked,
    axes:byId('axes').checked, rotation:byId('rotation').checked, background:byId('background').value});
}

dropzone.addEventListener('click',() => fileInput.click());
for (const type of ['dragover','dragenter']) dropzone.addEventListener(type,event => {
  event.preventDefault();
  dropzone.classList.add('dragover');
});
for (const type of ['dragleave','drop']) dropzone.addEventListener(type,event => {
  event.preventDefault();
  dropzone.classList.remove('dragover');
  if (type === 'drop') chooseFile(event.dataTransfer.files[0]);
});
fileInput.addEventListener('change',() => chooseFile(fileInput.files[0]));
byId('replace-video').addEventListener('click',() => fileInput.click());
byId('video').addEventListener('error',() => {
  if (file) notify('O navegador não consegue pré-visualizar este codec. O pipeline ainda pode abrir o MP4.');
});
form.addEventListener('submit',async event => {
  event.preventDefault();
  if (!file || uploading || running(job)) return;
  uploading = true;
  refreshActions();
  notify('Enviando vídeo…');
  const settings = Object.fromEntries([...new FormData(form)].map(([key,value]) =>
    [key,key === 'output_format' ? value : Number(value)]));
  try {
    const state = await sendFile(settings);
    jobs.unshift(state);
    notify('');
    track(state);
  } catch (error) { notify(error.message,true); }
  finally { uploading = false; refreshActions(); }
});
for (const action of ['cancel','resume']) byId(action).addEventListener('click',async () => {
  if (!job) return;
  try {
    const response = await api(`/api/jobs/${job.id}/${action}`,{method:'POST'});
    const state = await response.json();
    jobs = jobs.map(item => item.id === state.id ? state : item);
    if (action === 'resume') track(state); else showJob(state);
  } catch (error) { notify(error.message,true); }
});
byId('job-select').addEventListener('change',event => {
  const selected = jobs.find(item => item.id === event.target.value);
  if (!selected) return;
  track(selected);
});
byId('logs').addEventListener('toggle',() => refreshLogs(true));
for (const button of byId('presets').querySelectorAll('button')) button.addEventListener('click',() => {
  const selection = presets[button.dataset.preset];
  if (!selection) return;
  for (const [name,value] of Object.entries(selection)) form.elements.namedItem(name).value = value;
  for (const peer of byId('presets').querySelectorAll('button')) peer.setAttribute('aria-pressed',String(peer === button));
});
form.addEventListener('input',event => {
  if (event.target.name && event.target.name !== 'output_format') {
    for (const button of byId('presets').querySelectorAll('button')) button.setAttribute('aria-pressed','false');
  }
});
byId('download-format').addEventListener('change',refreshDownload);
byId('color-mode').addEventListener('change',event => viewer?.configure({mode:event.target.value}));
byId('projection').addEventListener('change',event => {
  viewer?.projection(event.target.value);
  byId('camera-label').textContent = event.target.value === 'orthographic' ? 'ORTOGRÁFICA' : 'PERSPECTIVA';
});
for (const id of ['point-size','opacity','point-count','grid','axes','rotation','background']) {
  byId(id).addEventListener('input',configureViewer);
}
byId('center').addEventListener('click',() => viewer?.reset());
byId('fullscreen').addEventListener('click',async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen(); else await byId('viewer').requestFullscreen();
  } catch (error) { message.textContent = error.message; message.hidden = false; }
});
document.addEventListener('fullscreenchange',() => {
  const title = document.fullscreenElement ? 'Sair da tela cheia' : 'Tela cheia';
  byId('fullscreen').setAttribute('aria-label',title);
  byId('fullscreen').title = title;
});
byId('setup-jump').addEventListener('click',() => {
  byId('setup').scrollIntoView({behavior:'smooth',block:'start'});
  byId('setup').focus({preventScroll:true});
});

function browserOS() {
  const platform = navigator.userAgentData?.platform || navigator.platform;
  const agent = navigator.userAgent;
  if (/Android/i.test(agent)) return 'Android';
  if (/iPhone|iPad|iPod/i.test(agent)) return 'iOS / iPadOS';
  if (/Windows|Win32/i.test(platform)) return 'Windows';
  if (/Mac/i.test(platform)) return 'macOS';
  if (/Linux/i.test(platform)) return 'Linux';
  return platform || 'Não informado pelo navegador';
}

byId('system-open').addEventListener('click', async () => {
  byId('system-dialog').showModal();
  byId('browser-os').textContent = browserOS();
  byId('browser-gpu').textContent = viewer?.graphics() || 'WebGL 2 indisponível';
  const status = byId('system-status');
  status.textContent = 'Verificando o contêiner…';
  try {
    const system = await (await api('/api/system')).json();
    const needs = system.recommended;
    byId('engine-os').textContent = `${system.environment} · ${system.architecture} · processamento em CPU`;
    byId('engine-cpu').textContent = `${format(system.cpus)} CPU(s) · recomendado ${needs.cpus}`;
    byId('engine-memory').textContent = `${format(system.memory_gib)} GiB · recomendado ${needs.memory_gib} GiB`;
    byId('engine-disk').textContent = `${format(system.disk_free_gib)} GiB · recomendado ${needs.disk_free_gib} GiB livres`;
    const meets = system.cpus >= needs.cpus && system.memory_gib >= needs.memory_gib &&
      system.disk_free_gib >= needs.disk_free_gib;
    status.textContent = !system.writable ? 'O diretório output está sem permissão de escrita.' :
      meets ? 'Recursos recomendados disponíveis.' : 'Alguns recursos estão abaixo do recomendado.';
    status.classList.toggle('error', !system.writable || !meets);
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('error');
  }
});

async function initialize() {
  try {
    viewer = new CloudViewer(byId('canvas-host'), count => {
      byId('visible-points').textContent = `${format(count || null)} pontos`;
    });
    configureViewer();
  } catch (_) { viewer = null; }
  try {
    [presets,jobs] = await Promise.all(['/api/presets','/api/jobs'].map(async path => (await api(path)).json()));
    await refreshResult();
    const pending = jobs.filter(item => item.status !== 'completed');
    const initial = jobs.find(running) ||
      pending.find(item => item.id === localStorage.getItem('fotogrametria-job')) ||
      pending[0] || jobs.find(item => item.id === artifact?.id);
    if (initial) track(initial);
    refreshActions();
  } catch (error) {
    byId('connection').textContent = 'Serviço indisponível';
    message.hidden = false;
    message.textContent = error.message;
  }
}

initialize();
