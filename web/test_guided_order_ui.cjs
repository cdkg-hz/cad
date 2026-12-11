const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
for (const name of ['guided-order', 'guided-settings','guided-bends']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'static', name + '.js'), 'utf8'), context);
}

test('deductions share only the same material, angle, thickness, radius and applicable rule', () => {
  const rows=[['A',45],['A',90],['B',45],['A',45],['A',45]].map(([material,angle],i)=>({
    part:i+1,material,bends:[{angle,radius:1,thickness:2,editable:i!==4,deduction:null}]}));
  const groups=context.guidedBendGroups(rows,{},(_row,b)=>b);
  assert.deepEqual(Array.from(groups,g=>Array.from(g.members,m=>m.row.part)),[[1,4],[2],[3],[5]]);
  assert.equal(context.guidedSameBend({radius:1,thickness:2},{radius:1,thickness:2,angle:90}),true);
  assert.equal(context.guidedSameBend({radius:1,thickness:2,angle:45},{radius:1,thickness:2,angle:90}),false);
});

test('settings group identical definitions only when their editable conditions agree', () => {
  const part = {definition_id:'rib',part_name:'rib',kind:'折弯件'};
  const parts = [1,2,3,4].map(n=>({...part,n}));
  const rows = parts.map(p=>({part:p.n,material:'Steel',thickness:1.2,
    bends:[{radius:p.n===4?.5:1.2,thickness:1.2,deduction:2,scope:'rule'}],
    operations:p.n===3?[]:null}));
  const groups = context.guidedSettingGroups(parts,rows);
  assert.deepEqual(Array.from(groups, g=>Array.from(g.members,r=>r.part)),[[1,2],[3],[4]]);
});

test('one K trial groups missing angles without including populated or locked conditions', () => {
  const rows = [
    ['SPCC',45,2,true,null],['SPCC',90,2,true,null],['SPCC',120,2,true,null],
    ['SPCC',60,2,true,2],['SPCC',135,2,false,null],
    ['SPCC',90,1,true,null],['SECC',90,2,true,null],
  ].map(([material,angle,radius,editable,deduction],i) => ({
    part:i+1,material,bends:[{angle,radius,thickness:2,editable,deduction,
      deduction_upper_limit:2*(radius+2)*Math.tan(angle*Math.PI/360)}]
  }));
  const groups = context.guidedBendGroups(rows,{},(_row,bend)=>bend);
  const available = context.guidedAnsiKGroups(groups,(_row,bend)=>bend.deduction);
  const shared = available.get(JSON.stringify(['SPCC',2,2]));
  assert.equal(available.size,3);
  assert.deepEqual(Array.from(shared.conditions,row=>row.bend.angle),[45,90,120]);
  for(const {bend} of shared.conditions){
    const expected=bend.deduction_upper_limit-(bend.angle*Math.PI/180)*2.8;
    assert.ok(Math.abs(context.guidedAnsiKDeduction(bend,.4)-expected)<1e-12);
  }
});

test('resume leads unconfigured work to intake, edited work to pending step, signed work to delivery', () => {
  const job = {intake:{questions:[],decisions:{}},parts:[{n:1}],issues:[]};
  assert.equal(context.guidedResumeStep(job),1);
  job.intake.decisions[1]={material:'Steel'};
  assert.equal(context.guidedResumeStep(job),2);
  job.parts[0].size=[6,8];
  assert.equal(context.guidedResumeStep(job),3);
  job.production_ready=true;
  assert.equal(context.guidedResumeStep(job),4);
});
