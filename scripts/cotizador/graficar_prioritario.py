"""Exporta métricas reales de validación; no lee ni evalúa fotografías de prueba."""
import argparse
import csv
import json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def render(run):
    metrics=json.loads((run/'metrics.json').read_bytes())
    names=metrics['confusion_matrix']['labels']
    matrix=np.asarray(metrics['confusion_matrix']['counts'])
    with (run/'metricas-por-clase.csv').open('w',encoding='utf-8-sig',newline='') as output:
        writer=csv.DictWriter(output,fieldnames=['modelo','precision','recall','f1-score','support'])
        writer.writeheader()
        for name in names:
            writer.writerow(dict(modelo=name,**metrics['classification'][name]))
    fig,ax=plt.subplots(figsize=(11,10),layout='constrained')
    chart=ax.imshow(matrix,cmap='Blues')
    fig.colorbar(chart,ax=ax,label='Fotografías')
    ax.set(xticks=range(len(names)),yticks=range(len(names)),xticklabels=names,yticklabels=names,
        xlabel='Predicción',ylabel='Etiqueta revisada',
        title=f"{metrics['architecture']} · {metrics['particion']} · n={metrics['samples']}\nEvaluación exploratoria; sin autorización de publicación")
    plt.setp(ax.get_xticklabels(),rotation=55,ha='right')
    for y in range(len(names)):
        for x in range(len(names)):
            ax.text(x,y,str(matrix[y,x]),ha='center',va='center',fontsize=8,
                color='white' if matrix[y,x]>matrix.max()/2 else 'black')
    fig.savefig(run/'matriz-confusion.png',dpi=160)
    plt.close(fig)
    fig,ax=plt.subplots(figsize=(10,6),layout='constrained')
    ax.barh(names,[metrics['classification'][name]['f1-score'] for name in names])
    ax.axvline(.85,color='darkred',linestyle='--',label='Objetivo F1 0,85')
    ax.set(xlim=(0,1),xlabel='F1',title=f"{metrics['architecture']} · F1 por clase en validación")
    ax.legend()
    fig.savefig(run/'f1-por-clase.png',dpi=160)
    plt.close(fig)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path)
    render(parser.parse_args().run)
