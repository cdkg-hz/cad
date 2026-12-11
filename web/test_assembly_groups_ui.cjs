const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const file = path.join(__dirname, 'static', 'assembly-groups.js');
const workspace = vm.createContext({});
if (fs.existsSync(file)) vm.runInContext(fs.readFileSync(file, 'utf8'), workspace);
const call = (name, ...args) => {
  assert.equal(typeof workspace[name], 'function', `Missing workspace behavior ${name}`);
  return JSON.parse(JSON.stringify(workspace[name](...args)));
};

test('only reliable groups with 100 original STEP positions are the default', () => {
  const parts = Array.from({length: 99}, (_, i) => ({n: i + 1}));
  const groups = [{id: 'one', parts: [1, 2]}];
  const order = {state: 'done', parts: [...parts, {n: 100, source_n: 1}, {n: 101, forming_parent: 2}], assembly_groups: groups};
  assert.equal(call('assemblyDefaultView', order), false);
  order.parts.push({n: 102});
  assert.equal(call('assemblyDefaultView', order), true);
  assert.equal(call('assemblyDefaultView', {...order, assembly_groups: []}), false);
});

test('shared question scope stays inside the current group and the actual question', () => {
  const group = {parts: [3, 4, 7]};
  const question = {kind: 'bend', parts: [3, 4, 9], compatible_parts: [3, 4, 7, 9]};
  assert.deepEqual(call('assemblyQuestionParts', question, group, 3), [3, 4]);
  assert.deepEqual(call('assemblyQuestionParts', {...question, kind: 'hardware'}, group, 3), [3]);
  assert.deepEqual(call('assemblyQuestionParts', question, null, 9), [9]);
});

test('group facts distinguish zero measured bends from a missing bend count', () => {
  const group = {parts: [1]};
  assert.deepEqual(call('assemblyGroupFacts', group, new Map([[1, {kind:'平板', material:'SPCC', thickness:1.2, per_set:2}]])),
    ['2 件/套','SPCC','板厚 1.2 mm','0 道折弯']);
  assert.deepEqual(call('assemblyGroupFacts', group, new Map([[1, {kind:'待判定', bend_count:0}]])),
    ['1 件/套','材料未登记','板厚未知','折弯数未知']);
});

test('picking a body reveals its group outside the current filter and scroll window', () => {
  const category = {open:false};
  const search = {value:'#01'};
  const row = {closest:()=>category, getBoundingClientRect:()=>({top:82,bottom:98})};
  const list = {
    scrollTop:0, querySelector:()=>search.value ? null : row,
    getBoundingClientRect:()=>({top:0,bottom:60}),
  };
  const ctx = vm.createContext({$:id=>id==='#assemblySearch'?search:list});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'static','assembly-groups.js'),'utf8'),ctx);
  vm.runInContext(`
    resetAssemblyWorkspace('job');
    assemblyState.group='ribs';
    assemblyState.search='#01';
    assemblyIndex=()=>({byPart:new Map([[2,{id:'ribs',category:'sheet'}]])});
    assemblyGroupList=assemblyMembers=assemblyQuestions=assemblySelectionNote=assemblyDraw=()=>{};
    assemblySelectMember(2);
  `,ctx);
  assert.equal(search.value,'');
  assert.equal(category.open,true);
  assert.equal(list.scrollTop,38);
  assert.equal(vm.runInContext('assemblyState.member',ctx),2);
});

test('refreshing to a new run invalidates the previewed question scope even when its ID is unchanged', () => {
  const context=vm.createContext({showToast:()=>{},position:0});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'static','intake.js'),'utf8'),context);
  const question={id:'material-a',kind:'material',parts:[1,2]};
  context.current={run:'r2',state:'done',parts:[{n:1},{n:2}],intake:{questions:[question]}};
  context.question=question;
  const preview=vm.runInContext(`
    Object.assign(intakeState,{part:1,active:question,groupQuestion:{run:'r1',parts:[1,2],selected:1},scope:new Set([1,2])});
    intakeSync(current,false);
    JSON.stringify([intakeState.active,intakeState.groupQuestion,[...intakeState.scope]]);
  `,context);
  assert.deepEqual(JSON.parse(preview),[null,null,[]]);
});

test('a same-run regroup invalidates a previously previewed shared answer', () => {
  const context=vm.createContext({showToast:()=>{},position:0});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'static','intake.js'),'utf8'),context);
  const question={id:'operations-a',kind:'operations',parts:[1,2]};
  context.current={run:'r1',state:'done',parts:[{n:1},{n:2}],intake:{questions:[question]},
    assembly_groups:[{id:'a',parts:[1]},{id:'b',parts:[2]}]};
  context.question=question;
  const preview=vm.runInContext(`
    Object.assign(intakeState,{part:1,active:question,groupQuestion:{run:'r1',groupId:'a',parts:[1,2],selected:1},scope:new Set([1,2])});
    intakeSync(current,false);
    JSON.stringify([intakeState.active,intakeState.groupQuestion,[...intakeState.scope]]);
  `,context);
  assert.deepEqual(JSON.parse(preview),[null,null,[]]);
});

test('saving an alias uses the originally viewed value and pauses on a concurrent change', async () => {
  const writes=[];
  const group={id:'a',alias:'原来',parts:[1],material_parts:[]};
  const current={id:'job',run:'r1',state:'done',parts:[{n:1}],assembly_groups:[group]};
  const context=vm.createContext({current,$:()=>({focus(){}}),intakeQuestions:()=>[],jobUrl:()=>'/order',showToast:()=>{},
    refresh:async()=>{},post:async(url,data)=>{
      writes.push(data);
      if(writes.length===1)throw Object.assign(new Error('别名已变化'),{status:409,alias:''});
    }});
  vm.runInContext(fs.readFileSync(file,'utf8'),context);
  await vm.runInContext(`(async()=>{
    assemblyMembers=()=>{};
    assemblyMaterial=()=>{};
    resetAssemblyWorkspace('job');
    assemblyState.job=current;
    assemblyState.group='a';
    await assemblyAction({dataset:{assemblyAction:'alias-open'}});
    assemblyState.aliasEdit.value='新名称';
    await saveAssemblyAlias();
    await saveAssemblyAlias();
  })()`,context);
  assert.deepEqual(JSON.parse(JSON.stringify(writes)),[{run:'r1',group:'a',alias:'新名称',expected_alias:'原来'}]);
  assert.equal(vm.runInContext('assemblyState.aliasEdit.value',context),'新名称');
  await vm.runInContext(`(async()=>{
    await assemblyAction({dataset:{assemblyAction:'alias-review'}});
    await saveAssemblyAlias();
  })()`,context);
  assert.deepEqual(JSON.parse(JSON.stringify(writes[1])),{run:'r1',group:'a',alias:'新名称',expected_alias:''});
});

test('complete procurement includes only eligible positions of one intrinsic counting unit', () => {
  const question={kind:'supply',parts:[1,3],compatible_parts:[1,2,3,4,8]};
  const index={parts:new Map([[1,{supply_unit:'pair-a'}],[3,{supply_unit:'pair-b'}]]),
    bySupplyUnit:new Map([['pair-a',[1,2,7]],['pair-b',[3,4]]])};
  assert.deepEqual(call('assemblySupplyUnit',question,1,index),{id:'pair-a',positions:[1,2,7],parts:[1,2]});
  assert.equal(call('assemblySupplyUnit',{...question,kind:'material'},1,index),null);
});
