"""The editable test rules and the one-time import of older workshop profiles."""
import json

from process_templates import bend_rules
from bend_parameters import RIGHT_ANGLE


SAMPLE_MATERIAL = '演示板材'
SAMPLE_BENDS = [(2, .2, 3.4), (1.2, 1.2, 2), (1.2, .5, 2)]


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS workbench_rules(
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
        rules TEXT NOT NULL, guides TEXT NOT NULL)''')
    with db:
        db.execute('BEGIN IMMEDIATE')
        if 'recipe_bindings' not in {r[1] for r in db.execute('PRAGMA table_info(workbench_rules)')}:
            db.execute("ALTER TABLE workbench_rules ADD COLUMN recipe_bindings TEXT NOT NULL DEFAULT '[]'")
        if db.execute('SELECT 1 FROM workbench_rules').fetchone():
            return

        values = {}
        for row in db.execute('SELECT rules FROM shops ORDER BY rowid'):
            for rule in json.loads(row['rules']):
                key = rule['material'], rule['thickness'], rule.get('radius')
                values.setdefault(key, set()).add(rule.get('deduction'))
        for thickness, radius, deduction in SAMPLE_BENDS:
            values.setdefault((SAMPLE_MATERIAL, thickness, radius), {deduction})

        guides = []
        for row in db.execute('SELECT entries FROM shop_guides ORDER BY rowid'):
            for guide in json.loads(row['entries']):
                guide.pop('customer', None)
                if guide not in guides:
                    guides.append(guide)

        rules = []
        for (material, thickness, radius), deductions in values.items():
            if len(deductions) > 1:
                guides.append(dict(kind='general', name='旧折弯扣除值待核', material=material,
                                   condition=f'板厚 {thickness:g} mm，内半径 {radius:g} mm',
                                   value=' / '.join(f'{d:g} mm' for d in sorted(deductions)),
                                   source='合并前的折弯记录。核对后可在测试规则中录入取值。'))
                continue
            # A release permission granted to a particular customer does not apply to all parts.
            rules.append(dict(material=material, thickness=thickness, radius=radius,
                              deduction=next(iter(deductions)), flat=False, single_bend=False))
        latest = db.execute('''SELECT COALESCE(MAX(revision),0) FROM
            (SELECT revision FROM shops UNION ALL SELECT revision FROM jobs)''').fetchone()[0]
        db.execute('INSERT INTO workbench_rules(id,revision,rules,guides) VALUES (1,?,?,?)',
                   (latest + 1, json.dumps(rules, ensure_ascii=False), json.dumps(guides, ensure_ascii=False)))


def read(db):
    row = db.execute('SELECT revision,rules,guides,recipe_bindings FROM workbench_rules WHERE id=1').fetchone()
    return dict(revision=row['revision'], rules=json.loads(row['rules']), guides=json.loads(row['guides']),
                recipe_bindings=json.loads(row['recipe_bindings']))


def revision(db):
    return db.execute('SELECT revision FROM workbench_rules WHERE id=1').fetchone()[0]


def material_rules(config, material):
    if 'process_template' in config:
        return bend_rules(config['process_template'], material)
    # Saved pre-migration worker inputs can still be replayed with their original scope.
    matches=[r for r in config['rules'] if r['material'] == material
             and (not r.get('step_sha256') or r['step_sha256'] == config.get('source_sha256'))
             and (not r.get('customer') or r['customer'] == config.get('customer'))
             and (not r.get('account') or r['account'] == config.get('account'))]
    matches.sort(key=lambda r:(bool(r.get('order_override')),bool(r.get('step_sha256')),bool(r.get('account'))),
                 reverse=True)
    if not config.get('intake_version'):
        return matches
    valid=[]
    for row in matches:
        if row.get('approved') and row.get('source') or row.get('single_bend'):
            valid.append(row)
        elif row.get('flat'):
            valid.append(dict(row,radius=None,deduction=None))
    # The first applicable rule per stock, radius and rotation wins.
    selected={}
    for row in valid:
        selected.setdefault((row['thickness'],row['radius'],row.get('angle', RIGHT_ANGLE)),row)
    return list(selected.values())
