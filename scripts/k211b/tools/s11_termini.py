"""S11 amb termini d'entrega a L'Hospitalet ≤5 dies laborables (N-10, D-111-01, esmenat per D-211-02 i D-211-03, lot 211).

Objectiu: llegir de la política d'enviament d'una botiga el termini d'entrega declarat per a Espanya (o per a tota la UE, l'estranger
o el món) en qualsevol de les llengües de la UE, i decidir S11 sense cap estimació optimista (§3.14.5, §4.1).

Regles:
1. **Termini declarat.** Un nombre o un interval de dies o setmanes a prop d'una paraula d'entrega o d'enviament de la llengua de
   la pàgina; els terminis de devolució o desistiment no compten.
2. **Destí.** Cada termini s'assigna al destí que el segueix just després («… to the rest of the EU», C-192-02) o, si no
   n'hi ha, al destí més proper que el precedeix dins la mateixa frase: Espanya, UE/Europa,
   estranger/món, el país de la botiga o «nacional» (domèstic) o cap (genèric). Decideix el nivell més específic per a Espanya que
   la botiga declari (Espanya > UE > món); un termini domèstic o genèric no prova res per a Espanya (R14) i el criteri queda
   UNKNOWN amb el camp exacte que falta.
3. **Dies naturals, cas pitjor.** Els dies laborables es converteixen al màxim de dies naturals que poden ocupar
   (n + 2·⌈n/5⌉); les setmanes, ×7. Un temps de preparació declarat (p. ex. «Bearbeitungszeit», «dispatch within») se suma.
4. **Decisió.** Termini aplicable màxim ≤7 dies naturals (5 dies laborables, D-211-03) ⇒ PASS; >7 ⇒ FAIL, excepte si hi ha una opció exprés aplicable ≤7, que
   dona PASS amb `express_required` (el cost entra a P07, D-111-01). Sense termini aplicable ⇒ UNKNOWN. ≤3 dies naturals (72 h) és l'ideal del titular: es marca
   (`is_ideal`) i dona preferència, no exclou.
"""

from __future__ import annotations

import math
import re
from typing import Any

LIMIT_DAYS = 7  # D-211-03: 5 dies laborables, preparació declarada inclosa; 7 dies naturals seguits en contenen sempre 5 de laborables
LIMIT_TEXT = '5 dies laborables'
IDEAL_DAYS = 3  # D-211-02: 72 h
RULE = 'D-211-03'
OLD_LIMIT = re.compile(r'\d dies naturals, més de [46]\b')
NUM = r'(?<!\d)(\d{1,3})(?:\s*(?:-|–|—|/|bis|à|a|to|tot|do|až|till|til|–|ar|iki|és|până la|la|до|έως|ως)\s*(\d{1,3})(?!\d))?'
UNIT_DAY = (r'(?:werktag\w*|arbeitstag\w*|geschäftstag\w*|tag\w*|business\s+days?|working\s+days?|days?|jours?\s+ouvr\w+|jours?|'
            r'd[ií]as?\s+(?:h[aá]biles|laborab?les|[uú]teis)|d[ií]as?|giorni\s+lavorativi|giorno\s+lavorativo|giorni|giorno|werkdag\w*|dag\w*|dni\s+robocz\w*|dni|'
            r'dzień|pracovn[íi]ch\s+dn[íiů]|pracovn[íé]\s+dn[iy]|dn[íiůy]|dní|arbetsdag\w*|hverdag\w*|arbejdsdag\w*|arkip[äa]iv\w*|'
            r'p[äa]iv\w*|t[öo][öo]p[äa]ev\w*|p[äa]ev\w*|darba\s+dien\w*|dien\w*|darbo\s+dien\w*|d\.\s?d\.|munkanap\w*|nap\w*|'
            r'zile\s+lucr[ăa]toare|zile|radnih\s+dana|radna\s+dana|dana|delovnih\s+dni|delovni\s+dnevi|dni|работни\s+дни|дни|ден|'
            r'εργάσιμες\s+ημέρες|εργάσιμων\s+ημερών|ημέρες|ημερών)')
UNIT_HOUR = (r'(?:stunden|std\.?|hours?|heures|horas|hores|ore|uur|godzin\w*|hodin\w*|timmar|timer|tuntia|tundi\w*|stund\w*|valand\w*|'
             r'órá\w*|óra|sati|ur|часа|ώρες|ωρών|hrs?|h)')  # C-211-18: «24/48h», «48-72 H» (només múltiples de 24, vegeu extract_terms)
