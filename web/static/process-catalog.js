'use strict';

const processCatalogKinds = {materials: '材料', machines: '折弯设备', tooling: '模具'};
const processReferences = {material: 'materials', machine: 'machines', tooling: 'tooling'};
const processRuleFields = [
  ['thickness_mm', '板厚（mm）'],
  ['radius_mm', '内半径（mm）'],
  ['angle_deg', '折弯角度（°）'],
  ['deduction_mm', '折弯扣除（mm）']
];

function processInput(name, label, attributes, value = '', type = 'text') {
  return `<label class="field">${label}<input name="${name}" type="${type}" ${attributes} value="${h(value)}"></label>`;
}

function processId(name, label, value) {
  return processInput(name, label, 'required maxlength="64" pattern="[a-zA-Z0-9][a-zA-Z0-9._\\-]{0,63}" title="使用字母、数字、点、下划线或连字符"', value);
}

function processNumber(name, label, value = '', max = 1000000) {
  return processInput(name, label, `required min="0" max="${max}" step="any"`, value, 'number');
}

function readProcessFields(root) {
  return Object.fromEntries([...root.querySelectorAll('[name]')].map(field =>
    [field.name, field.type === 'number' ? field.valueAsNumber : field.value.trim()]));
}

function clearProcessErrorOnEdit(form) {
  form.addEventListener('input', () => { $('#dialogError').textContent = ''; });
}

function processCatalogForm(kind, onSave) {
  const label = processCatalogKinds[kind];
  modal('新增' + label, `<div id="processCatalogForm" class="process-form">
    <div class="studio-fields">
      ${processId('id', '目录编号')}
      ${processInput('name', '规格名称', 'required maxlength="160"')}
      ${processNumber('min_thickness_mm', '最小板厚（mm）')}
      ${processNumber('max_thickness_mm', '最大板厚（mm）')}
      ${kind === 'materials'
        ? processInput('category', '材料类别', 'required maxlength="100" placeholder="例如镀锌钢、不锈钢"') +
          processInput('grade', '材料牌号', 'required maxlength="100"')
        : processNumber('max_bend_length_mm', '额定折弯长度（mm）')}
    </div>
    <label class="field">规格来源<textarea name="source" required maxlength="400" rows="2"></textarea></label>
  </div>`, '保存' + label, async () => {
    const record = await post('/api/process-catalog/' + kind, readProcessFields($('#processCatalogForm')));
    await onSave(kind);
    showToast(`${label}已保存 · ${record.id}`);
  });
  clearProcessErrorOnEdit($('#processCatalogForm'));
}

function processRecordName(row) {
  return `${row.name}（${row.id}）`;
}

function processMaterialCategory(row) {
  return row.category || '未登记';
}

function processRange(row) {
  const length = row.max_bend_length_mm ? ` · 额定折弯长度 ${row.max_bend_length_mm} mm` : '';
  return `板厚 ${row.min_thickness_mm}–${row.max_thickness_mm} mm${length}`;
}

