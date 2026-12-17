// Retain only the visible run's view controls between server snapshots.
let graphView;
function missionGraph(data, inspect) {
  const {state:s, workers, summary:report={}, activity=[]}=data;
  if(graphView?.run!==data.id) graphView={run:data.id,key:'plan',zoom:1,left:0,timeline:false};
  const viewState=graphView;
  const root=el('section','mc-flow panel'), head=el('div','mc-bar');
  const button=(label,fn,id)=>{
    const b=el('button','',label);
    b.type='button'; b.onclick=fn; b.id='mc-'+id;
    return b;
  };
  const viewport=el('div','mc-scroll'), map=el('div','mc-map'), info=el('div','mc-info');
  const lines=el('div','mc-time');
  const duration=seconds=>Number.isFinite(seconds)?Math.floor(seconds/60)+'m '+Math.round(seconds%60)+'s':'';
  const elapsed=duration(report.duration_seconds);
  head.append(el('h2','','Orchestration'),el('span','',elapsed));
  const zoom=delta=>{
    viewState.zoom=Math.max(.65,Math.min(1.6,Math.round((viewState.zoom+delta)*100)/100));
    map.style.zoom=viewState.zoom;
    reset.textContent=Math.round(viewState.zoom*100)+'%';
  };
  const reset=button('',()=>{viewState.zoom=1;zoom(0);viewport.scrollLeft=0},'reset');
  reset.title='Reset zoom';
  const minus=button('−',()=>zoom(-.15),'minus'), plus=button('+',()=>zoom(.15),'plus');
  minus.setAttribute('aria-label','Zoom out');plus.setAttribute('aria-label','Zoom in');
  const toggle=button('Timeline',()=>{viewState.timeline=!viewState.timeline;showTimeline()},'timeline');
  function showTimeline(){
    lines.hidden=!viewState.timeline;
    toggle.setAttribute('aria-expanded',String(viewState.timeline));
  }
  showTimeline();zoom(0);head.append(minus,reset,plus,toggle);
  viewport.append(map);root.append(head,viewport,info,lines);
  viewport.tabIndex=0;
  viewport.setAttribute('role','region');
  viewport.setAttribute('aria-label','Orchestration graph. Scroll horizontally to pan.');
  viewport.onpointerdown=event=>{
    if(event.pointerType!=='mouse'||event.button!==0||event.target.closest('button'))return;
    const start=event.clientX, left=viewport.scrollLeft;
    viewport.setPointerCapture(event.pointerId);
    viewport.onpointermove=e=>{viewport.scrollLeft=left+start-e.clientX;};
  };
  viewport.onlostpointercapture=()=>{viewport.onpointermove=null;};
  viewport.onscroll=()=>{if(viewport.isConnected&&viewport.clientWidth)viewState.left=viewport.scrollLeft};
  requestAnimationFrame(()=>{viewport.scrollLeft=viewState.left});
  const review=report.review, repair=report.repair, changes=report.changes||s.changes||{};
  const reviewStage=reviewStatus(data);
  const columns=[
    [{key:'plan',title:'Lead · Planning',agent:s.leader,model:s.leader_model,
      status:s.plan_skipped?'skipped':data.plan?'completed':s.status==='planning'?'planning':null,
      detail:data.plan?.summary,usage:data.leader_usage?.plan}],
    workers.map(w=>({key:'worker:'+w.id,title:'Worker '+w.id,agent:w.agent,model:w.model,status:w.status,
      detail:[w.title||w.task,w.criterion,w.result?.result?.summary||w.result?.summary||w.error||w.result?.error].filter(Boolean).join(' · '),
      usage:{total_tokens:w.token_count,cost_usd:w.cost_usd}})),
    [{key:'merge',title:'Integration',status:s.status==='merging'?'merging':changes.state,
      detail:changes.shortstat||report.patch}],
    [{key:'resume',title:'Review',agent:review?.reviewer||s.reviewer||s.leader,
      model:s.reviewer_model??(!s.reviewer?s.leader_model:null),
      status:reviewStage==='completed'?review?.verdict||reviewStage:reviewStage,
      detail:review?.summary||(reviewStage==='completed'?data.final:null),usage:data.leader_usage?.resume}],
    [{key:'result',title:'Outcome',status:s.status,detail:s.error||data.lane_reason||data.final}]
  ];
  if(repair?.rounds_used)columns[3].push({key:'repair',title:'Repair',status:repair.rounds_used+(repair.rounds_used===1?' round':' rounds'),detail:repair.last_reason,usage:data.leader_usage?.repair});
  const rows=Math.max(...columns.map(c=>c.length));
  map.style.height=rows*94+28+'px';
  const links=document.createElementNS('http://www.w3.org/2000/svg','svg');
  links.setAttribute('width','100%');links.setAttribute('height','100%');links.setAttribute('aria-hidden','true');
  links.setAttribute('viewBox','0 0 100 '+(rows*94+28));
  links.setAttribute('preserveAspectRatio','none');
  map.append(links);
  const position=(col,i)=>(rows-columns[col].length)/2*94+i*94+61;
  const nodes=[];
  columns.forEach((group,col)=>group.forEach((item,i)=>{
    const y=position(col,i), x=10+col*20;
    // Only connect known worker branches. Repairs are a review annotation.
    if(col && item.key!=='repair'){
      columns[col-1].forEach((prev,j)=>{
        if(prev.key==='repair')return;
        const path=document.createElementNS(links.namespaceURI,'path');
        const a=position(col-1,j);
        path.setAttribute('vector-effect','non-scaling-stroke');
        path.setAttribute('d',`M ${x-12} ${a} C ${x-9} ${a} ${x-11} ${y} ${x-8} ${y}`);
        links.append(path);
      });
    }
    const label=(item.status||'Not reported').replaceAll('_',' ');
    const tone=/fail|error|cancel|timed out|stopped|interrupted/.test(label)?'red':/request|conflict|resolution|pending/.test(label)?'amber':/^(completed|approve|applied|merged)$/.test(label)?'green':item.status&&!['not_run','skipped'].includes(item.status)?'blue':'muted';
    const b=button('',()=>select(item),'node-'+item.key);
    b.className='mc-node';b.style.top=y+'px';b.style.left=x+'%';
    b.style.setProperty('--tone','var(--'+tone+')');
    b.append(el('strong','',item.title));
    if(item.agent)b.append(agentChip(item.agent));
    b.append(el('span','mc-status',label));
    b.title=[item.title,label,item.detail].filter(Boolean).join(' · ');
    nodes.push({item,b});map.append(b);
  }));
  function select(item){
    viewState.key=item.key;
    for(const node of nodes)node.b.setAttribute('aria-pressed',String(item===node.item));
    const usage=item.usage||{};
    const meta=[item.title,item.model,Number.isFinite(usage.total_tokens)?usage.total_tokens.toLocaleString()+' tokens':'',
      Number.isFinite(usage.cost_usd)?'$'+usage.cost_usd.toFixed(4):''].filter(Boolean);
    const text=el('div');text.append(el('strong','',meta.join('  ·  ')));
    const events=activity.filter(e=>e.stage===item.key),last=events[events.length-1];
    const detail=item.detail||last?.title||last?.text;
    if(detail)text.append(el('div','mc-detail',detail));
    if(item.detail&&last&&(last.title||last.text)){
      text.append(el('div','mc-detail','Latest · '+(last.title||last.text)));
    }
    info.replaceChildren(text);
    if(['plan','resume'].includes(item.key)||item.key.startsWith('worker:')){
      info.append(button('View activity →',()=>inspect(item.key),'inspect'));
    }
  }
  select(nodes.find(n=>n.item.key===viewState.key)?.item||columns[0][0]);
  // Epoch timestamps only. Stage event arrays are grouped, not a global clock.
  const moments=[];
  function record(subject,obj){
    for(const [key,verb] of [['started_at','started'],['completed_at','finished']]){
      if(Number.isFinite(obj[key]))moments.push({at:obj[key],label:subject+' '+verb});
    }
  }
  record('Run',s);
  record('Worker phase',{started_at:s.workers_started_at,completed_at:s.workers_finished_at});
  workers.forEach(w=>record('Worker '+w.id,{
    started_at:w.result?.started_at??w.started_at,
    completed_at:w.result?.finished_at??w.finished_at??w.completed_at
  }));
  for(const event of activity){
    const at=typeof event.at==='string'?Date.parse(event.at)/1000:event.at;
    if(Number.isFinite(at)&&at>0&&at<1e11){
      moments.push({at,label:event.stage+' · '+(event.title||event.kind||'Activity')});
    }
  }
  moments.sort((a,b)=>a.at-b.at).forEach(m=>{
    const row=el('div');row.append(el('time','',new Date(m.at*1000).toLocaleString()),el('span','',m.label));lines.append(row);
  });
  if(!moments.length)lines.append(el('span','','No recorded timestamps'));
  return root;
}