UNIT_WEEK = r'(?:wochen?|weeks?|semaines?|semanas?|settimane|settimana|weken|week|tygodni\w*|týdn\w*|veckor|uger|viikko\w*|nädal\w*)'
# C-211-30: «de 1 a 2 días laborales» (escrit així per moltes botigues) també són dies laborables
BUSINESS = re.compile(r'werktag|arbeitstag|geschäftstag|business|working|ouvr|h[aá]bil|laborab?le|[uú]tei|lavorativ|werkdag|robocz|pracovn|'
                      r'arbetsdag|hverdag|arbejdsdag|arkip|t[öo][öo]p|darba|darbo|d\.\s?d\.|munkanap|lucr|radn|delovn|работни|εργάσιμ', re.I)
# C-195-01: «48 working hours», «24 business hours», «48 heures ouvrées»: hores laborables (= dies laborables de 24 h)
HOUR_BUSINESS = r'(?:(?:working|business)\s+)?'
TERM = re.compile(NUM + r'\s*(?:(?P<week>' + UNIT_WEEK + r')|(?P<hour>' + HOUR_BUSINESS + UNIT_HOUR + r'(?:\s+ouvr\w+)?)|(?P<day>' + UNIT_DAY + r'))\b', re.I)
DELIVERY = re.compile(r'liefer|zustell|versand|geliefert|laufzeit|sendung|ankomm|ankunft|deliver|shipping|transit|arriv|livraison|livr[ée]|acheminement|exp[ée]di|'
                      r'entrega|env[ií]o|enviament|lliurament|plazo|consegna|spedizion|recapit|levertijd|levering|bezorg|verzend|prazo|dostaw|doręcz|wysyłk|'
                      r'doručen|dodán|dodan|doprav|leverans|leverera|leveringstid|levere|forsendelse|toimitus|toimitet|tarne|kohale|'
                      r'piegād|pristat|llegar|llegada|recib|arribar|arriver|ricev|receb|chegar|siunt|szállít|kézbesít|livrare|livrar|dostav|isporu|достав|παράδοσ|αποστολ', re.I)
STANDARD = re.compile(r'standard|normal|regular|klassisch|economy|économique|est[aá]ndar|ordinari', re.I)
RETURN = re.compile(r'widerruf|rückgabe|rücksend|retour|return|devoluci|desistim|reso\b|recesso|herroep|zwrot|odstąp|vrácen|odstoup|'
                    r'returrätt|ånger|fortryd|palautu|peruuttam|tagastam|atteik|grąžin|elállás|retur|odustan|odstop|отказ|επιστροφ', re.I)
# C-211-27: «Envío gratis desde 50 € · Cambios en tienda en 14 días» (capçalera de la botiga) és un termini de canvi, no d'entrega
EXCHANGE = re.compile(r'\bc[aà]mbi(?:os?|ar|ala|alo)\b|\bcanvi(?:s|ar)?\b|\btroc[ao]s?\b|\bumtausch\w*|\bexchanges?\b|\b[ée]changes?\b|\bomruil\w*', re.I)
# C-211-38: «debe notificarnos el error antes de 24 horas»: termini perquè el client avisi, no d'entrega
NOTIFY = re.compile(r'\b(?:notific\w*|comunic\w*|avis(?:ar|e|arnos|ad)\w*|reclam\w*|inform(?:ar|e)nos|contact(?:ar|e)\w*|responde\w*|contesta\w*|reservar\w*|pagar|abonar|cancelar\w*|notify|report|inform\s+us)\b[^.;!?]{0,60}$', re.I)
HANDLING = re.compile(r'bearbeitung|versandbereit|verschickt\s+innerhalb|versand\s+innerhalb|dispatch|processing|handling|ships?\s+within|'
                      r'préparation|exp[ée]di\w*\s+sous|traitement|preparaci|se\s+env[ií]a\s+en|spedit\w*\s+entro|elaborazion|'
                      r'leaves?\s+(?:us|our\s+(?:warehouse|workshop|studio|shop))\s+within|sent\s+out\s+within|'
                      r'ready\s+(?:for\s+shipment|to\s+ship)|versandfertig|verwerk|verzonden\s+binnen|realizacj|wysyłk\w*\s+w\s+ciągu|expedic|expedier|afsend|käsittely|käsitell', re.I)
