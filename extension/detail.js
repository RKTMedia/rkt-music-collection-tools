function captureDetail(expected){
  const fail=(reason,security=false)=>({captureError:reason,security});
  try{
    const u=new URL(location.href), title=document.title||'', page=document.body?.innerText||'';
    if(/just a moment|один момент|attention required|checking your browser|access denied|too many requests|rate limit/i.test(title)||/выполнение проверки безопасности|слишком много запросов/i.test(page)||document.querySelector('#challenge-form,#cf-challenge-running,iframe[src*="challenges.cloudflare.com"],input[name="captcha"],#captcha'))return fail('Проверка безопасности сайта',true);
    if(u.origin!=='https://rutracker.org'||/\/login\.php/.test(u.pathname))return fail('Проверьте доступ и авторизацию',true);
    if(u.pathname!=='/forum/viewtopic.php'||u.searchParams.get('t')!==expected.topic_id||Number(u.searchParams.get('start')||0)!==0)return fail('URL не соответствует заданию');
    const post=document.querySelector('.post_body,.post-body');
    if(!post){if(document.querySelector('form[action*="login.php"] input[type="password"]'))return fail('Требуется авторизация',true);return fail('Первый пост не найден');}
    const clean=x=>String(x??'').replace(/\u00a0/g,' ').trim();
    // Read text already in the DOM, including collapsed spoilers. No network requests or attachment downloads.
    function text(el,skipSpoilers=false){let out='';function walk(n){if(n.nodeType===3){out+=n.nodeValue;return;}if(n.nodeType!==1)return;
      if(n.matches('script,style,iframe,img,button,video,audio,input')||(skipSpoilers&&n.matches('.sp-wrap,.spoiler,details')))return;
      if(n.tagName==='BR'){out+='\n';return;}
      const block=/^(DIV|P|PRE|LI|TR|SECTION|H[1-6]|BLOCKQUOTE|TABLE|UL|OL)$/.test(n.tagName);if(block)out+='\n';for(const c of n.childNodes)walk(c);if(block)out+='\n';}
      walk(el);return clean(out.replace(/\r/g,'').replace(/[ \t]+\n/g,'\n').replace(/\n{3,}/g,'\n\n'));}
    const body=text(post,true), metadata={}, max=180000;let truncated=false;
    const cap=(s,n=max)=>{if(s.length>n)truncated=true;return s.slice(0,n);};
    const labels={genre:'Жанр',media:'Носитель',year:'Год(?: выпуска| издания)?',label:'Лейбл',country:'Страна(?:[- ]производитель)?',codec:'Аудио ?кодек|Кодек',rip_type:'Тип рипа|Тип записи',recording_format:'Формат записи',distribution_format:'Формат раздачи|Разрядность\/частота',duration:'Продолжительность',catalog:'Каталожный номер|Каталог|Catalog(?: number)?',source:'Источник(?: оцифровки)?',vinyl_condition:'Код класса состояния винила|Состояние винила',turntable:'Устройство воспроизведения',cartridge:'Головка звукоснимателя',preamp:'Предварительный усилитель',adc:'АЦП',software:'Программа[- ]оцифровщик',processing:'Обработка',mastering:'Мастеринг|Mastering',bitrate:'Битрейт',edition:'Издание'};
    for(const [k,v] of Object.entries(labels)){const m=body.match(new RegExp('(?:^|\\n)\\s*(?:'+v+')\\s*:\\s*([^\\n]+)','i'));if(m)metadata[k]=cap(clean(m[1]),2000);}
    const header=body.split('\n').find(x=>x.trim())||'';
    const catalog=header.match(/\([^()]*?\s[-–]\s([A-Z0-9][A-Z0-9 .-]{3,30})\)\s*$/i);
    if(catalog&&!metadata.catalog)metadata.catalog_from_heading=catalog[1].trim();
    const spoilers=[], dr=[],eac=[], track=[], evidence=[];let evidenceSize=0;
    const trackMatch=body.match(/(?:^|\n)\s*(?:Трек[- ]?лист|Track\s*list)\s*:\s*([\s\S]*?)(?=\n\s*(?:Источник|Код класса|Устройство|Доп\.? информация|Обработка|Лог|Спектр|Состав|DR\b)\s*[^\n]*:|$)/i);if(trackMatch)track.push(cap(clean(trackMatch[1]),30000));
    function logs(s,h=''){if(/Official\s+DR\s+value|Dynamic Range Meter|^\s*DR\d+\s+[-+\d.]+\s+dB/m.test(s))dr.push(cap(s));if(/Exact Audio Copy|EAC extraction logfile|AccurateRip|CUETools DB Plugin/i.test(s))eac.push(cap(s));if(/трек.?лист|track.?list/i.test(h))track.push(cap(s,30000));}
    logs(body);
    for(const sp of post.querySelectorAll('.sp-wrap,.spoiler,details')){const head=sp.querySelector('.sp-head,.spoiler-title,summary');const content=sp.querySelector('.sp-body,.spoiler-body')||sp;const h=cap(clean(head?.textContent||''),300),s=text(content);
      logs(s,h);if(evidenceSize<160000){const part=cap(s,Math.min(30000,160000-evidenceSize));evidence.push({title:h,text:part});evidenceSize+=part.length;}else if(s)truncated=true;spoilers.push({title:h,kind:/Official\s+DR\s+value|Dynamic Range Meter/i.test(s)?'dr':/Exact Audio Copy|AccurateRip/i.test(s)?'eac':/трек.?лист|track.?list/i.test(h)?'tracklist':'other',text_length:s.length,has_images:!!content.querySelector('img')});
    }
    const refs=[];for(const a of post.querySelectorAll('a[href]')){try{const x=new URL(a.href);if(x.protocol==='https:'&&/^(www\.)?(discogs\.com|musicbrainz\.org|dr\.loudness-war\.info|loudness-war\.info)$/.test(x.hostname))refs.push(x.href);}catch{}}
    const author=post.closest('table')?.querySelector('.nick,.post-author,.username')?.textContent||'';
    // Metadata only: inspect links already rendered; never click, fetch, or download.
    const delivery={download_url:'',magnet_uri:'',info_hash:'',total_size:'',torrent_status:'',seeders:'',leechers:'',file_list_text:'',file_list_state:'not_loaded',link_state:'not_found'};
    const dl=[], magnets=new Set(), magnetLinks=new Map();
    const anchors=Array.from(document.querySelectorAll('a[href]'));
    for(const a of anchors){
      try{
        const x=new URL(a.getAttribute('href'),u.href);
        if(x.origin===u.origin && x.pathname==='/forum/dl.php' && x.searchParams.getAll('t').length===1 && x.searchParams.get('t')===expected.topic_id){dl.push(a);delivery.download_url=x.origin+x.pathname+'?t='+expected.topic_id;}
      }catch{}
    }
    const table=dl[0]?.closest('table');
    for(const a of anchors){
      try{
        const x=new URL(a.getAttribute('href'),u.href);
        if(x.protocol==='magnet:' && (table?table.contains(a):post.contains(a)))for(const xt of x.searchParams.getAll('xt')){
          const m=xt.match(/^urn:btih:([a-f0-9]{40}|[a-z2-7]{32})$/i);
          if(m){let h=m[1].toUpperCase();if(h.length===32){let bits=0,v=0,hex='';for(const c of h){v=(v<<5)|'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c);bits+=5;if(bits>=8){bits-=8;hex+=((v>>bits)&255).toString(16).padStart(2,'0');}}h=hex;}h=h.toLowerCase();magnets.add(h);const prev=magnetLinks.get(h);if(!prev || x.searchParams.getAll('tr').length>new URL(prev).searchParams.getAll('tr').length)magnetLinks.set(h,x.href);}
        }
      }catch{}
    }
    if(magnets.size===1){delivery.info_hash=[...magnets][0];delivery.magnet_uri=magnetLinks.get(delivery.info_hash);}
    delivery.link_state=magnets.size>1?'ambiguous_magnet':delivery.download_url||delivery.magnet_uri?'found':'not_found';
    // Only read values from the download table or explicit labelled counters.
    if(table)for(const tr of table.querySelectorAll('tr')){
      const cells=Array.from(tr.children).filter(e=>e.matches('td,th'));if(cells.length<2)continue;
      const key=clean(cells[0].textContent).replace(/:\s*$/,'');const val=clean(cells[1].textContent);
      if(/^Размер$/i.test(key)){const m=val.match(/\d[\d.,\s]*\s*(?:[KMGT]i?B|[КМГТ]Б|bytes?)\b/i);if(m)delivery.total_size=clean(m[0]);}
      if(/^Статус$/i.test(key))delivery.torrent_status=val.slice(0,200);
    }
    for(const [key,rx] of [['seeders',/Сиды\s*:\s*(\d[\d ,.]*)/i],['leechers',/Личи\s*:\s*(\d[\d ,.]*)/i]]){const m=page.match(rx);if(m)delivery[key]=m[1].replace(/\D/g,'');}
    // These are optional DOM containers; an unopened AJAX file list is not an empty list.
    const fileList=document.querySelector('#file-list,#filelist,#tor-filelist,#torrent-filelist,.torrent-file-list,.tor-filelist');
    if(fileList){const txt=text(fileList);if(txt&&!/^(?:Список файлов|Загрузка\.?\.?\.?|загружается\.?\.?\.?|Loading\.?\.?\.?)$/i.test(txt)){delivery.file_list_text=cap(txt,100000);delivery.file_list_state=txt.length>100000?'truncated':'present';}}
    return {schema:2,raw_post_text:cap(body),spoiler_evidence:evidence,delivery,topic_id:expected.topic_id,url:u.href,title:clean(document.querySelector('#topic-title,h1.maintitle,h1')?.textContent||expected.title||title),author:clean(author),post_confirmed:true,metadata,tracklist:cap([...new Set(track)].join('\n\n'),60000),dr_log:cap([...new Set(dr)].join('\n\n')),eac_log:cap([...new Set(eac)].join('\n\n')),external_refs:[...new Set(refs)].slice(0,100),spoilers:spoilers.slice(0,100),truncated};
  }catch(e){return fail(String(e.message||e));}
}

// Refresh only an existing selected source. Never invent tracker addresses.
async function captureSource(expected){
  const fail=(reason,security=false)=>({captureError:reason,security});
  try{
    const u=new URL(location.href),page=document.body?.innerText||'',title=document.title||'';
    if(/just a moment|один момент|attention required|checking your browser|access denied|too many requests|rate limit/i.test(title)||/выполнение проверки безопасности|слишком много запросов/i.test(page)||document.querySelector('#challenge-form,#cf-challenge-running,iframe[src*="challenges.cloudflare.com"],input[name="captcha"],#captcha'))return fail('Проверка безопасности сайта',true);
    if(u.origin!=='https://rutracker.org'||u.pathname!=='/forum/viewtopic.php'||u.searchParams.get('t')!==expected.topic_id||Number(u.searchParams.get('start')||0)!==0)return fail('URL не соответствует заданию');
    if(!document.querySelector('.post_body,.post-body'))return fail('Первый пост не найден; проверьте доступ',true);
    let link=null;
    const anchors=Array.from(document.querySelectorAll('a[href]'));
    for(const a of anchors){try{const x=new URL(a.getAttribute('href'),u.href);if(x.origin===u.origin&&x.pathname==='/forum/dl.php'&&x.searchParams.getAll('t').length===1&&x.searchParams.get('t')===expected.topic_id){link=a;break;}}catch{}}
    const payload={schema:2,topic_id:expected.topic_id,url:expected.url};
    let reason='Ссылка .torrent отсутствует';
    if(link){
      try{
        // Request the actual attachment only through the user's current authorized browser session.
        const response=await fetch(link.href,{credentials:'same-origin',mode:'same-origin',cache:'no-store',signal:AbortSignal.timeout(20000)});
        if([401,403,429].includes(response.status)||/\/login\.php(?:\?|$)/i.test(response.url))return fail('Доступ к источнику: HTTP '+response.status+'. Проверьте авторизацию.',true);
        if(!response.ok)throw Error('HTTP '+response.status);
        if(/text\/html/i.test(response.headers.get('Content-Type')||''))return fail('Вместо .torrent получена HTML-страница. Проверьте вкладку и авторизацию.',true);
        const limit=16*1024*1024;
        if(Number(response.headers.get('Content-Length')||0)>limit)throw Error('Файл превышает лимит');
        const bytes=new Uint8Array(await response.arrayBuffer());
        if(bytes.length>limit||bytes[0]!==100)throw Error('Ответ не является .torrent');
        let binary='';for(let i=0;i<bytes.length;i+=16384)binary+=String.fromCharCode(...bytes.subarray(i,i+16384));
        return {...payload,kind:'torrent',data:btoa(binary)};
      }catch(e){reason='Не удалось получить .torrent: '+String(e.message||e);}
    }
    const table=link?.closest('table'),post=document.querySelector('.post_body,.post-body');
    const magnets=[];
    for(const a of anchors){try{const x=new URL(a.getAttribute('href'),u.href);if(x.protocol==='magnet:'&&(table?table.contains(a):post.contains(a))&&x.searchParams.getAll('tr').length&&x.searchParams.getAll('xt').some(v=>/^urn:btih:(?:[a-f0-9]{40}|[a-z2-7]{32})$/i.test(v)))magnets.push(x.href);}catch{}}
    const unique=[...new Set(magnets)];
    if(unique.length===1)return {...payload,kind:'magnet',magnet:unique[0]};
    return fail(reason+(unique.length>1?'; неоднозначная magnet-ссылка':'; полный magnet отсутствует'));
  }catch(e){return fail(String(e.message||e));}
}
