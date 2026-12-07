/* Every curve knot and tooltip is a recorded Webull observation. */
let historyRange='1D', historyMode='value', historyData={points:[]}, historyBusy=false, historyFetched=0, historyRequest=0, chartHit=[], chartHover=null, chartSeries=null, lastXLabels=[];

function monotonePath(ctx,points){
 if(!points.length)return;ctx.moveTo(points[0].x,points[0].y);if(points.length===1)return;
 const d=points.slice(1).map((p,i)=>(p.y-points[i].y)/Math.max(.001,p.x-points[i].x));
 const m=points.map((p,i)=>i===0?d[0]:i===points.length-1?d.at(-1):d[i-1]*d[i]<=0?0:2/(1/d[i-1]+1/d[i]));
 for(let i=0;i<d.length;i++){
  if(d[i]===0){m[i]=m[i+1]=0;continue;}
  const a=m[i]/d[i],b=m[i+1]/d[i],n=a*a+b*b;if(n>9){const t=3/Math.sqrt(n);m[i]=t*a*d[i];m[i+1]=t*b*d[i];}
 }
 for(let i=0;i<d.length;i++){const a=points[i],b=points[i+1],dx=(b.x-a.x)/3;ctx.bezierCurveTo(a.x+dx,a.y+m[i]*dx,b.x-dx,b.y-m[i+1]*dx,b.x,b.y);}
}

function dailyCloses(points){
 const last={};
 for(const p of points||[]){if(p&&p.day)last[p.day]=p;}
 return Object.keys(last).sort().map(d=>last[d]);
}

function lastValueBuckets(points,limit=480){
 if(!points||points.length<=limit)return points||[];
 const t0=points[0].time,span=Math.max(1e-6,points.at(-1).time-t0),buckets={};
 for(const p of points){
  const i=Math.min(limit-1,Math.floor((p.time-t0)/span*limit));
  buckets[i]=p;
 }
 const kept=[points[0]];
 for(const i of Object.keys(buckets).map(Number).sort((a,b)=>a-b)){
  const p=buckets[i];if(p!==kept.at(-1))kept.push(p);
 }
 if(kept.at(-1)!==points.at(-1))kept.push(points.at(-1));
 return kept;
}

function compactOffsets(points,gap=30*60){
 if(!points.length)return [];
 const xs=[0];
 let x=0;
 for(let i=1;i<points.length;i++){
  const dt=Math.max(0,points[i].time-points[i-1].time);
  x+=dt>gap?gap:dt;
  xs.push(x);
 }
 return xs;
}

function prepareSeries(data,range){
 const raw=((data&&data.points)||[]).filter(p=>p&&Number.isFinite(p.equity)&&Number.isFinite(p.time));
 if(!raw.length)return {points:[],grain:'empty',offsets:[]};
 const days=dailyCloses(raw);
 if(range!=='1D'&&days.length>1)return {points:days,grain:'day',offsets:days.map((_,i)=>i)};
 const pts=lastValueBuckets(raw);
 return {points:pts,grain:'intraday',offsets:compactOffsets(pts)};
}

function pointPL(p,base,first,range){
 if(range==='1D'&&p.day_pl!=null&&Number.isFinite(p.day_pl))return p.day_pl;
 return p.equity-base-((p.flows||0)-(first&&first.flows||0));
}

function pointValue(p,mode,base,first,range){
 const pl=pointPL(p,base,first,range);
 if(mode==='pl')return pl;
 if(mode==='pct')return base?100*pl/base:0;
 return p.equity;
}

function niceNum(range,round){
 if(!(range>0))return 1;
 const exp=Math.floor(Math.log10(range)),f=range/Math.pow(10,exp);
 let n;
 if(round)n=f<1.5?1:f<3?2:f<7?5:10;
 else n=f<=1?1:f<=2?2:f<=5?5:10;
 return n*Math.pow(10,exp);
}

function niceTicks(lo,hi,target=5){
 if(!Number.isFinite(lo)||!Number.isFinite(hi))return [0];
 if(hi===lo){const pad=Math.max(1,Math.abs(hi)*0.05||1);lo-=pad;hi+=pad;}
 if(hi<lo){[lo,hi]=[hi,lo];}
 const step=niceNum((hi-lo)/Math.max(2,target-1),true);
 const start=Math.floor(lo/step)*step;
 const ticks=[];
 const end=hi+step*0.5;
 for(let v=start,i=0;v<=end&&i<20;v=+(v+step).toFixed(12),i++){
  ticks.push(Math.abs(v)<1e-12?0:v);
 }
 return ticks.length?ticks:[0];
}

function tickLabel(v,mode){
 if(mode==='pct'){
  const d=Math.abs(v)>=10||Number.isInteger(Math.round(v*1e6)/1e6)?0:(Math.abs(v)>=1?1:2);
  return (v<0?'−':'')+Math.abs(v).toFixed(d)+'%';
 }
 const sign=v<0?'−':'';
 const a=Math.abs(v);
 if(Math.abs(a-Math.round(a))<1e-6)return sign+'$'+Math.round(a).toLocaleString('en-US');
 return sign+'$'+a.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
}

