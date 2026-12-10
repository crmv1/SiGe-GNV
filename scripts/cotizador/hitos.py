"""Hitos compartidos por el entrenamiento y el tablero."""

MILESTONES=(100,200,300,500,1000)
PILOT={'Toyota Corolla':100,'Toyota RAV4':100}
MIN_GROUPS=12


def next_milestone(completed):
    return next((point for point in MILESTONES if point>completed),None)
