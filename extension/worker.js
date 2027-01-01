importScripts('search.js','detail.js');
const BASE='http://127.0.0.1:8765', sleep=ms=>new Promise(r=>setTimeout(r,ms));
let busy=false;
async function api(path,body){let error;for(let i=0;i<3;i++){try{const r=await fetch(BASE+path,{cache:'no-store',signal:AbortSignal.timeout(['/export','/sources/capture','/sources/submit','/sources/check'].includes(path)?90000:15000),...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});if(!r.ok)throw Error('API '+r.status+': '+await r.text());return await r.json();}catch(e){if(e.message.startsWith('API '))throw e;error=e;if(i<2)await sleep(1000*(i+1));}}throw Error('Нет ответа '+BASE+path+': '+error.message);}
async function get(){return (await chrome.storage.local.get('unifiedJob')).unifiedJob||{};}
async function put(j){await chrome.storage.local.set({unifiedJob:j});}
async function running(j){const x=await get();return x.running&&x.runId===j.runId;}
async function stop(message){const j=await get();await put({...j,running:false,message});await chrome.alarms.clear('resume');}
function samePage(url,n,mode){try{const u=new URL(url),v=new URL(n.url);return u.origin===v.origin&&u.pathname===v.pathname&&(mode==='search'?u.searchParams.get('nm')===n.query&&Number(u.searchParams.get('start')||0)===n.offset:u.searchParams.get('t')===n.topic_id&&Number(u.searchParams.get('start')||0)===0);}catch{return false;}}
function counts(s){return Object.entries(s).map(([k,v])=>`${k}: ${v}`).join(' | ');}
async function advance(j){if(!await running(j))return;const n=await api('/'+j.mode+'/next');if(!await running(j))return;if(!n.url){await stop('Очередь завершена. '+counts(n.stats));await api('/export',{});return;}
  await put({...j,current:n,started:Date.now(),message:counts(n.stats)+'\n'+(n.query||n.title)});await chrome.tabs.update(j.tab,{url:n.url});}
async function defer(j,reason){if(!await running(j))return;await api('/'+j.mode+'/defer',j.mode==='search'?{jid:j.current.jid,offset:j.current.offset,reason}:{topic_id:j.current.topic_id,reason});await sleep(j.mode==='sources'?5000+Math.floor(Math.random()*5001):4000);await advance(j);}
async function tick(tab){if(busy)return;busy=true;try{const j=await get();if(!j.running||j.tab!==tab)return;if(!j.current){await advance(j);return;}const n=j.current,t=await chrome.tabs.get(tab);
  if(/just a moment|один момент|access denied|too many requests|checking your browser|rate limit/i.test(t.title||'')){await stop('Проверка доступа сайта. Проверьте вкладку.');return;}
  if(t.status!=='complete'){if(Date.now()-j.started>90000)await defer(j,'Тайм-аут загрузки');return;}
  if(!samePage(t.url,n,j.mode)){if(Date.now()-j.started<5000)return;await stop('Неожиданная страница. Проверьте доступ и авторизацию.');return;}
  let result,reason='';for(let i=0;i<(j.mode==='sources'?1:3);i++){if(!await running(j))return;try{const [x={}]=await chrome.scripting.executeScript({target:{tabId:tab},func:j.mode==='search'?captureSearch:j.mode==='sources'?captureSource:captureDetail,args:[n]});result=x.result;reason=result?.captureError||'Нет снимка';if(result?.security){await stop('Остановлено: '+reason);return;}if(result?.schema===2)break;}catch(e){reason=e.message;result=null;}if(j.mode!=='sources'&&i<2)await sleep(1500);}
  if(!await running(j))return;if(result?.schema!==2){await defer(j,reason);return;}try{await api('/'+j.mode+'/capture',result);}catch(e){if(!e.message.startsWith('API 400:'))throw e;await defer(j,e.message);return;}
  await sleep(j.mode==='search'?3000:j.mode==='sources'?5000+Math.floor(Math.random()*5001):5000);await advance(j);
}catch(e){await stop('Остановлено: '+e.message);}finally{busy=false;const current=await get();if(current.running&&current.tab===tab){try{const t=await chrome.tabs.get(tab);if(t.status==='complete'&&current.current&&current.started!==undefined&&samePage(t.url,current.current,current.mode))setTimeout(()=>void tick(tab),1000);}catch{}}}}

