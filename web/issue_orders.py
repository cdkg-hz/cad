"""Register formal issue endpoints; the ZIP saved at issue time is immutable."""
import json
import hashlib
import os
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from flask import abort, jsonify, request, send_file

import work_orders as work


def register(app, root, connect, mutex, one, present, folder, token, engine):
    @app.post('/api/jobs/<id_>/release')
    def issue(id_):
        from production_export import write_production_zip
        payload = request.get_json(silent=True) or {}
        with mutex, closing(connect()) as db:
            record = one(db,'jobs',id_)
            job = present(db,record)
            if job['run']==payload.get('run') and job['check_blockers']:
                abort(409,f"仍有 {job['check_blockers']} 项工艺要求与图纸不符，请查看零件清单。")
            if job['run'] != payload.get('run') or not job['production_ready']:
                abort(409,'当前订单尚未齐套核准，或图纸已有更新。请刷新后检查。')
            cfg = json.loads(record['config'])
            if payload.get('checked') is not True and not job['repeat_verified']:
                abort(409,'请确认整单数量、装配和工艺资料后签发。')
            if len(job['parts'])>1 and not cfg.get('assembly_note','').strip():
                abort(409,'请先在整单设置中填写装配要求，或说明这些零件独立交付。')
            reviewed = work.review_snapshot(job['parts'])
            key = work.digest([record['digest'],engine,record['revision'],cfg,reviewed])
            existing = db.execute('SELECT id FROM production_releases WHERE job=? AND fingerprint=?',(id_,key)).fetchone()
            if existing:
                db.execute('INSERT OR IGNORE INTO release_versions VALUES (?,?,?)',(id_,job['run'],existing['id']))
                return jsonify(id=existing['id'])
            production_id = token()
            job['production_id'] = production_id
            job['assembly_note'] = cfg.get('assembly_note','')
            # A practice entry can follow a signed physical inspection. Official
            # deliverables use the physical record covered by this signature.
            for part in job['parts']:
                if part.get('shop_plan'):
                    part['shop_article']=part.get('shop_physical')
            dest = root/id_/'issued'
            dest.mkdir(exist_ok=True)
            drawing_dir = folder(job)
        try:
            with tempfile.TemporaryDirectory(dir=dest) as scratch:
                temp = Path(scratch)/'production.zip'
                with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED,allowZip64=True) as archive:
                    write_production_zip(archive,job,job['parts'],drawing_dir)
                with zipfile.ZipFile(temp) as archive:
                    if archive.testzip():
                        raise ValueError('归档校验失败。')
                with temp.open('rb') as stream:
                    checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
                with mutex, closing(connect()) as db:
                    db.execute('BEGIN IMMEDIATE')
                    latest = one(db,'jobs',id_)
                    current = present(db,latest,geometry=False)
                    if latest['run'] != job['run'] or not current['production_ready'] or work.review_snapshot(current['parts']) != reviewed:
                        abort(409,'导出期间工单发生变更，请重新签发。')
                    existing = db.execute('SELECT id FROM production_releases WHERE job=? AND fingerprint=?',(id_,key)).fetchone()
                    if existing:
                        db.execute('INSERT OR IGNORE INTO release_versions VALUES (?,?,?)',(id_,job['run'],existing['id']))
                        db.commit()
                        return jsonify(id=existing['id'])
                    filename = ('演示_' if job['demo'] else '') + Path(job['filename']).stem + '_生产包_' + production_id[:8] + '.zip'
                    final = dest/(production_id+'.zip')
                    os.replace(temp,final)
                    try:
                        db.execute('INSERT INTO production_releases VALUES (?,?,?,?,?,?,?)',
                                   (production_id,id_,key,datetime.now().isoformat(timespec='seconds'),
                                    work.recipe_key(record,cfg,engine),json.dumps(cfg,ensure_ascii=False),filename))
                        db.execute('INSERT INTO release_checksums(release_id,sha256) VALUES (?,?)', (production_id,checksum))
                        db.execute('INSERT INTO release_versions VALUES (?,?,?)',(id_,job['run'],production_id))
                        db.commit()
                    except Exception:
                        final.unlink(missing_ok=True)
                        raise
        except (ValueError,RuntimeError,OSError) as exc:
            abort(422,'生产包未签发。'+str(exc)[:500])
        return jsonify(id=production_id),201

    @app.get('/api/jobs/<id_>/issues/<issue_id>')
    def archive_file(id_,issue_id):
        with closing(connect()) as db:
            one(db,'jobs',id_)
            found=db.execute('''SELECT r.filename,c.sha256 FROM production_releases r
                                LEFT JOIN release_checksums c ON c.release_id=r.id
                                WHERE r.job=? AND r.id=?''',(id_,issue_id)).fetchone()
            if not found:
                abort(404,'签发记录不存在。')
            archive = root/id_/'issued'/(issue_id+'.zip')
            try:
                stream = archive.open('rb')
            except OSError:
                abort(409,'已签发文件缺失，请核对归档。')
            try:
                checksum = hashlib.file_digest(stream,'sha256').hexdigest()
                if not found['sha256'] or checksum != found['sha256']:
                    abort(409,'归档文件缺少签发时的摘要或与签发记录不符，请核对原签发版本。')
                stream.seek(0)
                result = send_file(stream,as_attachment=True,download_name=found['filename'],mimetype='application/zip')
                db.execute('INSERT INTO artifact_downloads(job,version,artifact,sha256) VALUES (?,?,?,?)',
                           (id_,issue_id,'issued_zip',checksum))
            except BaseException:
                stream.close()
                raise
            return result

    @app.get('/api/jobs/<id_>/downloads')
    def download_records(id_):
        with closing(connect()) as db:
            one(db,'jobs',id_)
            return jsonify([dict(row) for row in db.execute(
                'SELECT id,version,part,artifact,sha256,requested_at FROM artifact_downloads WHERE job=? ORDER BY id DESC',
                (id_,))])
