const $ = id => document.getElementById(id);
let token = '';
const form = $('connect');
const project = $('project');
async function api(name) {
  const query = name ? '?project=' + encodeURIComponent(name) : '';
  const response = await fetch('/dashboard/state' + query, {
    headers: {Authorization: 'Bearer ' + token}, cache: 'no-store'
  });
  if (!response.ok) throw new Error(response.status === 401 ? 'Access denied.' : 'Project unavailable.');
  return response.json();
}
async function refresh() {
  if (!project.value) return;
  try {
    const data = await api(project.value);
    $('policy').textContent = data.profile + ' · ' + data.execution;
    $('checkpoint').textContent = data.context.text || 'No checkpoint saved';
    $('jobs').replaceChildren(...data.recent_jobs.map(job => {
      const row = document.createElement('li');
      row.textContent = job.request_id + ' · ' + job.status +
        (job.exit_code == null ? '' : ' · exit ' + job.exit_code);
      return row;
    }));
    $('state').textContent = '';
  } catch (error) {
    $('state').textContent = error.message;
  }
}
form.addEventListener('submit', async event => {
  event.preventDefault();
  token = $('token').value.trim();
  $('token').value = '';
  $('workspace').hidden = true;
  try {
    const listing = await api();
    project.replaceChildren(...listing.projects.map(name => new Option(name, name)));
    $('workspace').hidden = !listing.projects.length;
    if (listing.projects.length) await refresh();
    else $('state').textContent = 'No projects yet.';
  } catch (error) {
    token = '';
    $('state').textContent = error.message;
  }
});
project.addEventListener('change', refresh);
$('refresh').addEventListener('click', refresh);
