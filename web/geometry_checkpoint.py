"""Recover complete per-position geometry from an interrupted calculation."""
import hashlib
import json
import os
import re
import shutil


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def link_or_copy(source, destination):
    try:
        os.link(source,destination)
    except OSError:
        shutil.copyfile(source,destination)


class Checkpoints:
    def __init__(self, folder):
        self.folder = folder
        self.target = folder/'checkpoints'
        self.base = None
        identity = folder/'checkpoint-context'
        self.context = identity.read_text(encoding='ascii') if identity.is_file() else None
        if self.context:
            self.target.mkdir(exist_ok=True)
            resume = folder/'resume-from'
            if resume.is_file():
                old = resume.read_text(encoding='ascii')
                if re.fullmatch('[0-9a-f]{32}',old):
                    self.base = folder.parent/old/'checkpoints'

    def save(self, row):
        if not self.context:
            return
        number = row['n']
        files = {}
        for suffix in ('-cut.dxf','-native.log'):
            source = self.folder/f'{number}{suffix}'
            if source.is_file():
                copy = self.target/source.name
                link_or_copy(source,copy)
                files[source.name] = checksum(copy)
        entry = dict(context=self.context, part=row, files=files)
        payload = json.dumps(entry,ensure_ascii=False,separators=(',',':')).encode('utf8')
        header = hashlib.sha256(payload).hexdigest().encode('ascii')
        temp = self.target/f'{number}.tmp'
        temp.write_bytes(header+b'\n'+payload)
        temp.replace(self.target/f'{number}.json')

    def restore(self, number, identity):
        if self.base is None:
            return None
        try:
            header,payload = (self.base/f'{number}.json').read_bytes().split(b'\n',1)
            if hashlib.sha256(payload).hexdigest().encode('ascii') != header:
                return None
            entry = json.loads(payload)
            row, files = entry['part'],entry['files']
            if entry['context'] != self.context or row['n'] != number or any(
                    row.get(k)!=identity.get(k) for k in ('definition_id','occurrence_key','sub_solid','placement')):
                return None
            if set(files) - {f'{number}-cut.dxf',f'{number}-native.log'}:
                return None
            if row.get('size') and f'{number}-cut.dxf' not in files:
                return None
            if any(checksum(self.base/name)!=digest for name,digest in files.items()):
                return None
        except (OSError, KeyError, ValueError, TypeError):
            return None
        for name in files:
            link_or_copy(self.base/name,self.folder/name)
        return dict(row,checkpoint_run=self.base.parent.name,calculation_ms=None)