function signedCash(n){
 if(n==null||!Number.isFinite(n))return '—';
 if(n>0)return '+$'+money(n);
 return cash(n);
}

function signedPct(n){
 if(n==null||!Number.isFinite(n))return '—';
 if(n>0)return '+'+n.toFixed(2)+'%';
 if(n<0)return n.toFixed(2)+'%';
 return '0.00%';
}

function formatDay(t){
 return new Date(t*1000).toLocaleString('en-US',{timeZone:'America/New_York',month:'short',day:'numeric'});
}

function formatDayYear(t){
 return new Date(t*1000).toLocaleString('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',year:'numeric'});
}

function formatHour(t){
 return new Date(t*1000).toLocaleString('en-US',{timeZone:'America/New_York',hour:'numeric',minute:'2-digit'});
}

function formatRangeLine(start,end){
 if(start==null||end==null)return '';
 const a=formatDayYear(start),b=formatDayYear(end);
 if(a===b)return a;
 const ay=new Date(start*1000).toLocaleString('en-US',{timeZone:'America/New_York',year:'numeric'});
 const by=new Date(end*1000).toLocaleString('en-US',{timeZone:'America/New_York',year:'numeric'});
 if(ay===by)return formatDay(start)+' – '+formatDay(end)+', '+ay;
 return a+' – '+b;
}

function pickLabels(items,minGap){
 if(items.length<=2)return items;
 const out=[items[0]];
 for(let i=1;i<items.length-1;i++){
  const nxt=items[items.length-1];
  if(items[i].x-out.at(-1).x>=minGap&&nxt.x-items[i].x>=minGap)out.push(items[i]);
 }
 const last=items.at(-1);
 if(last.x-out.at(-1).x>=minGap*0.8)out.push(last);
 else{out[out.length-1]=last;}
 return out;
}

function placeXLabels(items,left,right){
 if(!items.length)return [];
 if(items.length===1){
  const x=Math.min(right,Math.max(left,items[0].x));
  const align=x-left<=right-x?'left':'right';
  return [{text:items[0].text,x:align==='left'?left:right,align}];
 }
 return items.map((lab,i,arr)=>{
  if(i===0)return {text:lab.text,x:Math.max(left,lab.x),align:'left'};
  if(i===arr.length-1)return {text:lab.text,x:Math.min(right,lab.x),align:'right'};
  return {text:lab.text,x:lab.x,align:'center'};
 });
}

function changeClass(n){return n>0?'green':n<0?'red':'';}

function signedPair(dollars,percent){return signedCash(dollars)+' · '+signedPct(percent);}

function rrect(ctx,x,y,w,h,r){
 if(ctx.roundRect){ctx.beginPath();ctx.roundRect(x,y,w,h,r);return;}
 const rr=Math.min(r,w/2,h/2);
 ctx.beginPath();ctx.moveTo(x+rr,y);ctx.arcTo(x+w,y,x+w,y+h,rr);ctx.arcTo(x+w,y+h,x,y+h,rr);ctx.arcTo(x,y+h,x,y,rr);ctx.arcTo(x,y,x+w,y,rr);ctx.closePath();
}

function seriesBase(data,prepared){
 const pts=prepared.points,first=pts[0],rawFirst=(data.points||[])[0]||first;
 let base=data.start_equity;
 if(base==null||!Number.isFinite(base))base=first&&first.equity;
 return {base,first:rawFirst||first};
}

function wSmall(c){return c.clientWidth<600;}

