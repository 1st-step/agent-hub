'use strict';
const $ = (id) => document.getElementById(id);
const state = {project: '', thread: '', tab: 'overview', seq: 0, token: '', catalog: [], creating: ''};
const drafts = new Map();
const pathFor = (name, id) => '/api/' + name + '?id=' + encodeURIComponent(id);
function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function options(select, rows, empty) {
  select.replaceChildren(...rows.map(r => new Option(r.name, r.id)));
  if (!rows.length) select.add(new Option(empty, ''));
  select.disabled = !rows.length;
}
async function api(path, data) {
  const init = {cache:'no-store'};
  if (data !== undefined) Object.assign(init, {method:'POST', headers:{
    'Content-Type':'application/json', 'X-Hub-Token':state.token}, body:JSON.stringify(data)});
  const res = await fetch(path, init);
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || 'Запрос завершился ошибкой.');
  return body;
}
function notify(message) { $('status').textContent = message || ''; }
function guarded(fn) {
  return async ev => {
    try { await fn(ev); }
    catch (err) { notify(err.message || 'Не удалось выполнить действие.'); }
  };
}
function updateUrl() {
  const url = new URL(location.href);
  for (const key of ['project','thread']) {
    if (state[key]) url.searchParams.set(key,state[key]);
    else url.searchParams.delete(key);
  }
  url.hash = 'tab-' + state.tab;
  history.replaceState(null,'',url);
}
function tab(name) {
  state.tab = ['overview','chat','plans','discipline','monitor'].includes(name) ? name : 'overview';
  if (!state.project && ['chat','plans'].includes(state.tab)) state.tab='overview';
  document.querySelectorAll('[data-tab]').forEach(b=>{
    if (b.dataset.tab === state.tab) b.setAttribute('aria-current','page');
    else b.removeAttribute('aria-current');
  });
  for (const id of ['overview','chat','plans','discipline','monitor']) $(id).hidden = id !== state.tab;
  document.querySelectorAll('[data-project-tab]').forEach(b=>b.hidden=!state.project);
  $('welcome').hidden=Boolean(state.project) || state.tab!=='overview';
  $('work').hidden=!state.project || ['discipline','monitor'].includes(state.tab);
  $('crumb').textContent = {overview:'Обзор',chat:'Диалоги',plans:'Цели и планы',discipline:'Правила работы',monitor:'Мониторинг'}[state.tab];
  if(state.tab==='discipline') guarded(showRules)();
  if(state.tab==='monitor') guarded(showMonitor)();
  updateUrl();
}
function showTools(rows) {
  state.catalog = rows;
  $('tool-catalog').textContent='Инструменты · '+rows.filter(t=>t.available).length+' из '+rows.length;
  $('tools').replaceChildren(...rows.map(t=>{
    const li = node('li'), button = node('button',t.name);
    button.type='button'; button.className='tool-info';
    button.setAttribute('aria-label','Настройка инструмента ' + t.name);
    button.append(node('small',t.available ? 'Установлен' : 'Не установлен', t.available ? 'ready' : ''));
    button.onclick=()=>{
      $('tool-title').textContent=t.name; $('tool-hint').textContent=t.hint; $('catalog-list').replaceChildren();
      $('tool-info').showModal();
    };
    li.append(button);
    return li;
  }));
  options($('agent'),rows.filter(t=>t.chat && t.available),'Агент не подключён');
  $('ask').disabled = $('agent').disabled || state.project === '@archive';
}
async function showRules() {
  const data = await api('/api/discipline');
  $('instructions').textContent=data.instructions;
  $('rules').replaceChildren(...data.sections.map(s=>{
    const el=node('section',undefined,'rule');
    el.append(node('h3',s.title),node('p',s.text));
    return el;
  }));
}
const statuses={running:'В работе',stalled:'Требуют проверки',done:'Завершены',failed:'Ошибки',blocked:'Остановлены'};
let monitorBusy=false;
async function showMonitor() {
  if(monitorBusy || document.hidden) return;
  monitorBusy=true;
  try {
    const data=await api('/api/monitor');
    $('counts').replaceChildren(...Object.entries(statuses).map(([status,label])=>{
      const el=node('div',undefined,'counter');el.dataset.status=status;
      el.append(node('span',label),node('strong',String(data.counts[status]||0)));return el;
    }));
    $('events').replaceChildren(...data.events.map(event=>{
      const el=node('li'),stamp=new Date(event.started);
      el.append(node('strong',event.agent+' · '+event.project),node('span',statuses[event.status]||event.status));
      if(event.started && !Number.isNaN(stamp.valueOf())) el.append(node('time',stamp.toLocaleString('ru-RU')));
      if(Number.isFinite(event.duration_ms)) el.append(node('small',new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1}).format(event.duration_ms/1000)+' с'));
      if(event.reason) el.append(node('p',event.reason));
      return el;
    }));
    if(!data.events.length) $('events').append(node('li','Пока нет запусков. Выберите подключённого агента в диалоге.','empty'));
    $('monitor-time').textContent='Обновлено в '+new Date().toLocaleTimeString('ru-RU')+' · каждые 5 секунд';
  } finally { monitorBusy=false; }
}
async function loadWorkspace(prefer) {
  const overview = await api('/api/workspace');
  state.token = overview.token;
  options($('projects'),overview.projects,'Нет проектов');
  const pid = overview.projects.find(p=>p.id === prefer)?.id || overview.projects[0]?.id || '';
  showTools(overview.tools);
  if (pid) await selectProject(pid, false);
  else {
    $('subtitle').textContent = 'Проекты, задачи и диалоги в вашей песочнице.';
    state.project = state.thread = ''; updateUrl();
  }
  tab(state.tab);
}
function taskRow(t) {
  const li = node('li'), label = node('label'), box = node('input');
  box.type = 'checkbox'; box.checked = Boolean(t.done);
  box.addEventListener('change', guarded(async()=>{
    box.disabled = true;
    try {
      await api('/api/complete',{id:t.id,project:state.project,done:box.checked});
      if(box.isConnected) $('subtitle').textContent='Завершено задач — '+$('tasks').querySelectorAll(':checked').length+' из '+$('tasks').querySelectorAll('input').length;
    }
    catch(err) { box.checked = !box.checked; throw err; }
    finally { box.disabled = false; }
  }));
  label.append(box,node('span',t.text)); li.append(label); return li;
}
function showProject(data) {
  $('title').textContent = data.name;
  $('subtitle').textContent = data.tasks.length ? 'Завершено задач — ' + data.tasks.filter(t=>t.done).length + ' из ' + data.tasks.length : '';
  $('task-count').textContent = data.tasks.length;
  $('chat-count').textContent = data.threads.length;
  $('tasks').replaceChildren(...data.tasks.map(taskRow));
  if (!data.tasks.length) $('tasks').append(node('li','Задач пока нет.','empty'));
  $('thread-list').replaceChildren(...data.threads.map(t=>{
    const b = node('button',t.title,'thread-link'); b.type = 'button';
    b.addEventListener('click',guarded(async()=>{tab('chat'); await selectThread(t.id);}));
    const li = node('li'); li.append(b); return li;
  }));
  if (!data.threads.length) $('thread-list').append(node('li','Диалогов пока нет.','empty'));
  options($('threads'),data.threads.map(t=>({id:t.id,name:t.title})),'Нет диалогов');
  const docs = Object.entries(data.docs);
  $('documents').replaceChildren(...docs.map(([k,v])=>{
    const el=node('details'); el.append(node('summary',k==='goals'?'Цели':'Карта задач'),node('pre',v,'doc'));
    return el;
  }));
  if (!docs.length) $('documents').append(node('p','Здесь появятся восстановленные файлы целей и карты задач из каталога проекта.','empty'));
  if (data.skipped) notify('Пропущены недоступные файлы. Количество — ' + data.skipped + '.');
}
async function selectProject(pid, reset=true) {
  const seq = ++state.seq;
  state.project = pid;
  if (reset) state.thread = '';
  $('projects').value = pid;
  $('ask').disabled = $('agent').disabled || pid === '@archive';
  updateUrl();
  const data = await api(pathFor('project',pid));
  if (seq !== state.seq) return;
  showProject(data);
  const tid = data.threads.find(t=>t.id === state.thread)?.id || data.threads[0]?.id || '';
  await selectThread(tid);
}
function messageRow(m) {
  const label = {note:'Заметка',user:'Вы',assistant:'Агент',system:'Система'};
  const el = node('article',undefined,'message'); el.dataset.role=m.role;
  el.append(node('strong',Object.hasOwn(label,m.role) ? label[m.role] : 'Сообщение'));
  const dt = new Date(m.ts);
  if (m.ts && !Number.isNaN(dt.valueOf())) el.append(node('time',dt.toLocaleString('ru-RU')));
  el.append(node('p',m.text)); return el;
}
async function selectThread(tid) {
  const seq = ++state.seq;
  state.thread=tid; $('threads').value=tid; updateUrl();
  $('message').value = drafts.get(tid)||'';
  $('history').replaceChildren(); $('compose').hidden=!tid;
  if (!tid) return;
  const t = await api(pathFor('thread',tid));
  if (seq !== state.seq) return;
  $('history').replaceChildren(...t.messages.map(messageRow));
  if (!t.messages.length) $('history').append(node('p','Запишите первую заметку или отправьте вопрос подключённому агенту.','empty'));
  $('history').scrollTop=$('history').scrollHeight;
}
function dialog(kind) {
  state.creating = kind;
  $('create-name').value=''; $('dialog-status').textContent='';
  $('dialog-title').textContent=kind==='project'?'Создание проекта':'Новый диалог';
  $('create-name').maxLength=kind==='project'?80:300;
  $('create').showModal(); $('create-name').focus();
}
document.querySelectorAll('[data-new-project]').forEach(b=>b.onclick=()=>dialog('project'));
document.querySelectorAll('[data-new-thread]').forEach(b=>b.onclick=()=>dialog('thread'));
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
$('cancel').onclick=()=>$('create').close();
$('tool-close').onclick=()=>$('tool-info').close();
$('view-monitor').onclick=()=>tab('monitor');
$('refresh-monitor').onclick=guarded(showMonitor);
setInterval(()=>{if(state.tab==='monitor') guarded(showMonitor)();},5000);
$('tool-catalog').onclick=()=>{
  $('tool-title').textContent='Инструменты';$('tool-hint').textContent='';
  $('catalog-list').replaceChildren(...state.catalog.map(t=>{
    const el=node('section',undefined,'catalog-row');
    el.append(node('h3',t.name),node('small',t.available?'Установлен':'Требуется установка'),node('p',t.hint));
    return el;
  }));
  $('tool-info').showModal();
};
$('projects').onchange=guarded(e=>selectProject(e.target.value));
$('threads').onchange=guarded(e=>selectThread(e.target.value));
$('message').oninput=e=>{ if(state.thread) drafts.set(state.thread,e.target.value); };
$('create-form').onsubmit=guarded(async e=>{
  e.preventDefault();
  const name=$('create-name').value.trim(), kind=state.creating, btn=e.submitter;
  btn.disabled=true;
  try {
    const res=await api('/api/'+kind,kind==='project'?{name}:{project:state.project,title:name});
    $('create').close();
    if (kind==='project') { state.thread=''; tab('overview'); await loadWorkspace(res.id); }
    else { state.thread=res.id; tab('chat'); await selectProject(state.project,false); }
  } catch(err) { $('dialog-status').textContent=err.message; }
  finally { btn.disabled=false; }
});
$('example').onclick=guarded(async e=>{
  const b=e.currentTarget; b.disabled=true;
  try {
    const res=await api('/api/example',{});
    state.thread=''; tab('overview'); await loadWorkspace(res.id);
  } finally { b.disabled=false; }
});
$('add-task').onsubmit=guarded(async e=>{
  e.preventDefault(); const pid=state.project, text=$('task').value.trim(), b=e.submitter; b.disabled=true;
  try { await api('/api/task',{project:pid,text}); if(state.project===pid){$('task').value=''; await selectProject(pid,false);} }
  finally { b.disabled=false; }
});
$('compose').onsubmit=guarded(async e=>{
  e.preventDefault(); const tid=state.thread, action=e.submitter?.value||'note', text=$('message').value.trim();
  const controls=Array.from($('compose').elements);
  if ($('compose').dataset.busy) return;
  $('compose').dataset.busy='1';
  controls.forEach(c=>c.disabled=true);
  if(action==='ask') notify('Агент готовит ответ…');
  try {
    const agent=$('agent').value;
    let key, request;
    if(action==='ask') {
      const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify([tid,agent,text])));
      key='hub-request-'+Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
      request=sessionStorage.getItem(key) || crypto.randomUUID();
      sessionStorage.setItem(key,request);
    }
    const result=await api('/api/'+action,{thread:tid,text,agent,request});
    if (key && !result.running) sessionStorage.removeItem(key);
    notify(result.running?'Запрос уже принят. Обновите диалог, чтобы увидеть результат.':'');
    drafts.delete(tid);
    if(state.thread===tid){ $('message').value=''; await selectThread(tid); }
  } finally {
    delete $('compose').dataset.busy;controls.forEach(c=>c.disabled=false);showTools(state.catalog);
  }
});
const initial=new URL(location.href);
state.project=initial.searchParams.get('project')||'';
state.thread=initial.searchParams.get('thread')||'';
tab(initial.hash.replace('#tab-',''));
guarded(()=>loadWorkspace(state.project))();
