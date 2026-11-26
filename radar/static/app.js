const base='/outreach/api/monitor/';
let state={};
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path,body){
  const response=await fetch(base+path,{method:body===undefined?'GET':'POST',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
  const data=await response.json().catch(()=>({}));
  if(!response.ok)throw new Error(data.error||response.statusText);
  return data;
}
function showError(error){$('#status').textContent=error.message;$('#status').className='error'}
function stamp(value){return value?new Date(Number(value)*1000).toLocaleString():''}
function paint(){
  $('#enabled').checked=state.enabled;
  $('#interval').value=state.interval;
  $('#triggers').value=(state.triggers||[]).join('\n');
  $('#stops').value=(state.stops||[]).join('\n');
  $('#chats').innerHTML=state.chats?.map(c=>`<div class="chat"><strong>${esc(c.title)}</strong><div class="muted">${esc(c.error|| (c.enabled?'Monitoring':'Paused'))}${c.last_check?' · checked '+esc(stamp(c.last_check)):''}</div><div class="row"><button class="secondary" data-chat="${c.chat_id}" data-action="toggle">${c.enabled?'Pause':'Resume'}</button><button class="secondary" data-chat="${c.chat_id}" data-action="remove">Remove</button></div></div>`).join('')||'<p class="muted">No groups added yet.</p>';
  $('#hits').innerHTML=state.hits?.map(h=>`<article class="hit"><strong>${h.author_url?`<a href="${esc(h.author_url)}" target="_blank" rel="noopener">${esc(h.author_name)}</a>`:esc(h.author_name)} <span class="badge">in ${esc(h.chat_title)} · ${esc(stamp(h.message_date))}</span></strong><div class="body">${esc(h.body)}</div><div class="row">${h.message_url?`<a href="${esc(h.message_url)}" target="_blank" rel="noopener">Open message</a>`:''}<button class="secondary" data-block="${esc(h.author_key||'')}" data-label="${esc(h.author_name)}">Block author</button></div><div class="muted">Matched: ${esc(h.terms)}</div></article>`).join('')||'<p class="muted">No matches yet.</p>';
}
async function refresh(){
  try{
    const [next,accounts]=await Promise.all([api('state'),fetch('/api/accounts').then(r=>r.json())]);
    state=next;
    $('#account').innerHTML=accounts.accounts.filter(a=>a.connected).map(a=>`<option value="${a.id}">${esc(a.name)}${a.username?' · @'+esc(a.username):''}</option>`).join('');
    $('#status').textContent=`${accounts.accounts.filter(a=>a.connected).length} Telegram account(s) connected`;
    $('#status').className='';paint();
  }catch(error){showError(error)}
}
$('#save-settings').onclick=async()=>{try{await api('settings',{enabled:$('#enabled').checked,interval:Number($('#interval').value)});await refresh()}catch(e){showError(e)}};
$('#save-rules').onclick=async()=>{try{await api('rules',{triggers:$('#triggers').value.split('\n').filter(Boolean),stops:$('#stops').value.split('\n').filter(Boolean),category:$('#category').value});await refresh()}catch(e){showError(e)}};
$('#add-chat').onsubmit=async event=>{event.preventDefault();try{await api('chats',{account_id:Number($('#account').value),target:$('#target').value,category:$('#category').value});$('#target').value='';await refresh()}catch(e){showError(e)}};
$('#run-now').onclick=async()=>{try{await api('run',{});$('#status').textContent='Scan queued';}catch(e){showError(e)}};
$('#refresh').onclick=refresh;
document.addEventListener('click',async event=>{
  const chat=event.target.closest('[data-chat]');
  const block=event.target.closest('[data-block]');
  try{
    if(chat)await api('chats',{chat_id:Number(chat.dataset.chat),action:chat.dataset.action});
    if(block&&block.dataset.block)await api('blocks',{key:block.dataset.block,label:block.dataset.label});
    if(chat||block)await refresh();
  }catch(e){showError(e)}
});
refresh();setInterval(refresh,15000);
