
const el=(tag,text)=>{let x=document.createElement(tag);if(text!==undefined)x.textContent=text;return x};const p=(parent,t)=>parent.append(el('p',t));const section=(root,t)=>{let s=el('section');s.append(el('h2',t));root.append(s);return s};const pct=x=>x===null?'Unknown':(Number(x)*100).toFixed(2)+'%';

let researchToken='';
const api=(path,options={})=>fetch(path,{...options,headers:{...options.headers,...(researchToken?{Authorization:'Bearer '+researchToken}:{})}});
async function loadPrivate(){
 const wrapper=document.getElementById('fixture-example');wrapper.open=true;wrapper.querySelector('summary').textContent='Current source decision';
 for(const id of ['sec-status','price-status','macro-status','gmail-status'])document.getElementById(id).hidden=true;
 const get=async path=>{const r=await api(path);if(r.status===409)throw Error('New source evidence has arrived, but the investment assessment has not been reviewed and republished. The previous decision is superseded; no current recommendation is available.');if(!r.ok)throw Error('Saved research unavailable ('+r.status+').');return r.json();};
 const root=document.getElementById('content');root.replaceChildren(el('p','Loading verified decision…'));
 try{
  const [account,decision,research,storage]=await Promise.all(['/api/v1/paper-account','/api/v1/source-decision','/api/v1/source-research','/api/v1/storage'].map(get));
  const panel=document.getElementById('paper-account-status');panel.replaceChildren(el('h2','Approved practice account'));
  p(panel,'US$'+Number(account.snapshot.cash).toLocaleString('en-CA')+' virtual cash · '+account.snapshot.positions.length+' holdings · '+account.snapshot.pending_orders.length+' pending orders');
  const settings=account.policy.settings;p(panel,settings.horizon_days+' days · Stock limit '+settings.max_position_percent+'% · Sector limit '+settings.max_sector_percent+'% · Cash minimum '+settings.min_cash_percent+'%');
  root.replaceChildren();const record=decision.record;const s=section(root,decision.current_outcome+' · '+decision.status.replaceAll('_',' '));
  if(decision.status!=='CURRENT')p(s,'This saved assessment is not current. A fresh source review is required before using it for a new decision.');
  p(s,record.reason);p(s,record.cash_comparison);
  const table=el('table');let tr=el('tr');for(const h of ['Instrument','Current weight','Recommended weight'])tr.append(el('th',h));table.append(tr);
  for(const i of Object.keys(record.target_weights)){tr=el('tr');for(const v of [i,Number(record.current_weights[i]||0)+'%',Number(record.target_weights[i])+'%'])tr.append(el('td',v));table.append(tr);}s.append(table);
  p(s,'Strongest alternative: '+record.strongest_alternative);p(s,'Counterargument: '+record.counterargument);p(s,'Reopening condition: '+record.trigger);
  const time=value=>new Date(value).toLocaleString('en-CA',{timeZone:'America/Toronto'});
  p(s,'Source review: '+time(record.asof)+' Toronto · Recheck: '+time(record.window.recheck_at)+' · Expires: '+time(record.window.expires_at));
  p(s,'Modelled cost of recommended action: US$'+record.constraints.cost_usd+' · Stress loss: '+record.constraints.stress_loss_percent+'%');
  p(s,'No account change or order has been made.');
  const detail=section(root,'Company comparison');
  for(const row of record.qualification.assessment.ranked){
   const metric=row.valuation.metrics;p(detail,row.instrument+' · Reported TTM P/E '+Number(metric.ttm_pe_proxy).toFixed(2)+' · FCF-yield proxy '+Number(metric.ttm_fcf_yield_proxy_percent).toFixed(2)+'%');
   const returns=row.returns.windows['20'];p(detail,'20-session return '+Number(returns.total_return_percent).toFixed(2)+'% · Versus SPY '+Number(returns.benchmark_relative_percentage_points).toFixed(2)+' percentage points');
  }
  p(detail,'These are descriptive calculations, not return forecasts. Weighted diluted shares approximate market value. FCF excludes acquisitions and finance leases.');
  const live=document.getElementById('live-research');live.replaceChildren(el('h2','Evidence and operation'));
  p(live,research.summary);p(live,'Volume-based signals remain disabled. Closing-price agreement and the liquidity floor are checked separately.');
  p(live,'Returns are rebuilt from closing prices and reviewed cash dividends. Provider adjusted prices are not treated as certified total returns.');
  p(live,'Refresh mode: '+storage.refresh_mode+'. No continuous monitoring or automatic trading is claimed.');
  const details=el('details');details.append(el('summary','Sources and audit record'));p(details,'Decision ID: '+record.id);p(details,'Storage: '+storage.status);
  for(const source of research.sources){const a=el('a',source.label);a.href=source.url;a.target='_blank';a.rel='noopener noreferrer';const line=el('p');line.append(a);details.append(line);}live.append(details);
 }catch(e){root.replaceChildren(el('p',e.message));root.setAttribute('role','alert');}
}
function loadPanels(){
api('/api/v1/paper-account').then(r=>{if(!r.ok)throw Error('Practice account unavailable');return r.json()}).then(o=>{
 const panel=document.getElementById('paper-account-status');
 panel.replaceChildren(el('h2',o.mode==='FIXTURE'?'Practice account — synthetic test':'Practice account'));
 if(o.status!=='STARTER_CONFIGURED'){p(panel,'Practice account not configured. No paper decision is available.');return;}
 const settings=o.policy.settings;const snapshot=o.snapshot;
 const money=value=>new Intl.NumberFormat('en-CA',{style:'currency',currency:settings.currency}).format(Number(value));
 p(panel,'Virtual cash: '+money(snapshot.cash)+' '+settings.currency+' · Holdings: '+snapshot.positions.length+' · Pending orders: '+snapshot.pending_orders.length);
 p(panel,'Stock limit '+settings.max_position_percent+'% · Sector limit '+settings.max_sector_percent+'% · Minimum cash '+settings.min_cash_percent+'%');
 p(panel,'US ordinary shares · '+settings.horizon_days+'-day decision horizon · No borrowing');
 const rules=o.decision_rules;
 if(rules?.status==='ACTIVE'){
  p(panel,'Practice rules approved. Modelled trading cost '+rules.rules.cost_per_side_percent+'% each way · Liquidity floor US$50 million daily · Purchase pause at 10% account drawdown');
  p(panel,'Stress test: 30% equity decline, maximum 25% account loss · Recheck next session; expire at its close');
  p(panel,'Still needed: verified price adjustments, complete company evidence and a qualified investment comparison.');
 }else{
  p(panel,'Starter settings saved. No qualified paper decision yet.');
  p(panel,rules?.status==='REAPPROVAL_REQUIRED'?'Changed starter limits need a matching decision-rule approval.':'Detailed practice rules are not yet approved.');
 }
 const details=el('details');details.append(el('summary','Saved practice setup and remaining checks'));p(details,'Policy version '+o.policy.version+' · Effective '+o.policy.effective_at);p(details,'Policy ID: '+o.policy.id);p(details,'Opening snapshot: '+snapshot.id);for(const gate of o.missing_gates)p(details,gate.replaceAll('_',' ').toLowerCase());panel.append(details);
 api('/api/v1/paper-source-review').then(r=>{if(!r.ok)throw Error('Source review unavailable');return r.json()}).then(review=>{
  if(review.status==='NOT_RUN'){p(panel,'Source paper review has not yet run on this account.');return;}
  p(panel,'Source paper review: '+review.current_outcome+' · '+review.status.toLowerCase());
  p(panel,review.record.reason+'. No purchase is authorised.');
  const comparison=review.record.source_prices?.independent_comparison;
  if(comparison&&comparison.status!=='NOT_RUN'){
   p(panel,'Independent daily-data comparison: '+comparison.status.toLowerCase().replaceAll('_',' '));
   for(const row of comparison.instruments||[]){
    const n=row.sessions_checked;
    p(panel,row.instrument+' · Closing prices matched '+(n-row.close_mismatch_sessions.length)+'/'+n+' · Trading volumes matched '+(n-row.volume_mismatch_sessions.length)+'/'+n);
    if(row.liquidity?.status==='PASS')p(panel,row.instrument+' · Both sources meet the approved liquidity floor over the same '+row.liquidity.sessions+' sessions.');
    if(row.missing_reference_sessions.length)p(panel,'Missing reference sessions: '+row.missing_reference_sessions.length);
   }
   p(panel,'Price adjustments and total returns remain unverified.');
   if(comparison.volume_signal_eligible===false)p(panel,'Volume differences remain recorded. Volume-based signals are disabled.');
  }
  const time=new Date(review.record.window.expires_at).toLocaleString('en-CA',{timeZone:'America/Toronto'});
  p(panel,'Decision deadline: '+time+' Toronto time. An unchanged source packet cannot extend this deadline.');
 }).catch(e=>p(panel,e.message));
}).catch(e=>{document.getElementById('paper-account-status').replaceChildren(el('h2','Practice account'),el('p',e.message))});
api('/api/v1/desk').then(r=>{if(!r.ok)throw Error('Desk unavailable: '+r.status);return r.json()}).then(o=>{let root=document.getElementById('content');root.replaceChildren();let d=o.decision;let s=section(root,d.action+(d.transaction?' · '+d.transaction:'')+' — simulated decision');p(s,d.incumbent+' → '+d.candidate);p(s,d.reason);p(s,'As of '+d.asof+' | Deadline '+d.deadline);let t=el('table');let row=el('tr');['Instrument','Current','Proposed'].forEach(v=>row.append(el('th',v)));t.append(row);for(let k of new Set([...Object.keys(d.current_weights),...Object.keys(d.proposed_weights)])){let row=el('tr');[k,pct(d.current_weights[k]||0),pct(d.proposed_weights[k]||0)].forEach(v=>row.append(el('td',v)));t.append(row)}s.append(t);p(s,'Cash: '+pct(d.cash_before)+' → '+pct(d.cash_after));p(s,'Funding: '+d.funding);p(s,'Scenario comparison: '+pct(d.comparison_edge)+' | '+d.comparison_basis);p(s,'Counterargument: '+d.counterargument);p(s,'Invalidation: '+d.invalidation);p(s,'Execution: '+d.execution_window);if(d.errors.length)p(s,d.errors.join('; '));let m=section(root,'Research-only relative strength');for(let [k,v] of Object.entries(d.metrics)){p(m,k+': '+Object.entries(v).map(([n,x])=>n+' sessions '+(x.rs_pp??'unknown')+' pp (accel '+(x.acceleration_pp??'unknown')+')').join(' | '))}let h=section(root,'Data and operational receipts');for(let r of o.receipts)p(h,r.mode+' import: '+r.status+' · '+r.verified_records+' records · '+(r.errors.join('; ')||'readback passed'));p(h,'Archived workbook samples: '+JSON.stringify(o.archive_counts)+'; excluded from fixture decisions. Original provider availability not verified.');let det=el('details');det.append(el('summary','Decision evidence IDs and configuration hash'));p(det,'Decision ID: '+d.id);p(det,'Policy hash: '+d.policy_hash);for(let id of d.input_ids){let a=el('a',id.slice(0,16)+'…');a.href='/api/v1/evidence/'+id;let line=el('p');line.append(a);det.append(line)}h.append(det)}).catch(e=>{let r=document.getElementById('content');r.textContent=e.message;r.setAttribute('role','alert')});


api('/api/v1/sec').then(r=>{if(!r.ok)throw Error('SEC status unavailable');return r.json()}).then(o=>{let panel=document.getElementById('sec-status');panel.replaceChildren(el('h2','SEC research ingestion'));p(panel,o.note);for(let [mode,v] of Object.entries(o.modes)){p(panel,mode+': '+v.counts.sec_filings+' filings · '+v.counts.sec_facts+' reported facts · '+(v.last_run?v.last_run.status:'not run'));if(v.last_run){p(panel,'Last run: '+v.last_run.completed_at);for(let err of v.last_run.errors)p(panel,err);for(let row of v.last_run.results) p(panel,row.ticker+': filings '+row.filings_status+', facts '+row.facts_status+' '+row.errors.join('; '));}let a=el('a','Inspect '+mode+' records (JSON)');a.href='/api/v1/sec/records/'+mode;let line=el('p');line.append(a);panel.append(line);}}).catch(e=>{document.getElementById('sec-status').append(el('p',e.message))});


api('/api/v1/prices').then(r=>{if(!r.ok)throw Error('Market data status unavailable');return r.json()}).then(o=>{let panel=document.getElementById('price-status');panel.replaceChildren(el('h2','Market data ingestion'));p(panel,'Provider data and synthetic fixtures are separate. No price data is authorised for trading decisions.');for(let [mode,v] of Object.entries(o.modes)){p(panel,mode+': '+v.bars+' stored bar versions · '+v.snapshots+' source snapshots · '+(v.last_run?v.last_run.status:'not run'));if(v.last_run){p(panel,'Last receipt: '+v.last_run.completed_at);for(let err of v.last_run.errors||[])p(panel,err);for(let row of v.last_run.results||[])p(panel,row.instrument+' · '+row.basis+' · '+row.status+' · '+row.bars+'/'+row.expected_sessions+' sessions');}}}).catch(e=>document.getElementById('price-status').append(el('p',e.message)));


api('/api/v1/macro').then(r=>{if(!r.ok)throw Error('Macro status unavailable');return r.json()}).then(o=>{let panel=document.getElementById('macro-status');panel.replaceChildren(el('h2','Macroeconomic data ingestion'));p(panel,'Research context only. Publication-time and historical vintage checks remain outstanding.');for(let [mode,v] of Object.entries(o.modes)){p(panel,mode+': '+v.observations+' observations · '+(v.last_run?v.last_run.status:'not run in this database'));if(v.last_run){p(panel,'Last receipt: '+v.last_run.completed_at);for(let row of v.last_run.results||[]){p(panel,row.source+' · '+row.status+' · '+row.returned+' observations');for(let [id,s] of Object.entries(row.series||{}))p(panel,id+' · '+s.status+' · '+(s.latest||'unknown'));}}}}).catch(e=>document.getElementById('macro-status').append(el('p',e.message)));


api('/api/v1/gmail').then(r=>{if(!r.ok)throw Error('Research handoff unavailable');return r.json()}).then(o=>{let panel=document.getElementById('gmail-status');panel.replaceChildren(el('h2','Gmail research handoff'));p(panel,'Read-only archive; legacy weights are audit context, not decision inputs.');for(let [mode,v] of Object.entries(o.modes)){p(panel,mode+': '+v.records+' research records · '+(v.last_run?v.last_run.status:'not run'));if(v.last_run)p(panel,'Imported '+v.last_run.new+'; duplicates '+v.last_run.duplicates+'; legacy nonzero '+v.last_run.legacy_nonzero+'; decision weight 0');}}).catch(e=>document.getElementById('gmail-status').append(el('p',e.message)));


api('/api/v1/source-research').then(r=>{if(!r.ok)throw Error('Hosted research unavailable');return r.json()}).then(o=>{let s=document.getElementById('live-research');s.replaceChildren(el('h2','Live research — unverified'));p(s,o.note);p(s,'Cutoff: '+o.asof);p(s,'Missing macro series: '+(o.missing_macro.join(', ')||'none'));for(const error of o.errors)p(s,error.series+': '+error.code);for(let r of o.coverage)p(s,r.ticker+': '+r.filings+' filings, '+r.facts+' historical facts; latest report '+(r.latest_report_period??'unknown')+': '+r.latest_filing_facts+' facts — '+r.status);for(let [k,v] of Object.entries(o.macro))p(s,k+': '+v.value+'% · '+v.date+' · age '+v.age_days+' days · collected '+v.collected_at+' · '+v.freshness);p(s,'Yield curve spread (aligned observation dates): '+(o.curve_spread_pp??'unavailable')+' pp')}).catch(e=>{document.getElementById('live-research').replaceChildren(el('h2','Live research'),el('p',e.message))});

}
async function openDesk(){
  const response=await api('/api/v1/access');
  if(response.ok){const access=await response.json();document.getElementById('access-panel').hidden=true;if(access.mode==='PRIVATE_SOURCE_RESEARCH')await loadPrivate();else loadPanels();return;}
  if(response.status===401){document.getElementById('access-panel').hidden=false;document.getElementById('content').textContent='Enter your token to read research data.';return;}
  document.getElementById('content').textContent='Research access unavailable ('+response.status+').';
}
document.getElementById('access-form').addEventListener('submit',async event=>{
 event.preventDefault();researchToken=document.getElementById('access-token').value;document.getElementById('access-token').value='';
 try{await openDesk();if(!document.getElementById('access-panel').hidden)document.getElementById('access-error').textContent='Token not accepted.';}catch(error){document.getElementById('access-error').textContent='Research service unavailable.';}
});
openDesk().catch(()=>{document.getElementById('content').textContent='Research service unavailable.'});

document.addEventListener('click',async event=>{
 const link=event.target.closest('a');if(!link||!link.getAttribute('href')?.startsWith('/api/'))return;
 event.preventDefault();let panel=document.getElementById('record-detail');if(!panel){panel=el('section');panel.id='record-detail';document.body.append(panel);}
 try{const response=await api(link.getAttribute('href'));const record=await response.json();panel.replaceChildren(el('h2',response.ok?'Research record':'Record unavailable'),el('pre',JSON.stringify(record,null,2)));panel.scrollIntoView();}catch(error){panel.textContent='Record unavailable.';}
});
