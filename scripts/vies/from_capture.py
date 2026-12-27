"""Build the VIES questions (number and declared trader) from the legal notice inside collection tars, so that nobody's tax number or name is written in this repository.

Usage (from scripts/p06s): python3 ../vies/from_capture.py OUT_JSON HOST=TAR [HOST=TAR ...]. Prints only how many questions there are per host."""
import json
import re
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from tools import s01_s12_dossiers as sd  # noqa: E402

NAME = re.compile(r'(?:Denominaci[oó]n social|Raz[oó]n social|\bTitular\b)\s*:?\s*([A-ZÀ-Ú][\wÀ-ú.\'-]+(?:\s+[A-ZÀ-Ú][\wÀ-ú.\'-]+){1,4}?)(?=\s+(?:Nombre|N\.?I\.?F|C\.?I\.?F|DNI|Domicilio|Direcci|Tel|E-?mail|Correo|con\b)|\s*[,.;:(])', re.I)
PLACE = re.compile(r'((?:calle|c/|carrer|av\.|avda\.?|avenida|avinguda|pla[zç]a|paseo|passeig|ronda|camino)\s?[^:;|]{2,60}?\d{1,4}\b)[^:;|]{0,40}?\b(\d{5}),?\s+([A-ZÀ-Ú][\wÀ-ú]+(?:\s+(?:de|del|la|las|los)\s+[A-ZÀ-Ú]\w+)*)', re.I)


def questions(host: str, tar: str) -> list[dict]:
    """Read the pages of one shop and return one question per writing of the owner's name (as declared, and with the surnames first)."""
    with tarfile.open(tar) as t:
        prefix = './' if './collect_report.json' in t.getnames() else ''
        rep = json.load(t.extractfile(prefix + 'collect_report.json'))
        shop = next(r for r in rep['results'] if r['host'] == host)
        col = sd.Collection(Path(tar))
        text = col.text(shop['pages'].get('impressum'))
    nif = next((re.sub(r'\W', '', m[1]).upper() for m in sd.ES_NIF.finditer(text) if sd.es_nif_ok(re.sub(r'\W', '', m[1]).upper())), None)
    name, place = NAME.search(text), PLACE.search(text)
    if not (nif and name and place):
        return []
    words = name[1].split()
    orders = [' '.join(words)] + ([' '.join(words[k:] + words[:k]) for k in range(1, len(words) - 1)] if nif[0].isdigit() or nif[0] in 'XYZ' else [])
    return [{'key': f'ES:{nif}', 'ms': 'ES', 'number': nif, 'trader': {'name': n.upper(), 'street': place[1].upper(), 'postal_code': place[2], 'city': place[3].upper()}} for n in orders]


if __name__ == '__main__':
    out = []
    for arg in sys.argv[2:]:
        shop_host, path = arg.split('=', 1)
        try:
            q = questions(shop_host, path)
        except (OSError, StopIteration, KeyError) as exc:
            q = []
            print(shop_host, type(exc).__name__)
        print(shop_host, 'questions', len(q))
        out += q
    Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
