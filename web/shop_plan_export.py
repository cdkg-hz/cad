"""Engineering overlays and paired process / inspection records."""
import hashlib
import io
import json
import math
from pathlib import Path
import tempfile

import ezdxf
from flask import abort
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from shop_plan import LABELS, describe


LAYERS={'tap':('OP_TAP',5),'countersink':('OP_CSINK',6),'counterbore':('OP_CBORE',4),
        'weld':('OP_WELD',1),'finish':('OP_FINISH',3),'dimension':('QC_DIM',2)}
STATES={'pass':'合格','fail':'不合格','pending':'待检','recorded':'已记录'}


def point_pair(points):
    return ' → '.join(f'({x:g}, {y:g})' for x,y in points)


def location(op):
    if op.get('centers'):
        return ' / '.join(f'{h} ({x:g}, {y:g})' for h,(x,y) in op['centers'].items())
    if op.get('contacts'):
        return '\n'.join(f"实体 #{line['member']} · {point_pair(line['points'])}" for line in op['contacts'])
    if op.get('points'):
        return point_pair(op['points'])
    return op['face']


def annotation_lines(op):
    a,b=op['points']
    if op['kind']=='dimension' and op['axis']=='x':
        ordinate=max(a[1],b[1])+4
        c,d=(a[0],ordinate),(b[0],ordinate)
        return [(a,c),(b,d),(c,d)]
    if op['kind']=='dimension' and op['axis']=='y':
        abscissa=max(a[0],b[0])+4
        c,d=(abscissa,a[1]),(abscissa,b[1])
        return [(a,c),(b,d),(c,d)]
    if op['kind']=='finish' and a[0]!=b[0] and a[1]!=b[1]:
        c,d=(a[0],b[1]),(b[0],a[1])
        return [(a,c),(c,b),(b,d),(d,a)]
    return [(a,b)]


def line_marks(op):
    if op.get('contacts'):
        return [([line['points']], line['points']) for line in op['contacts']]
    if op.get('points'):
        lines=annotation_lines(op)
        return [(lines,lines[-1])]
    return []


def pdf_marks(pdf,font,part,view,ox,oy,unit):
    from reportlab.lib.colors import HexColor
    pdf.saveState()
    pdf.setStrokeColor(HexColor('#653977'))
    pdf.setFillColor(HexColor('#653977'))
    pdf.setFont(font,7)
    for i,op in enumerate(part['shop_plan']['operations'],1):
        if op.get('view','flat')!=view:
            continue
        if 'holes' in op:
            r=op.get('diameter_mm',op['base_diameter_mm'])*unit/2
            for x,y in op['centers'].values():
                pdf.circle(ox+x*unit,oy+y*unit,r,fill=0)
                pdf.drawString(ox+x*unit+r+1,oy+y*unit+r+1,f'P{i:02d}')
        for lines,((ax,ay),(bx,by)) in line_marks(op):
            for (x,y),(x2,y2) in lines:
                pdf.line(ox+x*unit,oy+y*unit,ox+x2*unit,oy+y2*unit)
            pdf.drawString(ox+(ax+bx)*unit/2+2,oy+(ay+by)*unit/2+2,f'P{i:02d}')
    pdf.restoreState()


def annotate(doc,part,views):
    plan=part.get('shop_plan')
    if not plan:
        return
    width,height=part['size']
    x=width+35
    offsets={'flat':(0,0)}
    for name,v in views.items():
        offsets[name]=(x-v['origin'][0],-v['origin'][1])
        x+=v['size'][0]+35
    ms=doc.modelspace()
    ms.add_text(f"{plan['number']} {plan['revision']} · {plan['source']}",dxfattribs={'layer':'TEXT','height':2.5,'insert':(0,-23)})
    for i,op in enumerate(plan['operations'],1):
        layer,color=LAYERS[op['kind']]
        if layer not in doc.layers:
            doc.layers.new(layer,dxfattribs={'color':color})
        attr=dict(layer=layer)
        tag=f'P{i:02d}'
        legend=(0,-24-6*i)
        ms.add_text(f'{tag} {describe(op)}',dxfattribs=dict(attr,height=2.2,insert=legend))
        dx,dy=offsets[op.get('view','flat')]
        if 'holes' in op:
            for xy in op['centers'].values():
                r=op.get('diameter_mm',op['base_diameter_mm'])/2
                ms.add_circle(xy,r,dxfattribs=attr)
                end=(xy[0]+r+2,xy[1]+r+2)
                ms.add_line((xy[0]+r*math.sqrt(.5),xy[1]+r*math.sqrt(.5)),end,dxfattribs=attr)
                ms.add_text(tag,dxfattribs=dict(attr,height=1.6,insert=end))
        for lines,((ax,ay),(bx,by)) in line_marks(op):
            for (x,y),(x2,y2) in lines:
                ms.add_line((dx+x,dy+y),(dx+x2,dy+y2),dxfattribs=attr)
            ms.add_text(tag+(' '+describe(op) if op['kind']=='dimension' else ''),dxfattribs=dict(attr,height=2,
                        insert=(dx+(ax+bx)/2+1,dy+(ay+by)/2+1)))


