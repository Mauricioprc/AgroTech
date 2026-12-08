"""Data/hora no fuso do Brasil, não o do servidor.

O PythonAnywhere roda em UTC; sem isso, depois das 21h (horário local)
o sistema já registra o dia seguinte.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

FUSO_BR = ZoneInfo("America/Sao_Paulo")


def agora():
    """Agora no fuso do Brasil, sem tzinfo anexado (naive) — pra continuar
    compatível com strptime/strftime do resto do código, que não espera
    datetimes com fuso.
    """
    return datetime.now(FUSO_BR).replace(tzinfo=None)


def hoje():
    return agora().date()
