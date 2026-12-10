"""Métricas multiclase sin cargar SciPy/sklearn en el proceso CUDA."""
UNKNOWN='__desconocido__'


def classification(truth,predicted,names):
    truth,predicted=list(truth),list(predicted)
    if len(truth)!=len(predicted) or not truth:
        raise ValueError('Se requieren dos listas no vacías de igual longitud.')
    counts=[[0 for _ in names] for _ in names]
    for expected,actual in zip(truth,predicted):
        if not 0<=expected<len(names) or not 0<=actual<len(names):
            raise ValueError('Etiqueta fuera del catálogo.')
        counts[expected][actual]+=1
    report={}
    for i,name in enumerate(names):
        support=sum(counts[i])
        predictions=sum(row[i] for row in counts)
        precision=counts[i][i]/predictions if predictions else 0.0
        recall=counts[i][i]/support if support else 0.0
        report[name]={'precision':precision,'recall':recall,
            'f1-score':2*precision*recall/(precision+recall) if precision+recall else 0.0,'support':support}
    total=len(truth)
    report['accuracy']=sum(counts[i][i] for i in range(len(names)))/total
    for average in ('macro avg','weighted avg'):
        report[average]={key:sum(report[name][key]*(1 if average=='macro avg' else report[name]['support'])
            for name in names)/(len(names) if average=='macro avg' else total)
            for key in ('precision','recall','f1-score')}
        report[average]['support']=total
    return report,counts
