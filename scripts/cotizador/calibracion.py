"""Evalúa en lectura las decisiones humanas de una muestra congelada."""
def evaluate(sample, decisions, alpha=.05):
    votes=[decisions[sha] for sha in sample if sha in decisions]
    approved=[group for decision,group in votes if decision=='aprobada']
    result=dict(total=len(sample),revisadas=len(votes),correctas=len(approved),inferior=None)
    if not sample or len(votes)!=len(sample):
        return dict(result,estado='Muestra incompleta')
    if any(not group for group in approved) or len(set(approved))!=len(approved):
        return dict(result,estado='Grupos físicos faltantes o repetidos')
    if any(decision!='aprobada' for decision,_ in votes):
        return dict(result,estado='Hay errores o descartes. Registra sus grupos antes de estimar independencia.')
    # Límite exacto unilateral de Clopper–Pearson para n éxitos en n ensayos.
    lower=alpha**(1/len(sample))
    return dict(result,inferior=lower,estado=(
        'Supera 95% en la muestra. Falta confirmar representatividad y evidencia por foto.'
        if lower>=.95 else 'La muestra no alcanza el límite inferior de 95%.'))