SPAIN = re.compile(r'spanien|spain|españa|espagne|spagna|spanje|espanha|hiszpani|španěls|španiels|espanja|hispaania|spānij|ispanij|'
                   r'spanyolorsz|spania|španjolsk|španij|испания|ισπανί', re.I)
EUROPE = re.compile(r'(?-i:(?:\bEU\b|\bUE\b))|europ|eu-länder|eu-ausland', re.I)
WORLD = re.compile(r'international|internacional|internazional|internationa|weltweit|worldwide|ausland|étranger|estero|buitenland|'
                   r'zagranic|zahrani|utland|udland|ulkomail|välismaa|ārzem|užsien|külföld|străinătate|inozem|tujin|чужбин|εξωτερικ|'
                   r'abroad|mundial|rest\s+of\s+the\s+world', re.I)
APPLICABLE = ('SPAIN', 'EU', 'WORLD')
# C-189-05: «buiten EU», «outside the EU», «außerhalb der EU»: el destí és fora de la UE, no la UE
OUTSIDE = re.compile(r'(?:buiten|outside|au(?:ß|ss)erhalb|hors|fuera|fuori)(?:\s+(?:de|der|the|del|dell[’\']|l[’\']|of|van|die))?\s*$', re.I)
# C-189-05: el termini va seguit del verb d'expedició («binnen 1-2 werkdagen te verzenden», «within 2 days dispatched»)
HANDLING_AFTER = re.compile(r'^\s*[)\]]?\s*(?:\w+\s+){0,2}?(?:te\s+)?(?:verzenden|verzonden|verstuurd|versendet|versandt|verschickt|exp[ée]di\w*|enviad\w*|'
                            r'dispatched|shipped\s+out|spedit\w*)', re.I)
# C-211-18: «24/48h en días laborables», «48 h (hábiles)»: hores laborables dites després de la unitat
HOUR_BUSINESS_AFTER = re.compile(r'\s*[(,]?\s*(?:(?:en|de|dies|días|dias|giorni|jours)\s+){0,3}(?:laborab?les|h[aá]biles|feiners|[uú]teis|lavorativ\w+|ouvr\w+)', re.I)
# C-211-23: «14 días para devoluciones»: el termini és el de la devolució encara que la paraula vingui després
RETURN_AFTER = re.compile(r'\s*(?:naturales\s+|laborab?les\s+|h[áa]biles\s+)?(?:para|de|por|per|for|to|zur|zum|pour|voor)\s+(?:\w+\s+){0,2}?(?:devol|cambi|return|desist|retour|r[üu]ck|reso\b|canvi|exchange|refund)', re.I)
# C-211-23: l'Hospitalet és a la península. Una botiga espanyola que separa zones («48/72h a la península … resto de España 2-10 días»)
# es jutja pel termini peninsular; el de les illes, Ceuta, Melilla o «resto de España» no hi arriba
PENINSULA = re.compile(r'pen[ií]nsula(?:r(?:es)?)?\b|\bpeninsula\b', re.I)
OTHER_ZONE = re.compile(r'rest[oa]\s+(?:de\s+)?(?:la\s+)?(?:Espa[ñn]a|Espanya|Europa|UE|pa[íi]ses|mundo)|Baleares|Balears|Canarias|Canàries|Ceuta|Melilla|\bislas?\b|\billes\b|'
                        r'Uni[óo]n\s+Europea|Europa|internacional\w*|extranjero|Portugal|Francia|Italia|Alemania|B[ée]lgica', re.I)
ZONE_AFTER = re.compile(r'\s*(?:laborab?les|h[áa]biles)?\s*(?:a|en|para|al|en\s+la|a\s+la|para\s+la)\s+(?:toda\s+)?(?:la\s+)?(?:Espa[ñn]a\s+)?$', re.I)