function renderEquity(){
 const c=$('plchart');if(!c||($('panel-pl')&&$('panel-pl').hidden)||!c.clientWidth)return;
 const [ctx,w,h]=canvas('plchart',wSmall(c)?260:340);
 chartHit=[];ctx.clearRect(0,0,w,h);ctx.font='12px system-ui';ctx.fillStyle='#9db5a8';
 const prepared=prepareSeries(historyData,historyRange);chartSeries=prepared;
 const p=prepared.points;
 if(!p.length){ctx.fillText('No recorded account history in this range.',18,h/2);return;}
 const {base,first}=seriesBase(historyData,prepared);
 const values=p.map(r=>pointValue(r,historyMode,base,first,historyRange));
 const startVal=historyMode==='value'?(p[0].start_equity!=null&&historyRange==='1D'&&Number.isFinite(p[0].start_equity)?p[0].start_equity:values[0]):0;
 let lo=Math.min(startVal,...values),hi=Math.max(startVal,...values);
 if(hi===lo){const pad=Math.max(1,Math.abs(hi)*0.05);lo-=pad;hi+=pad;}
 else{const pad=(hi-lo)*0.12;lo-=pad;hi+=pad;}
 const ticks=niceTicks(lo,hi,5);
 lo=Math.min(lo,ticks[0]);hi=Math.max(hi,ticks.at(-1));
 const left=14,right=w-76,top=18,bottom=h-32;
 const maxOff=prepared.offsets.at(-1)||0;
 const xAt=off=>left+(maxOff?off/maxOff:0)*(right-left);
 const yAt=v=>top+(hi-v)/Math.max(1e-9,hi-lo)*(bottom-top);
 const pts=p.map((r,i)=>({x:xAt(prepared.offsets[i]),y:yAt(values[i]),row:r,value:values[i]}));
 chartHit=pts;
 const up=(historyData.change!=null?historyData.change:values.at(-1)-values[0])>=0;
 const stroke=up?'#3ee08f':'#ff8a8a';
 const fillTop=up?'rgba(62,224,143,0.28)':'rgba(255,138,138,0.25)';

 ctx.strokeStyle='#1c3328';ctx.lineWidth=1;
 ctx.font='11px system-ui';ctx.textAlign='right';ctx.textBaseline='middle';ctx.fillStyle='#8aa396';
 for(const tick of ticks){
  const yy=yAt(tick);
  ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(right,yy);ctx.stroke();
  ctx.fillText(tickLabel(tick,historyMode),w-8,yy);
 }

 const baseY=yAt(startVal);
 ctx.save();ctx.setLineDash([5,5]);ctx.strokeStyle='#5d7f6e';ctx.lineWidth=1;
 ctx.beginPath();ctx.moveTo(left,baseY);ctx.lineTo(right,baseY);ctx.stroke();ctx.restore();

 ctx.save();
 ctx.beginPath();monotonePath(ctx,pts);
 if(pts.length===1)ctx.lineTo(pts[0].x,pts[0].y);
 ctx.lineTo(pts.at(-1).x,bottom);ctx.lineTo(pts[0].x,bottom);ctx.closePath();
 let fill=fillTop;
 try{
  const grd=ctx.createLinearGradient(0,top,0,bottom);
  if(grd&&typeof grd.addColorStop==='function'){grd.addColorStop(0,fillTop);grd.addColorStop(1,'rgba(7,17,14,0)');fill=grd;}
 }catch(e){}
 ctx.fillStyle=fill;ctx.fill();ctx.restore();

 ctx.strokeStyle=stroke;ctx.lineWidth=2;ctx.lineCap='round';ctx.lineJoin='round';
 ctx.beginPath();monotonePath(ctx,pts);ctx.stroke();
 if(pts.length===1){ctx.beginPath();ctx.arc(pts[0].x,pts[0].y,2.5,0,Math.PI*2);ctx.fillStyle=stroke;ctx.fill();}

 const last=pts.at(-1);
 const pillText=historyMode==='pct'?signedPct(last.value):historyMode==='pl'?signedCash(last.value):cash(last.value);
 ctx.font='11px system-ui';
 let tw=pillText.length*6.6;
 try{const m=ctx.measureText(pillText);if(m&&Number.isFinite(m.width))tw=m.width;}catch(e){}
 const pw=Math.max(54,tw+16),ph=22;
 let py=last.y-ph/2;py=Math.max(top-6,Math.min(bottom-ph+6,py));
 const px=Math.min(w-pw-4,right+6);
 rrect(ctx,px,py,pw,ph,11);
 ctx.fillStyle=up?'#143525':'#3a1c1c';ctx.fill();
 ctx.strokeStyle=stroke;ctx.lineWidth=1;ctx.stroke();
 ctx.fillStyle=up?'#b5f7d0':'#ffd0d0';ctx.textAlign='center';ctx.textBaseline='middle';
 ctx.fillText(pillText,px+pw/2,py+ph/2+0.5);

 if(chartHover&&chartHit.length){
  const hit=chartHover;
  ctx.save();
  ctx.strokeStyle='rgba(226,241,233,0.35)';ctx.lineWidth=1;ctx.setLineDash([]);
  ctx.beginPath();ctx.moveTo(hit.x,top);ctx.lineTo(hit.x,bottom);ctx.stroke();
  ctx.beginPath();ctx.arc(hit.x,hit.y,7,0,Math.PI*2);ctx.fillStyle=up?'rgba(62,224,143,0.22)':'rgba(255,138,138,0.22)';ctx.fill();
  ctx.beginPath();ctx.arc(hit.x,hit.y,3.2,0,Math.PI*2);ctx.fillStyle=stroke;ctx.fill();
  ctx.restore();
 }

 ctx.fillStyle='#8aa396';ctx.font='11px system-ui';ctx.textAlign='center';ctx.textBaseline='alphabetic';
 let candidates;
 if(prepared.grain==='day'){
  candidates=pts.map(pt=>({x:pt.x,text:formatDay(pt.row.time)}));
 }else{
  const hours=[9*60+30,11*60,12*60+30,14*60,16*60];
  const t0=p[0].time,t1=p.at(-1).time;
  const seen={};
  candidates=[];
  const etParts=ts=>{
   const parts=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour:'numeric',minute:'2-digit',hour12:false,hourCycle:'h23'}).formatToParts(new Date(ts*1000));
   const hour=+parts.find(x=>x.type==='hour').value,minute=+parts.find(x=>x.type==='minute').value;
   return hour*60+minute;
  };
  for(const minute of hours){
   for(let i=0;i<p.length;i++){
    const m=etParts(p[i].time);
    if(m>=minute&&(!i||etParts(p[i-1].time)<minute)){
     const key=formatHour(p[i].time);
     if(!seen[key]){candidates.push({x:pts[i].x,text:key});seen[key]=1;}
     break;
    }
   }
  }
  if(candidates.length<2){
   candidates=pts.filter((_,i)=>i===0||i===pts.length-1||i===Math.round((pts.length-1)/2)).map(pt=>({x:pt.x,text:formatHour(pt.row.time)}));
  }
 }
 const placed=placeXLabels(pickLabels(candidates,wSmall(c)?72:86),left,right);
 lastXLabels=placed;
 for(const lab of placed){ctx.textAlign=lab.align;ctx.fillText(lab.text,lab.x,h-8);}
 ctx.textAlign='left';ctx.textBaseline='alphabetic';
}