async function storedSource(n){
  const fail=(reason,security=false)=>({captureError:reason,security});
  try{
    const u=new URL(n.download_url), page=new URL(n.url);
    if(u.origin!==page.origin||u.protocol!=='https:'||u.pathname!=='/forum/dl.php'||u.searchParams.getAll('t').length!==1||u.searchParams.get('t')!==n.topic_id)return fail('Сохранённый адрес источника отсутствует или не соответствует карточке');
    if(typeof document!=='undefined'&&(/just a moment|один момент|access denied|too many requests|checking your browser/i.test(document.title||'')||document.querySelector('#challenge-form,#cf-challenge-running,iframe[src*="challenges.cloudflare.com"],input[name="captcha"],#captcha')))return fail('Проверка доступа сайта. Проверьте вкладку Chrome.',true);
    const r=await fetch(u.href,{credentials:'include',cache:'no-store',signal:AbortSignal.timeout(20000)});
    if([401,403,429].includes(r.status)||/\/login\.php(?:\?|$)/i.test(r.url))return fail('Источник недоступен: HTTP '+r.status+'. Проверьте авторизацию в Chrome.',true);
    if(!r.ok)return fail('HTTP '+r.status+' при получении источника');
    if(/text\/html/i.test(r.headers.get('Content-Type')||''))return fail('Вместо файла получена HTML-страница. Проверьте авторизацию; при необходимости используйте восстановление через карточки.',true);
    const limit=16*1024*1024;
    if(Number(r.headers.get('Content-Length')||0)>limit)return fail('Файл превышает лимит');
    const bytes=new Uint8Array(await r.arrayBuffer());
    if(bytes.length>limit||bytes[0]!==100)return fail('Ответ не является .torrent');
    let binary='';for(let i=0;i<bytes.length;i+=16384)binary+=String.fromCharCode(...bytes.subarray(i,i+16384));
    return {schema:2,topic_id:n.topic_id,url:n.url,kind:'torrent',data:btoa(binary)};
  }catch(e){return fail('Не удалось получить источник: '+String(e.message||e));}
}
async function fromStoredAddress(n){
  // Use the existing authenticated site's tab if available; no navigation is performed.
  if(n.download_url&&n.url){
    const origin=new URL(n.url).origin;
    const tabs=await chrome.tabs.query({url:origin+'/*'});
    const tab=tabs.find(t=>t.status==='complete'&&t.id!==undefined);
    if(tab){
      try{const [x={}]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:storedSource,args:[n]});if(x.result)return x.result;}catch(e){/* An unavailable tab is not required for extension fetch. */}
    }
  }
  return storedSource(n);
}
async function directTick(){
  if(busy)return;busy=true;
  try{
    const j=await get();if(!j.running||!j.direct)return;
    const n=await api('/sources/next_download');if(!await running(j))return;
    if(!n.url&&!n.ready){
      await api('/task/start',{mode:'download'});await stop('Источники обработаны. '+counts(n.stats)+'; синхронизация qBittorrent.');return;
    }
    await put({...j,current:n,message:counts(n.stats)+'\n'+(n.ready?'Передача в qBittorrent: ':'Получение источника: ')+n.title});
    if(!n.ready){
      const r=await fromStoredAddress(n);if(!await running(j))return;
      if(r.security){await stop(r.captureError);return;}
      if(r.schema!==2)await api('/sources/defer',{topic_id:n.topic_id,reason:r.captureError});
      else{
        try{await api('/sources/capture',r);}catch(e){if(!e.message.startsWith('API 400:'))throw e;await api('/sources/defer',{topic_id:n.topic_id,reason:e.message});}
        // Next iteration prioritizes this newly restored source before further retrieval.
      }
    }else{
      const r=await api('/sources/submit',{topic_id:n.topic_id});
      if(await running(j))await put({...j,current:n,message:n.title+'\nqBittorrent: '+r.state+(r.detail?' · '+r.detail:'')});
    }
    // One network retrieval at a time; submitting a local file does not revisit the site.
    if(!n.ready)await sleep(5000+Math.floor(Math.random()*5001));
  }catch(e){await stop('Остановлено: '+e.message);}
  finally{busy=false;const j=await get();if(j.running&&j.direct)setTimeout(()=>void directTick(),500);}
}

chrome.runtime.onMessage.addListener((m,s,reply)=>{(async()=>{
  if(m.action==='stop'){await stop('Остановлено пользователем.');await api('/task/stop',{});return;}
  if(!['start','retry'].includes(m.action))return;
  if(busy||(await get()).running)throw Error('Сначала остановите текущий сбор.');
  busy=true;try{const h=await api('/health');if(h.version!=='0.10.5')throw Error('Запустите start.cmd версии 0.10.5.');await api('/mode',{mode:m.mode});
  if(m.mode==='download'){
    await api('/sources/check',{});
    if(m.action==='retry')await api('/sources/retry',{});
    const j={mode:'download',direct:true,runId:crypto.randomUUID(),running:true,message:'Stage 3: запуск'};await put(j);await chrome.alarms.create('resume',{periodInMinutes:0.5});setTimeout(()=>void directTick(),100);return;
  }
  if(m.mode==='audit'){await api('/task/start',{mode:m.mode,root:m.root||''});await put({running:false,mode:m.mode,message:'Локальный этап запущен. Статус на панели.'});return;}
  if(m.action==='retry')await api('/'+m.mode+'/retry',{});
  const old=await get();let tab;try{if(old.tab){const t=await chrome.tabs.get(old.tab);if(t.url==='about:blank'||t.url?.startsWith('https://rutracker.org/forum/'))tab=t;}}catch{}
  if(!tab)tab=await chrome.tabs.create({url:'about:blank',active:false});
  const j={mode:m.mode,tab:tab.id,runId:crypto.randomUUID(),running:true,message:'Запуск'};await put(j);await chrome.alarms.create('resume',{periodInMinutes:0.5});await advance(j);setTimeout(()=>void tick(tab.id),1000);
  }catch(e){await stop('Остановлено: '+e.message);throw e;}finally{busy=false;}
})().then(()=>reply({ok:true}),e=>reply({error:e.message}));return true;});
chrome.tabs.onUpdated.addListener((tab,c)=>{if(c.status==='complete')void tick(tab);});
chrome.alarms.onAlarm.addListener(async a=>{if(a.name==='resume'){const j=await get();if(j.running){if(j.direct)await directTick();else await tick(j.tab);}}});
chrome.tabs.onRemoved.addListener(async tab=>{if((await get()).tab===tab)await stop('Вкладка закрыта. Прогресс сохранён.');});
chrome.runtime.onStartup.addListener(async()=>{if((await get()).running)await stop('Chrome перезапущен. Нажмите Продолжить.');});

chrome.runtime.onInstalled.addListener(async()=>{if((await get()).running)await stop("Расширение обновлено. Выберите этап и нажмите Продолжить.");});
