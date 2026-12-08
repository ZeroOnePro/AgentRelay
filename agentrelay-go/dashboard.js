const $ = id => document.getElementById(id);
const form = $('connect');
const tokenlessDashboard = document.body.hasAttribute('data-local-dashboard') || document.body.hasAttribute('data-tailnet-dashboard');
const project = $('project');
const workspace = $('workspace');
const jobs = $('jobs');
const jobDetails = $('job-details');
const jobOutput = $('job-output');
const jobMessage = $('job-message');
const moreLog = $('more-log');
let token = '';
let workspaceRequest = 0;
let selectedJob;

async function api(path, params = {}) {
  const query = new URLSearchParams(params);
  let response;
  try {
    response = await fetch(path + (query.size ? '?' + query : ''), {
      headers: tokenlessDashboard ? {} : {Authorization: 'Bearer ' + token}, cache: 'no-store'
    });
  } catch {
    throw new Error('AgentRelay에 연결할 수 없습니다.');
  }
  if (!response.ok) {
    throw new Error(response.status === 401 || response.status === 403
      ? '접근 권한을 확인해 주세요.'
      : '프로젝트나 작업을 불러올 수 없습니다.');
  }
  try {
    return await response.json();
  } catch {
    throw new Error('AgentRelay 응답을 읽을 수 없습니다.');
  }
}

const statusLabels = {
  queued: '대기',
  running: '실행 중',
  succeeded: '성공',
  failed: '실패',
  interrupted: '중단',
  cancelled: '취소',
  timeout: '시간 초과',
  log_limit: '로그 한도',
  storage_limit: '저장 한도',
  cleanup_pending: '정리 대기',
};
const profileLabels = {development: '개발', 'read-only': '읽기 전용', read_only: '읽기 전용'};
const executionLabels = {'isolated, offline, Chat-controlled Go workers': '격리·오프라인에서 실행'};

function renderStatus(badge, status) {
  badge.dataset.status = status;
  badge.textContent = statusLabels[status] ?? status.replaceAll('_', ' ');
}

function renderJobSummary(job) {
  renderStatus($('job-status'), job.status);
  $('job-summary').textContent = job.client + (job.exit_code == null ? '' : ' · 종료 코드 ' + job.exit_code);
}

function closeJob() {
  selectedJob = undefined;
  jobDetails.hidden = true;
  $('log-empty').hidden = false;
  moreLog.hidden = true;
  jobOutput.textContent = '';
  jobMessage.textContent = '';
}

function selectJob(job, focusTitle = true) {
  closeJob();
  selectedJob = {project: project.value, id: job.id, offset: 0, decoder: new TextDecoder()};
  $('job-title').textContent = job.request_id;
  renderJobSummary(job);
  $('log-empty').hidden = true;
  jobDetails.hidden = false;
  for (const button of jobs.querySelectorAll('.job-row')) {
    button.setAttribute('aria-pressed', String(button.dataset.id === job.id));
  }
  if (focusTitle) $('job-title').focus();
  loadLog();
}

async function loadLog() {
  const current = selectedJob;
  if (!current || current.loading) return;
  current.loading = true;
  moreLog.disabled = true;
  jobMessage.textContent = '로그를 불러오는 중…';
  try {
    const data = await api('/dashboard/job', {
      project: current.project, id: current.id, offset: current.offset
    });
    if (selectedJob !== current) return;
    const running = data.status === 'queued' || data.status === 'running';
    const bytes = Uint8Array.from(atob(data.chunk ?? ''), value => value.charCodeAt(0));
    jobOutput.textContent += current.decoder.decode(bytes, {stream: data.has_more || running});
    current.offset = data.next_offset;
    renderJobSummary(data);
    jobMessage.textContent = current.offset ? '' : running ? '로그가 생성되기를 기다리는 중입니다.' : '기록된 로그가 없습니다.';
    moreLog.textContent = data.has_more ? '로그 더 보기' : '로그 새로고침';
    moreLog.hidden = !data.has_more && !running;
  } catch (error) {
    if (selectedJob !== current) return;
    jobMessage.textContent = error.message;
    moreLog.textContent = '로그 다시 불러오기';
    moreLog.hidden = false;
  } finally {
    if (selectedJob === current) {
      current.loading = false;
      moreLog.disabled = false;
    }
  }
}

