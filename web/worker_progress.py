"""Per-run progress and timestamps from the actual CAD and validation workers."""
from datetime import datetime, timezone
import json
import os
import time
from pathlib import Path


def publish(folder, stage, *, part=None, total=None):
    folder = Path(folder)
    event = dict(stage=stage, part=part, total=total, at=datetime.now(timezone.utc).isoformat())
    encoded = json.dumps(event, separators=(',', ':'))
    with (folder/'progress.jsonl').open('a', encoding='utf8') as log:
        log.write(encoded + '\n')
    temp = folder/f'progress-{os.getpid()}.tmp'
    temp.write_text(encoded, encoding='utf8')
    # Readers on Windows can briefly hold the previous snapshot open for sharing.
    # The append-only event above remains durable even if the live display is busy.
    for attempt in range(5):
        try:
            temp.replace(folder/'progress.json')
            break
        except PermissionError:
            if attempt == 4:
                temp.unlink(missing_ok=True)
            else:
                time.sleep(.025)
