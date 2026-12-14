"""B02-10: robots.txt fail-closed. 5xx, xarxa, 401/403 (i qualsevol resposta no llegible) => NO PERMÈS.

404/410 = absència de robots.txt => permès (RFC 9309 §2.3.1.3). El fetcher és injectable: rep URL i
retorna (codi HTTP, bytes) o llança OSError; així el mòdul no fa cap petició per si sol.
"""
from __future__ import annotations

from typing import Any, Callable
from urllib.parse import urlsplit
from urllib import robotparser

from shared.rlf_core.exit_contract import make_result

USER_AGENT = 'RLF-CI'
MAX_ROBOTS_BYTES = 512 * 1024

Fetcher = Callable[[str], tuple[int, bytes]]


def robots_url(page_url: str) -> str | None:
    """Args: URL https d'una pàgina. Returns: URL del robots.txt del mateix origen o None."""
    try:
        parts = urlsplit(page_url)
    except ValueError:
        return None
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        return None
    port = f':{parts.port}' if parts.port not in (None, 443) else ''
    return f'https://{parts.hostname}{port}/robots.txt'


def check_allowed(page_url: str, fetcher: Fetcher, *, user_agent: str = USER_AGENT) -> dict[str, Any]:
    """Args: URL a rastrejar, fetcher i user-agent. Returns: SUCCESS amb allowed=True/False i motiu."""
    target = robots_url(page_url)
    if target is None:
        return make_result('REJECT', reason='URL_NOT_HTTPS_OR_INVALID')
    try:
        status, body = fetcher(target)
    except (OSError, ValueError) as error:
        return make_result('SUCCESS', data={'allowed': False, 'reason': 'ROBOTS_NETWORK_ERROR', 'detail': type(error).__name__, 'robots_url': target})
    if status in (404, 410):
        return make_result('SUCCESS', data={'allowed': True, 'reason': 'ROBOTS_ABSENT', 'robots_url': target, 'http_status': status})
    if status != 200:
        return make_result('SUCCESS', data={'allowed': False, 'reason': f'ROBOTS_HTTP_{status}', 'robots_url': target, 'http_status': status})
    if len(body) > MAX_ROBOTS_BYTES:
        return make_result('SUCCESS', data={'allowed': False, 'reason': 'ROBOTS_TOO_LARGE', 'robots_url': target})
    try:
        text = body.decode('utf-8')
    except UnicodeDecodeError:
        return make_result('SUCCESS', data={'allowed': False, 'reason': 'ROBOTS_UNREADABLE', 'robots_url': target})
    parser = robotparser.RobotFileParser()
    parser.parse(text.splitlines())
    allowed = parser.can_fetch(user_agent, page_url)
    delay = parser.crawl_delay(user_agent)
    return make_result('SUCCESS', data={'allowed': bool(allowed), 'reason': 'ROBOTS_RULE', 'robots_url': target,
                                        'http_status': 200, 'crawl_delay': delay})