def sheets(book,parts,card):
    from production_export import _safe_cell
    def append(sheet,values):
        sheet.append([_safe_cell(v) for v in values])
    bare=card.max_row==1 and card.cell(1,1).value is None
    header=['零件','顺序','工序号','工序','视图','加工面','加工位置 mm','加工要求','图号','版次','依据']
    # Append fields to the existing production bend card; keep its legacy columns intact.
    start=0 if bare else card.max_column
    for col,label in enumerate(header,start+1):
        card.cell(1,col,label)
    checks=book.create_sheet('检验表')
    checks.append(['零件','工序号 / 检验项','检验要求','检验类型','公称值','下限','上限','单位','首件实测 / 检查','单项判定',
                   '检验人','样件','记录性质','整件判定','图号','版次','依据','备注','记录时间 UTC','加工位置 mm'])
    for p in parts:
        plan=p.get('shop_plan')
        if not plan:
            continue
        ref=[plan['number'],plan['revision'],plan['source']]
        for i,op in enumerate(plan['operations'],1):
            append(card,[None]*start+[p['n'],i,op['id'],LABELS[op['kind']],op.get('view','flat') if any(k in op for k in ('points','holes','contacts')) else '整面',
                                     op.get('face'),location(op),describe(op),*ref])
        last=p.get('shop_article')
        physical=p.get('shop_physical')
        articles=[last]
        if physical and last and physical['id']!=last['id']:
            articles.append(physical)
        by_id={op['id']:op for op in plan['operations']}
        for item in articles:
            r=item or {}
            for row in p['shop_inspection']:
                ident=row['id']
                op=by_id[row['operation']]
                val=r.get('values',{}).get(ident)
                append(checks,[p['n'],ident,row['label'],'测量' if row['kind']=='numeric' else '工艺检查',row['nominal'],row['lower'],row['upper'],
                               row['unit'],STATES.get(val,val),STATES[r.get('results',{}).get(ident,'pending')],r.get('inspector'),r.get('sample'),
                               ('试填' if r.get('trial') else '实物') if item else '尚无记录',STATES[r.get('status','pending')],*ref,r.get('note'),r.get('created'),
                               location(op) if not row.get('hole') else str(op['centers'][row['hole']])])


def workbook(part):
    book=Workbook()
    card=book.active
    card.title='工艺卡'
    sheets(book,[part],card)
    for ws in book:
        ws.freeze_panes='C2'
        ws.auto_filter.ref=ws.dimensions
        ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.page_setup.orientation='landscape'
        ws.page_setup.fitToWidth=1
        ws.page_setup.fitToHeight=0
        ws.print_title_rows='1:1'
        for cell in ws[1]:
            cell.font=Font(bold=True,color='FFFFFF')
            cell.fill=PatternFill('solid',fgColor='1C4158')
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width=min(60,max(12,max(len(str(c.value or '')) for c in col)*1.6+2))
            for c in col[1:]:
                c.alignment=Alignment(vertical='top',wrap_text=True)
    output=io.BytesIO()
    book.save(output)
    return output.getvalue()


def write_review(archive,prefix,job,part,directory):
    import production_export as production
    from release_quality import problem
    if part.get('shop_problem') or not part.get('size'):
        abort(409,part.get('shop_problem') or '本件缺展开图，请先核实板坯。')
    mismatch=problem(directory,part)
    if mismatch:
        abort(409,mismatch)
    n=part['n']
    part=dict(part,**json.loads((directory/f'{n}-detail.json').read_bytes()))
    proof=part['dxf_validation']
    cut=(directory/f'{n}-validated.dxf').read_bytes()
    if hashlib.sha256(cut).hexdigest()!=proof['sha256']:
        abort(409,'切割图和本版回读摘要不符，请重算。')
    try:
        _,(part,)=production._resolve_views(job,[part],directory)
        raw=ezdxf.readfile(directory/f'{n}-cut.dxf')
        doc=production._drawing(raw,part,job,bend_layer=proof['output_profile']['engineering_bend_layer'])
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'engineering.dxf'
            doc.saveas(path,encoding='gbk')
            engineering=path.read_bytes()
        sheet=workbook(part)
    except (ValueError,KeyError,OSError) as exc:
        abort(409,'本件图表无法生成，请核对当前几何。'+str(exc))
    files={'工程图.dxf':engineering,'切割.dxf':cut,'工艺卡与检验表.xlsx':sheet}
    record={k:part.get(k) for k in ('n','shop_edition','shop_plan','shop_inspection','shop_article','shop_physical','shop_hold','quality_level')}
    record.update(scope='工单核对稿',job=job['id'],run=job['run'],step_sha256=job['source_sha256'],
                  files={name:hashlib.sha256(blob).hexdigest() for name,blob in files.items()})
    files['工艺记录.json']=json.dumps(record,ensure_ascii=False,indent=2)
    for name,blob in files.items():
        archive.writestr(prefix+name,blob)
