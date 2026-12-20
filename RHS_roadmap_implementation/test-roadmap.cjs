const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {normalize,markup,mount}=require('./roadmap.js');
const raw={rows:[{id:'math',label:'Math'}],summary:{earnedCredits:0,weightedGpa:0,requiredCredits:120},years:[
 {grade:8,courses:[{id:'w',rowId:'math',name:'Grade 8 Math'}]},
 {grade:9,label:'Completed',courses:[{id:'a',rowId:'math',name:'Algebra I',status:'completed',actualGrade:'B',code:'3020',level:'CP'},{id:'b',rowId:'math',name:'Math Seminar',status:'completed',actualGrade:'A'}]},
 {grade:10,label:'In progress',courses:[{id:'c',rowId:'math',name:'Geometry',status:'in_progress',actualGrade:'B+',gradeKind:'MP1',eligibility:'conditional'}]},
 {grade:11,courses:[{id:'d',rowId:'unknown',rowLabel:'New elective',name:'<img src=x onerror=alert(1)>',status:'projected',actualGrade:'A',targetGrade:'B+',code:'084'}]},
 {grade:12,courses:[{id:'e',rowId:'math',name:'Precalculus',status:'planned',eligibility:'ineligible'}]}]};
const model=normalize(raw);
assert.equal(model.years.length,4); assert.deepEqual(model.years.map(y=>y.grade),[9,10,11,12]);
assert.equal(model.years[0].courses.length,2); assert.equal(model.years[1].courses[0].actualGrade,'B+');
assert.equal(model.years[2].courses[0].actualGrade,'');assert.equal(model.years[2].courses[0].code,'084');
assert.equal(model.rows[1].label,'New elective');assert.equal(model.summary.earnedCredits,0);
const html=markup(model,'all'); assert(!html.includes('Grade 8 Math'));assert(html.includes('&lt;img'));assert(!html.includes('<img src'));assert(html.includes('Not eligible'));assert(html.includes('Conditional'));assert(html.includes('0.000'));assert(html.includes('MP1'));
assert(!markup(model,'9').includes('Precalculus'));
const single=normalize({years:[{grade:12,courses:[]}]});assert.equal(single.years.length,4);assert.equal(single.summary.weightedGpa,null);
const duplicate=normalize({years:[{grade:9,courses:[{id:'a',rowId:'math',name:'A'},{id:'a',rowId:'math',name:'A'}]}]});assert.equal(duplicate.years[0].courses.length,1);assert.equal(duplicate.issues.length,1);
const demo=vm.runInNewContext(fs.readFileSync('demo-data.js','utf8')+'\ndemoModel;');assert.equal(normalize(demo).years.flatMap(y=>y.courses).length,29);
let call, removed=false, selected, requirementCalled=false, exported=false;
const el={classList:{add(){},remove(){}},innerHTML:'',addEventListener(_,f){call=f},removeEventListener(){removed=true},contains(){return true},querySelector(){return null},replaceChildren(){this.innerHTML=''}};
const api=mount(el,{...raw,warnings:['Financial Literacy']},{onCourse:c=>selected=c,onRequirements:()=>requirementCalled=true,onExport:()=>exported=true});
function click(dataset){call({target:{closest:()=>({dataset})}})}
click({action:'course',id:'a',grade:'9'});assert.equal(selected.name,'Algebra I');
click({action:'requirements'});assert(requirementCalled);click({action:'export'});assert(exported);
click({action:'view',view:'12'});assert(!el.innerHTML.includes('Algebra I'));api.setView('all');assert(el.innerHTML.includes('Algebra I'));
api.update({years:[]});assert(!el.innerHTML.includes('Algebra I'));api.destroy();assert(removed&&el.innerHTML==='');
console.log('PASS: normalization, grade filtering, multi-course cells, escaping, exact codes, status, missing GPA, duplicates, sample rows, view switching, callbacks, update/destroy.');