def in_peninsula(before: str, after: str) -> bool:
    """Args: la frase abans del termini i el text de després. Returns: si el termini és el de la península: la zona escrita just després
    («1-2 días laborables a Península y Baleares») o, si no n'hi ha cap, l'última zona escrita abans dins la frase."""
    tail = re.split(r'[.;!?]', after[:60])[0]
    p, o = PENINSULA.search(tail), OTHER_ZONE.search(tail)
    if p and ZONE_AFTER.match(tail[:p.start()]):
        return True
    if o and ZONE_AFTER.match(tail[:o.start()]):
        return False
    pen, other = [m.start() for m in PENINSULA.finditer(before)], [m.start() for m in OTHER_ZONE.finditer(before)]
    return bool(pen) and (not other or max(pen) > max(other) or re.match(r'\s*[^,;]{0,12}(?:y|e|i)\s+$', before[max(pen) + 9:max(other)]) is not None)


# C-211-22: «En 24-48 horas en península» diu el lliurament amb el destí just després del termini
IN_PENINSULA = re.compile(r'\s*(?:laborab?les\s*)?(?:en|a|para)\s+(?:toda\s+)?(?:la\s+)?pen[ií]nsula', re.I)
# C-211-22: «24 a 48 horas en toda España (no fines de semana ni festivos)»: les hores són laborables i es compten amb el cap de setmana
NO_WEEKEND = re.compile(r'(?:\bno|\bsin|except\w*|salvo|excluid\w*|excluyendo|excluding|not\s+including|hors)\s+(?:(?:se\s+incluyen|incluye|los|en|contar|las?|les)\s+){0,3}(?:s[áa]bados|fines?\s+de\s+semana|festivos|caps?\s+de\s+setmana|weekends?|week-ends?)|'
                        r'de\s+lunes\s+a\s+viernes|de\s+dilluns\s+a\s+divendres|monday\s+to\s+friday', re.I)
# C-211-32: «las entregas a domicilio se realizan en días laborables»: tots els terminis de la botiga es compten en dies laborables
WORKING_DAYS_ONLY = re.compile(r'(?:entregas?|env[ií]os?|repartos?|lliuraments?|enviaments?)\b[^.;!?\d]{0,60}?\bse\s+(?:realizan?|efect[uú]an?|hacen?|fan|reparten|entregan)\s+'
                               r'(?:s[oó]lo\s+|[uú]nicamente\s+|solamente\s+|siempre\s+)?en\s+(?:d[ií]as|dies)\s+(?:laborab?les|h[aá]biles|feiners)|'
                               r'(?:no\s+(?:se\s+)?(?:realiza\w*|hace\w*|efect[uú]a\w*|entrega\w*|reparte\w*))\s+(?:entregas?|env[ií]os?|repartos?)?\s*(?:en|los|las)?\s*(?:fines?\s+de\s+semana|festivos|s[aá]bados)', re.I)
DECIMAL = re.compile(r'(?<=\d)[.,](?=\d)')
PRICE = re.compile(r'€|\beur\b|£|\$|\bfree\b|gratis|gratuit', re.I)
# C-197-02: el punt d'una abreviatura («max.», «ca.», «z. B.», «approx.») no tanca la frase del termini
ABBR = re.compile(r'\b(?:max|min|ca|approx|aprox|env|bzw|inkl|zzgl|evtl|ggf|z\.\s?B|u\.\s?a|d\.\s?h|resp|vgl|max\s+ca)\.', re.I)


# C-189-05: expedició el dia laborable següent (un dia laborable de preparació)
HANDLING_NEXT = re.compile(r'(?:dispatch|ship)\w*\s+(?:all\s+)?(?:orders\s+)?(?:on\s+|by\s+)?the\s+next\s+(?:working|business)\s+day|'
                           r'same\s+or\s+next\s+(?:working\s+|business\s+)?day\s+dispatch|volgende\s+werkdag\s+(?:verzonden|verstuurd)|'
                           r'am\s+n[äa]chsten\s+Werktag\s+(?:versendet|verschickt|versandt)', re.I)
DOMESTIC = re.compile(r'\binland|innerhalb\s+(?:deutschlands|österreichs)|\bdomestic|\bnational\b|\bnacional|\bnazionale|binnenland|'
                      r'krajow|tuzem|inrikes|indenland|kotimaa|eesti\s+sees|belföld|vnitrostát|na\s+území', re.I)
# C-192-02: el destí que segueix el termini («3 to 7 working days to the rest of the EU», «2 working days within France»)
AFTER_DEST = re.compile(r'^\s*(?:\(\w+\)\s*)?(?:to|for|within|in|into|across|nach|innerhalb|vers|pour|en|dans|a|al|para|hacia|naar|binnen|'
                        r'per|in\s+tutta|verso|para\s+o|do|till|til|inom)\s+(?:the\s+|die\s+|la\s+|le\s+|l[’\']|el\s+|het\s+|de\s+)?'
                        r'(?P<dest>[^.;,()]{2,40})', re.I)
