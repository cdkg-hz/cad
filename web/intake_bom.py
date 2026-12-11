"""Match order-approved material and procurement lists to exact STEP definitions."""
import csv
import hashlib
import io
import json
import math
import unicodedata
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from flask import abort, jsonify, request
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

import intake
import work_orders as work


HEADERS = {
    'number':('图号','物料编码','物料编号','料号','华澳料号','零件号','零件图号','物料号','partnumber'),
    'name':('名称','零件名称','产品名称','物料名称','品名','name'),
    'material':('材料','材质','材料牌号','material'),
    'thickness':('板厚','板厚(mm)','厚度','厚度(mm)'),
    'supply':('供货方式','加工方式','自制/外购','自制外购','采购方式','零件分类','supply'),
    'model':('型号','规格型号','采购型号','model'),
    'drawing':('交付图纸','外购图纸','交付图纸及版次','图纸版次','交付图号'),
    'quantity':('单套用量','每套数量','单套数量'),
    'revision':('版次','版本','revision'),
}
METHODS={'标准件采购':'buy','标准件':'buy','采购':'buy','外购':'buy','buy':'buy',
         '按图外购':'outsource','外协':'outsource','外协加工':'outsource','outsource':'outsource',
         '厂内自制':'make','自制':'make','自产':'make','make':'make'}


def norm(value):
    return ''.join(unicodedata.normalize('NFKC',str(value or '')).casefold().split())


def cell(value):
    return str(value).strip() if value is not None else ''


def sheets(data,suffix):
    if suffix=='.csv':
        try:
            text=data.decode('utf-8-sig')
        except UnicodeDecodeError:
            text=data.decode('gb18030')
        yield 'CSV',csv.reader(io.StringIO(text))
    elif suffix=='.xlsx':
        with ZipFile(io.BytesIO(data)) as zip_file:
            if sum(e.file_size for e in zip_file.infolist())>100*1024*1024:
                raise ValueError('工作簿内容过大。')
        book=load_workbook(io.BytesIO(data),read_only=True,data_only=True)
        try:
            for sheet in book:
                yield sheet.title,sheet.values
        finally:
            book.close()
    else:
        import xlrd
        try:
            book=xlrd.open_workbook(file_contents=data,on_demand=True)
        except xlrd.XLRDError as exc:
            raise ValueError('无法读取 XLS 清单。') from exc
        try:
            for sheet in book.sheets():
                yield sheet.name,(sheet.row_values(i) for i in range(sheet.nrows))
        finally:
            book.release_resources()


def records(data,suffix):
    result=[]
    header_map={norm(name):key for key,names in HEADERS.items() for name in names}
    found=False
    for sheet,rows in sheets(data,suffix):
        cols={}
        for number,row in enumerate(rows,1):
            if number>20000:
                raise ValueError('请按订单拆分清单，每张表最多 20000 行。')
            fields={header_map[norm(v)]:i for i,v in enumerate(row) if norm(v) in header_map}
            if ('number' in fields or 'name' in fields) and ('material' in fields or 'supply' in fields):
                cols=fields
                found=True
                continue
            if cols:
                values={k:cell(row[i]) for k,i in cols.items() if i<len(row)}
                if (values.get('name') or values.get('number')) and (values.get('material') or values.get('supply')):
                    result.append(dict(values,sheet=sheet,row=number))
    if not found:
        raise ValueError('需要“图号”或“零件名称”列，以及“材料”或“供货方式”列。')
    return result


