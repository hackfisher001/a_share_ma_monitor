'use strict';
const $=id=>document.getElementById(id), all=sel=>Array.from(document.querySelectorAll(sel));
const strings={
 title:'发言归档|發言歸檔|Archive',desc:'Terry 在美股与加密资产频道的发言，按时间归档。|Terry 在美股與加密資產頻道的發言，按時間歸檔。|Terry’s messages from the US stocks and crypto channels.',
 groups:'频道分组|頻道分組|Channels',notify:'飞书推送|飛書推送|Feishu alerts',timeline:'时间轴目录|時間軸目錄|Timeline',monthly:'月|月|Month',daily:'日|日|Day',
 posts:'消息总数|訊息總數|Messages',count:'频道|頻道|Channels',span:'跨度|跨度|Months',media:'配图|配圖|Images',
 updated:'原站更新|原站更新|Source updated',last:'最近检查|最近檢查|Last checked',active:'已开启|已開啟|Enabled',stale:'更新延迟|更新延遲|Delayed',
 alerts:'原站收录新发言后，逐条推送到飞书。页面筛选只影响浏览。|原站收錄新發言後，逐條推送到飛書。頁面篩選只影響瀏覽。|Every new archived message is sent to Feishu. Filters only affect this view.',
 detail:'此页同步 OnlyTerry 公开归档，来源为 Telegram 群内的美股和加密资产话题。每 2 分钟检查一次，原站通常每小时更新。时间均为北京时间。\n\n标签按 Terry 本人文字自动识别，供检索使用。挂单与意向不代表成交，图片内容未参与分类。请结合原文和回复判断。|本頁同步 OnlyTerry 公開歸檔，來源是 Telegram 群內的美股與加密資產話題。每 2 分鐘檢查一次，原站通常每小時更新。時間均為北京時間。\n\n標籤只根據 Terry 的文字自動辨識。掛單與意向不代表成交，圖片未參與分類。請結合原文與回覆判斷。|This page checks OnlyTerry’s public Telegram archive every two minutes. Its source usually updates hourly. Times are UTC+8.\n\nLabels are based on Terry’s words, not trade confirmations. Images and replies are not classified.',
 about:'关于归档|關於歸檔|About',theme:'切换明暗主题|切換明暗主題|Switch theme',close:'关闭|關閉|Close',
 search:'搜索消息、股票代码或回复…|搜尋訊息、股票代碼或回覆…|Search messages, tickers or replies…',all:'全部频道|全部頻道|All channels',session2:'Crypto|Crypto|Crypto',session3:'美股|美股|US stocks',
 any:'全部发言|全部發言|All posts',trades:'买卖记录|買賣紀錄|Trades',buy:'买入|買入|Buy',sell:'卖出|賣出|Sell',trade:'期权与其他交易|期權與其他交易|Options & other trades',plan:'挂单与计划|掛單與計劃|Orders & plans',view:'持仓与观点|持倉與觀點|Positions & views',images:'有图|有圖|Images',
 new:'新 → 旧|新 → 舊|Newest first',old:'旧 → 新|舊 → 新|Oldest first',copy:'复制本条内容|複製本條內容|Copy message',link:'复制链接|複製連結|Copy link',ok:'已复制|已複製|Copied',manual:'请手动复制|請手動複製|Copy manually',
 empty:'没有匹配的发言|沒有符合的發言|No matching posts',reset:'清除筛选|清除篩選|Reset filters',load:'加载更多|載入更多|Load more',done:'已全部显示|已全部顯示|All loaded',err:'暂时无法加载，点击重试|暫時無法載入，點擊重試|Unable to load. Retry',
 other:'群友|群友|Group member',missing:'原消息未收录|原訊息未收錄|Original not available',expand:'展开全文|展開全文|Expand',collapse:'收起|收起|Collapse',img:'查看原图|查看原圖|View image',file:'非文字消息|非文字訊息|Media only',back:'回到顶部|回到頂部|Back to top',go:'时间跳转|時間跳轉|Jump to date',refresh:'有新发言，点击查看|有新發言，點擊查看|New posts available. Refresh',
};
const tagNames={
'卖出期权':'賣出期權|Sold options','期权操作':'期權操作|Options','挂单待确认':'掛單待確認|Order placed','买入计划':'買入計劃|Buy plan','卖出计划':'賣出計劃|Sell plan','买入':'買入|Buy','卖出':'賣出|Sell','加仓':'加倉|Added','建仓':'建倉|Opened','减仓':'減倉|Trimmed','清仓':'清倉|Exited','投资观点':'投資觀點|View','持仓观点':'持倉觀點|Position','期权观点':'期權觀點|Options view','期权计划':'期權計劃|Options plan','做空意向':'做空意向|Short idea','定投策略':'定投策略|DCA','组合操作':'組合操作|Multiple trades','期权平仓':'期權平倉|Closed options','未成交或撤单':'未成交或撤單|Unfilled or cancelled','仓位调整':'倉位調整|Position change','操作计划':'操作計劃|Plan'
};
let lang=Number(localStorage.getItem('terry.language')||0), scope='session3', kind='any', mode='month', asc=false, query='', activeID=0;
let data=null, rows=[], dates={}, counts={}, drawn=0, currentMonth='', index=[], toastTimer;
const t=k=>strings[k]?.split('|')[lang]||k;
const tag=p=>!lang?p.label:(tagNames[p.label]?.split('|')[lang-1]||t(p.kind));
function el(name,cls='',content=''){
 const a=document.createElement(name); if(cls)a.className=cls; if(content!==undefined)a.textContent=content; return a;
}
function label(a,s){a.setAttribute('aria-label',s);a.title=s;return a}
function button(title,func,cls=''){let b=el('button',cls,title); b.onclick=func;return b}
function icon(name,desc,func){
 const b=label(button('',func,'ico'),t(desc));
 const s=document.createElementNS('http://www.w3.org/2000/svg','svg'),u=document.createElementNS(s.namespaceURI,'use');
 u.setAttribute('href','#i-'+name);s.append(u);b.append(s);return b;
}
function pick(b,yes){b.classList.toggle('active',yes);b.setAttribute('aria-pressed',String(yes));return b}
function num(n){return n.toLocaleString('en-US')+(lang===2?' posts':' 条')}
function fmt(s){return new Date(s).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'})}
function dayName(key){
 const [y,m,d]=key.split('-');if(lang===2)return key;
 return y+' 年 '+Number(m)+' 月'+(d?' '+Number(d)+' 日':'');
}
function stamp(p){const a=p.date_local;return lang===2?a.slice(0,16).replace('T',' '):a.slice(0,4)+'年'+a.slice(5,7)+'月'+a.slice(8,10)+'日 '+a.slice(11,16)}
const trad='買賣倉減掛單計劃漲價資幣達輝積電蘋華爾網銀錢產險這個現獲進場選擇權準備時會塊萬億長還後裡點漸轉開執穩認實繼續', simp='买卖仓减挂单计划涨价资币达辉积电苹华尔网银钱产险这个现获进场选择权准备时会块万亿长还后里点渐转开执稳认实继续';
const fold=s=>Array.from(s.toLowerCase(),c=>trad.includes(c)?simp[trad.indexOf(c)]:c).join('');
const keys=()=>fold(query).trim().split(/\s+/).filter(Boolean);
function notify(s){$('toast').textContent=s;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,1700)}
async function copy(text){
 if(!text)return;
 try{await navigator.clipboard.writeText(text);notify(t('ok'));return}catch{}
 const a=el('textarea');a.value=text;a.setAttribute('readonly','');a.style.cssText='position:fixed;left:-9000px;top:0';document.body.append(a);a.select();
 let ok=false;try{ok=document.execCommand('copy')}catch{}a.remove();
 if(ok)notify(t('ok'));else window.prompt(t('manual'),text);
}
function theme(name){document.documentElement.dataset.theme=name;$('theme').querySelector('use').setAttribute('href',name==='dark'?'#i-sun':'#i-moon');localStorage.setItem('terry.theme',name)}
theme(localStorage.getItem('terry.theme')||'light');
$('theme').onclick=()=>theme(document.documentElement.dataset.theme==='dark'?'light':'dark');
function info(isAlert){let d=$('info');d.querySelector('h2').textContent=t(isAlert?'notify':'about');d.querySelector('p').textContent=(isAlert?t('alerts')+'\n\n':'')+t('detail');d.showModal()}
$('about').onclick=()=>info(false);
$('bell').onclick=()=>{$('alerts').hidden=false;localStorage.removeItem('terry.dismissed');info(true)};
$('dismiss').onclick=()=>{$('alerts').hidden=true;localStorage.setItem('terry.dismissed','yes')};
$('alerts').hidden=!!localStorage.getItem('terry.dismissed');
for(const d of all('dialog')){d.querySelector('.close').onclick=()=>d.close();d.onclick=e=>{if(e.target===d)d.close()}}
$('lightbox').querySelector('img').onclick=()=>$('lightbox').close();
function langUI(){
 document.documentElement.lang=['zh-CN','zh-TW','en'][lang];document.title='Terry · '+t('title');
 all('[data-t]').forEach(n=>n.textContent=t(n.dataset.t));
 all('[data-lang]').forEach(b=>pick(b,+b.dataset.lang===lang));
 for(let [id,k] of [['bell','notify'],['about','about'],['theme','theme'],['top','back']])label($(id),t(k));
 all('.close').forEach(b=>label(b,t('close')));
 $('query').placeholder=t('search');$('query').setAttribute('aria-label',t('search'));
}
all('[data-lang]').forEach(b=>b.onclick=()=>{lang=Number(b.dataset.lang);localStorage.setItem('terry.language',String(lang));langUI();render()});
function stats(){
 let p=data.posts;
 $('stats').replaceChildren(...[['posts',p.length.toLocaleString('en-US')],['count',new Set(p.map(x=>x.session)).size],['span',new Set(p.map(x=>x.date_local.slice(0,7))).size+(lang===2?'':' 月')],['media',p.filter(x=>x.media).length]].map(([k,n])=>{const d=el('div','stat');d.append(el('span','',t(k)),el('b','',n));return d}));
 $('meta').textContent=num(p.length)+' · '+t('updated')+' '+fmt(data.updated_at)+' (UTC+8)';
 $('checked').textContent=t('last')+' '+fmt(data.checked_at);
 $('badge').textContent=t(Date.now()-Date.parse(data.checked_at)>600000?'stale':'active');
}
function clearHash(){activeID=0;if(location.hash)history.replaceState(null,'',location.pathname)}
function changeScope(next){scope=next;clearHash();render()}
function changeKind(next){kind=next;clearHash();render()}
function reset(){query='';$('query').value='';scope='all';kind='any';clearHash();render()}
function render(){
 if(!data)return;
 stats();const words=keys(),allRows=data.posts;
 const matches=p=>words.every(w=>p.search.includes(w));
 const matchKind=(p,k)=>k==='any'||(k==='trades'&&['buy','sell','trade'].includes(p.kind))||(k==='images'&&p.media)||k===p.kind;
 const source=allRows.filter(matches), scoped=source.filter(p=>scope==='all'||p.session===scope);
 rows=scoped.filter(p=>matchKind(p,kind));if(asc)rows.reverse();
 const groups=['all','session3','session2'];
 $('channels').replaceChildren(...groups.map(g=>{
  const n=source.filter(p=>(g==='all'||p.session===g)&&matchKind(p,kind)).length;
  const b=button(t(g),()=>changeScope(g));b.append(el('small','',n));return pick(b,scope===g)
 }));
 $('ratio').firstChild.style.width=(100*rows.length/Math.max(1,source.filter(p=>matchKind(p,kind)).length))+'%';
 $('filters').replaceChildren(...['any','trades','buy','sell','trade','plan','view','images'].map(k=>pick(button(t(k),()=>changeKind(k)),kind===k)));
 $('heading').textContent=t(scope);$('match').textContent=num(rows.length);$('sort').textContent=t(asc?'old':'new');
 counts={};dates={};drawn=0;currentMonth='';index=[];
 rows.forEach((p,i)=>{let month=p.date_local.slice(0,7),key=p.date_local.slice(0,mode==='month'?7:10);counts[month]=(counts[month]||0)+1;
  if(!dates[key])dates[key]={at:i,n:0}; dates[key].n++});
 all('[data-mode]').forEach(b=>pick(b,b.dataset.mode===mode));
 $('dates').replaceChildren(...Object.keys(dates).map((k,i)=>{const b=button(dayName(k),()=>jump(k));b.append(el('small','',dates[k].n));b.dataset.date=k;return pick(b,i===0)}));
 const s=label(el('select'),t('groups')), d=label(el('select'),t('go'));
 groups.forEach(g=>s.add(new Option(t(g),g)));s.value=scope;s.onchange=()=>changeScope(s.value);
 d.add(new Option(t('go'),''));Object.keys(dates).forEach(k=>d.add(new Option(dayName(k),k)));d.onchange=()=>{if(d.value)jump(d.value);d.value=''};
 $('mobileScope').replaceChildren(s,d,button(t(mode==='month'?'daily':'monthly'),()=>{mode=mode==='month'?'day':'month';render()}),button(t('about'),()=>info(false)));
 $('list').replaceChildren();$('notice').hidden=true;
 if(!rows.length){$('notice').replaceChildren(document.createTextNode(t('empty')+' · '),button(t('reset'),reset));$('notice').hidden=false}
 const i=activeID?rows.findIndex(x=>x.id===activeID):-1;
 appendThrough(Math.max(30,i+8));
 if(i>=0)requestAnimationFrame(()=>index[i]?.scrollIntoView({block:'center'}));
}
function textInto(node,str){
 const words=keys();
 for(const part of str.split(/(https?:\/\/[^\s<>"'，。！、」）]+)/ig)){
  if(/^https?:\/\//i.test(part)){
   try{const addr=new URL(part);const a=el('a','',part);a.href=addr.href;a.rel='noreferrer noopener';a.target='_blank';node.append(a);continue}catch{}
  }
  if(!words.length){node.append(document.createTextNode(part));continue}
  const low=fold(part);let pos=0;
  while(pos<part.length){
   let at=part.length,word='';for(let w of words){const n=low.indexOf(w,pos);if(n!==-1&&n<at){at=n;word=w}}
   node.append(document.createTextNode(part.slice(pos,at)));if(!word)break;
   node.append(el('mark','',part.slice(at,at+word.length)));pos=at+word.length;
  }
 }
}
function postNode(p){
 const card=el('article','post'+(activeID===p.id?' focus':''));card.id='post-'+p.id;card.dataset.k=p.date_local.slice(0,mode==='month'?7:10);
 const m=el('div','meta'),left=el('div'),acts=el('div','actions');
 const tm=el('time','',stamp(p));tm.dateTime=p.date;left.append(tm);
 if(scope==='all')left.append(el('small','',t(p.session)));
 if(p.kind!=='other'){const tagNode=el('span','label '+p.kind,tag(p));tagNode.title=p.evidence;left.append(tagNode)}
 for(let sym of p.symbols.slice(0,5)){const b=button(sym,()=>{query=sym;$('query').value=sym;clearHash();render();$('query').scrollIntoView({block:'center'})},'ticker');left.append(b)}
 const permalink=location.origin+location.pathname+'#post-'+p.id;
 acts.append(icon('link','link',()=>copy(permalink)),icon('copy','copy',()=>copy(p.text||permalink)));
 m.append(left,acts);card.append(m);
 if(p.reply_context){
  const q=p.reply_context;const b=el('button','quote'); const body=q.text||q.quote||(q.media_type?t('file'):t('missing'));
  b.append(el('b','',q.is_self?'Terry':q.missing?'Telegram':t('other')),el('span','',body));
  const more=el('em','',t('expand'));if(body.length>65||body.includes('\n'))b.append(more);
  b.setAttribute('aria-expanded','false');b.onclick=()=>{const yes=b.classList.toggle('open');more.textContent=t(yes?'collapse':'expand');b.setAttribute('aria-expanded',String(yes))};card.append(b);
 }
 if(p.text||!p.media){let body=el('div','body');textInto(body,p.text||t('file'));card.append(body)}
 if(p.media){
  const img=el('img');img.loading='lazy';img.decoding='async';img.alt=t('img');img.src='https://terry.ronyu.me/media/'+p.id+'.jpg';
  const a=el('a','attachment');a.target='_blank';a.rel='noreferrer noopener';a.href=img.src;a.append(img);
  img.onerror=()=>{a.replaceChildren(document.createTextNode(t('img')+' ↗'));a.onclick=null};
  a.onclick=e=>{e.preventDefault();$('lightbox').querySelector('img').src=img.src;$('lightbox').showModal()};card.append(a);
 }
 return card;
}
function appendThrough(target){
 const frag=document.createDocumentFragment();
 while(drawn<Math.min(rows.length,target)){
  const p=rows[drawn],month=p.date_local.slice(0,7);
  if(month!==currentMonth){currentMonth=month;let h=el('div','month');h.append(el('h3','',dayName(month)),el('span','muted',num(counts[month])));frag.append(h)}
  const node=postNode(p);frag.append(node);index.push(node);drawn++;
 }
 $('list').append(frag);$('more').hidden=!rows.length;$('more').disabled=drawn===rows.length;
 $('more').textContent=(drawn===rows.length?t('done'):t('load'))+' · '+drawn+' / '+rows.length;
}
function jump(key){if(!dates[key])return;const at=dates[key].at;appendThrough(at+30);index[at].scrollIntoView({block:'start'});setActive(key)}
function setActive(key){const prev=$('dates').querySelector('.active'),next=$('dates').querySelector('[data-date="'+key+'"]');if(!next||prev===next)return;if(prev)pick(prev,false);pick(next,true)}
function locate(){
 const match=location.hash.match(/^#post-(\d+)$/);activeID=match?Number(match[1]):0;
 if(!activeID||!data)return;
 let p=data.posts.find(x=>x.id===activeID);
 if(p){scope=p.session;kind='any';$('query').value=query='';asc=false}
}
$('sort').onclick=()=>{clearHash();asc=!asc;render()};
all('[data-mode]').forEach(b=>b.onclick=()=>{mode=b.dataset.mode;render()});
$('more').onclick=()=>appendThrough(drawn+30);
$('query').oninput=()=>{clearHash();query=$('query').value;render()};
document.addEventListener('keydown',e=>{if(e.key==='/'&&document.activeElement!==$('query')&&!document.querySelector('dialog[open]')){e.preventDefault();$('query').focus()}});
window.addEventListener('hashchange',()=>{locate();render()});
$('top').onclick=()=>window.scrollTo({top:0,behavior:'smooth'});
let scrolling=false;window.addEventListener('scroll',()=>{if(scrolling)return;scrolling=true;requestAnimationFrame(()=>{
 scrolling=false;$('top').hidden=scrollY<500;
 if(drawn<rows.length&&$('more').getBoundingClientRect().top<innerHeight+350)appendThrough(drawn+30);
 const first=index.find(n=>n.getBoundingClientRect().bottom>65);if(first)setActive(first.dataset.k);
})},{passive:true});
async function load(auto=false){
 try{
  const r=await fetch('data/posts.json',{cache:'no-cache'}); if(!r.ok)throw Error();const obj=await r.json();
  if(!obj.posts?.length)throw Error();
  if(auto&&data){
    if(data.updated_at===obj.updated_at){data.checked_at=obj.checked_at;stats();return}
    if(data.posts[0].id!==obj.posts[0].id&&scrollY>350){
      $('notice').replaceChildren(button(t('refresh'),()=>load(false)));$('notice').hidden=false;notify(t('refresh'));return;
    }
  }
  data=obj;for(const p of data.posts)p.search=fold([p.text,p.reply_context?.text,p.reply_context?.quote,p.label,...p.symbols].join(' '));
  locate();render()
 }catch(e){if(!data){$('notice').hidden=false;$('notice').replaceChildren(button(t('err'),()=>load(false)));$('meta').textContent=t('err')}}
}
langUI();load();setInterval(()=>{if(!document.hidden)load(true)},120000)
