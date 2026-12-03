"""Contracte canònic de resultats RLF; tots els errors es retornen explícitament."""
from __future__ import annotations
from typing import Any

STATUSES = frozenset({'SUCCESS', 'SKIPPED', 'HOLD', 'REJECT', 'ERROR', 'FAILURE'})


def make_result(status: str, *, reason: str | None = None,
                data: Any = None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Retorna el contracte fix. Args: estat, motiu, dades, metadades. Returns: dict."""
    if not isinstance(status, str) or status not in STATUSES:
        return {'status': 'REJECT', 'reason': 'INVALID_STATUS', 'data': None, 'meta': None}
    if (reason is not None and (not isinstance(reason, str) or not reason.strip())) or (meta is not None and not isinstance(meta, dict)):
        return {'status': 'REJECT', 'reason': 'INVALID_RESULT_CONTRACT', 'data': None, 'meta': None}
    if status != 'SUCCESS' and data is not None:
        return {'status': 'REJECT', 'reason': 'NON_SUCCESS_HAS_DATA', 'data': None, 'meta': None}
    return {'status': status, 'reason': reason, 'data': data, 'meta': meta}
