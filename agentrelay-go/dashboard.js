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
