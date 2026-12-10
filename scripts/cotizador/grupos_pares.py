"""Decisiones humanas sobre identidad y duplicados, separadas de la aprobación."""

OPTIONS={'mismo':'MISMO VEHÍCULO','diferentes':'VEHÍCULOS DIFERENTES',
         'duplicada':'FOTOGRAFÍA DUPLICADA','duda':'NO ESTOY SEGURA'}


def read(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pares_decisiones'").fetchone():
        return []
    return list(db.execute('SELECT modelo,a,b,decision FROM pares_decisiones'))


def resolve(records, approved=()):
    parent={}
    def find(key):
        while key in parent:
            key=parent[key]
        return key
    def join(a,b):
        a,b=sorted((find(a),find(b)))
        if a!=b:
            parent[b]=a
    first={}
    for sha,group in approved:
        if sha and group:
            join(sha,first.setdefault(group,sha))
    for _,a,b,value in records:
        if value in ('mismo','duplicada'):
            join(a,b)
    conflicts=any(find(a)==find(b) for _,a,b,value in records if value=='diferentes')
    duplicates={b for _,_,b,value in records if value=='duplicada'}
    members={sha for _,a,b,value in records if value in ('mismo','duplicada') for sha in (a,b)}
    roots={find(sha) for sha in members}
    groups={sha:'par:'+find(sha) for sha in members|set(parent)|set(first.values()) if find(sha) in roots}
    return groups,duplicates,conflicts


def save(db,model,a,b,value):
    db.execute('CREATE TABLE IF NOT EXISTS pares_decisiones (modelo TEXT,a TEXT,b TEXT,decision TEXT, PRIMARY KEY(modelo,a,b))')
    db.execute('BEGIN IMMEDIATE')
    records=read(db)
    approved=list(db.execute("SELECT sha,grupo FROM decisiones WHERE decision='aprobada' OR decision LIKE 'aprobada:%'"))
    proposed=(model,*sorted((a,b)),value)
    if any(row[:3]==proposed[:3] for row in records):
        raise ValueError('El par ya tiene una decisión registrada.')
    if value=='duplicada' and proposed[2] in {sha for sha,_ in approved}:
        raise ValueError('La segunda copia ya está aprobada. Revisa su decisión individual antes de descartarla.')
    if resolve([*records,proposed],approved)[2]:
        raise ValueError('La decisión contradice una relación física registrada.')
    db.execute('INSERT INTO pares_decisiones VALUES (?,?,?,?)',proposed)