async function fetchHistory(force=false){
 if(historyBusy||(!force&&Date.now()-historyFetched<10000))return;
 historyBusy=true;const serial=++historyRequest,range=historyRange;
 try{
  const r=await fetch('/history?range='+range,{cache:'no-store'});if(!r.ok)throw Error('history');
  const data=await r.json();
  if(serial===historyRequest&&range===historyRange){historyData=data;historyFetched=Date.now();renderPL(latestState||{});}
 }catch(e){if($('pl-note'))$('pl-note').textContent='History temporarily unavailable.';}
 finally{historyBusy=false;if(range!==historyRange)fetchHistory(true);}
}

function syncModeButtons(){
 for(const b of document.querySelectorAll('[data-pl-mode]'))b.setAttribute('aria-pressed',String(b.dataset.plMode===historyMode));
}

function paintHeader(s,scrubRow){
 const raw=s.account_summary||{},a=raw.day===dayET(Date.now()/1000)?raw:{baseline_source:'Awaiting this session’s account baseline'},d=historyData;
 const prepared=prepareSeries(d,historyRange);
 const pts=prepared.points;
 const first=pts[0],last=pts.at(-1);
 if(scrubRow&&pts.length){
  const {base,first:rawFirst}=seriesBase(d,prepared);
  const pl=pointPL(scrubRow,base,rawFirst,historyRange);
  const pct=base?100*pl/base:null;
  let hero='—',heroClass='pl-hero';
  if(historyMode==='pl'){hero=signedCash(pl);heroClass='pl-hero '+changeClass(pl);}
  else if(historyMode==='pct'){hero=signedPct(pct);heroClass='pl-hero '+changeClass(pct);}
  else{hero=cash(scrubRow.equity);heroClass='pl-hero '+changeClass(pl);}
  if($('pl-headline')){$('pl-headline').textContent=hero;$('pl-headline').className=heroClass;}
  const when=prepared.grain==='day'?formatDayYear(scrubRow.time):formatHour(scrubRow.time)+' ET';
  if($('pl-range-line'))$('pl-range-line').textContent=when;
  if($('pl-today-line')){$('pl-today-line').innerHTML=`<span class="${esc(changeClass(pl))}">${esc(signedPair(pl,pct))}</span>`;$('pl-today-line').className='muted';}
  if($('pl-metrics'))$('pl-metrics').innerHTML='';
  return;
 }
 const endEq=d.end_equity!=null?d.end_equity:(last&&last.equity);
 const change=d.change,percent=d.percent;
 let hero='—',heroClass='pl-hero';
 if(historyMode==='pl'){hero=signedCash(change);heroClass='pl-hero '+(change>0?'green':change<0?'red':'');}
 else if(historyMode==='pct'){hero=signedPct(percent);heroClass='pl-hero '+(percent>0?'green':percent<0?'red':'');}
 else{hero=cash(endEq);heroClass='pl-hero '+(change>0?'green':change<0?'red':'');}
 if($('pl-headline')){$('pl-headline').textContent=pts.length?hero:'—';$('pl-headline').className=heroClass;}
 if($('pl-range-line'))$('pl-range-line').textContent=pts.length?formatRangeLine(first.time,last.time):'No recorded account history in this range.';
 const hasToday=a.day_pl!=null||a.day_percent!=null;
 const todayText=hasToday?('Today '+signedPair(a.day_pl,a.day_percent)):'';
 const periodText=pts.length?(historyRange+' '+signedPair(change,percent)):'';
 if($('pl-today-line')){
  if(historyRange==='1D'){$('pl-today-line').innerHTML=todayText?`<span class="${esc(changeClass(a.day_pl))}">${esc(todayText)}</span>`:'';$('pl-today-line').className='muted';}
  else{$('pl-today-line').innerHTML=periodText?`<span class="${esc(changeClass(change))}">${esc(periodText)}</span>`:'';$('pl-today-line').className='muted';}
 }
 if($('pl-metrics'))$('pl-metrics').innerHTML=(historyRange!=='1D'&&todayText)?`<div class="muted pl-today-secondary">${esc('Today')} <span class="${esc(changeClass(a.day_pl))}">${esc(signedPair(a.day_pl,a.day_percent))}</span></div>`:'';
 if($('period-result'))$('period-result').textContent='';
 const strip=[];
 if(pts.length){
  strip.push(`<span>Period change<b class="${changeClass(change)}">${esc(signedPair(change,percent))}</b></span>`);
  if(hasToday)strip.push(`<span>Today’s change<b class="${changeClass(a.day_pl)}">${esc(signedPair(a.day_pl,a.day_percent))}</b></span>`);
  const startEq=d.start_equity!=null?d.start_equity:(first&&first.equity);
  if(startEq!=null)strip.push(`<span>Start equity<b>${esc(cash(startEq))}</b></span>`);
 }
 if($('pl-strip'))$('pl-strip').innerHTML=strip.join('');
 if($('pl-note'))$('pl-note').textContent='';
}