function jobRow(job) {
  const item = document.createElement('li');
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'job-row';
  button.dataset.id = job.id;
  button.setAttribute('aria-controls', 'job-details');
  button.setAttribute('aria-pressed', String(selectedJob?.id === job.id));

  const name = document.createElement('span');
  name.className = 'job-name';
  name.textContent = job.request_id;
  name.title = job.request_id;
  const client = document.createElement('span');
  client.className = 'job-client';
  client.textContent = job.client;
  const status = document.createElement('span');
  status.className = 'job-status';
  renderStatus(status, job.status);
  button.append(name, client, status);
  button.addEventListener('click', () => selectJob(job));
  item.append(button);
  return item;
}

async function refresh() {
  const name = project.value;
  if (!name) return;
  const request = ++workspaceRequest;
  try {
    const data = await api('/dashboard/state', {project: name});
    if (request !== workspaceRequest) return;
    const recent = data.recent_jobs ?? [];
    const profile = profileLabels[data.profile] ?? data.profile;
    const execution = executionLabels[data.execution] ?? data.execution;
    $('policy').textContent = profile + ' · ' + execution;
    $('checkpoint').textContent = data.context.text || '저장된 체크포인트가 없습니다.';
    $('checkpoint-revision').textContent = data.context.revision ? '리비전 ' + data.context.revision : '없음';
    $('jobs-empty').hidden = recent.length !== 0;
    $('job-count').textContent = recent.length ? String(recent.length) : '';
    if (selectedJob) {
      const current = recent.find(job => job.id === selectedJob.id);
      if (current) renderJobSummary(current);
      else closeJob();
    }
    jobs.replaceChildren(...recent.map(jobRow));
    if (!selectedJob && recent.length) selectJob(recent[0], false);
    $('state').textContent = '';
  } catch (error) {
    if (request === workspaceRequest) $('state').textContent = error.message;
  }
}

async function connect() {
  const request = ++workspaceRequest;
  workspace.hidden = true;
  closeJob();
  try {
    const listing = await api('/dashboard/state');
    if (request !== workspaceRequest) return;
    project.replaceChildren(...listing.projects.map(name => new Option(name, name)));
    workspace.hidden = !listing.projects.length;
    if (listing.projects.length) {
      form.closest('.access-panel').hidden = true;
      await refresh();
    } else {
      $('state').textContent = '등록된 프로젝트가 없습니다.';
    }
  } catch (error) {
    if (request !== workspaceRequest) return;
    token = '';
    $('state').textContent = error.message;
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  token = $('token').value.trim();
  $('token').value = '';
  connect();
});
project.addEventListener('change', () => {
  closeJob();
  jobs.replaceChildren();
  $('job-count').textContent = '';
  $('checkpoint-panel').open = false;
  $('checkpoint').textContent = '';
  $('checkpoint-revision').textContent = '';
  $('jobs-empty').hidden = true;
  $('policy').textContent = '';
  refresh();
});
$('refresh').addEventListener('click', refresh);
moreLog.addEventListener('click', loadLog);
if (tokenlessDashboard) connect();

