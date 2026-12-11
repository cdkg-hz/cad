"""Keep the exact digital cut verified for each run, and detect later file changes."""
import hashlib

from flask import abort
import work_orders as work
import process_templates


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def record(folder, part, config, job, run, engine):
    from production_export import FinalDxfError, prepare_cutting_dxf, stabilize_source_dxf

    decorated = part.copy()
    work.decorate(decorated, config.get('part_edits', {}).get(str(part['n']), {}))
    if decorated['classification'] == 'buy' or not part.get('size'):
        return None
    number = part['n']
    source = folder / f'{number}-cut.dxf'
    identity = dict(job_id=job['id'], calculation_run=run, part_number=number, step_sha256=job['digest'],
                    algorithm_version=engine, process_revision=config['revision'])
    try:
        context = dict(digest=job['digest'], run=run, revision=config['revision'], work_version=engine,
                       output_profile=config.get('output_profile'))
        if source.is_file():
            stabilize_source_dxf(source)
        content, report = prepare_cutting_dxf(source, decorated, context)
        if not report['passed'] or hashlib.sha256(content).hexdigest() != report['sha256']:
            raise ValueError('最终 DXF 与验证报告的文件摘要不符。')
        (folder / f'{number}-validated.dxf').write_bytes(content)
    except FinalDxfError as exc:
        report = exc.report
    except (ValueError, OSError) as exc:
        report = dict(passed=False, failures=[dict(code='final_dxf_unavailable', message=str(exc))])
    template = config.get('process_template')
    if template:
        report['process_template'] = {key: template[key] for key in ('id','revision','effective_from','source')}
        issues = process_templates.part_issues(config, decorated)
        if issues:
            report['failures'].extend(issues)
            report['passed'] = False
    return {**report, **identity}


def problem(folder, part):
    proof = part.get('dxf_validation')
    if not proof:
        return '缺少最终切割 DXF 验证记录，请重新计算。'
    if not proof.get('passed'):
        return next((f['message'] for f in proof.get('failures', []) if f.get('message')), '最终切割 DXF 验证失败。')
    number = part['n']
    try:
        if file_digest(folder / f'{number}-cut.dxf') != proof['source_dxf_sha256']:
            return '源切割 DXF 在验证后已改变，请重新计算。'
        if file_digest(folder / f'{number}-validated.dxf') != proof['sha256']:
            return '最终切割 DXF 在验证后已改变，请重新计算。'
    except (KeyError, OSError):
        return '验证所需的 DXF 或文件摘要缺失，请重新计算。'
    return None


def order_spec(value):
    """A versioned, per-part drawing and shop specification, in millimetres."""
    if not isinstance(value, dict):
        abort(400, '请提供本件工单验收依据。')
    spec = {key: work.text_field(value.get(key), label, 400, True) for key, label in (
        ('drawing', '图号或图纸依据'), ('drawing_revision', '图纸版次'), ('material', '图纸材料'),
        ('process_source', '适用工艺卡及版次'), ('machine', '设备'), ('tooling', '刀具或模具'))}
    for key in ('short_side_mm', 'long_side_mm', 'thickness_mm', 'size_tolerance_mm', 'thickness_tolerance_mm'):
        spec[key] = work.number(value.get(key), key, True)
    if spec['short_side_mm'] > spec['long_side_mm']:
        abort(400, '目标短边应小于或等于长边。')
    return spec


def check_order_spec(part, spec, template=None):
    proof = part.get('dxf_validation') or {}
    size = (proof.get('measured') or {}).get('size_mm')
    if not spec or not size or not part.get('thickness'):
        return None
    short, long = sorted(size)
    failures = []
    if part['material'] != spec['material']:
        failures.append('材料与本件图纸要求不符')
    if template:
        if spec['process_source'] != template['source']:
            failures.append(f'工单工艺依据与模板 {template["id"]} V{template["revision"]} 的已登记来源不符')
        for field, label in (('machine','设备'), ('tooling','刀具或模具')):
            selected = template[field]
            if spec[field] not in (selected['id'], selected['name']):
                failures.append(f'工单{label}与工艺模板 {template["id"]} V{template["revision"]} 不符')
    for measured, key, tolerance, label in (
        (part['thickness'], 'thickness_mm', 'thickness_tolerance_mm', '板厚'),
        (short, 'short_side_mm', 'size_tolerance_mm', '短边'),
        (long, 'long_side_mm', 'size_tolerance_mm', '长边'),
    ):
        if abs(measured - spec[key]) > spec[tolerance] + 1e-10:
            failures.append(f'{label}实测 {measured:g} mm，要求 {spec[key]:g} ± {spec[tolerance]:g} mm')
    missing_process = bool(part.get('bend_count') or part.get('bends')) and template is None
    return dict(passed=not failures and not missing_process, failures=failures,
                missing_process_template=missing_process, measured_short_mm=short,
                measured_long_mm=long, measured_thickness_mm=part['thickness'])