function renderPL(s){
 paintHeader(s);
 syncModeButtons();
 renderEquity();fetchHistory();
}

function tooltipFor(row){
 const prepared=chartSeries||prepareSeries(historyData,historyRange);
 const {base,first}=seriesBase(historyData,prepared);
 const value=row.equity;
 const pl=pointPL(row,base,first,historyRange);
 const pct=base?100*pl/base:null;
 const when=prepared.grain==='day'?formatDayYear(row.time):formatHour(row.time)+' ET';
 return `${when} · Account Value ${cash(value)} · ${signedCash(pl)} · ${signedPct(pct)}`;
}

function eventClientX(e,c){
 const t=(e.touches&&e.touches[0])||(e.changedTouches&&e.changedTouches[0]);
 return (t?t.clientX:e.clientX)-c.getBoundingClientRect().left;
}

function preventChartGesture(e){
 if(e&&typeof e.preventDefault==='function'&&e.cancelable!==false)e.preventDefault();
}

function scrubFromEvent(e,c){
 preventChartGesture(e);
 if(!chartHit.length)return;
 const x=eventClientX(e,c);
 const hit=chartHit.reduce((a,b)=>Math.abs(a.x-x)<Math.abs(b.x-x)?a:b);
 chartHover=hit;
 if(latestState)paintHeader(latestState,hit.row);
 renderEquity();
 const tip=$('chart-tooltip');if(!tip)return;
 tip.textContent=tooltipFor(hit.row);tip.hidden=false;
}

function endScrub(){
 chartHover=null;
 if($('chart-tooltip'))$('chart-tooltip').hidden=true;
 if(latestState)paintHeader(latestState);
 renderEquity();
}

function initEquity(){
 try{const saved=localStorage.getItem('spy-v12-pl-mode');if(saved==='value'||saved==='pl'||saved==='pct')historyMode=saved;}catch(e){}
 for(const b of document.querySelectorAll('[data-history-range]'))b.addEventListener('click',()=>{historyRange=b.dataset.historyRange;historyFetched=0;for(const a of document.querySelectorAll('[data-history-range]'))a.setAttribute('aria-pressed',String(a===b));historyData={points:[]};chartHover=null;if($('chart-tooltip'))$('chart-tooltip').hidden=true;renderEquity();fetchHistory(true);});
 for(const b of document.querySelectorAll('[data-pl-mode]'))b.addEventListener('click',()=>{historyMode=b.dataset.plMode;try{localStorage.setItem('spy-v12-pl-mode',historyMode);}catch(e){}syncModeButtons();if(latestState)renderPL(latestState);else renderEquity();});
 syncModeButtons();
 const c=$('plchart');
 const opts={passive:false};
 c.addEventListener('pointermove',e=>{if(e.pointerType==='touch')return;scrubFromEvent(e,c);});
 c.addEventListener('pointerleave',e=>{if(e.pointerType==='touch')return;endScrub();});
 c.addEventListener('pointerdown',e=>{if(e.pointerType==='touch'){preventChartGesture(e);try{c.setPointerCapture(e.pointerId);}catch(err){}}});
 c.addEventListener('touchstart',e=>scrubFromEvent(e,c),opts);
 c.addEventListener('touchmove',e=>scrubFromEvent(e,c),opts);
 c.addEventListener('touchend',e=>{preventChartGesture(e);endScrub();},opts);
 c.addEventListener('touchcancel',e=>{preventChartGesture(e);endScrub();},opts);
 c.addEventListener('selectstart',preventChartGesture);
 c.addEventListener('contextmenu',preventChartGesture);
}

function etHM(ts){
 const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',hour12:false,hourCycle:'h23'}).formatToParts(new Date(ts*1000)).map(x=>[x.type,x.value]));
 return {h:Number(p.hour)%24,m:Number(p.minute)};
}
function formatChartTime(ts){
 if(!Number.isFinite(ts))return '';
 const {h,m}=etHM(ts);
 return h+':'+String(m).padStart(2,'0');
}
function chartTimeStep(spanMin,plotW){
 const target=spanMin/Math.max(2,Math.floor(Math.max(plotW,1)/80));
 return [5,10,15,30,60,120].find(s=>s>=target)||120;
}

/* Webull-style fixed spacing (2026-11-25): `visible` is the number of bar SLOTS across the plot,
   not the number of bars, so early in the day bars pack left from the session start at a fixed
   width and the empty right side fills as the day goes. Zoom changes the slot count. */
