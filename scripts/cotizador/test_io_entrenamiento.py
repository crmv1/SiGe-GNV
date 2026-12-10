import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from io_entrenamiento import atomic_json,commit,single_writer,temporary_for


class SafeWrites(unittest.TestCase):
    def test_progressive_retry_then_atomic_success(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'estado.json'
            actual_replace=Path.replace
            calls=[]
            def locked_twice(path,destination):
                calls.append(path)
                if len(calls)<3:
                    raise PermissionError('lector Windows')
                return actual_replace(path,destination)
            with patch.object(Path,'replace',locked_twice),patch('io_entrenamiento.time.sleep') as sleep:
                self.assertTrue(atomic_json(target,{'ok':True}))
                self.assertEqual([c.args[0] for c in sleep.call_args_list],[.025,.05])
            self.assertEqual(json.loads(target.read_text()),{'ok':True})

    def test_status_failure_keeps_previous_state_and_continues(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'estado.json'
            target.write_text('{"epoca":4}')
            with patch.object(Path,'replace',side_effect=PermissionError('bloqueado')),patch('io_entrenamiento.time.sleep'):
                self.assertFalse(atomic_json(target,{'epoca':5},critical=False))
            self.assertEqual(json.loads(target.read_text()),{'epoca':4})

    def test_critical_failure_preserves_previous_and_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'checkpoint.pt'
            target.write_bytes(b'checkpoint valido')
            candidate=temporary_for(target)
            candidate.write_bytes(b'checkpoint nuevo')
            with patch.object(Path,'replace',side_effect=PermissionError('bloqueado')),patch('io_entrenamiento.time.sleep'):
                with self.assertRaises(PermissionError):
                    commit(candidate,target)
            self.assertEqual(target.read_bytes(),b'checkpoint valido')
            self.assertEqual(candidate.read_bytes(),b'checkpoint nuevo')

    def test_unique_temporaries_and_single_writer(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'estado.json'
            self.assertNotEqual(temporary_for(target),temporary_for(target))
            with single_writer(folder):
                with self.assertRaises(RuntimeError):
                    with single_writer(folder):
                        self.fail('dos escritores')


if __name__=='__main__':
    unittest.main()
