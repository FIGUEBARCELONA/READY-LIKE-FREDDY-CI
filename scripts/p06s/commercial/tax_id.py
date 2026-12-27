"""Números d'identificació fiscal: diu si un NIF espanyol està ben escrit, amb el seu caràcter de control oficial (C-211-55, D-214-02)."""
from __future__ import annotations

import re

SPANISH = re.compile(r'[A-Z]\d{7}[A-Z0-9]|\d{8}[A-Z]')  # un número d'un altre país s'escriu amb el país al davant (PT…, ATU…)


def es_nif_ok(nif: str) -> bool:
    """C-211-55. Args: NIF espanyol sense signes. Returns: si el caràcter de control és el de l'algorisme oficial (DNI i NIE: lletra del mòdul
    23, Ordre INT/2058/2008; entitats: dígit o lletra de control, Ordre EHA/451/2008)."""
    if m := re.fullmatch(r'([XYZ]?)(\d{7,8})([A-Z])', nif):
        n = ('XYZ'.index(m[1]) if m[1] else '')
        return len(m[1] + m[2]) == 8 and 'TRWAGMYFPDXBNJZSQVHLCKE'[int(f'{n}{m[2]}') % 23] == m[3]
    if m := re.fullmatch(r'([ABCDEFGHJNPQRSUVW])(\d{7})([0-9A-J])', nif):
        odd = sum(sum(divmod(int(x) * 2, 10)) for x in m[2][::2])
        c = (10 - (odd + sum(map(int, m[2][1::2]))) % 10) % 10
        return m[3] == 'JABCDEFGHI'[c] if m[1] in 'NPQRSW' else m[3] in (str(c), 'JABCDEFGHI'[c]) if m[1] not in 'ABEH' else m[3] == str(c)
    return False
