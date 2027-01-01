function captureSearch(expected){
  const fail=(reason,security=false)=>({captureError:reason,security});
  try {
    const u=new URL(location.href), clean=x=>String(x??'').replace(/\s+/g,' ').trim();
    const text=clean(document.body?.innerText),title=clean(document.title);
    if(/just a moment|один момент|attention required|checking your browser|access denied|too many requests|rate limit/i.test(title)||/выполнение проверки безопасности|слишком много запросов/i.test(text)||document.querySelector('#challenge-form,#cf-challenge-running,#challenge-running,#cf-please-wait,iframe[src*="challenges.cloudflare.com"],input[name="cap_sid"],input[name="captcha"],#captcha'))return fail('Проверка безопасности сайта',true);
    if(u.origin!=='https://rutracker.org')return fail('Неожиданный сайт',true);
    if(/\/login\.php/.test(u.pathname)||document.querySelector('form[action*="login.php"] input[type="password"]')&&!document.querySelector('#tor-tbl')&&!/Результатов\s+поиска/i.test(text))return fail('Требуется авторизация',true);
    if(u.pathname!=='/forum/tracker.php')return fail('Не страница поисковой выдачи');
    const offset=Number(u.searchParams.get('start')||0);
    if(u.searchParams.get('nm')!==expected.query||offset!==expected.offset)return fail('URL не соответствует заданию');
    // URL is authoritative; unrelated form fields must not invalidate a result.
    let total=null;
    const match=text.match(/Результатов\s+поиска\s*:\s*([\d][\d\s\u00a0\u202f]*)/i);
    if(match)total=Number(match[1].replace(/\s/g,''));
    const table=document.querySelector('#tor-tbl'), hits=[],seen=new Set();
    for(const tr of table?.querySelectorAll('tr')||[]){
      const a=tr.querySelector('a.torTopic,a.tt-text[href*="viewtopic.php"],a[href*="viewtopic.php?t="]');
      if(!a)continue;
      const cells=Array.from(tr.children).filter(el=>el.tagName==='TD');
      if(cells.length<10)return fail('Неизвестная структура строки результатов');
      const link=new URL(a.href),tid=link.searchParams.get('t');
      if(link.origin!==u.origin||link.pathname!=='/forum/viewtopic.php'||!/^\d+$/.test(tid||''))return fail('Неизвестная ссылка темы');
      if(seen.has(tid))continue;seen.add(tid);
      const cell=(i,sel)=>clean((sel?cells[i].querySelector(sel)||cells[i]:cells[i])?.innerText);
      hits.push({topic_id:tid,title:clean(a.innerText),category:cell(2),author:cell(4,'a'),size:cell(5),seeds:cell(6),leechers:cell(7),downloads:cell(8),published:cell(9),topic_url:`https://rutracker.org/forum/viewtopic.php?t=${tid}`});
    }
    if(!hits.length&&total===null&&/по вашему запросу ничего не найдено|ничего не найдено|не найдено ни одной темы|нет результатов поиска/i.test(text))total=0;
    if(!hits.length&&total!==0)return fail('Не распознаны результаты; пустая выдача не подтверждена');
    if(hits.length&&total===0)return fail('Противоречивая выдача');
    const offsets=[];
    for(const a of document.querySelectorAll('a[href*="start="]')){
      try{const p=new URL(a.href);const n=Number(p.searchParams.get('start'));if(p.origin===u.origin&&p.pathname===u.pathname&&p.searchParams.get('nm')===expected.query&&Number.isSafeInteger(n)&&n>offset)offsets.push(n);}catch{}
    }
    return {schema:2,jid:expected.jid,url:u.href,query:expected.query,offset,total,hits,nextOffset:offsets.length?Math.min(...offsets):null};
  }catch(e){return fail(String(e.message||e));}
}