function processTable(headers, rows) {
  return `<div class="tablewrap"><table>
    <thead><tr>${headers.map(label => `<th scope="col">${label}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(row => `<tr>${row.map(value => `<td>${h(value)}</td>`).join('')}</tr>`).join('')}</tbody>
  </table></div>`;
}

function processCatalogList(kind, label, entries) {
  const material = kind === 'materials';
  const headers = ['规格', ...(material ? ['材料类别', '材料牌号'] : []), '适用范围', '来源'];
  const rows = entries.map(row => [processRecordName(row),
    ...(material ? [processMaterialCategory(row), row.grade] : []), processRange(row), row.source]);
  return `<details class="studio-section" data-process-key="${kind}">
    <summary>${label}目录（${entries.length} 条）</summary>
    ${entries.length ? processTable(headers, rows) : '<p class="hint">尚未录入规格。</p>'}
  </details>`;
}

function processRuleRow(rule = {}) {
  return `<div class="rule-row" data-process-rule>
    <div class="rule-fields">${processRuleFields.map(([key, label]) =>
      processNumber(key, label, rule[key] ?? (key === 'angle_deg' ? 90 : ''), key === 'angle_deg' ? 180 : 1000000)).join('')}</div>
    <div class="actions"><button type="button" class="text-btn" data-remove-process-rule>移除取值</button></div>
  </div>`;
}

function processTemplateForm(catalog, templates, onSave, previous) {
  const revision = previous ? 1 + Math.max(...templates.filter(row => row.id === previous.id).map(row => row.revision)) : 1;
  const selectCatalog = ([field, kind]) => {
    const options = catalog[kind].map(row => {
      const material = kind === 'materials' ? ` · ${row.grade} · 类别 ${processMaterialCategory(row)}` : '';
      return `<option value="${h(row.id)}" ${previous?.[field + '_id'] === row.id ? 'selected' : ''}>
        ${h(processRecordName(row) + material + ' · ' + processRange(row))}
      </option>`;
    }).join('');
    return `<label class="field">${processCatalogKinds[kind]}<select name="${field}_id" required>
      <option value="">请选择</option>${options}
    </select></label>`;
  };
  modal('新建工艺模板版本', `<div class="process-form process-template-form">
    <div class="studio-fields" id="processTemplateFields">
      ${processId('id', '模板编号', previous?.id)}
      ${processInput('name', '模板名称', 'required maxlength="160"', previous?.name)}
      ${processInput('revision', '版本号', 'required min="1" max="1000000" step="1"', revision, 'number')}
      ${processInput('effective_from', '生效日期', 'required', '', 'date')}
      ${processInput('account', '适用客户（选填）', 'maxlength="100"', previous?.account)}
      ${Object.entries(processReferences).map(selectCatalog).join('')}
      <label class="field process-note">工艺发布依据<textarea name="source" required maxlength="400" rows="2"></textarea></label>
    </div>
    <h3 class="gap">折弯取值</h3>
    <p class="hint">角度填从平板折过的角度。展开时按这份模板中的板厚、内半径和角度取每道扣除。</p>
    <div id="processTemplateRules">${(previous?.rules || [{}]).map(processRuleRow).join('')}</div>
    <button type="button" class="btn" id="addProcessRule">${icon('plus')}添加折弯取值</button>
  </div>`, '保存模板版本', async () => {
    const rules = [...$('#processTemplateRules').children].map(readProcessFields);
    const saved = await post('/api/process-templates', {...readProcessFields($('#processTemplateFields')), rules});
    await onSave(processVersionKey(saved));
    showToast(`模板版本已保存 · ${saved.id} V${saved.revision}`);
  });
  clearProcessErrorOnEdit($('.process-template-form'));
  const rows = $('#processTemplateRules');
  const add = $('#addProcessRule');
  const syncButtons = () => {
    for (const button of rows.querySelectorAll('[data-remove-process-rule]')) {
      button.parentElement.hidden = rows.childElementCount <= 1;
    }
    add.disabled = rows.childElementCount >= 500;
  };
  add.onclick = () => {
    rows.insertAdjacentHTML('beforeend', processRuleRow());
    syncButtons();
    rows.lastElementChild.querySelector('input').focus();
  };
  rows.onclick = event => {
    const button = event.target.closest('[data-remove-process-rule]');
    if (!button || rows.childElementCount <= 1) return;
    button.closest('[data-process-rule]').remove();
    $('#dialogError').textContent = '';
    syncButtons();
    add.focus();
  };
  syncButtons();
}

const processVersionKey = row => `template:${row.id}:${row.revision}`;

function processTemplateVersion(row, index) {
  const details = [
    ['模板编号', row.id],
    ['生效日期', row.effective_from],
    ['适用客户', row.account || '工厂通用'],
    ['工艺发布依据', row.source],
    ['材料类别', processMaterialCategory(row.material)],
    ['材料牌号', row.material.grade],
    ...Object.entries(processReferences).map(([field, kind]) => [processCatalogKinds[kind],
      `${processRecordName(row[field])} · ${processRange(row[field])} · 来源 ${row[field].source}`])
  ];
  return `<details class="studio-section process-version" data-process-key="${h(processVersionKey(row))}">
    <summary><span>${h(row.name)} · V${row.revision}</span><span class="chip ${row.active ? 'ready' : ''}">
      ${row.active ? '当前可选' : '当前不可选'}</span>
      <span class="meta">${h(row.id)} · ${h(row.effective_from)}</span></summary>
    <dl>${details.map(([label, value]) => `<dt>${label}</dt><dd>${h(value)}</dd>`).join('')}</dl>
    ${processTable(processRuleFields.map(([, label]) => label), row.rules.map(rule =>
      processRuleFields.map(([key]) => rule[key])))}
    <button type="button" class="btn gap" data-process-copy="${index}">按此版本新建</button>
  </details>`;
}

function mountProcessCatalog() {
  const root = document.createElement('section');
  root.className = 'panel process-catalog';
  root.setAttribute('aria-labelledby', 'processCatalogTitle');
  root.innerHTML = `<div class="section-head"><h2 id="processCatalogTitle">工艺模板与目录</h2>
    <button type="button" class="btn primary" data-process-new disabled>${icon('plus')}新建工艺模板</button>
    </div><div data-process-content><p class="hint" role="status">正在读取工艺目录和模板…</p></div>`;
  main.querySelector('.page-head').after(root);
  const content = root.querySelector('[data-process-content]');
  const create = root.querySelector('[data-process-new]');
  let catalog, templates;
  async function load(openKey) {
    try {
      const [records, editions] = await Promise.all([api('/api/process-catalog'), api('/api/process-templates')]);
      if (!root.isConnected) return;
      catalog = records;
      templates = editions.templates;
      const missing = Object.entries(processCatalogKinds).filter(([kind]) => !catalog[kind].length).map(([, label]) => label);
      const open = new Set([...content.querySelectorAll('details[open]')].map(el => el.dataset.processKey));
      if (openKey) open.add(openKey);
      create.disabled = Boolean(missing.length);
      content.innerHTML = `<div class="actions">${Object.entries(processCatalogKinds).map(([kind, label]) =>
        `<button type="button" class="btn" data-process-kind="${kind}">新增${label}</button>`).join('')}</div>
        ${missing.length ? `<p class="hint gap" role="status">请先录入${missing.join('、')}，再新建工艺模板。</p>` : ''}
        ${Object.entries(processCatalogKinds).map(([kind, label]) => processCatalogList(kind, label, catalog[kind])).join('')}
        <h3 class="gap">模板版本</h3>
        ${templates.length ? templates.map(processTemplateVersion).join('') : '<p class="hint">还没有工艺模板。</p>'}`;
      for (const el of content.querySelectorAll('details')) el.open = open.has(el.dataset.processKey);
    } catch (error) {
      create.disabled = true;
      content.innerHTML = `<p class="error" role="alert">${h(error.message)}</p>
        <button type="button" class="btn gap" data-process-retry>重新读取</button>`;
    }
  }
  create.onclick = () => processTemplateForm(catalog, templates, load);
  content.onclick = event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-process-retry')) {
      button.disabled = true;
      void load();
    } else if (button.dataset.processKind) {
      processCatalogForm(button.dataset.processKind, load);
    } else if (button.hasAttribute('data-process-copy')) {
      processTemplateForm(catalog, templates, load, templates[Number(button.dataset.processCopy)]);
    }
  };
  void load();
}
