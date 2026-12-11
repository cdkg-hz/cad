const guideKinds = {
  general:'通用说明', press_hole:'压铆底孔 mm', punch:'数冲模具',
  hem:'压死边基准与扣除', mark:'打标约定', tolerance:'加工公差'
};

function experiencePicker(id) {
  return `<div class="experience-picker" id="${id}">
    <div class="experience-filters">
      <label class="field">适用项目<select data-exp="group"></select></label>
      <label class="field">工艺类别<select data-exp="category"></select></label>
    </div>
    <label class="field">工艺或型号<select data-exp="entry"></select></label>
    <div data-exp="detail" aria-live="polite"></div>
  </div>`;
}

function bindExperiencePicker(root, guides, cite) {
  const find = key => root.querySelector(`[data-exp="${key}"]`);
  const group = find('group'), category = find('category'), entry = find('entry'), detail = find('detail');
  const saved = guides.map(g => ({
    group:'已保存的自定义参数', category:guideKinds[g.kind] || '通用说明', name:g.name,
    material:g.material || '未限定材料', condition:g.condition || '未注明附加条件',
    value:g.kind === 'press_hole' ? `Ø${g.value} mm` : g.value, source:g.source
  }));
  const entries = [...experienceLibrary.entries, ...saved];
  let visible = [];
  function filterOptions(select, values, label) {
    const previous = select.value;
    select.replaceChildren(new Option(label, ''));
    for (const value of new Set(values)) select.add(new Option(value, value));
    if ([...select.options].some(option => option.value === previous)) select.value = previous;
  }
  function showEntries() {
    const filtered = entries.filter(row => !group.value || row.group === group.value);
    filterOptions(category, filtered.map(row => row.category), '全部类别');
    visible = filtered.filter(row => !category.value || row.category === category.value);
    entry.replaceChildren(new Option(`请选择（${visible.length} 项）`, ''));
    const groups = new Map();
    for (const [index,row] of visible.entries()) {
      if (!groups.has(row.group)) {
        const section = document.createElement('optgroup');
        section.label = row.group;
        entry.append(section);
        groups.set(row.group, section);
      }
      groups.get(row.group).append(new Option(row.name, String(index)));
    }
    detail.replaceChildren();
  }
  function showDetail() {
    if (entry.value === '') { detail.replaceChildren(); return; }
    const row = visible[Number(entry.value)];
    const source = Object.hasOwn(experienceLibrary.sources,row.source) ? experienceLibrary.sources[row.source] : null;
    const sourceLabel = source ? `${source.path} · ${source.heading}` : row.source;
    const fields = [['适用项目',row.group], ['材料',row.material], ['适用条件',row.condition],
                    ['参数或做法',row.value], ['来源',sourceLabel]];
    detail.innerHTML = `<dl>${fields.map(([key,value]) => `<dt>${h(key)}</dt><dd>${h(value)}</dd>`).join('')}</dl>
      ${source ? `<details><summary>查看经验库原文</summary><div class="experience-source">${h(source.text)}</div></details>` : ''}
      ${cite ? '<button type="button" class="btn" data-exp="cite">引用到本件工艺依据</button>' : ''}`;
    if (cite) find('cite').onclick = () => cite(`【${row.group} · ${row.name}】${row.material} · ${row.condition}。${row.value}（${sourceLabel}）`);
  }
  filterOptions(group, entries.map(row => row.group), '全部项目');
  group.onchange = showEntries;
  category.onchange = showEntries;
  entry.onchange = showDetail;
  showEntries();
}
