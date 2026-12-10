"""Pruebas de no duplicacion y prioridad humana; fixtures fuera del dataset."""
import hashlib,json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from PIL import Image
import decisiones_ia as d
from cotejar_recursos_duplicados import key

class ResourceCopies(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.rows=[]
        for i in range(2):
            p=self.root/f'fixture-{i}.jpg';Image.new('RGB',(256,256),(45,80,115)).save(p,quality=85+i*5)
            sha=hashlib.sha256(p.read_bytes()).hexdigest()
            self.rows.append(dict(sha256=sha,modelo='Suzuki Swift',archivo=str(p),autor='fixture de prueba',licencia='CC-BY-2.0',licencia_url='https://creativecommons.org/licenses/by/2.0/',fuente='https://www.flickr.com/photos/fixture/12345',descarga=f'https://live.staticflickr.com/1/12345_fixture_{i}.jpg',phash='1234567890abcdef'))
        with closing(sqlite3.connect(self.root/'decisiones.sqlite')) as db:
            db.execute('CREATE TABLE identidad_revision(modelo,sha,decision,fecha)')
            db.executemany('INSERT INTO identidad_revision VALUES(?,?,?,?)',[(r['modelo'],r['sha256'],'correcto',1) for r in self.rows])
            db.commit()
        with closing(sqlite3.connect(self.root/'documentacion.sqlite')) as db:
            db.execute('CREATE TABLE expedientes(sha,evidence)')
            db.executemany('INSERT INTO expedientes VALUES(?,?)',[(r['sha256'],'{"documentos_confirmados":true}') for r in self.rows])
            db.commit()
        files={r['sha256']:dict(path=r['archivo'],size=Path(r['archivo']).stat().st_size,mtime=Path(r['archivo']).stat().st_mtime_ns) for r in self.rows}
        self.proof=dict(sha=self.rows[0]['sha256'],recurso=key(self.rows[0]),miembros=[r['sha256'] for r in self.rows],copias=[self.rows[1]['sha256']],archivos=files)
        (self.root/'duplicados-recurso-resueltos.json').write_text(json.dumps(dict(grupos=[self.proof])))
    def tearDown(self):self.tmp.cleanup()
    def test_one_original_and_all_human_votes_preserved(self):
        before=d.identity_votes(self.root)
        accepted,issues=d.human_acceptances(self.rows,self.root)
        self.assertEqual(set(accepted),{self.rows[0]['sha256']})
        self.assertIn(self.rows[1]['sha256'],issues)
        self.assertEqual(before,d.identity_votes(self.root))
    def test_changed_asset_invalidates_proof(self):
        p=Path(self.rows[0]['archivo']);p.write_bytes(p.read_bytes()+b'changed')
        self.assertEqual(d.human_acceptances(self.rows,self.root)[0],{})
    def test_later_human_negative_cannot_be_overridden(self):
        with closing(sqlite3.connect(self.root/'decisiones.sqlite')) as db:
            db.execute('UPDATE identidad_revision SET decision=? WHERE sha=?',('incorrecto',self.rows[0]['sha256']));db.commit()
        self.assertEqual(d.human_acceptances(self.rows,self.root)[0],{})
    def test_missing_documents_cannot_be_bypassed(self):
        with closing(sqlite3.connect(self.root/'documentacion.sqlite')) as db:
            db.execute('DELETE FROM expedientes WHERE sha=?',(self.rows[0]['sha256'],));db.commit()
        self.assertEqual(d.human_acceptances(self.rows,self.root)[0],{})
    def test_unresolved_neighbor_remains_held(self):
        r=dict(self.rows[1],sha256='a'*64,fuente='https://www.flickr.com/photos/fixture/99999',descarga='https://live.staticflickr.com/1/99999_other_b.jpg')
        self.assertEqual(d.human_acceptances([*self.rows,r],self.root)[0],{})
    def review_fixture(self,decision,owner='ia_visual',keep_human=False):
        sha=self.rows[0]['sha256']
        if not keep_human:
            with closing(sqlite3.connect(self.root/'decisiones.sqlite')) as db:db.execute('DELETE FROM identidad_revision');db.commit()
        with closing(sqlite3.connect(self.root/'reservas-revision.sqlite')) as db:
            db.execute('CREATE TABLE identidad_ia(sha PRIMARY KEY,propietario,modelo,decision,evidencia,sha_integridad,fecha)')
            db.execute('CREATE TABLE identidad_ia_revisiones(sha,propietario,modelo,decision,evidencia,sha_integridad,fecha)')
            db.execute('INSERT INTO identidad_ia VALUES(?,?,?,?,?,?,?)',(sha,owner,'Suzuki Swift','correcto','eco generico',sha,1))
            db.execute('INSERT INTO identidad_ia_revisiones VALUES(?,?,?,?,?,?,?)',(sha,'codex:auditoria','Suzuki Swift',decision,'Inspeccion independiente con rasgos concretos del vehiculo.',sha,2));db.commit()
        return sha,d.visual_identity_reviews(self.root)
    def test_independent_agreement_enriches_echo_without_erasing_it(self):
        sha,reviews=self.review_fixture('correcto')
        self.assertEqual(reviews[sha]['propietario'],'codex:auditoria')
        with closing(sqlite3.connect(self.root/'reservas-revision.sqlite')) as db:self.assertEqual(db.execute('SELECT propietario,decision FROM identidad_ia').fetchone(),('ia_visual','correcto'))
    def test_independent_disagreement_holds_generic_prediction(self):
        sha,reviews=self.review_fixture('incorrecto')
        self.assertEqual(reviews[sha]['decision'],'dudoso');self.assertTrue(reviews[sha]['conflicto_ia'])
    def test_independent_ia_cannot_override_human_vote(self):
        sha,reviews=self.review_fixture('incorrecto',keep_human=True)
        self.assertEqual(d.identity_votes(self.root)['Suzuki Swift',sha],'correcto')
        self.assertEqual(reviews[sha]['decision'],'correcto')
if __name__=='__main__':unittest.main()
