const $ = id => document.getElementById(id)
const token = document.querySelector('meta[name=agora]').content
const names = {gpt:'GPT', opus:'Claude Opus', neon:'Gemini Neon'}
const icons = {
 plus:'M12 5v14M5 12h14', x:'M6 6l12 12M6 18L18 6', menu:'M3 6h18M3 12h18M3 18h18',
 search:'M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0M16 16l6 6',
 moon:'M20 15a9 9 0 0 1-11-11 9 9 0 1 0 11 11Z',stop:'M6 6h12v12H6z',
 panel:'M3 4h18v16H3zM15 4v16',book:'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
 flask:'M9 3h6M10 3v7L4 20h16l-6-10V3M8 14h8',code:'M7 6l-6 6 6 6M17 6l6 6-6 6M14 4l-4 16',
 leaf:'M4 20 15 9M6 18C-2 4 15 8 20 3c1 10-3 19-14 15',up:'M12 20V4m-7 7 7-7 7 7',
 lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3', forward:'M4 19Q4 10 15 10V5l7 7-7 7v-5q-8 0-11 5Z',
 copy:'M9 9h11v12H9zM5 15H3V3h11v2'
}
function el(tag,cls='',txt=''){const e=document.createElement(tag);e.className=cls;e.textContent=txt;return e}
function svg(path,fill='none'){
 const s=document.createElementNS('http://www.w3.org/2000/svg','svg')
 s.setAttribute('viewBox','0 0 24 24');s.setAttribute('aria-hidden','true')
 const p=document.createElementNS(s.namespaceURI,'path')
 for(const [k,v] of Object.entries({d:path,stroke:'currentColor',fill,'stroke-width':'1.7','stroke-linejoin':'round','stroke-linecap':'round'}))p.setAttribute(k,v)
 s.append(p);return s
}
document.querySelectorAll('[data-icon]').forEach(n=>n.prepend(svg(icons[n.dataset.icon])))
function avatar(a){
 const e=el('span','avatar '+a)
 if(a==='opus'){
  const s=svg('M12 2v20M2 12h20M5 5l14 14M5 19 19 5')
  const p=s.firstChild.cloneNode();p.setAttribute('transform','rotate(22.5 12 12)');s.append(p);e.append(s)
 }else if(a==='neon')e.append(svg('M12 2Q14 10 22 12 14 14 12 22 10 14 2 12 10 10 12 2Z','currentColor'))
 else {
  const s=svg('M12 8 8 14l4 2 4-6-4-2M12 8V3q8-2 8 7l-4 2')
  for(let i=1;i<6;i++){const p=s.firstChild.cloneNode();p.setAttribute('transform','rotate('+i*60+' 12 12)');s.append(p)}
  e.append(s)
 }
 return e
}
function button(txt,action,icon){
 const b=el('button','',txt);if(icon)b.prepend(svg(icons[icon]));b.onclick=action;return b
}
const errors={BUSY:'该模型正在回答，请稍候。',PAUSED:'模型已暂停，请在工作台状态中恢复。',STORAGE_LIMIT:'空间不足，已停止写入。',AUTH_REQUIRED:'请先在官方 CLI 登录。',PROFILE_UNVERIFIED:'未能确认轻聊权限，已停止。',INTERRUPTED:'上次运行意外中断。',MODEL_MISMATCH:'模型与已验证版本不符，请重新预检。',OUTPUT_LIMIT:'已达到消息长度上限。',BAD_INPUT:'内容为空或超出 64 KiB，请缩短。',CLI_MISSING:'未找到官方 CLI。',PERMISSION_DENIED:'权限受限，请在 Mac 终端启动服务。',RATE_LIMITED:'已限流，通道暂停。',QUOTA_UNKNOWN:'无法确认订阅额度，已暂停。',QUOTA_EXHAUSTED:'可用额度已耗尽，已暂停。',TIMEOUT:'超过等待时间，已中止。',SUBSCRIPTION_UNVERIFIED:'未能确认个人订阅。'}
function describe(code){return errors[code]||('请求未完成 · '+code)}
async function api(url,body){
 const opts={headers:{'X-Agora':token}}
 if(body!==undefined){opts.method='POST';opts.headers['Content-Type']='application/json';opts.body=JSON.stringify(body)}
 const r=await fetch('/api/'+url,opts)
 if(!r.ok){const err=await r.json().catch(()=>({}));throw Error(r.status===403?'连接已失效，请刷新页面。':describe(err.error||r.status))}
 return r.json()
}
let state,agent='gpt',room=null,title='',before=0,roomBefore=0,seq=0,sending=false,target,connected=false
const drafts=new Map(),key=()=>room||agent
const showError=e=>{$('notice').textContent=e.message}
function controls(){
 const pending=state?.busy[agent]
 $('send').disabled=sending||!connected||!!pending||!!state?.paused[agent]||!$('input').value.trim()
 $('stop').disabled=!state||!Object.keys(state.busy).length
 $('input').placeholder=pending?'该模型正在回答，可先起草下一条…':'输入问题，Shift + Enter 换行'
 $('confirm').disabled=sending||!connected||!!state?.busy[target]||!!state?.paused[target]
}
function closePanels(){
 document.body.classList.remove('showNav','showInfo');$('shade').hidden=true
}
function choose(a,id=null,t=''){
 drafts.set(key(),$('input').value);agent=a;room=id;title=t;before=0
 $('input').value=drafts.get(key())||'';$('notice').textContent='';$('list').replaceChildren()
 closePanels();draw();refresh(true);$('input').focus()
}
function draw(){
 if(!state)return
 $('mode').textContent=state.live?'订阅模式':'离线演示'
 $('foot').textContent=state.live?'发送会使用所选模型的额度 · 请确认已关闭额外付费':'演示回复由本机生成 · 退出服务后清空'
 $('current').textContent=title||'新建对话'
 $('hero').replaceChildren(avatar(agent))
 $('writer').replaceChildren(avatar(agent),names[agent])
 $('intro').textContent='与 '+names[agent]+' 私聊，或将回答转给另一个模型评审。'
 $('welcome').hidden=!!room;$('messages').hidden=!room
 $('providers').replaceChildren();$('channels').replaceChildren()
 for(const a in names){
  const b=button(names[a],()=>choose(a));b.prepend(avatar(a));b.disabled=a==='neon'
  if(a===agent)b.className='active'
  const flag=a==='neon'?'待接入':state.paused[a]?'已暂停':state.busy[a]?'生成中':''
  if(flag)b.append(el('span','tag',flag))
  $('providers').append(b)
  const c=el('div','channel'),name=el('div','',names[a])
  name.append(el('small','',({auto:'CLI 默认模型',opus:'Opus 默认版本'})[state.models[a]]||state.models[a]||'需要 agy CLI'));c.append(avatar(a),name)
  if(state.paused[a])c.append(button('恢复',async()=>{try{await api('reset?agent='+a,{});refresh()}catch(e){showError(e)}}))
  else c.append(el('span','tag'+(a==='neon'?' off':''),flag||(state.live?'按需启动':'演示')))
  $('channels').append(c)
 }
 const recent=$('recent');recent.replaceChildren()
 if(roomBefore)recent.append(button('返回最新',()=>{roomBefore=0;refresh()}))
 for(const r of state.rooms){
  const b=button('',()=>choose(r.agent,r.id,r.title));b.title=r.title
  b.append(el('i',r.agent),el('span','',(state.busy[r.agent]===r.id?'生成中 · ':'')+r.title))
  if(r.id===room)b.className='active';recent.append(b)
 }
 if(!state.rooms.length)recent.append(el('p','',$('filter').value?'未找到匹配的对话':'发送消息后，记录会出现在这里。'))
 if(state.older)recent.append(button('更早的对话',()=>{roomBefore=state.rooms.at(-1).updated;refresh()}))
 $('busy').textContent=Object.keys(state.busy).length+' / 2'
 $('rss').textContent=state.peak+' MB';$('used').textContent=state.size+' / 500 MB'
 $('meter').value=state.size;$('meter').classList.toggle('warn',state.size>=425)
 $('free').textContent='磁盘可用 '+state.free+' GiB · 保留 5 GiB'
 controls()
}
function forward(turn){
 target=agent==='gpt'?'opus':'gpt'
 $('destination').textContent='新会话 · '+names[agent]+' → '+names[target]
 $('preview').value='转发内容（来自 '+names[agent]+'）\n\n原问题：\n'+turn.prompt+'\n\n回答：\n'+turn.answer
 controls();$('forward').showModal()
}
function render(turn){
 const a=el('article'),by=el('div','by'),answer=el('div','answer')
 by.append(avatar(agent),names[agent])
 turn.answer.split('```').forEach((part,i)=>answer.append(i%2?el('pre','',part):document.createTextNode(part)))
 if(turn.status==='streaming')answer.append(el('span','',turn.answer?' ▍':'正在等待回复…'))
 if(turn.status==='cancelled')answer.append(el('small','',' 已停止'))
 if(turn.status==='error')answer.append(el('div','error',describe(turn.error)))
 const actions=el('div','actions'),u=JSON.parse(turn.usage||'null')
 if(turn.duration!=null){
  const info=[(turn.duration/1000).toFixed(2)+' 秒']
  if(state.live&&turn.model)info.unshift(turn.model)
  if(u)info.push('输入 '+(u.input??'—'),'输出 '+(u.output??'—'),'缓存 '+(u.cached??'—'))
  const quota=JSON.parse(turn.quota||'null')
  if(quota?.primary!=null)info.push('发送前窗口累计已用 '+quota.primary+'%')
  actions.append(el('small','',info.join(' · ')))
 }
 if(turn.status==='streaming')actions.append(button('停止生成',()=>stop(room),'stop'))
 if(turn.answer)actions.append(button('复制',async e=>{const b=e.currentTarget;try{await navigator.clipboard.writeText(turn.answer);b.textContent='已复制'}catch{$('notice').textContent='复制失败，请手动选择文字。'}},'copy'))
 if(turn.status==='done')actions.append(button('询问其他模型',()=>forward(turn),'forward'))
 if(['error','cancelled'].includes(turn.status))actions.append(button('重新编辑',()=>{$('input').value=turn.prompt;controls();$('input').focus()}))
 a.append(el('div','question',turn.prompt),by,answer,actions);return a
}
async function refresh(force=false){
 const id=++seq
 try{
  const [s,h]=await Promise.all([api('state?q='+encodeURIComponent($('filter').value)+'&before='+roomBefore),room?api('history/'+room+'?before='+before):null])
  if(id!==seq)return
  state=s;draw()
  if(h){
   const chat=$('chat'),bottom=chat.scrollHeight-chat.scrollTop-chat.clientHeight<70
   $('prev').hidden=!h.older;$('latest').hidden=!before
   $('prev').onclick=()=>{before=h.items[0].id;refresh(true)}
   $('list').replaceChildren(...h.items.map(render))
   if(force||bottom)chat.scrollTop=chat.scrollHeight
  }
 }catch(e){if(id===seq)showError(e)}
}
async function submit(a,r,prompt,transfer=false){
 if(sending||!state||!prompt.trim())return
 if(state.live&&!sessionStorage.getItem('approved-'+token)){
  if(!confirm('将通过本机官方 CLI 向所选服务发送内容并使用额度。请确认账号已关闭额外付费。继续吗？'))return
  sessionStorage.setItem('approved-'+token,'yes')
 }
 const original=key();sending=true;controls()
 try{
  const result=await api('send',{agent:a,room:r,prompt})
  if(transfer)$('forward').close()
  else if(original===key()&&$('input').value===prompt)$('input').value=''
  if(original===key()){
   roomBefore=0;$('filter').value=''
   choose(a,result.room,r?title:prompt.trim().replace(/\s+/g,' ').slice(0,46))
  }
 }catch(e){if(transfer)alert(e.message);else showError(e)}
 finally{sending=false;controls()}
}
async function stop(id){try{await api('stop'+(id?'?room='+id:''),{});refresh()}catch(e){showError(e)}}
$('form').onsubmit=e=>{e.preventDefault();if(!$('send').disabled)submit(agent,room,$('input').value)}
$('input').oninput=controls
$('input').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();$('form').requestSubmit()}}
$('stop').onclick=()=>stop()
$('confirm').onclick=()=>submit(target,null,$('template').value+'\n\n'+$('preview').value,true)
$('close').onclick=()=>$('forward').close()
$('new').onclick=()=>choose(agent)
$('latest').onclick=()=>{before=0;refresh(true)}
let timer
$('filter').oninput=()=>{roomBefore=0;clearTimeout(timer);timer=setTimeout(()=>refresh(),180)}
document.querySelectorAll('[data-text]').forEach(b=>b.onclick=()=>{$('input').value=b.dataset.text;controls();$('input').focus()})
$('menu').onclick=()=>{document.body.classList.add('showNav');$('shade').hidden=false}
$('closeNav').onclick=$('shade').onclick=closePanels
$('panel').onclick=$('closeInfo').onclick=()=>{
 if(innerWidth>1100)document.body.classList.toggle('compact')
 else if(document.body.classList.contains('showInfo'))closePanels()
 else{document.body.classList.add('showInfo');$('shade').hidden=false}
}
addEventListener('resize',closePanels)
document.documentElement.classList.toggle('dark',localStorage.getItem('theme')==='dark')
$('theme').onclick=()=>localStorage.setItem('theme',document.documentElement.classList.toggle('dark')?'dark':'light')
function connect(){
 const ws=new WebSocket('ws://'+location.host+'/events')
 ws.onopen=()=>ws.send(token)
 ws.onmessage=()=>{connected=true;$('dot').className='on';$('link').textContent='本机已连接';refresh()}
 ws.onclose=e=>{
  connected=false;controls();$('dot').className=''
  if(e.code===1008){$('link').textContent='请刷新页面';$('notice').textContent='本机服务已重启，请刷新页面。';return}
  $('link').textContent='正在重连';setTimeout(connect,2500)
 }
}
refresh();connect()
