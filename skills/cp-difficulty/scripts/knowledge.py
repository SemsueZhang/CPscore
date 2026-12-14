"""CPscore's fixed K scale. Only this projection enters a run, never public problem labels."""
import json
import os
from pathlib import Path
import re


def load_catalog():
    configured = os.environ.get('CPSCORE_CATALOG')
    if configured:
        path = Path(configured).expanduser()
        if path.is_dir():
            path /= 'catalog.json'
    else:
        root = Path(__file__).resolve().parents[3]
        paths = [base / 'resources/algorithm-catalog/catalog.json' for base in (root, Path.cwd())]
        path = next((p for p in paths if p.is_file()), None)
        if not path:
            return {}
    raw = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(raw, dict) or raw.get('schema_version') != 1
            or not isinstance(raw.get('entries'), list) or not raw['entries']):
        raise ValueError('Invalid CPscore catalog')
    result, ids = {}, set()
    for row in raw['entries']:
        if not isinstance(row, dict):
            raise ValueError('Invalid CPscore knowledge entry')
        name, key, k = row.get('name'), row.get('id'), row.get('cp_k')
        if (not isinstance(name, str) or not name.strip() or name in result or
                not isinstance(key, str) or not re.fullmatch(r'oiwiki\.[a-z0-9.-]+', key) or key in ids or
                type(k) is not int or not 1 <= k <= 7):
            raise ValueError(f'Invalid or duplicate CPscore identity/cp_k: {key}')
        ids.add(key)
        result[name] = [key, k]
    return result


def instructions(catalog):
    text = """
List only the prerequisites of the chosen route in required_knowledge. Copy canonical names
exactly and explain why each is needed. Use the most specific applicable method. Do not
list unused alternatives, umbrella topics or all of their prerequisites. For only elementary
operations give [] (K=1). For an unlisted method give its actual name (K unknown), never
silently omit it or substitute a related topic. K is the maximum listed value, independent
of the number of methods. Charge creative use and proof to T and R. Keep numerical K
claims out of free text. If ready=false, required_knowledge may be empty.
区间最值操作 denotes Segment Tree Beats. Simple range maxima do not require Beats.
"""
    if not catalog:
        return text + 'No K catalog available. Leave non-elementary K unknown.'
    return text + '\n'.join(f'K{k} ' + '、'.join(sorted(n for n, (_, v) in catalog.items() if v == k))
                           for k in range(1, 8))


def resolve(required, catalog):
    """Exact names resolve to stable IDs. An unknown method cannot be treated as elementary."""
    entries, missing = [], []
    for item in required:
        name = item['name'].strip()
        if name not in catalog:
            missing.append(name)
            continue
        key, k = catalog[name]
        entries.append(dict(id=key, name=name, cp_k=k, reason=item['reason']))
    score = 0 if missing else max((e['cp_k'] for e in entries), default=1)
    return dict(K=score, entries=entries, unmapped=missing)