# C-192-02: un altre país (no Espanya) just després del termini; una paraula qualsevol («nach Vertragsschluss») no és un destí
OTHER_COUNTRY = re.compile(r'(?:France|Frankreich|Francia|Frankrijk|Germany|Deutschland|Alemania|Allemagne|Germania|Duitsland|Italy|Italien|Italia|'
                           r'Italie|Itali[eë]|Portugal|Portogallo|Belgium|Belgien|B[ée]lgica|Belgique|Belgio|Belgi[eë]|Netherlands|Niederlande|'
                           r'Pa[íi]ses\s+Bajos|Pays-Bas|Paesi\s+Bassi|Nederland|Austria|[ÖO]sterreich|Autriche|Oostenrijk|Luxemb\w+|Ireland|'
                           r'Irland|Irlanda|Irlande|Ierland|Denmark|D[äa]nemark|Dinamarca|Danimarca|Denemarken|Danmark|Sweden|Schweden|Suecia|Su[èe]de|'
                           r'Svezia|Zweden|Sverige|Finland|Finnland|Finlandia|Finlande|Poland|Polen|Polonia|Pologne|Polska|Greece|Griechenland|Grecia|'
                           r'Gr[èe]ce|Griekenland|Switzerland|Schweiz|Suiza|Suisse|Svizzera|Zwitserland|United\s+Kingdom|UK|Gro(?:ß|ss)britannien|'
                           r'Reino\s+Unido|Royaume-Uni|Regno\s+Unito|Verenigd\s+Koninkrijk|United\s+States|USA|Czech\w*|Tschechien|Hungary|Ungarn|'
                           r'Romania|Rum[äa]nien|Bulgaria|Bulgarien|Croatia|Kroatien|Slovenia|Slowenien|Slovakia|Slowakei|Estonia|Estland|Latvia|'
                           r'Lettland|Lithuania|Litauen|Cyprus|Zypern|Malta|Norway|Norwegen|Noruega|Norv[èe]ge|Norvegia|Noorwegen|Norge|Corsica|Corse|'
                           r'Mainland|Fastland|Festland)\b')
EXPRESS = re.compile(r'express|exprés|expres|ekspres|urgent|\beil|premium|priority|prioritair|prioridad|prioritari|spoedlevering|kurier|'
                     r'pikatoimitus|експрес|εξπρές|επείγ', re.I)


# C-194-04: taules per zones («EUROPE ZONE 1 … 2 à 3 jours» i, més avall, «EUROPE ZONE 1 : Allemagne, …, Espagne, …»)
ZONE = r'(?:zone|zona|zóna|strefa|zón)'
ZONE_DEF = re.compile(ZONE + r'\s*(\d{1,2})\s*[:=]\s*([^.:]{1,600})', re.I)
ZONE_REF = re.compile(ZONE + r'\s*(\d{1,2})\b', re.I)


def spain_zones(text: str) -> set[str]:
    """Args: text de la política. Returns: números de zona la llista de països dels quals inclou Espanya («ZONE 1 : …, Espagne, …»)."""
    return {m.group(1) for m in ZONE_DEF.finditer(text) if SPAIN.search(m.group(2))}


def is_ideal(days: int | None) -> bool:
    """Args: dies naturals del cas pitjor, o None. Returns: si arriba a l'Hospitalet en ≤72 h (ideal de D-211-02)."""
    return days is not None and days <= IDEAL_DAYS


def tighten(check: dict[str, Any]) -> dict[str, Any]:
    """Args: criteri S11 desat amb un límit anterior (6 dies o 96 h). Returns: el mateix criteri amb el límit vigent. Només pot endurir: un PASS amb un
    termini desat superior passa a UNKNOWN (l'expedient antic no desa si hi havia una opció exprés més ràpida) i cal reavaluar la custòdia."""
    days = check.get('term_days_max')
    if check.get('status') != 'PASS' or (days is not None and days <= LIMIT_DAYS):
        return check
    why = f'termini desat de {days} dies naturals, més de {LIMIT_TEXT}' if days is not None else 'PASS desat sense termini mesurat'
    return {**check, 'status': 'UNKNOWN', 'missing_field': 'S11.termini_entrega_espanya', 'reason': f"{RULE}: {why}; {check.get('reason') or ''}"}


