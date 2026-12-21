/* RHS four-year roadmap: presentation only. The existing rules engine owns all academic decisions. */
(function(root,factory){
  const api=factory();
  if(typeof module==='object'&&module.exports)module.exports=api;
  else root.RHSRoadmap=api;
})(typeof globalThis!=='undefined'?globalThis:this,function(){
  'use strict';
  const YEARS=[9,10,11,12];
  const DEFAULT_ROWS=[
    {id:'english',label:'English'},{id:'math',label:'Mathematics'},
    {id:'science',label:'Science'},{id:'social',label:'Social Studies'},
    {id:'language',label:'World Language'},{id:'elective1',label:'Elective 1'},
    {id:'elective2',label:'Elective 2'},{id:'pe',label:'PE / Health'}
  ];
  const STATUS={completed:'Completed',in_progress:'In progress',planned:'Planned',projected:'Projected',unknown:'Needs review'};
  const LEVEL={CP:'cp',Honors:'honors',AP:'ap',Other:'other'};
  const ELIGIBILITY={eligible:'Eligible',conditional:'Conditional',ineligible:'Not eligible',unknown:'Needs review',catalog:'Catalog course'};
  const esc=(x)=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const display=x=>x===undefined||x===null||x===''?'—':String(x);
  const number=x=>typeof x==='number'&&Number.isFinite(x)?x:null;
  const text=x=>typeof x==='string'?x:'';
  const normalize=(raw={})=>{
    const rows=[], rowIds=new Set(), seen=new Set(), issues=[];
    for(const r of Array.isArray(raw.rows)?raw.rows:DEFAULT_ROWS){
      if(!r||!text(r.id)||rowIds.has(r.id))continue;
      rows.push({id:r.id,label:text(r.label)||r.id});rowIds.add(r.id);
    }
    const groups=new Map(YEARS.map(grade=>[grade,{grade,academicYear:'',label:'Not in plan',plannedCredits:null,courses:[]}]));
    for(const y of Array.isArray(raw.years)?raw.years:[]){
      if(!y||!YEARS.includes(y.grade))continue; // WAMS records are placement evidence only
      const group=groups.get(y.grade);
      group.academicYear=text(y.academicYear)||group.academicYear;
      group.label=text(y.label)||group.label;
      group.plannedCredits=number(y.plannedCredits)??group.plannedCredits;
      for(const c of Array.isArray(y.courses)?y.courses:[]){
        if(!c||!text(c.id)||!text(c.rowId)||!text(c.name)){
          issues.push('A Grade '+y.grade+' course record lacks an ID, row or name.');continue;
        }
        const key=y.grade+'|'+c.id;
        if(seen.has(key)){issues.push('Duplicate course record ID in Grade '+y.grade+': '+c.id);continue;}
        seen.add(key);
        if(!rowIds.has(c.rowId)){rows.push({id:c.rowId,label:text(c.rowLabel)||c.rowId});rowIds.add(c.rowId);}
        const status=Object.hasOwn(STATUS,c.status)?c.status:'unknown';
        const eligibility=Object.hasOwn(ELIGIBILITY,c.eligibility)?c.eligibility:'unknown';
        group.courses.push({
          id:c.id,grade:y.grade,rowId:c.rowId,name:c.name,code:text(c.code),
          level:Object.hasOwn(LEVEL,c.level)?c.level:'Other',status,eligibility,
          actualGrade:status==='completed'||status==='in_progress'?text(c.actualGrade):'',
          gradeKind:text(c.gradeKind),targetGrade:text(c.targetGrade),
          credits:number(c.credits),threshold:text(c.threshold),term:text(c.term),
          canChange:c.canChange===true&&['planned','projected'].includes(status)
        });
      }
    }
    const s=raw.summary||{};
    return {title:text(raw.title)||'My four-year plan',subtitle:text(raw.subtitle),
      summary:{earnedCredits:number(s.earnedCredits),requiredCredits:number(s.requiredCredits),pendingCredits:number(s.pendingCredits),weightedGpa:number(s.weightedGpa),unweightedGpa:number(s.unweightedGpa)},
      rows,years:YEARS.map(g=>groups.get(g)),
      warnings:(Array.isArray(raw.warnings)?raw.warnings:[]).filter(x=>typeof x==='string'),
      assumptions:text(raw.assumptions),issues};
  };
  const credits=(a,b)=>display(a)+(b===null?'':' / '+b);
  const gpa=x=>x===null?'—':x.toFixed(3);
  const badge=(label,cls)=>'<span class="rr-badge rr-'+cls+'">'+esc(label)+'</span>';
  const card=(c)=>{
    const a=[];
    a.push(badge(c.level,LEVEL[c.level]));
    if(c.code)a.push('<span class="rr-code">'+esc(c.code)+'</span>');
    if(c.eligibility==='catalog')a.push(badge('Catalog — confirm','conditional'));
    else if(c.eligibility==='conditional')a.push(badge('Conditional','conditional'));
    else if(c.eligibility==='ineligible')a.push(badge('Not eligible','danger'));
    else if(c.eligibility==='unknown'&&['planned','projected'].includes(c.status))a.push(badge('Review','conditional'));
    if(c.term)a.push('<span class="rr-code">'+esc(c.term)+'</span>');
    if(c.status==='completed')a.push('<span class="rr-actual">✓ '+esc(c.actualGrade||'Completed')+'</span>');
    else if(c.status==='in_progress')a.push('<span class="rr-actual">'+esc(c.actualGrade||'In progress')+(c.actualGrade?' '+esc(c.gradeKind||'current'):'')+'</span>');
    else if(c.targetGrade)a.push('<span class="rr-target">'+esc(c.targetGrade)+' target</span>');
    return '<button type="button" class="rr-course" data-action="course" data-id="'+esc(c.id)+'" data-grade="'+c.grade+'" aria-label="'+esc(c.name+', Grade '+c.grade+', '+STATUS[c.status])+'"><span class="rr-name">'+esc(c.name)+'</span><span class="rr-meta">'+a.join('')+'</span></button>';
  };
  const summaryCard=(label,value)=>'<div class="rr-metric"><span class="rr-metric-value">'+esc(value)+'</span><span class="rr-muted">'+esc(label)+'</span></div>';
  const table=(m,view)=>{
    const years=view==='all'?m.years:m.years.filter(y=>y.grade===Number(view));
    const heads=years.map(y=>'<th scope="col" class="'+(y.label==='Completed'?'rr-complete':'')+'">Grade '+y.grade+'<small>'+esc(y.label)+(y.academicYear?' · '+esc(y.academicYear):'')+'</small></th>').join('');
    const rows=m.rows.map(r=>'<tr><th scope="row">'+esc(r.label)+'</th>'+years.map(y=>{
      const courses=y.courses.filter(c=>c.rowId===r.id);
      return '<td>'+(courses.length?courses.map(card).join(''):'<span class="rr-empty" aria-label="No course recorded">—</span>')+'</td>';
    }).join('')+'</tr>').join('');
    const totals=years.some(y=>y.plannedCredits!==null)?'<tfoot><tr><th scope="row">Planned credits</th>'+years.map(y=>'<td>'+esc(display(y.plannedCredits))+'</td>').join('')+'</tr></tfoot>':'';
    return '<div class="rr-scroll" tabindex="0" role="region" aria-label="Four-year course comparison"><table class="rr-table'+(view==='all'?'':' rr-single')+'"><colgroup><col class="rr-subject">'+years.map(()=>'<col>').join('')+'</colgroup><thead><tr><th scope="col">Subject</th>'+heads+'</tr></thead><tbody>'+rows+'</tbody>'+totals+'</table></div>';
  };
  const markup=(m,view)=>'<header class="rr-header"><div><h1>'+esc(m.title)+'</h1>'+(m.subtitle?'<p>'+esc(m.subtitle)+'</p>':'')+'</div><button type="button" class="rr-button rr-primary" data-action="export">Export plan ↓</button></header>'+
    '<section class="rr-summary" aria-label="Academic summary">'+summaryCard('HS credits earned',credits(m.summary.earnedCredits,m.summary.requiredCredits))+summaryCard('Pending credits',display(m.summary.pendingCredits))+summaryCard('Weighted GPA',gpa(m.summary.weightedGpa))+summaryCard('Unweighted GPA',gpa(m.summary.unweightedGpa))+'</section>'+
    (m.warnings.length?'<div class="rr-warning"><span><strong>'+m.warnings.length+' graduation requirement'+(m.warnings.length===1?'':'s')+' to review.</strong> '+esc(m.warnings.join(' · '))+'</span><button type="button" data-action="requirements">Review requirements →</button></div>':'')+
    (m.issues.length?'<p role="alert" class="rr-warning">'+esc(m.issues.join(' '))+'</p>':'')+
    '<section class="rr-panel"><div class="rr-toolbar"><h2>Course roadmap</h2><div class="rr-views" aria-label="Roadmap view">'+['all',...YEARS].map(v=>'<button type="button" data-action="view" data-view="'+v+'" aria-pressed="'+(String(view)===String(v))+'">'+(v==='all'?'All 4 years':'Grade '+v)+'</button>').join('')+'</div><div class="rr-legend">'+badge('CP','cp')+badge('Honors','honors')+badge('AP','ap')+badge('Conditional','conditional')+'<span class="rr-actual">✓ Completed</span></div></div>'+
    table(m,view)+'<footer class="rr-footer"><span><strong>Click a course</strong> to see details.</span><span>'+esc(m.assumptions)+'</span></footer></section>';
  function mount(container,raw,options={}){
    if(!container||typeof container.addEventListener!=='function')throw new TypeError('A DOM container is required');
    container.classList.add('rhs-roadmap');
    let model=normalize(raw), view='all', disposed=false;
    const render=()=>{if(!disposed)container.innerHTML=markup(model,view);};
    function handle(e){
      const button=e.target.closest('button[data-action]');
      if(!button||!container.contains(button))return;
      switch(button.dataset.action){
        case 'view': {const v=button.dataset.view;if(v==='all'||YEARS.includes(Number(v))){view=v;render();container.querySelector('[data-action="view"][data-view="'+v+'"]')?.focus();}break;}
        case 'course': {const c=model.years.find(y=>y.grade===Number(button.dataset.grade))?.courses.find(c=>c.id===button.dataset.id);if(c&&options.onCourse)options.onCourse(c);break;}
        case 'requirements': if(options.onRequirements)options.onRequirements(model.warnings.slice());break;
        case 'export': if(options.onExport)options.onExport(model);else {const previous=view;view='all';render();try{window.print();}finally{view=previous;render();}}break;
      }
    }
    container.addEventListener('click',handle);render();
    return {update(raw){if(disposed)return;model=normalize(raw);render();},setView(v){if(v==='all'||YEARS.includes(Number(v))){view=String(v);render();}},destroy(){if(disposed)return;disposed=true;container.removeEventListener('click',handle);container.replaceChildren();container.classList.remove('rhs-roadmap');}};
  }
  return {normalize,markup,mount,YEARS};
});