function sessionView(canvasEl,n,opts){
 let v=canvasEl._sdView;
 if(!v)v=canvasEl._sdView={pinned:true,visible:0,start:0};
 const cap=opts.compactMax||120,minVis=12,maxVis=Math.max(cap,n);
 if(!v.visible)v.visible=cap;
 v.visible=Math.max(minVis,Math.min(maxVis,Math.round(v.visible)));
 const maxStart=Math.max(0,n-v.visible);
 if(v.pinned)v.start=maxStart;
 v.start=Math.max(0,Math.min(maxStart,Math.round(v.start)));
 if(v.start>=maxStart){v.pinned=true;v.start=maxStart;}
 v.n=n;v.minVis=minVis;v.maxVis=maxVis;
 return v;
}
/* Display-only extended hours: premarket bars before the first regular bar, after-hours bars after
   the last. Ext bars carry no vwap/band keys, so VWAP and bands are drawn from regular bars only. */
function withExtendedBars(bars,ext){
 const rth=(bars||[]).filter(b=>b&&Number.isFinite(b.ts));
 const first=rth.length?rth[0].ts:Infinity,last=rth.length?rth[rth.length-1].ts:-Infinity;
 const clean=(list,kind)=>(list||[]).filter(b=>b&&Number.isFinite(b.ts)&&Number.isFinite(b.open)&&Number.isFinite(b.close)).map(b=>({ts:b.ts,open:b.open,high:b.high,low:b.low,close:b.close,volume:b.volume,ext:kind}));
 const pre=clean(ext&&ext.pre,'pre').filter(b=>b.ts<first),post=clean(ext&&ext.post,'post').filter(b=>b.ts>last);
 return pre.concat(rth.length?bars:[],post);
}

function bindSessionChart(canvasEl,liveBtn){
 if(canvasEl._sdBound)return;
 canvasEl._sdBound=true;
 const view=()=>canvasEl._sdView||(canvasEl._sdView={pinned:true,visible:0,start:0});
 const pointers=new Map();
 let pinch0=0,vis0=0,usingPointer=false;
 const evX=e=>{
  const r=canvasEl.getBoundingClientRect?canvasEl.getBoundingClientRect():{left:0};
  const t=(e.touches&&e.touches[0])||(e.changedTouches&&e.changedTouches[0]);
  const x=(t?t.clientX:e.clientX)-((r&&r.left)||0);
  return x;
 };
 const goLive=()=>{const v=view();v.pinned=true;if(canvasEl._sdRedraw)canvasEl._sdRedraw();};
 if(liveBtn)liveBtn.addEventListener('click',e=>{if(e.preventDefault)e.preventDefault();if(e.stopPropagation)e.stopPropagation();goLive();});
 const panBy=dx=>{
  const v=view();if(!v.slot)return;
  const shift=dx/v.slot;if(!shift)return;
  v.pinned=false;v.start-=shift;
  if(canvasEl._sdRedraw)canvasEl._sdRedraw();
 };
 const zoomAt=(factor,cx)=>{
  const v=view();if(!v.n)return;
  const mid=v.start+((cx-(v.left||0))/Math.max(v.plotW||1,1))*v.visible;
  v.visible=Math.max(v.minVis||12,Math.min(v.maxVis||v.n,v.visible*factor));
  v.start=mid-v.visible/2;
  if(v.start+v.visible>=v.n-1)v.pinned=true;
  if(canvasEl._sdRedraw)canvasEl._sdRedraw();
 };
 const onDown=e=>{
  if(e.pointerId!=null){usingPointer=true;pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});}
  if(e.touches&&e.touches.length===2){
   pinch0=Math.hypot(e.touches[0].clientX-e.touches[1].clientX,e.touches[0].clientY-e.touches[1].clientY);
   vis0=view().visible;if(e.cancelable&&e.preventDefault)e.preventDefault();return;
  }
  if(pointers.size===2){
   const pts=[...pointers.values()];
   pinch0=Math.hypot(pts[0].x-pts[1].x,pts[0].y-pts[1].y);vis0=view().visible;
   if(e.cancelable&&e.preventDefault)e.preventDefault();return;
  }
  if(e.pointerType==='touch'||e.pointerId!=null){try{canvasEl.setPointerCapture&&canvasEl.setPointerCapture(e.pointerId);}catch(err){}}
  const v=view();v.dragX=evX(e);v.dragging=true;
  if(e.cancelable&&e.preventDefault)e.preventDefault();
 };
 const onMove=e=>{
  if(e.pointerId!=null&&pointers.has(e.pointerId))pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  if(e.touches&&e.touches.length===2&&pinch0){
   const d=Math.hypot(e.touches[0].clientX-e.touches[1].clientX,e.touches[0].clientY-e.touches[1].clientY);
   if(d>8&&pinch0>8){
    const r=canvasEl.getBoundingClientRect?canvasEl.getBoundingClientRect():{left:0};
    const cx=((e.touches[0].clientX+e.touches[1].clientX)/2)-((r&&r.left)||0);
    const v=view();v.visible=vis0;zoomAt(pinch0/d,cx);
   }
   if(e.cancelable&&e.preventDefault)e.preventDefault();return;
  }
  if(pointers.size===2&&pinch0){
   const pts=[...pointers.values()];
   const d=Math.hypot(pts[0].x-pts[1].x,pts[0].y-pts[1].y);
   if(d>8&&pinch0>8){
    const r=canvasEl.getBoundingClientRect?canvasEl.getBoundingClientRect():{left:0};
    const cx=((pts[0].x+pts[1].x)/2)-((r&&r.left)||0);
    const v=view();v.visible=vis0;zoomAt(pinch0/d,cx);
   }
   if(e.cancelable&&e.preventDefault)e.preventDefault();return;
  }
  if(e.touches&&usingPointer)return;
  const v=view();if(!v.dragging)return;
  const x=evX(e);panBy(x-v.dragX);v.dragX=x;
  if(e.cancelable&&e.preventDefault)e.preventDefault();
 };
 const onUp=e=>{
  if(e&&e.pointerId!=null)pointers.delete(e.pointerId);
  if(pointers.size<2)pinch0=0;
  if(!pointers.size)usingPointer=false;
  const v=view();v.dragging=false;
  if(e&&e.cancelable&&e.preventDefault)e.preventDefault();
 };
 canvasEl.addEventListener('pointerdown',onDown);
 canvasEl.addEventListener('pointermove',onMove);
 canvasEl.addEventListener('pointerup',onUp);
 canvasEl.addEventListener('pointercancel',onUp);
 canvasEl.addEventListener('touchstart',onDown,{passive:false});
 canvasEl.addEventListener('touchmove',onMove,{passive:false});
 canvasEl.addEventListener('touchend',onUp,{passive:false});
 canvasEl.addEventListener('touchcancel',onUp,{passive:false});
 canvasEl.addEventListener('wheel',e=>{
  if(e.preventDefault)e.preventDefault();
  if(e.ctrlKey||e.metaKey){
   const r=canvasEl.getBoundingClientRect?canvasEl.getBoundingClientRect():{left:0};
   zoomAt(e.deltaY>0?1.15:1/1.15,(e.clientX||0)-((r&&r.left)||0));
  }else{
   const d=Math.abs(e.deltaX)>Math.abs(e.deltaY)?e.deltaX:e.deltaY;
   panBy(-d);
  }
 },{passive:false});
 canvasEl.addEventListener('contextmenu',e=>{if(e.preventDefault)e.preventDefault();});
}

