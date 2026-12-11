"""Report observed product metrics with their own populations and denominators."""
from collections import Counter
from datetime import datetime, timezone
import json


def metric(outcomes, basis):
    sample_count = len(outcomes)
    passed = sum(outcomes)
    return dict(sample_count=sample_count, passed=passed,
                rate=passed/sample_count if sample_count else None, basis=basis)


def build(job, folder):
    parts = job['parts']
    make = [p for p in parts if p['classification']=='make']
    proofs = [p for p in make if p.get('dxf_validation')]
    referenced = [p for p in make if p.get('acceptance_result')]
    reviews = [r for p in parts for r in p.get('review_records', ())
               if r['job']==job['id'] and r['run']==job['run']]
    source_runs = sorted({p['dxf_validation']['calculation_run'] for p in parts
                          if (p.get('dxf_validation') or {}).get('calculation_run')})
    # The worker writes its context before reading STEP. Config-only revisions copy
    # the result and timeline, but explicitly exclude this per-execution file.
    executed = (folder/'checkpoint-context').is_file() or job['run'] in source_runs
    status = 'executed' if executed else ('reused' if source_runs else 'unverified')
    durations = [p['calculation_ms'] for p in parts if executed and p.get('calculation_ms') is not None]
    events = []
    timeline = folder/'progress.jsonl'
    if executed and timeline.is_file():
        events = [json.loads(line) for line in timeline.read_text(encoding='utf8').splitlines() if line]
    attempts = {event['part'] for event in events if event['stage']=='UNFOLDING' and event['part'] is not None}
    # A partial recompute may reuse unchanged positions. Only this timeline's attempts belong here.
    completed = [bool(p.get('size') and p.get('dxf_validation')) for p in make if p['n'] in attempts]
    parse_result = []
    if executed and job['source_inventory']:
        parse_result = [True]
    elif executed and job['state']=='failed' and job['error'] in ('无法读取 STP，请重新导出完整文件。',
                                                  '文件没有可读取的模型。','文件没有封闭实体，请导出实体模型。'):
        parse_result = [False]
    statistics = {
        'file_parse': metric(parse_result,'本次实际读取 STEP 并产生装配清单，或读取器返回明确的解析失败'),
        'classification_accuracy': metric([], '缺逐件独立分类标签'),
        'thickness_accuracy': metric([abs(p['thickness']-p['acceptance']['thickness_mm']) <=
                                      p['acceptance']['thickness_tolerance_mm'] + 1e-10 for p in referenced],
                                     '具有本版图纸板厚及其公差的自制件'),
        'automatic_unfold': metric(completed,'本轮实际进入几何展开的自制位置，包含复用已证明等价展开的实例'),
        'digital_validation': metric([job.get('source_integrity_verified') is True and p['dxf_validation'].get('passed') is True
                                      and not p.get('dxf_validation_problem') and not p.get('check_blockers')
                                      and not p.get('bound_recipe_pending')
                                      and not (p.get('acceptance_result') or {}).get('failures')
                                     for p in proofs],'有候选切割 DXF 的自制位置，核对最终文件、存档摘要及已登记的数字要求'),
        'manual_approval': {**metric([r['result']=='approved' for r in reviews], '本工单本版具名审核决定，含核准与退回'),
                            'signed_positions':sum(bool(p['signed']) for p in parts)},
        'drawing_size_agreement': metric([all(abs(actual-p['acceptance'][field]) <= p['acceptance']['size_tolerance_mm']+1e-10
                                              for actual,field in ((p['acceptance_result']['measured_short_mm'],'short_side_mm'),
                                                                 (p['acceptance_result']['measured_long_mm'],'long_side_mm')))
                                         for p in referenced], '有图纸版次、目标长短边及对应公差的自制件'),
        'factory_first_article': metric([p['shop_physical']['status']=='pass' for p in make if not p.get('shop_problem')
                                         and (p.get('shop_physical') or {}).get('status') in ('pass','fail')],
                                        '当前工艺版有明确判定的实物首件，按零件取最近实物记录'),
        'operator_independence': metric([], '未录入真实操作者的独立完成观察'),
        'part_processing_time': dict(sample_count=len(durations), mean_ms=sum(durations)/len(durations) if durations else None,
                                     basis='本次运行有实测几何处理用时的实体位置，计时范围从单件识别到处理结束'),
    }
    part_fields = ('n','part_name','definition_id','occurrence_key','classification','kind','part_stage','quality_level',
                   'material','size','thickness','recognition','thickness_evidence','signed','reason','failure_code',
                   'unfold_failure','checks','acceptance','acceptance_result','dxf_validation','dxf_validation_problem',
                   'drawing_process','drawing_workflow_problem','shop_plan','shop_edition','shop_article','shop_physical','shop_problem','shop_hold',
                   'forming_parent','forming_index','forming_count','forming_edition','forming_report','forming_problem',
                   'unfold_reuse','checkpoint_run','review_records','geometry_evidence','unresolved_recipes','bound_recipe_pending')
    rows = []
    for part in parts:
        row = {key:part.get(key) for key in part_fields}
        row['calculation_ms'] = part.get('calculation_ms') if executed else None
        rows.append(row)
    return dict(job_id=job['id'], filename=job['filename'], version=job['run'], source_sha256=job['source_sha256'],
                report_time=datetime.now(timezone.utc).isoformat(), first_stage_at=events[0]['at'] if events else None,
                last_stage_at=events[-1]['at'] if events else None, order_sets=job['order_sets'],
                geometry_execution=dict(status=status,source_runs=source_runs or ([job['run']] if executed else [])),
                source_units=job['source_units'], source_inventory=job['source_inventory'],
                source_integrity_verified=job.get('source_integrity_verified'), algorithm_version=job['work_version'],
                process_revision=job['revision'], process_template=job['process_template'], output_profile=job['output_profile'],
                job_state=job['state'], task_stage=job['task_stage'], error=job['error'], warnings=job['warnings'],
                grades=dict(Counter(p['quality_level'] for p in make)), part_types=dict(Counter(p['kind'] for p in make)),
                metrics=statistics, parts=rows)
