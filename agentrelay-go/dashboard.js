const $ = id => document.getElementById(id);
const form = $('connect');
const project = $('project');
const workspace = $('workspace');
const jobDetails = $('job-details');
const jobOutput = $('job-output');
const jobMessage = $('job-message');
const moreLog = $('more-log');
let token = '';
let workspaceRequest = 0;
let selectedJob;

async function api(path, params = {}) {
  const query = new URLSearchParams(params);
  const response = await fetch(path + (query.size ? '?' + query : ''), {
    headers: {Authorization: 'Bearer ' + token}, cache: 'no-store'
  });
  if (!response.ok) {
    throw new Error(response.status === 401 ? 'Access denied.' : 'Project or job unavailable.');
  }
  return response.json();
}

function jobSummary(job) {
  return job.status + ' · ' + job.client +
    (job.exit_code == null ? '' : ' · exit ' + job.exit_code);
}

function closeJob() {
  selectedJob = undefined;
  jobDetails.hidden = true;
  jobOutput.textContent = '';
  jobMessage.textContent = '';
}

function selectJob(job) {
  closeJob();
  selectedJob = {project: project.value, id: job.id, offset: 0, decoder: new TextDecoder()};
  $('job-title').textContent = job.request_id;
  $('job-summary').textContent = jobSummary(job);
  jobDetails.hidden = false;
  $('job-title').focus();
  loadLog();
}

async function loadLog() {
  const current = selectedJob;
  if (!current || current.loading) return;
  current.loading = true;
  moreLog.disabled = true;
  jobMessage.textContent = 'Loading log…';
  try {
    const data = await api('/dashboard/job', {
      project: current.project, id: current.id, offset: current.offset
    });
    if (selectedJob !== current) return;
    const running = data.status === 'queued' || data.status === 'running';
    const bytes = Uint8Array.from(atob(data.chunk ?? ''), value => value.charCodeAt(0));
    jobOutput.textContent += current.decoder.decode(bytes, {stream: data.has_more || running});
    current.offset = data.next_offset;
    $('job-summary').textContent = jobSummary(data);
    jobMessage.textContent = current.offset ? '' : running ? 'Waiting for log output.' : 'No log output.';
    moreLog.textContent = data.has_more ? 'Load more' : 'Refresh log';
    moreLog.hidden = !data.has_more && !running;
  } catch (error) {
    if (selectedJob !== current) return;
    jobMessage.textContent = error.message;
    moreLog.textContent = 'Retry log';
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
  button.setAttribute('aria-controls', 'job-details');
  button.textContent = job.request_id + ' · ' + jobSummary(job);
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
    $('policy').textContent = data.profile + ' · ' + data.execution;
    $('checkpoint').textContent = data.context.text || 'No checkpoint saved';
    $('jobs').replaceChildren(...(data.recent_jobs ?? []).map(jobRow));
    $('state').textContent = '';
  } catch (error) {
    if (request === workspaceRequest) $('state').textContent = error.message;
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const request = ++workspaceRequest;
  token = $('token').value.trim();
  $('token').value = '';
  workspace.hidden = true;
  closeJob();
  try {
    const listing = await api('/dashboard/state');
    if (request !== workspaceRequest) return;
    project.replaceChildren(...listing.projects.map(name => new Option(name, name)));
    workspace.hidden = !listing.projects.length;
    if (listing.projects.length) await refresh();
    else $('state').textContent = 'No projects yet.';
  } catch (error) {
    if (request !== workspaceRequest) return;
    token = '';
    $('state').textContent = error.message;
  }
});
project.addEventListener('change', () => {
  closeJob();
  $('jobs').replaceChildren();
  $('checkpoint').textContent = '';
  $('policy').textContent = '';
  refresh();
});
$('refresh').addEventListener('click', refresh);
moreLog.addEventListener('click', loadLog);