def rejudge(check: dict[str, Any]) -> dict[str, Any]:
    """Args: criteri S11 desat amb qualsevol límit anterior (6 dies, D-111-01; 96 h, D-211-02). Returns: el mateix criteri amb el límit vigent.
    `term_days_max` és el pitjor termini a Espanya que la botiga (o el seu transportista) declara: si l'única causa del rebuig era el límit
    d'aleshores i aquell termini cap en el vigent, és PASS amb la mateixa evidència. Tota la resta passa per `tighten`."""
    d = check.get('carrier_deduction') or {}
    days = check.get('term_days_max') if check.get('status') == 'FAIL' else d.get('term_days_max') if check.get('status') == 'UNKNOWN' else None
    why = str((check if check.get('status') == 'FAIL' else d).get('reason') or '')
    if days is None or days > LIMIT_DAYS or not OLD_LIMIT.search(why):
        return tighten(check)
    out = {**check, 'status': 'PASS', 'term_days_max': days, 'reason': f"{RULE}: {days} dies naturals com a màxim, dins de {LIMIT_TEXT}; criteri desat: {check.get('reason') or ''}"}
    out.pop('missing_field', None)
    if d:
        out['evidence_sha256'] = d.get('evidence_sha256')
    return out


def calendar_days(n: int, business: bool) -> int:
    """Args: dies i si són laborables. Returns: màxim de dies naturals que poden ocupar (cas pitjor, §4.1)."""
    return n + 2 * math.ceil(n / 5) if business else n


def _exchange_window(near: str) -> bool:
    """C-211-27. Args: text just abans del termini. Returns: si l'última paraula que el governa és un canvi i no una entrega o una preparació."""
    last = max((x.start() for x in EXCHANGE.finditer(near)), default=-1)
    return last >= 0 and last > max((x.start() for p in (DELIVERY, HANDLING) for x in p.finditer(near)), default=-1)


# C-215-38: «Envío 24/48h»: la paraula d'entrega just davant d'un termini en hores; una paraula de devolució més enrere és d'un altre enllaç o títol.
HOUR_HEADING = re.compile(r'\b(?:env[ií]os?|entregas?|enviaments?|lliuraments?|shipping|delivery|livraison|spedizion[ei]|consegna|versand|lieferung|verzending|levering|wysy[łl]ka|dostawa)\s*(?:en|in|:)?\s*$', re.I)


