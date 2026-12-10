const fs=require('fs'),vm=require('vm'),assert=require('assert');
const root=__dirname+'/',html=fs.readFileSync(root+'desk_v11.html','utf8'),script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const calls=[],ctx=new Proxy({},{get:(o,k)=>o[k]||((...a)=>{for(const n of a)if(typeof n==='number')assert(Number.isFinite(n),k);calls.push([k,...a]);}),set:(o,k,v)=>(o[k]=v,true)});
const elements={};function element(attrs={}){const e={attrs,clientWidth:390,hidden:false,textContent:'',innerHTML:'',events:{},listenerOptions:{},getContext:()=>ctx,getAttribute:k=>attrs[k],setAttribute:(k,v)=>attrs[k]=v,focus:()=>{},getBoundingClientRect:()=>({left:0}),setPointerCapture:()=>{}};e.addEventListener=(k,f,opts)=>{e.events[k]=f;e.listenerOptions[k]=opts;};return e;}
for(const m of html.matchAll(/<[^>]+\bid="([^"]+)"[^>]*>/g)){elements[m[1]]=element();elements[m[1]].hidden=/\bhidden\b/.test(m[0]);}
for(const id of ['main-tabs','order-tabs']){const nav=html.match(new RegExp('<nav[^>]*id="'+id+'"[^>]*>([\\s\\S]*?)</nav>'))[1],buttons=[];for(const m of nav.matchAll(/<button([^>]*)>/g)){const attrs=Object.fromEntries([...m[1].matchAll(/([\w-]+)="([^"]*)"/g)].map(x=>[x[1],x[2]]));const b=elements[attrs.id]=element(attrs);buttons.push(b);}elements[id].querySelectorAll=()=>buttons;}
const rangeButtons=[...html.matchAll(/data-history-range="([^"]+)"/g)].map(m=>{const e=element();e.dataset={historyRange:m[1]};return e;});
const modeButtons=[...html.matchAll(/data-pl-mode="([^"]+)"/g)].map(m=>{const e=element();e.dataset={plMode:m[1]};return e;});
let clock=new Date('2026-10-23T15:06:00-04:00').getTime();const D=Date;class TestDate extends D{constructor(...a){super(...(a.length?a:[clock]));}static now(){return clock;}}
const s=JSON.parse(fs.readFileSync(root+'test-data/desk-fixture.json'));s.now=clock/1000;s.account_summary={day:'2026-10-23',day_pl:-88.8,day_percent:-2.7577,start_equity:3220.04,reserved:0,available:187.29,baseline_source:'First fresh premarket Webull equity'};s.ai={configured:true,status:'Model <unsafe>',regime:'TRANSITION',budget:{available:true,budget_used_dollars:1.25},entry_mode:'DIRECT',position_reviews:{'0DTE':{state:'waiting_for_quote',age_seconds:22.4,exit_reason:''}},last_model_requests:[{lane:'NEXT',action:'ENTER',reason:'entry <unsafe>'}]};s.execution_alert='bad <unsafe>';s.entry_history=[{time:clock/1000,lane:'NEXT',state:'waiting',reason:'bad <unsafe>'}];
function testCalendar(year,month,today,pls={}){
 const startDow=new Date(Date.UTC(year,month-1,1)).getUTCDay();
 const last=new Date(Date.UTC(year,month,0)).getUTCDate();
 const cells=[];
 for(let i=0;i<startDow;i++)cells.push({kind:'pad',day:null,date:null,weekday:i,pl:null,is_today:false});
 for(let d=1;d<=last;d++){
  const date=`${year}-${String(month).padStart(2,'0')}-${String(d).padStart(2,'0')}`;
  const weekday=(startDow+d-1)%7,weekend=weekday===0||weekday===6,is_today=date===today,is_future=date>today;
  let kind,pl=null;
  if(is_future)kind='future';
  else if(weekend)kind='weekend';
  else if(is_today){kind='today';pl=Object.prototype.hasOwnProperty.call(pls,date)?pls[date]:null;}
  else{pl=Object.prototype.hasOwnProperty.call(pls,date)?pls[date]:0;kind=pl>0?'up':pl<0?'down':'flat';}
  cells.push({kind,day:d,date,weekday,pl,is_today});
 }
 while(cells.length%7)cells.push({kind:'pad',day:null,date:null,weekday:cells.length%7,pl:null,is_today:false});
 const weeks=[];for(let i=0;i<cells.length;i+=7)weeks.push(cells.slice(i,i+7));
 const total=weeks.flat().reduce((s,c)=>s+(c.pl!=null&&c.kind!=='weekend'&&c.kind!=='future'&&c.kind!=='pad'?c.pl:0),0);
 return {year,month,label:`${year}-${String(month).padStart(2,'0')}`,today,total,weeks,source:'test'};
}
const history={points:[0,10,20,30].map((n,i)=>({time:clock/1000-40+n,day:'2026-10-23',equity:[3220,3230,3100,3131.24][i],day_pl:[0,10,-120,-88.8][i],day_percent:[0,.31,-3.72,-2.76][i],segment:0})),observations:4,change:-88.8,percent:-2.7577,start_equity:3220,end_equity:3131.24};
const storage={},requests=[];const c={document:{getElementById:id=>{assert(elements[id],id);return elements[id]},querySelectorAll:sel=>typeof sel==='string'&&sel.includes('data-pl-mode')?modeButtons:rangeButtons},devicePixelRatio:1,fetch:async url=>{requests.push(url);return {ok:true,json:async()=>url.startsWith('/history')?history:s}},setTimeout:()=>{},window:{addEventListener:()=>{}},localStorage:{getItem:k=>storage[k],setItem:(k,v)=>storage[k]=v},Date:TestDate,Intl,Number,String,Math,JSON};
vm.createContext(c);vm.runInContext(fs.readFileSync(root+'chart_v11.js','utf8'),c);vm.runInContext(script,c);
(async()=>{await new Promise(setImmediate);s.spy={bid:700,ask:700.01,ts:clock/1000,received:clock/1000,source:'webull_rest_depth'};s.rest_health={accepted:12};await c.refresh();assert(elements.feed.textContent.includes('12 REST depth quotes'));assert(elements.feed.textContent.includes('source Webull REST depth'));s.storage_health={entry_allowed:false,reason:'Low disk space'};await c.refresh();assert(elements.feed.textContent.includes('Low disk space'));delete s.storage_health;assert(!elements.status.textContent.includes('cannot'));assert(elements.aiReviews.textContent.includes('waiting for quote'));s.ai.position_reviews['0DTE']={state:'protected_degraded',age_seconds:42};s.ai.recovery={required:true,successes:1};await c.refresh();assert(elements.aiReviews.textContent.includes('protected degraded'));assert(elements.aiReviews.textContent.includes('1/2 fresh reviews'));s.ai.position_reviews['0DTE']={state:'waiting_for_quote',age_seconds:22.4};s.ai.recovery={required:false};await c.refresh();assert(elements.aiReviews.textContent.includes('22.4s'));assert(!html.includes('12 seconds'));s.ai.position_reviews['0DTE']={state:'exit_latched',age_seconds:30.1,exit_reason:'test <unsafe>'};await c.refresh();assert(elements.aiReviews.textContent.includes('exit latched'));assert(elements.aiReviews.textContent.includes('test <unsafe>'));assert(elements.aiStatus.textContent.includes('Model <unsafe>'));assert(!elements.aiStatus.textContent.includes('API budget'));assert(!elements.aiStatus.textContent.includes('$1.25 / $20'));assert(elements['closed-evidence'].innerHTML.includes('entry &lt;unsafe&gt;'));assert(elements['closed-evidence'].innerHTML.includes('Latest model request: ENTER'));assert(elements.aiStatus.textContent.includes('Direct AI entries'));assert(elements['closed-evidence'].innerHTML.includes('0DTE · Decision evidence'));assert(elements['closed-evidence'].innerHTML.includes('NEXT · Decision evidence'));assert(!elements.lanes.innerHTML.includes('Decision evidence'));assert(elements['closed-evidence'].innerHTML.includes('No validated model response yet'));assert(!html.includes('id="directionChecks"'));assert(html.indexOf('id="closed-evidence"')<html.indexOf('id="panel-rules"'));assert(!html.includes('conditional plan'));assert(!html.includes('a 60-second cooldown'));assert(elements['entry-history'].innerHTML.includes('&lt;unsafe&gt;'));assert(!elements.lanes.innerHTML.includes('ledger'));assert(elements['lane-checks'].innerHTML.includes('&lt;unsafe&gt;'));assert(elements['lane-checks'].innerHTML.includes('2.200s'));assert(elements['orb-clock'].textContent.includes('ORB expired'));assert(html.includes('20/15 trailing stop'));assert(html.includes('40/50 profit lock'));assert(!html.includes('No fixed profit target or automatic profit trail'));assert(!html.includes('10% target on both expiries'));
 c.activate('main','pl');await new Promise(setImmediate);assert(elements['pl-today-line'].innerHTML.includes('Today'));assert(elements['pl-today-line'].innerHTML.includes('$-88.80'));assert(elements['pl-today-line'].innerHTML.includes('-2.76%'));assert(!elements['pl-metrics'].innerHTML.includes('Today'));assert(!elements['pl-range-line'].textContent.includes('Today'));assert.equal((elements['pl-headline'].textContent+elements['pl-range-line'].textContent+elements['pl-today-line'].innerHTML+elements['pl-metrics'].innerHTML).split('Today').length-1,1);assert(calls.some(x=>x[0]==='bezierCurveTo'));
 elements.plchart.events.pointermove({clientX:370});assert(elements['chart-tooltip'].textContent.includes('Account Value $3,131.24'));assert(elements['chart-tooltip'].textContent.includes('-2.76%'));assert(elements['chart-tooltip'].textContent.includes('$-88.80'));
 assert(html.includes('-webkit-user-select:none'));assert(html.includes('user-select:none'));assert(html.includes('-webkit-touch-callout:none'));assert(html.includes('touch-action:none'));assert(!html.includes('touch-action:pan-y'));assert(html.includes('-webkit-tap-highlight-color:transparent'));
 assert(elements.plchart.listenerOptions.touchstart&&elements.plchart.listenerOptions.touchstart.passive===false);
 assert(elements.plchart.listenerOptions.touchmove&&elements.plchart.listenerOptions.touchmove.passive===false);
 const touchEv=(x)=>({clientX:x,touches:[{clientX:x,clientY:10}],changedTouches:[{clientX:x,clientY:10}],cancelable:true,prevented:false,preventDefault(){this.prevented=true;},pointerType:'touch'});
 const evStart=touchEv(370);elements.plchart.events.touchstart(evStart);assert(evStart.prevented);assert(elements['chart-tooltip'].hidden===false);assert(elements['chart-tooltip'].textContent.includes('Account Value $3,131.24'));
 const evMove=touchEv(0);elements.plchart.events.touchmove(evMove);assert(evMove.prevented);assert(elements['pl-headline'].textContent.includes('$3,220'));assert(!elements['pl-today-line'].innerHTML.includes('Today'));
 const evEnd=touchEv(0);elements.plchart.events.touchend(evEnd);assert(evEnd.prevented);assert(elements['chart-tooltip'].hidden);assert(elements['pl-headline'].textContent.includes('$3,131.24'));assert(elements['pl-today-line'].innerHTML.includes('Today'));
 elements.plchart.events.touchstart(touchEv(0));const evCancel=touchEv(0);elements.plchart.events.touchcancel(evCancel);assert(evCancel.prevented);assert(elements['chart-tooltip'].hidden);assert(elements['pl-headline'].textContent.includes('$3,131.24'));
 const evSel={cancelable:true,prevented:false,preventDefault(){this.prevented=true;}};elements.plchart.events.selectstart(evSel);assert(evSel.prevented);
 const evMenu={cancelable:true,prevented:false,preventDefault(){this.prevented=true;}};elements.plchart.events.contextmenu(evMenu);assert(evMenu.prevented);
 for(const b of rangeButtons){b.events.click();await new Promise(setImmediate);assert(requests.includes('/history?range='+b.dataset.historyRange));}
 c.activate('main','orders');c.activate('order','broker');assert(!elements['orders-broker'].hidden);assert(elements['orders-trades'].hidden);assert.equal(storage['spy-v11-order-tab'],'broker');c.activate('order','trades');assert(!elements['orders-trades'].hidden);assert(elements['orders-broker'].hidden);assert.equal(storage['spy-v11-main-tab'],'orders');
 c.activate('main','pl');elements.plchart.clientWidth=1100;c.renderPL(s);assert(calls.every(a=>a.slice(1).every(n=>typeof n!=='number'||Number.isFinite(n))));
 // Monotone interpolation passes through observed turns without overshooting.
 let prev;const path={moveTo:(x,y)=>prev={x,y},bezierCurveTo:(x1,y1,x2,y2,x,y)=>{for(let k=0;k<=100;k++){const t=k/100,u=1-t,v=u*u*u*prev.y+3*u*u*t*y1+3*u*t*t*y2+t*t*t*y;assert(v>=Math.min(prev.y,y)-1e-7&&v<=Math.max(prev.y,y)+1e-7);}prev={x,y};}};
 c.monotonePath(path,[{x:0,y:0},{x:10,y:100},{x:15,y:-50},{x:100,y:20},{x:110,y:20}]);
 clock=new D('2026-10-24T00:00:01-04:00').getTime();c.renderPL(s);assert(!elements['pl-metrics'].innerHTML.includes('$-88.80'));assert(!elements['pl-metrics'].innerHTML.includes('Today'));assert(!elements['pl-today-line'].innerHTML.includes('Today'));
 s.feed_health={reason:'Healthy'};s.ai.status='AI response validated';await c.refresh();
 assert(elements.feed.textContent.includes('UNKNOWN'));assert(!elements.feed.textContent.includes('Healthy'));assert(elements.aiStatus.textContent.includes('state unknown'));
 c.fetch=async()=>{throw Error('synthetic disconnect')};await c.refresh();
 assert(elements.connection.textContent.includes('DISCONNECTED'));assert(elements.feed.textContent.includes('unknown'));assert(!elements.aiStatus.textContent.includes('validated'));assert(!elements.lanes.innerHTML.includes('current positions and evidence unknown'));assert(elements.lanes.innerHTML.includes('No confirmed open position')||elements.lanes.innerHTML.includes('Live trail')||elements.lanes.innerHTML.includes('Working order'));assert(elements['closed-evidence'].innerHTML.includes('Snapshot stale'));
 assert(!html.includes('paper-budget'));assert(!html.includes('Spent today'));
 assert(elements['think-bias']);assert(elements['think-decision']);assert(elements['think-watch']);assert(elements['think-details']);
 s.feed_health={reason:'Healthy'};s.now=clock/1000;s.ai.status='AI response validated';s.ai_thinking={bias:{m1:'Bull',m5:'Bull',m15:'Bear',spy:'700.00',vwap:'699.50',vs_vwap:'+0.50 above VWAP'},decision:{action:'WAIT',reason:'No qualifying setup',lane:'0DTE'},watching:'Waiting for a setup trigger',details:{vwap:'699.50',or_high:'701.00',or_low:'698.00',gate:'No qualifying setup',anti_chase:'Clear',filter:'Clear',candidates:[{symbol:'SPY261023P00700000',side:'PUT',strike:700,bid:1.1,ask:1.12,status:'chosen',why:'Nearest qualifying contract'}],as_of:'10:00:00 ET'}};
 c.fetch=async url=>{requests.push(url);if(String(url).startsWith('/history'))return {ok:true,json:async()=>history};if(String(url).startsWith('/calendar')){const m=/month=(\d{4})-(\d{2})/.exec(String(url));const year=m?+m[1]:2026,month=m?+m[2]:10;return {ok:true,json:async()=>testCalendar(year,month,'2026-10-23')};}return {ok:true,json:async()=>s};};
 await c.refresh();
 assert(elements['think-bias'].innerHTML.includes('M1'));assert(elements['think-bias'].innerHTML.includes('Bull'));assert(elements['think-decision'].innerHTML.includes('WAIT'));assert(elements['think-decision'].innerHTML.includes('No qualifying setup'));assert(elements['think-watch'].textContent.includes('Waiting for a setup trigger'));assert(elements['think-details'].innerHTML.includes('Gate-v1'));assert(elements['think-details'].innerHTML.includes('Nearest qualifying contract'));assert(!elements.aiStatus.textContent.includes('API budget'));
 s.lanes['0DTE']={position:{symbol:'SPY261023C00700000',side:'CALL',entry:2,peak_bid:2.5,stop_spy:698.5,entry_type:'AI',ai_reason:'hold',ai_review_at:clock/1000,estop:{price:1,state:'working'}},pending:null};
 s.quotes={'SPY261023C00700000':{bid:2.3,ask:2.32,ts:clock/1000,received:clock/1000}};
 s.exit_rules={option_trail_arm:0.20,option_trail_giveback:0.15,profit_lock_activate:0.40,profit_lock_giveback:0.50,broker_emergency_stop_fraction:0.50};
 await c.refresh();
 const lane=elements.lanes.innerHTML;
 assert(lane.includes('Live trail stop'));assert(lane.includes('Live $2.13'));assert(lane.includes('40/50 profit lock'));assert(lane.includes('Arm @ $2.80'));assert(lane.includes('emergency stop'));assert(lane.includes('$1.00'));assert(lane.includes('Structure stop (SPY)'));assert(lane.includes('$698.50'));assert(lane.includes('Entry → Bid · Peak'));
 s.lanes['0DTE'].position.peak_bid=3;
 await c.refresh();
 assert(elements.lanes.innerHTML.includes('Live $2.50'));
 delete s.lanes['0DTE'].position;await c.refresh();
 assert(elements.lanes.innerHTML.includes('No confirmed open position'));assert(!elements.lanes.innerHTML.includes('Live trail stop'));

 // Rebuilt P/L chart: daily closes, even day spacing, last-value buckets, modes, ticks, no V11 clutter.
 assert.equal(modeButtons.length,3);
 const ts=iso=>new D(iso).getTime()/1000;
 const week={points:[
  {time:ts('2026-11-15T16:00:00-05:00'),day:'2026-11-15',equity:3522.83,flows:0},
  {time:ts('2026-11-16T10:00:00-05:00'),day:'2026-11-16',equity:3500,flows:0},
  {time:ts('2026-11-16T16:00:00-05:00'),day:'2026-11-16',equity:3580.87,flows:0},
  {time:ts('2026-11-23T16:00:00-05:00'),day:'2026-11-23',equity:4110.91,flows:0}
 ],start_equity:3522.83,end_equity:4110.91,change:588.08,percent:16.69,observations:31408};
 const month=c.prepareSeries(week,'1M');
 assert.equal(month.grain,'day');assert.equal(month.points.length,3);
 assert.equal(month.points.map(p=>p.equity).join(','),'3522.83,3580.87,4110.91');
 assert.equal(month.offsets.join(','),'0,1,2');
 const oneDay=c.prepareSeries({points:history.points},'1D');
 assert.equal(oneDay.grain,'intraday');assert.equal(oneDay.points.length,4);
 const needle=Array.from({length:20},(_,i)=>({time:i,day:'2026-11-23',equity:i===3?0:i===4?100:10}));
 const reduced=c.lastValueBuckets(needle,4);
 assert(!reduced.some(p=>p.equity===0), 'min/max bucket lows must not be kept');
 assert(reduced.some(p=>p.equity===100));
 const ticks=c.niceTicks(3298.23,4244.69,5);
 assert(ticks.every(v=>Number.isFinite(v)));
 assert(!ticks.some(v=>String(v).includes('3298.23')||String(v).includes('4244.69')));
 assert(ticks.every(v=>Math.abs(v-Math.round(v))<1e-9||Math.abs(v*2-Math.round(v*2))<1e-9));
 assert(!html.includes('History starts with this V11 installation'));
 assert(!html.includes('bucket highs/lows'));
 assert(!html.includes('account observations'));
 clock=new D('2026-11-23T18:00:00-05:00').getTime();s.account_summary={day:'2026-11-23',day_pl:404.2,day_percent:10.9045,start_equity:3706.71,baseline_source:'First fresh premarket Webull equity'};
 const histFor=range=>range==='1W'?Object.assign({},week,{change:530.04,percent:14.80,start_equity:3580.87,points:week.points.filter(p=>p.day>='2026-11-17')}):((range&&range!=='1D')?week:history);
 c.fetch=async url=>{requests.push(url);const range=(/range=([^&]+)/.exec(url)||[])[1];return {ok:true,json:async()=>url.startsWith('/history')?histFor(range):s};};
 const headerText=()=>elements['pl-headline'].textContent+elements['pl-range-line'].textContent+elements['pl-today-line'].innerHTML+elements['pl-metrics'].innerHTML;
 const todayCount=s=>(s.match(/Today/g)||[]).length;
 c.activate('main','pl');
 const weekBtn=rangeButtons.find(b=>b.dataset.historyRange==='1W');
 weekBtn.events.click();await new Promise(setImmediate);
 assert(elements['pl-today-line'].innerHTML.includes('1W'));assert(elements['pl-today-line'].innerHTML.includes('+$530.04'));assert(elements['pl-today-line'].innerHTML.includes('+14.80%'));
 assert(!elements['pl-today-line'].innerHTML.includes('Today'));
 assert(elements['pl-metrics'].innerHTML.includes('Today'));assert(elements['pl-metrics'].innerHTML.includes('+$404.20'));assert(elements['pl-metrics'].innerHTML.includes('+10.90%'));
 assert.equal(todayCount(headerText()),1);
 await c.refresh();assert.equal(todayCount(headerText()),1);assert(elements['pl-today-line'].innerHTML.includes('1W +$530.04'));
 const monthBtn=rangeButtons.find(b=>b.dataset.historyRange==='1M');
 monthBtn.events.click();await new Promise(setImmediate);
 assert(elements['pl-headline'].textContent.includes('$4,110.91'));
 assert(elements['pl-range-line'].textContent.includes('Nov 15'));
 assert(elements['pl-range-line'].textContent.includes('Nov 23'));
 assert(elements['pl-today-line'].innerHTML.includes('1M'));assert(elements['pl-today-line'].innerHTML.includes('+$588.08'));assert(elements['pl-today-line'].innerHTML.includes('+16.69%'));
 assert(!elements['pl-today-line'].innerHTML.includes('Today'));
 assert(elements['pl-metrics'].innerHTML.includes('Today'));assert(elements['pl-metrics'].innerHTML.includes('+$404.20'));assert(elements['pl-metrics'].innerHTML.includes('+10.90%'));
 assert.equal(todayCount(headerText()),1);
 await c.refresh();assert.equal(todayCount(headerText()),1);assert(elements['pl-today-line'].innerHTML.includes('1M +$588.08'));
 // P/L and P/L% stay non-duplicated and keep the period + Today lines.
 const plBtnEarly=modeButtons.find(b=>b.dataset.plMode==='pl');plBtnEarly.events.click();
 assert(elements['pl-headline'].textContent.includes('+$588.08'));assert.equal(todayCount(headerText()),1);assert(elements['pl-today-line'].innerHTML.includes('+16.69%'));
 const pctBtnEarly=modeButtons.find(b=>b.dataset.plMode==='pct');pctBtnEarly.events.click();
 assert(elements['pl-headline'].textContent.includes('+16.69%'));assert.equal(todayCount(headerText()),1);
 modeButtons.find(b=>b.dataset.plMode==='value').events.click();
 const placed=c.placeXLabels([{x:14,text:'9:30 AM'},{x:160,text:'12:30 PM'},{x:314,text:'4:00 PM'}],14,314);
 assert.equal(placed[0].align,'left');assert(placed[0].x>=14);assert.equal(placed.at(-1).align,'right');assert(placed.at(-1).x<=314);
 const drawn=vm.runInContext('lastXLabels',c);
 assert(drawn.length>=2);assert.equal(drawn[0].align,'left');assert(drawn[0].x>=14);assert.equal(drawn.at(-1).align,'right');assert(drawn.at(-1).x<= (elements.plchart.clientWidth||1100));
 const dayBtn=rangeButtons.find(b=>b.dataset.historyRange==='1D');
 dayBtn.events.click();await new Promise(setImmediate);
 assert(elements['pl-today-line'].innerHTML.includes('Today'));assert(elements['pl-today-line'].innerHTML.includes('+$404.20'));assert(elements['pl-today-line'].innerHTML.includes('+10.90%'));
 assert(!elements['pl-metrics'].innerHTML.includes('Today'));assert.equal(todayCount(headerText()),1);
 await c.refresh();assert.equal(todayCount(headerText()),1);assert(!elements['pl-metrics'].innerHTML.includes('Today'));
 // back to 1M for remaining assertions
 monthBtn.events.click();await new Promise(setImmediate);
 assert(elements['pl-strip'].innerHTML.includes('Period change'));
 assert(elements['pl-strip'].innerHTML.includes('+$588.08'));
 assert(elements['pl-strip'].innerHTML.includes('+16.69%'));
 assert(elements['pl-strip'].innerHTML.includes('Today'));
 assert(elements['pl-strip'].innerHTML.includes('+$404.20'));
 assert(!elements['pl-strip'].innerHTML.includes('V11'));
 assert(!elements['pl-note'].textContent.includes('V11'));
 assert(!elements['period-result'].textContent.includes('account observations'));
 assert(!String(elements['pl-range-line'].textContent+elements['pl-strip'].innerHTML+elements['pl-note'].textContent).includes('31408'));
 const texts=calls.filter(x=>x[0]==='fillText').map(x=>String(x[1]));
 assert(!texts.some(t=>t.includes('3,298.23')||t.includes('3,613.72')||t.includes('account observations')));
 const plBtn=modeButtons.find(b=>b.dataset.plMode==='pl'),pctBtn=modeButtons.find(b=>b.dataset.plMode==='pct'),valueBtn=modeButtons.find(b=>b.dataset.plMode==='value');
 plBtn.events.click();assert(elements['pl-headline'].textContent.includes('+$588.08'));
 pctBtn.events.click();assert(elements['pl-headline'].textContent.includes('+16.69%'));
 valueBtn.events.click();assert(elements['pl-headline'].textContent.includes('$4,110.91'));
 const single=c.prepareSeries(history,'1M');assert.equal(single.grain,'intraday');

 // Simplified Orders tab: summary strip, collapsed trade rows, Trades/Broker toggle, quiet flat state, escaping.
 {
  const T=iso=>new D(iso).getTime()/1000;
  s.now=clock/1000;s.lanes={'0DTE':{position:null,pending:null},'NEXT':{position:null,pending:null}};s.broker.open_orders=[];s.review=null;s.execution_alert='';
  s.trades=[
   {lane:'0DTE',entry_type:'AI',symbol:'SPY261123C00722000',qty:1,entry:1.24,exit:1.58,gross:34,net:null,time:T('2026-11-23T10:12:05-05:00'),exit_time:T('2026-11-23T10:19:40-05:00'),exit_reason:'Trail +20/15: bid <unsafe> fell 16%',buy_id:'sdBUY<x>1',sell_id:'sdSELL1',peak_bid:1.86,stop_spy:720.5,estop:{price:0.62,status:'CANCELLED'},ai_reason:'thesis <unsafe>'},
   {lane:'0DTE',entry_type:'AI',symbol:'SPY261123P00721000',qty:1,entry:2.19,exit:1.98,gross:-21,net:null,time:T('2026-11-23T11:52:00-05:00'),exit_time:T('2026-11-23T12:03:00-05:00'),exit_reason:'AI structure stop invalidated',buy_id:'sdBUY2',sell_id:'sdSELL2'},
   {lane:'0DTE',entry_type:'AI',symbol:'SPY261120P00713000',qty:1,entry:2.94,exit:3.99,gross:105,net:null,time:T('2026-11-20T10:01:00-05:00'),exit_time:T('2026-11-20T10:20:00-05:00'),exit_reason:'Profit lock: bid gave back 50%',buy_id:'sdBUY3',sell_id:'sdSELL3'}
  ];
  s.outcomes=[{text:'0DTE buy confirmed: 1 contract at $1.24',time:T('2026-11-23T10:12:06-05:00')},{text:'0DTE cancel: Request failed: ServerException <b>x</b> | http_status=417 | message=Your order is being submitted. Please try again later. extra padding text here',time:T('2026-11-23T10:30:00-05:00')}];
  await c.refresh();
  const sum=elements['orders-summary'].innerHTML,tr=elements.trades.innerHTML,early=elements['trades-earlier'].innerHTML,outs=elements.outcomes.innerHTML;
  assert(sum.includes('>Trades<')&&sum.includes('<b>2</b>'));assert(sum.includes('1W · 1L'));assert(sum.includes('Day P/L'));assert(sum.includes('+$404.20'),'orders strip uses Webull day P/L');assert(!sum.includes('+$13.00'),'no gross ledger sum in strip');assert(!sum.includes('Realized'));assert(!elements['trades-head'].innerHTML.includes('$'));assert(sum.includes('Working'));assert(!sum.includes(' hot'));
  assert(elements.lanes.innerHTML.includes('No confirmed open position'));assert(elements.lanes.innerHTML.includes('quiet-pill'));assert(!elements.lanes.innerHTML.includes('<table'));
  assert.equal((tr.match(/<details class="trade"/g)||[]).length,2);assert(!/<details class="trade"[^>]*\sopen/.test(tr),'trade rows collapsed by default');
  assert(tr.indexOf('721')<tr.indexOf('722'),'newest trade first');
  assert(tr.includes('SPY 722<span class="cp-C">C</span>'));assert(tr.includes('SPY 721<span class="cp-P">P</span>'));assert(tr.includes('×1'));
  assert(tr.includes('$1.24 → $1.58'));assert(tr.includes('10:12 – 10:19 AM'));assert(tr.includes('11:52 AM – 12:03 PM'));
  assert(tr.includes('>Trail<'));assert(tr.includes('>Structure stop<'));assert(tr.includes('+$34.00'));assert(tr.includes('+27.4%'));assert(tr.includes('−$21.00'));assert(tr.includes('t-pl green'));assert(tr.includes('t-pl red'));
  assert(tr.includes('Exit reason'));assert(tr.includes('sdBUY&lt;x&gt;1'));assert(tr.includes('&lt;unsafe&gt;'));assert(!tr.includes('<unsafe>'));assert(!tr.includes('<x>'));assert(tr.includes('Fees not reported yet'));assert(tr.includes('0.62 · cancelled'));
  assert(!elements['earlier-wrap'].hidden);assert(early.includes('Fri, Nov 20'));assert(early.includes('>Profit lock<'));assert(early.includes('+$105.00'),'per-trade P/L stays in rows');assert(!/day-h[^]*?\+\$105\.00[^]*?<\/div>/.test(early.split('<details')[0]),'no gross day total in header');
  assert(outs.includes('ord ok'));assert(outs.includes('ord bad'));assert(outs.includes('&lt;b&gt;x&lt;/b&gt;'));assert(!outs.includes('<b>x</b>'));assert(outs.includes('<details>'));assert(outs.indexOf('Cancel')<outs.indexOf('Buy confirmed'),'newest broker activity first');assert(outs.includes('0DTE · 10:12 AM'));
  const ui=vm.runInContext('uiOpen',c);ui.add('t:sdSELL1');await c.refresh();assert(/data-key="t:sdSELL1" open/.test(elements.trades.innerHTML),'expanded row survives refresh');ui.clear();await c.refresh();assert(!/\sopen>/.test(elements.trades.innerHTML));
  // Working orders emphasise the strip and expand the active section.
  s.lanes['0DTE'].pending={kind:'buy',status:'working <unsafe>',id:'sdP1'};s.broker.open_orders=[{symbol:'SPY261123C00722000',side:'BUY',qty:1,limit_price:1.3,status:'WORKING',id:'sdP1'}];await c.refresh();
  assert(elements['orders-summary'].innerHTML.includes(' hot'));assert(elements.lanes.innerHTML.includes('Working order'));assert(elements.lanes.innerHTML.includes('Open broker orders'));assert(elements.lanes.innerHTML.includes('working &lt;unsafe&gt;'));assert(!elements.lanes.innerHTML.includes('quiet-pill'));
  assert(elements['ov-position'].innerHTML.includes('1 working order'));
  s.lanes['0DTE'].pending=null;s.broker.open_orders=[];
  // Overview hero, health strip and flat position card.
  await c.refresh();
  assert.equal(elements['ov-equity'].textContent,'$'+Number(s.broker.balance.equity).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}));assert(elements['ov-day'].innerHTML.includes('Today'));assert(elements['ov-day'].innerHTML.includes('+$404.20'));assert(elements['ov-day'].innerHTML.includes('+10.90%'));
  assert(!elements['overview-summary'].innerHTML.includes('Realized'));assert(!elements['overview-summary'].innerHTML.includes('$'),'overview strip has no competing P/L');assert(elements['overview-summary'].innerHTML.includes('Trades today'));assert(elements.balances.innerHTML.includes('Account value'));assert(elements.balances.innerHTML.includes('Day P/L'));assert(elements.balances.innerHTML.includes('+$404.20'));assert(!elements.balances.innerHTML.includes('Reserved'));for(const id of ['ov-day','overview-summary','balances','orders-summary'])assert(!/Realized|\+\$13\.00/.test(elements[id].innerHTML),id);
  assert(elements.health.innerHTML.includes('Stream')&&elements.health.innerHTML.includes('AI')&&elements.health.innerHTML.includes('Market'));
  assert(!elements['think-bias'].innerHTML.includes('vs VWAP'));assert(!/VWAP[^<]*<\/span>\s*<b>[^<]*VWAP/.test(elements['think-bias'].innerHTML));s.ai_thinking.bias={m1:'Bull'};s.vwap={ready:false};s.bars=[];await c.refresh();assert(elements['think-bias'].innerHTML.includes('<b>VWAP waiting</b>'));assert(!elements['think-bias'].innerHTML.includes('VWAP VWAP'));s.ai.status='Local AI (qwen3:4b-instruct via Ollama, free): gate-v1';s.ai.configured=true;await c.refresh();assert.equal(elements.aiBadge.textContent,'Local · qwen3:4b');assert(elements.aiStatus.textContent.includes('qwen3:4b-instruct'));
  assert(elements['ov-position'].innerHTML.includes('Flat'));assert(elements['ov-position'].innerHTML.includes('Trail 20/15 · Lock 40/50 · E-stop −50%'));
  assert.equal(elements.connection.className,'conn ok');assert(elements.connection.textContent.startsWith('Live'));
  // Fresh morning: clean empty states.
  s.trades=[];s.outcomes=[];await c.refresh();
  assert(elements.trades.innerHTML.includes('No trades yet today'));assert(elements['earlier-wrap'].hidden);assert(elements.outcomes.innerHTML.includes('No broker activity yet'));assert(elements['orders-summary'].innerHTML.includes('<b>0</b>'));
  // SPY $/% change, last-good reads, and candlesticks.
  const saveClock=clock;
  s.spy={bid:702,ask:702.02,ts:clock/1000,received:clock/1000,source:'stream'};s.prior_close=700;s.session_close=null;
  clock=new D('2026-11-24T10:30:00-05:00').getTime();s.now=clock/1000;await c.refresh();
  assert(elements['spy-chg'].innerHTML.includes('Today'));assert(elements['spy-chg'].innerHTML.includes('green'));assert(elements['spy-chg'].innerHTML.includes('+$2.01')||elements['spy-chg'].innerHTML.includes('+2.01'));
  clock=new D('2026-11-24T08:15:00-05:00').getTime();s.now=clock/1000;await c.refresh();
  assert(elements['spy-chg'].innerHTML.includes('Pre'));
  s.session_close=701;clock=new D('2026-11-24T16:10:00-05:00').getTime();s.now=clock/1000;await c.refresh();
  assert(elements['spy-chg'].innerHTML.includes('After-hours'));assert(elements['spy-chg'].innerHTML.includes('green'));
  const keptSpy=elements.spy.textContent, keptChg=elements['spy-chg'].innerHTML, keptLanes=elements.lanes.innerHTML;
  const keepGood=c.fetch;
  c.fetch=async()=>({ok:true,text:async()=>''});await c.refresh();
  assert.equal(elements.connection.className,'conn down');assert.equal(elements.spy.textContent,keptSpy);assert.equal(elements['spy-chg'].innerHTML,keptChg);assert.equal(elements.lanes.innerHTML,keptLanes);
  c.fetch=async()=>({ok:true,text:async()=>'{not json'});await c.refresh();
  assert.equal(elements.spy.textContent,keptSpy);assert.equal(elements.lanes.innerHTML,keptLanes);
  c.fetch=async()=>({ok:true,text:async()=>'{"now":1}'});await c.refresh();
  assert.equal(elements.lanes.innerHTML,keptLanes);
  c.fetch=keepGood;
  s.bars=[{ts:1,open:700,high:701,low:699.5,close:700.8,vwap:700.2,volume:100,upper_1:701.5,lower_1:698.9},{ts:2,open:700.8,high:700.9,low:699.8,close:700.1,vwap:700.25,volume:80,upper_1:701.6,lower_1:698.8},{ts:3,open:700.1,high:702,low:700,close:701.8,vwap:700.4,volume:90,upper_1:701.8,lower_1:698.9}];
  const beforeCalls=calls.length;c.drawPrice(s);
  const overviewCalls=calls.slice(beforeCalls);
  assert(overviewCalls.some(a=>a[0]==='fillRect'),'overview volume bars');
  assert(overviewCalls.some(a=>a[0]==='stroke'||a[0]==='beginPath'));
  const tickMoves=overviewCalls.filter(a=>a[0]==='moveTo');
  const tickLines=overviewCalls.filter(a=>a[0]==='lineTo');
  assert(tickMoves.length>=9&&tickLines.length>=9,'overview OHLC ticks');
  assert(html.includes('data-tab="chart"'));assert(html.includes('id="sessionchart"'));assert(html.includes('id="chart-live"'));assert(html.includes('id="panel-chart"'));
  assert(typeof c.formatChartTime==='function');assert.equal(c.formatChartTime(Date.parse('2026-11-24T09:30:00-05:00')/1000),'9:30');assert.equal(c.formatChartTime(Date.parse('2026-11-24T10:30:00-05:00')/1000),'10:30');
  const sessStart=Date.parse('2026-11-24T09:30:00-05:00')/1000;
  const sessionBars=Array.from({length:210},(_,i)=>({ts:sessStart+i*60,open:700+(i%4)*0.2,high:701+(i%4)*0.2,low:699.4,close:i%3?700.4:699.8,volume:80+i,vwap:700.2,upper_1:701.8,lower_1:698.6}));
  const sessionCanvas=elements.sessionchart;sessionCanvas.clientWidth=390;elements['chart-live'].hidden=true;
  const beforeSession=calls.length;c.renderPriceChart(sessionCanvas,sessionBars,{mode:'session',height:300,liveButton:elements['chart-live']});
  const sessionCalls=calls.slice(beforeSession);
  const texts=sessionCalls.filter(a=>a[0]==='fillText').map(a=>String(a[1]));
  assert(texts.includes('9:30')||texts.includes('10:30')||texts.includes('11:00')||texts.includes('12:00'),'time axis labels');
  assert(sessionCalls.some(a=>a[0]==='fillRect'),'volume bars');
  assert(elements['chart-live'].hidden,'live stays hidden when pinned');
  const startPinned=sessionCanvas._sdView.start;
  sessionCanvas.events.pointerdown({clientX:80,pointerId:1,pointerType:'mouse',cancelable:true,preventDefault(){}});
  sessionCanvas.events.pointermove({clientX:240,pointerId:1,pointerType:'mouse',cancelable:true,preventDefault(){}});
  sessionCanvas.events.pointerup({clientX:240,pointerId:1,pointerType:'mouse',cancelable:true,preventDefault(){}});
  assert(!sessionCanvas._sdView.pinned,'drag unpins from live');
  assert(sessionCanvas._sdView.start<startPinned,'drag right reveals earlier bars');
  assert(!elements['chart-live'].hidden,'Live button appears when scrolled back');
  const heldStart=sessionCanvas._sdView.start;
  const later=sessionBars.concat([{ts:sessStart+210*60,open:700,high:701,low:699,close:700.5,volume:90,vwap:700.3,upper_1:701.9,lower_1:698.7}]);
  c.renderPriceChart(sessionCanvas,later,{mode:'session',height:300,liveButton:elements['chart-live']});
  assert.equal(sessionCanvas._sdView.start,heldStart,'new bars do not yank a scrolled view');
  assert(!sessionCanvas._sdView.pinned);
  elements['chart-live'].events.click({preventDefault(){},stopPropagation(){}});
  assert(sessionCanvas._sdView.pinned,'Live jumps to the latest bars');
  assert(elements['chart-live'].hidden);
  clock=saveClock;s.now=clock/1000;s.bars=[];s.session_close=null;s.prior_close=null;await c.refresh();
  // Disconnect banner still loud.
  const keep=c.fetch;c.fetch=async()=>{throw Error('synthetic disconnect')};await c.refresh();assert.equal(elements.connection.className,'conn down');assert(elements.connection.textContent.includes('DISCONNECTED'));assert(elements.health.innerHTML.includes('unknown'));assert.equal(elements.aiBadge.textContent,'AI unknown');assert(!elements.lanes.innerHTML.includes('current positions and evidence unknown'));assert(elements.lanes.innerHTML.includes('No confirmed open position'));assert(elements.trades.innerHTML.includes('No trades yet today'));c.fetch=keep;
  // Static structure: segmented toggle defaults to Trades, Rules are clean V12 cards, no tables in Orders.
  const orders=html.slice(html.indexOf('id="panel-orders"'),html.indexOf('id="panel-rules"')),rules=html.slice(html.indexOf('id="panel-rules"'),html.indexOf('</main>'));
  assert(/data-order-tab="trades"/.test(html)&&/id="tab-trades"[^>]*aria-selected="true"/.test(html));assert(/id="orders-broker"[^>]*hidden/.test(html));assert(!orders.includes('<table'));
  for(const t of ['qwen3:4b-instruct','$0 · cloud AI off','09:30 – 15:00 ET','15:45 ET','20/15 trailing stop','40/35 profit lock','−50%'])assert(rules.includes(t),t);assert(rules.includes('id="rule-lock-label"'));
  assert(!rules.includes('V11'));assert(!/no broker-held protective stop/i.test(html));assert(!rules.includes('<p>The model'));assert(rules.includes('class="kv"'));

 // Monthly P/L calendar: real weekdays for Nov 2026 and Dec 2026, Today uses live day P/L.
 assert(html.includes('id="pl-calendar"'));assert(html.includes('P/L Calendar'));
 assert(html.includes('id="panel-pl"') && html.indexOf('id="pl-calendar"')>html.indexOf('id="plchart"') && html.indexOf('id="pl-calendar"')<html.indexOf('id="panel-orders"'));
 const nov=c.calendarGrid(2026,11);
 assert.equal(nov.length,5,'Nov 2026 is five weeks');
 assert.equal(nov[0][0].day,1);assert.equal(nov[0][0].weekday,0,'Nov 1 2026 is Sunday');
 assert.equal(nov[0].map(x=>x.day).join(','),'1,2,3,4,5,6,7');
 assert.equal(nov[3][2].day,24);assert.equal(nov[3][2].weekday,2,'Nov 24 2026 is Tuesday');
 assert.equal(nov[4][0].day,29);assert.equal(nov[4][1].day,30);assert.equal(nov[4][2].day,null);
 const dec=c.calendarGrid(2026,12);
 assert.equal(dec.length,5,'Dec 2026 is five weeks');
 assert.equal(dec[0][0].day,null);assert.equal(dec[0][1].day,null,'Dec 2026 starts Tuesday, two leading blanks');
 assert.equal(dec[0][2].day,1);assert.equal(dec[0][2].weekday,2,'Dec 1 2026 is Tuesday');
 const d31=dec.flat().find(x=>x.day===31);assert.equal(d31.weekday,4,'Dec 31 2026 is Thursday');
 // Default month follows the current ET date; today's tile uses live day P/L.
 clock=new D('2026-10-23T15:06:00-04:00').getTime();s.now=clock/1000;
 s.account_summary={...s.account_summary,day:'2026-10-23',day_pl:-88.8,day_percent:-2.7577};
 const etm=c.currentETMonth();assert.equal(etm.year,2026);assert.equal(etm.month,10);
 c.calendarMonth=etm;
 c.calendarData=testCalendar(2026,10,'2026-10-23');
 c.calendarFetched=Date.now();c.renderPLCalendar(s);
 assert.equal(elements['cal-month-label'].textContent,'2026-10');
 const oct=elements['pl-calendar'].innerHTML;
 assert(oct.includes('data-date="2026-10-01"')&&oct.includes('data-weekday="4"'),'Oct 1 2026 is Thursday');
 assert(/data-date="2026-10-01"[^>]*data-weekday="4"/.test(oct)||/data-weekday="4"[^>]*data-date="2026-10-01"/.test(oct));
 assert(oct.includes('data-date="2026-10-23"')&&oct.includes('Today'),'today tile is labeled Today');
 assert(oct.includes('−88.80')||oct.includes('-88.80'),'today tile uses live account_summary.day_pl');
 // November placement in the rendered grid, with live today overlay.
 const saveClock2=clock;clock=new D('2026-11-24T16:30:00-05:00').getTime();s.now=clock/1000;
 s.account_summary={...s.account_summary,day:'2026-11-24',day_pl:1.32,day_percent:0.03};
 c.calendarMonth={year:2026,month:11};
 c.calendarData=testCalendar(2026,11,'2026-11-24',{'2026-11-16':58.04,'2026-11-17':-13.60,'2026-11-18':-148.72,'2026-11-19':225.64,'2026-11-20':62.52,'2026-11-23':404.20,'2026-11-24':1.32});
 c.calendarFetched=Date.now();c.renderPLCalendar(s);
 assert.equal(elements['cal-month-label'].textContent,'2026-11');
 const novHtml=elements['pl-calendar'].innerHTML;
 const dates=[...novHtml.matchAll(/data-date="(2026-11-\d+)"/g)].map(m=>m[1]);
 assert.equal(dates[0],'2026-11-01','November starts on the first cell, a Sunday');
 assert(/data-date="2026-11-01"[^>]*data-weekday="0"/.test(novHtml)||/data-weekday="0"[^>]*data-date="2026-11-01"/.test(novHtml));
 assert(/data-date="2026-11-24"[^>]*data-weekday="2"/.test(novHtml)||/data-weekday="2"[^>]*data-date="2026-11-24"/.test(novHtml));
 assert(novHtml.includes('Today')&&(novHtml.includes('+1.32')),'Nov 24 today tile uses live +1.32');
 assert(novHtml.includes('+58.04')&&novHtml.includes('−13.60')||novHtml.includes('-13.60'));
 assert(novHtml.includes('+404.20'));
 c.calendarMonth={year:2026,month:12};c.calendarData=testCalendar(2026,12,'2026-11-24');c.calendarFetched=Date.now();c.renderPLCalendar(s);
 const decHtml=elements['pl-calendar'].innerHTML;
 const decDates=[...decHtml.matchAll(/data-date="(2026-12-\d+)"/g)].map(m=>m[1]);
 assert.equal(decDates[0],'2026-12-01');
 const beforeFirst=decHtml.slice(0,decHtml.indexOf('data-date="2026-12-01"'));
 assert.equal((beforeFirst.match(/cal-cell pad/g)||[]).length,2,'two leading blanks before Tuesday Dec 1');
 assert(/data-date="2026-12-01"[^>]*data-weekday="2"/.test(decHtml)||/data-weekday="2"[^>]*data-date="2026-12-01"/.test(decHtml));
 clock=saveClock2;s.now=clock/1000;s.account_summary.day='2026-10-23';s.account_summary.day_pl=-88.8;s.account_summary.day_percent=-2.7577;
 c.calendarMonth={year:2026,month:10};c.calendarData=testCalendar(2026,10,'2026-10-23');c.calendarFetched=Date.now();c.renderPLCalendar(s);
  assert(html.includes('@media(max-width:650px)'));assert(html.includes('overflow-x:hidden'));assert(html.includes('/chart_v11.js?v=20261125a'));assert(html.includes('id="spy-chg"'));assert(!html.includes('id="vwap"'));assert(html.includes('1× band'));assert(typeof c.renderPriceChart==='function');assert(typeof c.renderSpyChange==='function');
 }
 // ---- 2026-11-25 HNI-15/17: quote blanking fix, fixed bar spacing, extended hours, AI-down banner ----
 {
  const t0=clock/1000;
  s.lanes={'0DTE':{position:{symbol:'SPY261023C00700000',side:'CALL',entry:2,peak_bid:2.5,stop_spy:698.5,entry_type:'AI',ai_reason:'hold',ai_review_at:t0,estop:{price:1,state:'working'}},pending:null},'NEXT':{position:null,pending:null}};
  s.exit_rules={option_trail_arm:0.20,option_trail_giveback:0.15,profit_lock_activate:0.40,profit_lock_giveback:0.50,broker_emergency_stop_fraction:0.50};
  // trader snapshot 3 s behind the browser clock, quote 7 s old by trader clock (old rule blanked it at >5 s by browser clock)
  s.now=t0-3;s.quotes={'SPY261023C00700000':{bid:2.3,ask:2.32,ts:s.now-7,received:s.now-7}};
  await c.refresh();
  assert(elements['ov-position'].innerHTML.includes('$2.30'),'present bid always shows despite normal lag');
  assert(!elements['ov-position'].innerHTML.includes('100.0%'),'no -100%');
  assert(elements.lanes.innerHTML.includes('$2.30'),'orders lane shows bid too');
  // missing bid -> dash, never -100%
  s.quotes={'SPY261023C00700000':{bid:null,ask:2.32,ts:s.now-1,received:s.now-1}};await c.refresh();
  assert(!elements['ov-position'].innerHTML.includes('100.0%'),'null bid never renders -100%');
  assert(elements['ov-position'].innerHTML.includes('→ —'),'missing bid shows dash');
  assert(!elements.lanes.innerHTML.includes('100.0%'));
  // genuinely old quote (> 12 s since received by trader clock) -> dash
  s.quotes={'SPY261023C00700000':{bid:2.3,ask:2.32,ts:s.now-30,received:s.now-30}};await c.refresh();
  assert(elements['ov-position'].innerHTML.includes('→ —'),'old quote hidden');
  // positionTrailHtml directly: null bid -> no percent at all
  const ph=c.positionTrailHtml(s.lanes['0DTE'].position,null,null,s,t0);assert(!ph.includes('%</span>')||!ph.includes('100.0'),'trail html null bid');
  s.lanes={'0DTE':{position:null,pending:null},'NEXT':{position:null,pending:null}};s.quotes={};s.now=t0;
  // AI-down banner and pill
  s.local_ai_health={ollama_up:false,down_since:t0-600,error:'no answer',last_reply_at:t0-9000};await c.refresh();
  assert(!elements['ai-down'].hidden,'AI-down banner visible');assert(elements['ai-down'].innerHTML.includes('Local AI is DOWN'));
  assert(elements.health.innerHTML.includes('DOWN'),'health pill shows DOWN');
  s.local_ai_health={ollama_up:true,last_reply_at:t0-30,error:''};await c.refresh();
  assert(elements['ai-down'].hidden,'banner clears when Ollama answers');assert(!elements.health.innerHTML.includes('DOWN'));
  s.local_ai_health={ollama_up:null,error:'guard not running'};await c.refresh();
  assert(elements.health.innerHTML.includes('not verified'),'unknown liveness is not reported as ready');
  delete s.local_ai_health;
  // Fixed Webull-style spacing: 5 early bars pack left at a fixed slot width (no stretching)
  const ss=Date.parse('2026-11-25T09:30:00-05:00')/1000;
  const early=Array.from({length:5},(_,i)=>({ts:ss+i*60,open:700,high:700.5,low:699.5,close:700.2,volume:100,vwap:700.1,upper_1:701,lower_1:699}));
  const sc=elements.sessionchart;sc._sdView=null;sc.clientWidth=1000;
  let before=calls.length;c.renderPriceChart(sc,early,{mode:'session',height:380,liveButton:elements['chart-live']});
  let vol=calls.slice(before).filter(a=>a[0]==='fillRect').map(a=>a[1]);
  const plotW=1000-60-8,slot=plotW/140;
  assert(Math.abs(sc._sdView.slot-slot)<1e-9,'fixed slot width');assert.equal(sc._sdView.start,0);
  assert(vol.length>=5&&Math.max(...vol)<60+6*slot,'bars pack left from session start, right side empty');
  // Overview: 3 bars do not stretch across the width either
  const pc=elements.pricechart;pc.clientWidth=390;before=calls.length;c.renderPriceChart(pc,early.slice(0,3),{range:{},height:190});
  vol=calls.slice(before).filter(a=>a[0]==='fillRect').map(a=>a[1]);
  assert(vol.length>=3&&Math.max(...vol)<60+4*((390-68)/70),'overview fixed spacing');
  // Zoom/scroll still work on a full day
  const full=Array.from({length:300},(_,i)=>({ts:ss+i*60,open:700,high:700.5,low:699.5,close:700.2,volume:100,vwap:700.1}));
  sc._sdView=null;c.renderPriceChart(sc,full,{mode:'session',height:380,liveButton:elements['chart-live']});
  assert.equal(sc._sdView.start,160);assert(sc._sdView.pinned);
  sc.events.wheel({ctrlKey:true,deltaY:100,clientX:500,preventDefault(){}});assert(sc._sdView.visible>140,'zoom out');
  sc.events.wheel({deltaY:-200,deltaX:0,preventDefault(){}});assert(!sc._sdView.pinned,'scroll back unpins');
  elements['chart-live'].events.click({preventDefault(){},stopPropagation(){}});assert(sc._sdView.pinned,'Live re-pins');
  // Extended hours: premarket before / after-hours after regular bars, display only (no vwap on ext bars)
  const ext={pre:[{ts:ss-120,open:699,high:699.4,low:698.8,close:699.2,volume:10},{ts:ss-60,open:699.2,high:699.6,low:699,close:699.5,volume:12}],post:[{ts:ss+5*60,open:700.2,high:700.4,low:700,close:700.3,volume:5}]};
  const comb=c.withExtendedBars(early,ext);
  assert.equal(comb.length,8);assert.equal(comb[0].ext,'pre');assert.equal(comb[7].ext,'post');assert(!Number.isFinite(comb[0].vwap)&&!Number.isFinite(comb[7].vwap),'ext bars carry no VWAP');
  assert.equal(comb.filter(b=>!b.ext).length,5,'regular bars untouched');
  sc._sdView=null;before=calls.length;c.renderPriceChart(sc,comb,{mode:'session',height:380,liveButton:elements['chart-live']});
  assert(calls.slice(before).some(a=>a[0]==='fillRect'&&a[1]===60&&a[3]===2*slot),'premarket region lightly shaded');
  // premarket only (before 9:30): chart shows
  s.bars=[];s.ext_bars={pre:ext.pre,post:[]};c.drawPrice(s);assert(!elements.pricechart.hidden,'premarket bars render before the open');
  s.ext_bars=null;s.bars=[];
  // 200-MA line drawn only when available (display only)
  const withMA=full.map((b,i)=>({...b,ma200:699.9+i*0.001}));sc._sdView=null;before=calls.length;c.renderPriceChart(sc,withMA,{mode:'session',height:380});
  assert(calls.slice(before).some(a=>a[0]==='clip'),'MA line clipped to price pane');
  sc.clientWidth=390;sc._sdView=null;pc.clientWidth=390;
 }
 { // 2026-12-08: Rules lock label follows exit_rules; AI card shows 'Blocked by chop filter' when the chop filter refused an ENTER
  const ex={};const $=k=>ex[k]||(ex[k]={textContent:'',innerHTML:''});
  const src=html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const grab=name=>{const i=src.indexOf('function '+name+'(');let d=0,j=src.indexOf('{',i);for(let k=j;k<src.length;k++){if(src[k]==='{')d++;else if(src[k]==='}'){d--;if(!d)return src.slice(i,k+1);}}};
  const f=new Function('$','esc',grab('exitRules')+grab('renderExitRuleLabels')+grab('chopRefusal')+';return {renderExitRuleLabels,chopRefusal};')($,x=>String(x));
  f.renderExitRuleLabels({exit_rules:{option_trail_arm:0.2,option_trail_giveback:0.15,profit_lock_activate:0.4,profit_lock_giveback:0.35}});
  assert.equal(ex['rule-lock-label'].textContent,'40/35 profit lock');assert(ex['rule-lock-text'].textContent.includes('35% of the peak gain'));
  const nowS=1796751000;
  assert(f.chopRefusal({ai:{last_response:nowS-5,lane_outcomes:{'0DTE':{event:'ai_action_rejected',time:nowS-3,reason:'Chop-day break filter: chop day'}}}},nowS*1000));
  assert(!f.chopRefusal({ai:{last_response:nowS-1,lane_outcomes:{'0DTE':{event:'ai_action_rejected',time:nowS-30,reason:'Chop-day break filter: chop day'}}}},nowS*1000));
  assert(!f.chopRefusal({ai:{last_response:nowS-5,lane_outcomes:{'0DTE':{event:'ai_action_rejected',time:nowS-3,reason:'Offered contract changed'}}}},nowS*1000));
}
  {const dtg={enabled:true,day_type:'trend',label:'Day: Normal',open_range_pct:0.579,limit_pct:0.472,tag_rule:'em',em_pct:0.59,call_level:724,put_level:720};c.renderDayTag({day_tag:dtg});assert(elements['day-tag'].innerHTML.includes('EM 0.59%'));assert(elements['day-tag'].innerHTML.includes('0.58% vs 0.47%'));assert(elements['day-tag'].innerHTML.includes('Day: Normal'));c.renderDayTag({day_tag:{...dtg,tag_rule:'old',em_pct:null,limit_pct:1.0}});assert(!elements['day-tag'].innerHTML.includes('EM '));assert(elements['day-tag'].innerHTML.includes('vs 1.0%'));c.renderDayTag({day_tag:{...dtg,tag_rule:'fallback_0.6pct',em_pct:null,limit_pct:0.6}});assert(!elements['day-tag'].innerHTML.includes('EM '));}
console.log('PASS: desktop/mobile DOM, 6 ranges, hover/touch handler, exact balances, bounded smooth curve, escaping, tabs, stale/disconnected health and AI states, no simulated cash display, thinking box, trail math, no API budget, P/L daily closes, modes, round ticks, no V11 footer clutter, simplified Orders (summary strip, collapsed trade rows, Trades/Broker toggle, quiet flat/working states, escaping), clean Rules cards, overview hero + health, Webull-only P/L headlines (no competing gross Realized), clean VWAP pill and short AI badge, monthly P/L calendar weekday placement, quote no-blank/no -100%, AI-down banner, fixed bar spacing, extended hours, 200-MA clip.');
})().catch(e=>{console.error(e);process.exitCode=1;});
