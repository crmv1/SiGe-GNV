import unittest
from metricas_ligeras import classification


class MetricsTests(unittest.TestCase):
    def test_denominators_and_unknown_false_positive(self):
        report,matrix=classification([0,0,1,1,2],[0,1,1,1,0],['a','b','__desconocido__'])
        self.assertEqual(matrix,[[1,1,0],[0,2,0],[1,0,0]])
        self.assertEqual(report['accuracy'],3/5)
        self.assertEqual(report['a']['precision'],1/2)
        self.assertEqual(report['b']['precision'],2/3)
        self.assertEqual(report['b']['recall'],1)
        self.assertEqual(report['b']['f1-score'],.8)
        self.assertEqual(report['__desconocido__']['support'],1)

    def test_absent_class_is_explicit_zero_support(self):
        report,_=classification([0,0],[0,0],['a','b'])
        self.assertEqual(report['b'],{'precision':0.,'recall':0.,'f1-score':0.,'support':0})
        self.assertEqual(report['macro avg']['f1-score'],.5)
        self.assertEqual(report['weighted avg']['f1-score'],1.)

    def test_rejects_invalid_observations(self):
        for truth,predicted in (([],[]),([0],[0,1]),([2],[0])):
            with self.assertRaises(ValueError):
                classification(truth,predicted,['a','b'])


if __name__=='__main__':
    unittest.main()