def extract_terms(text: str, home: re.Pattern[str] | None = None, working_only: bool = False) -> list[dict[str, Any]]:
    """Args: text de la política d'enviament i, opcionalment, patró del país de la botiga. Returns: terminis declarats amb el màxim en
    dies naturals, el destí (APPLICABLE, DOMESTIC o GENERIC), si és exprés o temps de preparació, i l'extracte. `working_only`: una altra
    pàgina de la botiga ja diu que només entrega en dies laborables (C-211-32)."""
    out = []
    zones = spain_zones(text)
    working_only = working_only or bool(WORKING_DAYS_ONLY.search(text))
    for m in TERM.finditer(text):
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if hi < lo or hi == 0 or hi > (240 if m.group('hour') else 90):  # C-211-16: «96 hours», «120 horas»
            continue
        if m.group('hour') and re.fullmatch(r'hrs?|h', m.group('hour').strip(), re.I) and (hi % 24 or lo % 24):
            continue  # C-211-18: «10-14 h» és un horari d'obertura, no un termini
        # la frase on és el termini: el destí, la paraula d'entrega i qualsevol esment de devolució s'han de trobar dins seu
        window = text[max(0, m.start() - 150):m.start()]
        masked = ABBR.sub(lambda a: a.group(0).replace('.', ' '), window)
        cut = max(masked.rfind(c) for c in '.;!?')
        before = window[cut + 1:] if cut >= 0 else window
        # C-198-02: la resposta d'una pregunta freqüent («Wie lange dauert es, bis meine Sendung ankommt? … 5-7 Tage»): la paraula
        # d'entrega pot ser a la pregunta (l'última frase acabada en «?» dins la finestra, sense cap altre «?» fins al termini)
        qpos = masked.rfind('?')
        if qpos >= 0 and not DELIVERY.search(before):
            qcut = max(masked[:qpos].rfind(c) for c in '.;!?')
            question = window[qcut + 1:qpos]
            if DELIVERY.search(question):
                before = question + ' ' + window[qpos + 1:]
        # C-211-41: fila d'una llista de tarifes («Spain: €9.99; free from €80. 6–10 business days»): el termini obre frase i el destí és abans
        row = ''
        if not before.strip():
            row = re.split(r'\b(?:days?|d[ií]as?|dias|jours|giorni|tage|hours?|horas?|hores)\b', DECIMAL.sub(' ', window), flags=re.I)[-1]
            row = row if PRICE.search(row) and any(p.search(row) for p in (SPAIN, EUROPE, WORLD)) else ''
            before = row or before
        near = before[-60:]
        # C-197-02: «(innerhalb von max. 48 Stunden) verschickt»: el verb d'expedició després del termini també el fa termini de preparació
        after_handling = bool(HANDLING_AFTER.search(text[m.end():m.end() + 40]))
        in_spain = bool(IN_PENINSULA.match(text, m.end()))
        if not (row or in_spain or DELIVERY.search(before) or HANDLING.search(near) or EXPRESS.search(near) or STANDARD.search(near) or after_handling):
            continue
        heading = bool(m.group('hour') and HOUR_HEADING.search(before))  # C-215-38
        if (not heading and RETURN.search(before + text[m.start():m.end() + 12])) or _exchange_window(near) or NOTIFY.search(near) or RETURN_AFTER.match(text, m.end()):
            continue
        unit = m.group('week') or m.group('hour') or m.group('day')
        business = bool(m.group('day') or m.group('hour')) and bool(working_only or BUSINESS.search(unit) or (m.group('hour') and (HOUR_BUSINESS_AFTER.match(text, m.end()) or NO_WEEKEND.search(text[m.end():m.end() + 90]))))
        n_days = math.ceil(hi / 24) if m.group('hour') else hi
        days = hi * 7 if m.group('week') else calendar_days(n_days, business) if m.group('hour') and business else n_days if m.group('hour') else calendar_days(hi, business)
        hd, dl = [x.start() for x in HANDLING.finditer(near)], [x.start() for x in DELIVERY.finditer(near)]
        is_handling = (bool(hd) and max(hd) >= max(dl, default=-1)) or after_handling
        marks = []
        for kind, pat in (('SPAIN', SPAIN), ('EU', EUROPE), ('WORLD', WORLD), ('DOMESTIC', DOMESTIC)) + ((('DOMESTIC', home),) if home else ()):
            for h in pat.finditer(before):
                outside = kind in ('EU', 'WORLD') and OUTSIDE.search(before[:h.start()][-30:])
                marks.append((h.end(), 'NON_EU' if outside else kind))
        dest = max(marks)[1] if marks else 'GENERIC'
        a = AFTER_DEST.match(re.split(r'\s+(?:and|und|et|y|e|en|og|och|ja|i)\s+', text[m.end():m.end() + 60])[0])
        if a:
            post = a.group('dest')
            kinds = [k for k, pat in (('SPAIN', SPAIN), ('EU', EUROPE), ('WORLD', WORLD), ('DOMESTIC', DOMESTIC)) + ((('DOMESTIC', home),) if home else ())
                     if pat.search(post)]
            if kinds:
                dest = 'NON_EU' if kinds[0] in ('EU', 'WORLD') and OUTSIDE.search(text[m.end():m.end() + a.start('dest')]) else kinds[0]
            elif OTHER_COUNTRY.match(post.strip()):
                dest = 'OTHER_COUNTRY'
        # C-192-02: «para España y Europa», «Spain and the EU»: Espanya coordinada amb la UE és un termini per a Espanya
        sp = [h for h in SPAIN.finditer(before)]
        if dest in ('EU', 'WORLD') and sp and re.fullmatch(r'\s*(?:y|and|und|et|e|en|og|och|i|&|,|/)\s*(?:the\s+|die\s+|la\s+|l[’\']|el\s+)?\w*\s*',
                                                           before[sp[-1].end():max(marks)[0]] if marks else ''):
            dest = 'SPAIN'
        # C-194-04: si el termini és d'una fila de zona («ZONE 1 FEDEX … 2 à 3 jours»), el destí el diu la definició de la zona
        zref = list(ZONE_REF.finditer(before[-60:]))
        if zref and zones:
            dest = 'SPAIN' if zref[-1].group(1) in zones else 'OTHER_COUNTRY'
        out.append({'days_max': days, 'declared': m.group(0), 'business': business, 'n_hi': hi if m.group('day') else n_days if m.group('hour') and business else None,
                    'destination': dest, 'express': bool(EXPRESS.search(re.split(r'[,(]', before)[-1])),
                    'handling': is_handling, 'peninsula': in_peninsula(before, text[m.end():]),
                    'excerpt': text[max(0, m.start() - 80):m.end() + 20].strip()})
    return out