function renderPriceChart(canvasEl, bars, opts){
 opts=opts||{};
 if(!canvasEl||!canvasEl.clientWidth||!bars||!bars.length)return;
 const session=opts.mode==='session';
 const height=opts.height||(session?380:190), d=(typeof devicePixelRatio==='number'&&devicePixelRatio)||1;
 const w=canvasEl.clientWidth, h=height;
 canvasEl.width=Math.max(1,Math.round(w*d)); canvasEl.height=Math.max(1,Math.round(h*d));
 const ctx=canvasEl.getContext('2d'); if(!ctx)return;
 ctx.setTransform(d,0,0,d,0,0); ctx.clearRect(0,0,w,h);
 const all=bars.filter(b=>b&&Number.isFinite(b.open)&&Number.isFinite(b.close));
 if(!all.length)return;
 const axisH=session?20:8;
 const volH=Math.max(session?32:22,Math.round((h-12-axisH)*(session?0.18:0.16)));
 const gap=volH?6:0;
 const left=60, right=8, top=12, plotH=Math.max(1,h-top-axisH-volH-gap), plotW=Math.max(1,w-left-right);
 let data=all,slots=all.length;
 if(session){
  bindSessionChart(canvasEl,opts.liveButton);
  const v=sessionView(canvasEl,all.length,{compactMax:w<600?80:140});
  const start=Math.max(0,Math.min(all.length-1,Math.round(v.start)));
  const vis=Math.max(1,Math.min(all.length-start,Math.round(v.visible)));
  data=all.slice(start,start+vis);
  slots=Math.max(1,Math.round(v.visible));
  v.left=left;v.plotW=plotW;v.slot=plotW/slots;
  if(opts.liveButton)opts.liveButton.hidden=!!v.pinned;
  canvasEl._sdRedraw=()=>renderPriceChart(canvasEl,bars,opts);
 }else{
  const maxBars=w<600?70:120;
  data=all.slice(-Math.min(all.length,maxBars));
  slots=maxBars;
 }
 const n=data.length;
 const vals=[];
 for(const b of data){
  for(const k of ['high','low','open','close','vwap','upper_1','lower_1']) if(Number.isFinite(b[k])) vals.push(b[k]);
 }
 const showMA=data.filter(b=>Number.isFinite(b.ma200)).length>=2;
 const range=opts.range||{};
 if(Number.isFinite(range.low)) vals.push(range.low);
 if(Number.isFinite(range.high)) vals.push(range.high);
 if(!vals.length)return;
 let lo=Math.min(...vals), hi=Math.max(...vals), span=Math.max(.05,hi-lo);
 lo-=span*.1; hi+=span*.1;
 const y=v=>top+(hi-v)/(hi-lo)*plotH;
 const slot=plotW/Math.max(slots,n,1);
 const tickW=Math.max(2, Math.min(4.5, slot*0.35));
 const xAt=i=>left+slot*(i+0.5);
 ctx.font='11px system-ui'; ctx.fillStyle='#8aa396'; ctx.textAlign='left';
 const money=typeof cash==='function'?cash:n=>Number(n).toFixed(2);
 for(let i=0;i<3;i++){
  const value=lo+(hi-lo)*i/2, yy=y(value);
  ctx.strokeStyle='#1c3328'; ctx.lineWidth=1; ctx.beginPath(); ctx.moveTo(left,yy); ctx.lineTo(w-right,yy); ctx.stroke();
  ctx.fillStyle='#8aa396'; ctx.fillText(money(value), 0, yy+4);
 }
 const dash=(color,value)=>{
  if(!Number.isFinite(value))return;
  ctx.save(); ctx.setLineDash([4,5]); ctx.strokeStyle=color; ctx.lineWidth=1;
  ctx.beginPath(); ctx.moveTo(left,y(value)); ctx.lineTo(w-right,y(value)); ctx.stroke(); ctx.restore();
 };
 dash('#4f7360', range.low); dash('#4f7360', range.high);
 const strokeSeries=(key,color,width,alpha)=>{
  ctx.save(); ctx.strokeStyle=color; ctx.globalAlpha=alpha==null?1:alpha; ctx.lineWidth=width||1;
  ctx.beginPath(); let started=false;
  let any=false;
  data.forEach((b,i)=>{
   const v=b[key]; if(!Number.isFinite(v)){started=false;return;}
   const xx=xAt(i);
   if(started)ctx.lineTo(xx,y(v)); else{ctx.moveTo(xx,y(v)); started=true;}
   any=true;
  });
  if(any)ctx.stroke();
  ctx.restore();
 };
 // Extended-hours background: very light shade behind premarket / after-hours bars (display only).
 {let i=0;while(i<n){if(!data[i].ext){i++;continue;}let j=i;while(j+1<n&&data[j+1].ext)j++;ctx.save();ctx.fillStyle='rgba(138,163,150,0.07)';ctx.fillRect(left+slot*i,top,slot*(j-i+1),plotH+gap+volH);ctx.restore();i=j+1;}}
 strokeSeries('upper_1','#7d9a8c',1,0.85);
 strokeSeries('lower_1','#7d9a8c',1,0.85);
 if(volH){
  const maxVol=Math.max(1,...data.map(b=>Number(b.volume)||0));
  const volY=top+plotH+gap;
  const vw=Math.max(1,Math.min(slot*0.55,session?5:4));
  data.forEach((b,i)=>{
   const vol=Number(b.volume)||0, up=b.close>=b.open, bh=Math.max(1,(vol/maxVol)*volH);
   ctx.globalAlpha=b.ext?0.3:0.75; ctx.fillStyle=up?'#3ee08f':'#ff8080';
   ctx.fillRect(xAt(i)-vw/2, volY+volH-bh, vw, bh);
  });
  ctx.globalAlpha=1;
 }
 data.forEach((b,i)=>{
  const o=b.open, hgt=b.high, l=b.low, c=b.close;
  if(![o,hgt,l,c].every(Number.isFinite))return;
  const color=c>=o?'#3ee08f':'#ff8080', xx=xAt(i);
  ctx.globalAlpha=b.ext?0.45:1;
  ctx.strokeStyle=color; ctx.lineWidth=1.15; ctx.lineCap='butt';
  ctx.beginPath(); ctx.moveTo(xx,y(hgt)); ctx.lineTo(xx,y(l)); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(xx-tickW,y(o)); ctx.lineTo(xx,y(o)); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(xx,y(c)); ctx.lineTo(xx+tickW,y(c)); ctx.stroke();
 });
 ctx.globalAlpha=1;
 if(showMA){ctx.save();ctx.beginPath();ctx.rect(left,top,plotW,plotH);ctx.clip();strokeSeries('ma200','#9b8fd9',1,0.55);ctx.restore();}   // subtle 200-period M1 SMA, clipped to the price pane (display only)
 strokeSeries('vwap','#f1d68e',1.6,1);
 if(session){
  const t0=data[0].ts, t1=data[data.length-1].ts;
  const spanMin=Number.isFinite(t0)&&Number.isFinite(t1)?Math.max(1,(t1-t0)/60):n;
  const step=chartTimeStep(spanMin,plotW);
  const candidates=[];
  data.forEach((b,i)=>{
   if(!Number.isFinite(b.ts))return;
   const {h:hh,m}=etHM(b.ts), minutes=hh*60+m;
   if(minutes%step===0){
    const text=formatChartTime(b.ts);
    if(!candidates.length||candidates.at(-1).text!==text)candidates.push({x:xAt(i),text});
   }
  });
  if(!candidates.length&&Number.isFinite(data[0].ts)){
   candidates.push({x:xAt(0),text:formatChartTime(data[0].ts)});
   if(data.length>1&&Number.isFinite(data[data.length-1].ts))candidates.push({x:xAt(data.length-1),text:formatChartTime(data[data.length-1].ts)});
  }
  const labels=placeXLabels(pickLabels(candidates,56),left,w-right);
  ctx.font='11px system-ui'; ctx.fillStyle='#8aa396';
  for(const lab of labels){ctx.textAlign=lab.align||'center'; ctx.fillText(lab.text,lab.x,h-5);}
  ctx.textAlign='left';
 }
}