const hostPanel = $('host-panel');
const releaseLabels = {activate:'업데이트',rollback:'롤백'};
let hostLoading = false;
async function hostAPI(path, body) {
  const response = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: body ? {'Content-Type': 'application/json'} : {},
    body: body ? JSON.stringify(body) : undefined, cache: 'no-store',
  });
  if (!response.ok) throw new Error('운영 승인함 요청 실패 (' + response.status + ')');
  return response.json();
}
function hostRow(value) {
  const item = document.createElement('article');
  item.className = 'host-row';
  const title = document.createElement('h3');
  title.textContent = value.operation + ' · ' + (value.status === 'release_running' ? '릴리스 전환 중' : (statusLabels[value.status] || value.status)) + (value.approval === 'automatic' ? ' · 자동 승인' : '');
  const meta = document.createElement('p');
  meta.textContent = value.client + ' · ' + new Date(value.created_at * 1000).toLocaleString();
  const reason = document.createElement('p');
  reason.textContent = value.reason;
  const details = document.createElement('pre');
  details.textContent = value.release ? ('릴리스 변경 · ' + value.release.kind + '\n현재: ' + value.release.from + '\n대상: ' + value.release.to + '\nSHA-256: ' + value.release.sha256) : ('호스트 작업 · ' + value.cwd + '\n' + JSON.stringify(value.argv) + '\n시간 제한: ' + value.timeout_seconds + '초');
  item.append(title, meta, reason, details);
  if (value.output) {
    const log = document.createElement('pre');
    log.textContent = value.output;
    item.append(log);
  }
  if (value.status === 'pending') {
    const choices = [['한 번 허용', 'once'], ...(value.allow_always ? [['항상 허용', 'always']] : []), ['거부', 'deny']];
    for (const [label, mode] of choices) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = mode === 'once' ? 'primary-button' : 'secondary-button';
      button.textContent = label;
      button.addEventListener('click', async () => {
        if (mode === 'once' && !window.confirm('표시된 호스트 작업을 한 번 허용하시겠습니까?')) return;
        if (mode === 'always' && !window.confirm(value.client + '의 동일한 서비스 상태 조회를 이후 자동 허용하시겠습니까? 권한 관리에서 철회할 수 있습니다.')) return;
        for (const b of item.querySelectorAll('button')) b.disabled = true;
        try {
          await hostAPI('/dashboard/host-decision', {id: value.id, digest: value.digest, mode});
          await refreshHost();
        } catch (error) {
          $('host-message').textContent = error.message;
          for (const b of item.querySelectorAll('button')) b.disabled = false;
        }
      });
      item.append(button);
    }
  }
  return item;
}
function hostGrantRow(value) {
  const row = document.createElement('article');
  row.className = 'host-row';
  const title = document.createElement('h3');
  title.textContent = value.operation + (value.active ? ' · 항상 허용' : ' · 구성 변경으로 비활성');
  const who = document.createElement('p');
  who.textContent = value.client;
  row.append(title, who);
  if (value.argv) {
    const command = document.createElement('pre');
    command.textContent = JSON.stringify(value.argv);
    row.append(command);
  }
  const button = document.createElement('button');
  button.type = 'button'; button.className = 'secondary-button';
  button.textContent = '허용 철회';
  button.addEventListener('click', async () => {
    if (!window.confirm('이 작업의 이후 자동 허용을 철회하시겠습니까?')) return;
    button.disabled = true;
    try { await hostAPI('/dashboard/host-revoke', {id: value.id}); await refreshHost(); }
    catch (error) { $('host-message').textContent = error.message; button.disabled = false; }
  });
  row.append(button);
  return row;
}
function releaseRow([name,value]) {
  const row = document.createElement('article');
  row.className = 'host-row';
  const title = document.createElement('h3');
  title.textContent = (releaseLabels[value.release.kind] || value.release.kind) + ' · ' + value.release.to.slice(0,12);
  const info = document.createElement('p');
  info.textContent = '현재 ' + value.release.from.slice(0,12) + ' → 대상 ' + value.release.to.slice(0,12);
  const button = document.createElement('button');
  button.type = 'button'; button.className = 'secondary-button'; button.textContent = '승인 요청';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      const id = 'release-' + Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2,'0')).join('');
      await hostAPI('/dashboard/host-release-request', {operation:name,request_id:id});
      await refreshHost();
    } catch (error) { $('host-message').textContent = error.message; button.disabled = false; }
  });
  row.append(title,info,button);return row;
}
async function refreshHost() {
  if (hostPanel.hidden || hostLoading) return;
  hostLoading = true;
  try {
    const result = await hostAPI('/dashboard/host-actions');
    $('host-list').replaceChildren(...result.actions.map(hostRow));
    const grants = result.grants || [];
    $('host-grants').replaceChildren(...grants.map(hostGrantRow));
    $('host-grants-empty').hidden = grants.length > 0;
    const releases = Object.entries(result.releases || {});
    $('release-maintenance').hidden = releases.length === 0;
    $('release-list').replaceChildren(...releases.map(releaseRow));
    $('host-message').textContent = result.actions.length ? '' : '등록된 운영 요청이 없습니다.';
  } catch (error) {
    $('host-message').textContent = error.message;
  } finally { hostLoading = false; }
}
if (document.body.hasAttribute('data-tailnet-dashboard')) {
  fetch('/dashboard/host-enabled', {cache:'no-store'}).then(r => r.ok ? r.json() : null).then(r => {
    hostPanel.hidden = !r?.enabled;
    refreshHost();
  }).catch(() => {});
  $('host-refresh').addEventListener('click', refreshHost);
  window.setInterval(refreshHost, 3000);
}