def evaluate(text: str, home: re.Pattern[str] | None = None, domestic_is_spain: bool = False, working_only: bool = False) -> dict[str, Any]:
    """Args: text de la política d'enviament (Espanya ja confirmada com a destí), patró del país de la botiga i si la botiga és
    espanyola (C-189-05: per a una botiga establerta a Espanya, el termini domèstic o genèric és el termini a Espanya). Returns:
    veredicte S11 del termini (PASS, FAIL o UNKNOWN), motiu, dies naturals màxims, si cal exprés (cost a P07) i terminis trobats."""
    terms = extract_terms(text, home, working_only)
    if domestic_is_spain:
        terms = [{**t, 'destination': 'SPAIN'} if t['destination'] in ('DOMESTIC', 'GENERIC') or t['peninsula'] else t for t in terms]
        if any(t['peninsula'] and not t['handling'] and not t['express'] for t in terms):  # C-211-23
            terms = [t if t['peninsula'] or t['handling'] or t['express'] or t['destination'] != 'SPAIN' else {**t, 'destination': 'OTHER_ZONE'} for t in terms]
    hand = [t for t in terms if t['handling'] and t['destination'] not in ('DOMESTIC', 'NON_EU', 'OTHER_COUNTRY')]
    nxt = HANDLING_NEXT.search(text)
    if nxt:
        hand.append({'days_max': calendar_days(1, True), 'business': True, 'n_hi': 1, 'declared': nxt.group(0)})
    h = max(hand, key=lambda t: t['days_max'], default=None)
    handling = h['days_max'] if h else 0

    def total(t: dict[str, Any]) -> int:
        """C-189-05: preparació i trànsit en dies laborables es converteixen junts (cas pitjor sense comptar dues vegades el cap de setmana)."""
        if h and h['business'] and t['business'] and h.get('n_hi') and t.get('n_hi'):
            return calendar_days(h['n_hi'] + t['n_hi'], True)
        return t['days_max'] + handling
    # el destí més específic per a Espanya que la botiga declara: Espanya, si no la UE/Europa, si no l'estranger/món
    level = next((lv for lv in APPLICABLE if any(t['destination'] == lv and not t['handling'] for t in terms)), None)
    transit = [t for t in terms if not t['handling'] and t['destination'] == level]
    standard = [total(t) for t in transit if not t['express']]
    express = [total(t) for t in transit if t['express']]
    base = {'terms': terms, 'limit_days': LIMIT_DAYS, 'handling_days': handling, 'destination_level': level}
    if standard and max(standard) <= LIMIT_DAYS:
        return {**base, 'status': 'PASS', 'days_max': max(standard), 'express_required': False,
                'reason': f'{RULE}: termini a Espanya ≤{LIMIT_TEXT} (cas pitjor, en dies naturals: {max(standard)})'}
    if express and min(express) <= LIMIT_DAYS:
        return {**base, 'status': 'PASS', 'days_max': min(express), 'express_required': True,
                'reason': f'{RULE}: només amb enviament exprés ≤{LIMIT_TEXT} (cas pitjor, en dies naturals: {min(express)}); el cost entra a P07'}
    if standard or express:
        worst = max(standard or express)
        return {**base, 'status': 'FAIL', 'days_max': worst, 'express_required': False,
                'reason': f'{RULE}: termini a Espanya de fins a {worst} dies naturals, més de {LIMIT_TEXT}'}
    found = sorted({t['destination'] for t in terms})
    return {**base, 'status': 'UNKNOWN', 'days_max': None, 'express_required': False, 'missing_field': 'S11.termini_entrega_espanya',
            'reason': 'termini d’entrega a Espanya no declarat' + (f' (només terminis {", ".join(found)})' if found else '')}