def match(rows,job,config):
    index=defaultdict(list)
    for p in job['parts']:
        for k in {norm(p.get('definition_name')),norm(p.get('part_name')),norm(p.get('supply_name'))} - {''}:
            index[k].append(p)
    refs=defaultdict(list)
    for ref in job['references']:
        refs[norm(ref['name'])].append(ref)
    result=dict(matched=[],unmatched=[],conflicts=[])
    seen=defaultdict(list)
    for row in rows:
        # A supplied drawing number takes precedence over a possibly reused display name.
        name=row.get('number') or row['name']
        seen[norm(name)].append(row)
    for name,group in seen.items():
        row=group[0]
        shown=row.get('number') or row.get('name')
        entry=dict(name=shown,sheet=row['sheet'],row=row['row'])
        def conflict(msg):
            result['conflicts'].append(dict(entry,reason=msg))
        if len({tuple(r.get(k,'') for k in ('material','supply','model','drawing','quantity','revision','thickness')) for r in group})!=1:
            conflict('同一图号有多种材料、版次或数量。')
            continue
        parts=index[name]
        attachments=refs[name]
        if not parts and not attachments:
            result['unmatched'].append(dict(entry,reason='装配中未找到完全相同的图号或名称。'))
            continue
        method=METHODS.get(norm(row.get('supply')))
        if row.get('supply') and not method:
            conflict('供货方式无法识别。'); continue
        if attachments and parts or len(attachments)>1:
            conflict('同一标识对应多个定义。'); continue
        if attachments:
            ref=attachments[0]
            if method not in ('buy','outsource'):
                conflict('附属项需要明确的采购方式。'); continue
            positions=ref['quantity']
            entry['reference']=ref['id']
        else:
            definitions={p.get('supply_definition') if method in ('buy','outsource') and p.get('supply_candidate') else p.get('definition_id') for p in parts}
            if len(definitions)!=1 or (method not in ('buy','outsource') and len({p.get('sub_solid') for p in parts})>1):
                conflict('名称对应多个定义或板块，须在装配树中选择具体位置。'); continue
            positions=len({p.get('supply_unit') or p['n'] for p in parts})
            entry['parts']=[p['n'] for p in parts]
        material=row.get('material','').strip()
        if method in ('buy','outsource'):
            material=''
        if method=='outsource' and not row.get('drawing'):
            conflict('按图外购缺少交付图纸或版次。'); continue
        try:
            if row.get('quantity') and float(row['quantity'])!=positions:
                conflict(f'清单每套 {row["quantity"]}，模型为 {positions}。'); continue
            if row.get('thickness') and any(p.get('thickness') and not math.isclose(
                    float(row['thickness']),p['thickness'],abs_tol=.01) for p in parts):
                conflict('清单板厚与模型实测不一致。'); continue
        except ValueError:
            conflict('请核清单中的数量和板厚单位。'); continue
        if any(material and p.get('material') and norm(p['material'])!=norm(material) for p in parts):
            conflict('已有材料与清单不同。'); continue
        model=row.get('model') or shown
        if any((d.get('supply') and method and d['supply']!=method) or (method in ('buy','outsource') and
                d.get('model') and norm(d['model'])!=norm(model)) for d in [
                    config['decisions'].get(str(p['n']),{}) for p in parts]):
            conflict('已有供货决定或型号与清单不一致。'); continue
        if attachments:
            old=config.get('reference_decisions',{}).get(entry['reference'],{})
            if old and (old.get('supply',old.get('disposition'))!=method or norm(old.get('reference_name'))!=norm(model)):
                conflict('附属项已有不同的采购决定。'); continue
        entry.update(material=material,supply=method,model=model,drawing_reference=row.get('drawing',''),
                     revision=row.get('revision',''))
        result['matched'].append(entry)
    # Different STEP names or numbers in the list may refer to the same occurrence.
    claimed=defaultdict(list)
    for i,entry in enumerate(result['matched']):
        for key in entry.get('parts',[]) or [entry['reference']]:
            claimed[key].append(i)
    rejected=set()
    for indices in claimed.values():
        if len(indices)<2:
            continue
        group=[result['matched'][i] for i in indices]
        for field in ('material','supply','revision','drawing_reference','model'):
            values={norm(e[field]) for e in group if e[field] and (field!='model' or e['supply'] in ('buy','outsource'))}
            if len(values)>1:
                rejected.update(indices)
                break
    if rejected:
        result['conflicts'].extend(dict(result['matched'][i],reason='多行指向同一装配位置，但材料、型号、供货方式或版次不同。') for i in sorted(rejected))
        result['matched']=[e for i,e in enumerate(result['matched']) if i not in rejected]
    return result


def register(app,connect,mutex,one,present,folder,schedule):
    @app.post('/api/jobs/<id_>/intake-bom')
    def import_bom(id_):
        upload=request.files.get('file')
        name=Path((upload.filename or '').replace('\\','/')).name if upload else ''
        ext=Path(name).suffix.lower()
        if ext not in ('.csv','.xls','.xlsx') or len(name)>140:
            abort(400,'请选择本单 XLSX、XLS 或 CSV 清单。')
        edition=work.text_field(request.form.get('edition',''),'本单清单版次依据',120,True)
        data=upload.read(12*1024*1024+1)
        if len(data)>12*1024*1024:
            abort(413)
        try:
            rows=records(data,ext)
        except (OSError,ValueError,BadZipFile,KeyError,csv.Error,ParseError,InvalidFileException) as exc:
            abort(400,'清单读取失败。'+str(exc)[:180])
        with mutex,closing(connect()) as db:
            row=one(db,'jobs',id_)
            cfg=json.loads(row['config'])
            if not cfg.get('intake_version') or row['state']!='done' or request.form.get('run')!=row['run']:
                abort(409,'请先打开当前版本的拆件结果。')
            job=present(db,row,geometry=False)
            if job['stale'] or job['needs_upgrade']:
                abort(409,'请先按当前版本重新计算。')
            result=match(rows,job,cfg)
            if request.form.get('apply')!='1' or not result['matched']:
                return jsonify(result)
            digest=hashlib.sha256(data).hexdigest()
            for entry in result['matched']:
                evidence=f"{name} · {edition} · {entry['sheet']} 第{entry['row']}行 · {digest[:12]}"
                payload=dict(parts=entry.get('parts',[]),evidence=evidence,model=entry['model'],
                             drawing_reference=entry.get('drawing_reference',''),unit_mode='component')
                if entry.get('reference'):
                    intake.apply_answer(cfg,row['digest'],job,folder(row),dict(payload,question='ref:'+entry['reference'],value=entry['supply']))
                else:
                    if entry.get('supply'):
                        intake.apply_answer(cfg,row['digest'],job,folder(row),dict(payload,question='revise:supply',value=entry['supply']))
                    if entry.get('material'):
                        intake.apply_answer(cfg,row['digest'],job,folder(row),dict(payload,question='revise:material',value=entry['material']))
            dest=folder(row).parent/'order-documents'
            dest.mkdir(exist_ok=True)
            path=dest/(digest+ext)
            if not path.exists():
                tmp=path.with_suffix('.tmp')
                tmp.write_bytes(data)
                tmp.replace(path)
            cfg.setdefault('intake_documents',{})[digest]=dict(filename=name,edition=edition,file=path.name)
            if cfg!=json.loads(row['config']):
                schedule(db,row,cfg)
            return jsonify(result)
