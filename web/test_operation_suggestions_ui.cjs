const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, 'static', 'guided-settings.js'), 'utf8'), context);

test('operation adoption keeps required work and leaves saved, locked and draft choices alone', () => {
  const row = {operations:null, required_operations:['press'], operation_evidence:[
    {kind:'mark',status:'suggested'}, {kind:'punch',status:'review'}, {kind:'mark',status:'confirmed'}]};
  const eligible = context.guidedSuggestedOperations(row, {});
  assert.deepEqual(Array.from(eligible), ['mark','press']);
  assert.equal(context.guidedSuggestedOperations({...row,operations:[]}, {}), null);
  assert.equal(context.guidedSuggestedOperations({...row,operations_editable:false}, {}), null);
  assert.equal(context.guidedSuggestedOperations(row, {operations:['press']}), null);
  assert.equal(context.guidedSuggestedOperations({...row,operation_evidence:[]}, {}), null);
});

test('pieces of one definition split when their operation evidence differs', () => {
  const parts = [1,2,3].map(n=>({n,definition_id:'rib',part_name:'加筋'}));
  const cases = [{source:'本件工单 A',targets:['H001']},{source:'本件工单 A',targets:['H001']},
    {source:'STEP 装配配合',targets:['H002']}];
  const rows = cases.map((e,i)=>({part:i+1,operations:null,operation_evidence:[{kind:'press',status:'suggested',...e}]}));
  const grouped = context.guidedSettingGroups(parts,rows);
  assert.deepEqual(Array.from(grouped,g=>Array.from(g.members,r=>r.part)), [[1,2],[3]]);
});
