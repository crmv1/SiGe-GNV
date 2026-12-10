"""Comprueba las garantías del corte real sin entrenar ni modificar fotografías."""
import hashlib
import json
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/prioritario-10-20261202-v3'


class DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.splits=json.loads((ROOT/'splits.json').read_bytes())

    def test_ten_models_unknown_and_training_support(self):
        labels=self.splits['labels']
        self.assertEqual(len(labels),11)
        self.assertIn('__desconocido__',labels)
        self.assertEqual(set(labels),{r['modelo'] for r in self.splits['train']})

    def test_no_sha_path_or_conservative_group_crosses_partitions(self):
        for key in ('sha256','path','grupo'):
            seen=set()
            for part in ('train','val','test'):
                values={r[key] for r in self.splits[part]}
                self.assertFalse(seen & values,(part,key))
                seen.update(values)

    def test_no_classifier_only_acceptance_in_evaluation(self):
        for part in ('val','test'):
            for row in self.splits[part]:
                self.assertNotEqual(row['origen_revision'],'ia_solo_train')

    def test_fixed_test_and_explicit_independence_limit(self):
        fixed=json.loads((ROOT/'prueba-fija.json').read_bytes())
        self.assertEqual(set(fixed['sha256']),{r['sha256'] for r in self.splits['test']})
        audit=json.loads((ROOT/'auditoria.json').read_bytes())
        self.assertFalse(audit['publicable'])
        self.assertIn('Mazda Familia',audit['clases_ausentes']['test'])

    def test_source_hashes_of_one_original_per_class_and_partition(self):
        for part in ('train','val','test'):
            checked=set()
            for row in self.splits[part]:
                if row['modelo'] in checked:
                    continue
                checked.add(row['modelo'])
                with Path(row['path']).open('rb') as stream:
                    self.assertEqual(hashlib.file_digest(stream,'sha256').hexdigest(),row['sha256'])

    def test_no_test_feature_cache_during_architecture_selection(self):
        self.assertFalse(list((ROOT/'comparacion-v2').glob('*/cache/test_*.pt')))


if __name__=='__main__':
    unittest.main()
