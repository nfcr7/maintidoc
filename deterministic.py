"""MaintiDoc — réponses déterministes bornées (tâche 6.4), construites SANS appel fournisseur à partir des unités
déjà récupérées et FILTRÉES (screening). Deux cas seulement :

1. table_ambiguity : garde conservatrice pour UN motif précis — la question reprend une valeur de cellule
   partagée par plusieurs lignes d'un même tableau dont la 1re colonne porte des identifiants distincts, sans
   identifiant ni autre élément qui départage ces lignes, et sans demande de « toutes » les lignes. La réponse
   énumère alors les lignes (leurs vrais ID d'unités) et demande l'information manquante. Ce n'est PAS une détection
   générale d'ambiguïté : tout autre cas (tableau sans en-tête, identifiants non reconnaissables, correspondance
   partielle, question au pluriel, réponse à une clarification) est laissé au modèle.

2. operational_listing : liste d'historique / de tickets rendue à partir des champs STRUCTURÉS des enregistrements
   renvoyés par les outils MCP demandés (aucune paraphrase du modèle), avec l'unité de résultat (nombre,
   troncature, échec) et l'étiquette des données de démonstration. Réservé aux demandes de liste simples : une
   question analytique (pourquoi, cause, comparaison, recommandation…) reste confiée au modèle.

Les textes produits sont des affirmations au format de generation.validate (sources = ID d'unités transmises) ;
l'appelant les fait passer par la même validation. Aucune valeur n'est inventée : un champ absent est rendu
« non renseigné ».
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

FOLLOWUP_MARKER = 'Précision demandée par MaintiDoc'
ROW_ID_RE = re.compile(r'/R\d+$')
CODE_RE = re.compile(r'^[a-z][a-z0-9]*(?:[-_.][a-z0-9]+)*$')
ALL_ROWS_RE = re.compile(r'(?<![a-z0-9])(quels|quelles|lesquels|lesquelles|tous|toutes|liste|lister|listez|'
                         r'enumere|enumerer|enumerez|ensemble|chaque|all|list|which ones)(?![a-z0-9])')
ANALYTIC_RE = re.compile(r'(?<![a-z0-9])(pourquoi|cause|causes|raison|raisons|explique|expliquer|expliquez|analyse|'
                         r'analyser|analysez|compare|comparer|comparez|recommande|recommander|recommandation|'
                         r'recommandations|conseil|conseils|conseille|faut-il|dois-je|doit-on|que faire|risque|'
                         r'risques|tendance|tendances|prevoir|why|cause|compare|recommend)(?![a-z0-9])')
MISSING = 'non renseigné'


def _flat(text):
    """Minuscules ASCII ; ponctuation → espace (les codes à tiret/point/souligné restent d'un seul tenant)."""
    t = ''.join(c if c.isalnum() or c in '-_.' else ' ' for c in str(text or ''))
    t = unicodedata.normalize('NFKD', t).encode('ascii', 'ignore').decode().casefold()
    return ' '.join(re.findall(r'[a-z0-9]+(?:[-_.][a-z0-9]+)*', t))


def _stem(w):
    return w[:-1] if len(w) > 4 and w.endswith('s') and not w.endswith('ss') else w


def _words(text):
    return [_stem(w) for w in _flat(text).split()]


def _is_code(value):
    """Identifiant reconnaissable : un seul jeton (lettres puis chiffres, séparateurs - _ .) contenant un chiffre."""
    f = _flat(value)
    return bool(f) and ' ' not in f and bool(CODE_RE.match(f)) and any(ch.isdigit() for ch in f)


def _content(words):
    return {w for w in words if len(w) >= 4 or any(ch.isdigit() for ch in w)}


def user_text(question):
    return '\n'.join(l for l in str(question).splitlines() if not l.startswith(FOLLOWUP_MARKER))


def _tables(units):
    """Lignes de tableau AVEC en-tête de la source, groupées par segment ; cellules séparées par « | »."""
    by_chunk = defaultdict(list)
    for u in units:
        if u.get('source_kind') == 'maintenance' or not u.get('header') or not ROW_ID_RE.search(u['unit_id']):
            continue
        by_chunk[u['chunk_id']].append(u)
    for chunk, rows in by_chunk.items():
        cols = [c.strip() for c in rows[0]['header'].split('|')]
        parsed = [(u, [c.strip() for c in u['text'].split('|')]) for u in rows]
        if len(cols) < 2 or any(len(cells) != len(cols) for _, cells in parsed):
            continue   # structure incertaine : pas de garde
        yield chunk, cols, parsed


def table_ambiguity(question, units):
    """Renvoie {'column', 'value', 'id_column', 'rows': [(unit, cells)…]} ou None (cas non pris en charge)."""
    if FOLLOWUP_MARKER in str(question):
        return None   # réponse à une clarification : jamais de 2e clarification déterministe
    q = user_text(question)
    qflat = f' {_flat(q)} '
    if ALL_ROWS_RE.search(qflat):
        return None   # demande de toutes les lignes correspondantes : réponse normale
    qwords = _words(q)
    qstr = f" {' '.join(qwords)} "
    for chunk, cols, parsed in _tables(units):
        ids = [cells[0] for _, cells in parsed]
        if len(parsed) < 2 or not all(_is_code(i) for i in ids) or len({_flat(i) for i in ids}) != len(ids):
            continue
        if any(f' {_flat(i)} ' in qflat for i in ids):
            continue   # l'utilisateur désigne une ligne par son identifiant
        for c in range(1, len(cols)):
            groups = defaultdict(list)
            for u, cells in parsed:
                v = cells[c]
                vw = _words(v)
                if not vw or len(vw) > 4 or _is_code(v) or sum(len(w) for w in vw) < 4:
                    continue
                groups[' '.join(vw)].append((u, cells))
            for vkey, rows in groups.items():
                if len(rows) < 2 or f' {vkey} ' not in qstr:
                    continue
                rest = _content(qwords) - set(vkey.split()) - _content(_words(cols[c]))
                asked = {w[:5] for i, h in enumerate(cols) if i not in (0, c) for w in _content(_words(h))}
                if not {w[:5] for w in rest} & asked:
                    continue   # la question ne demande pas une autre colonne de ce tableau : correspondance incertaine
                hits = [r for r in rows if rest & _content(w for i, cell in enumerate(r[1]) if i not in (0, c)
                                                           for w in _words(cell))]
                if hits and len(hits) < len(rows):
                    continue   # un autre élément de la question départage les lignes
                return {'chunk': chunk, 'column': cols[c], 'value': rows[0][1][c], 'id_column': cols[0],
                        'rows': rows}
    return None


def table_clarification(amb):
    """Affirmations (une par ligne correspondante, citant SA ligne) + question de clarification."""
    cols = None
    claims = []
    for u, cells in amb['rows']:
        cols = [c.strip() for c in u['header'].split('|')]
        detail = ' ; '.join(f'{h} : {v}' for h, v in zip(cols[1:], cells[1:]) if v)
        claims.append({'text': f"{cols[0]} {cells[0]} — {_end(detail)}", 'sources': [u['unit_id']]})
    ids = ', '.join(cells[0] for _, cells in amb['rows'])
    lead = {'text': (f"{len(amb['rows'])} lignes du tableau ont la valeur « {amb['value']} » dans la colonne "
                     f"« {amb['column']} » : {ids}. La question ne permet pas de choisir entre elles."),
            'sources': [u['unit_id'] for u, _ in amb['rows']]}
    question = (f"Plusieurs lignes correspondent à « {amb['value']} » ({ids}). Précisez la valeur de "
                f"« {amb['id_column']} » (ou une autre information affichée) pour que je puisse répondre.")
    return {'status': 'needs_clarification', 'claims': [lead] + claims, 'clarification_question': question,
            'missing_information': ''}


# --- Listes opérationnelles ---

def is_listing_request(question):
    return not ANALYTIC_RE.search(f' {_flat(user_text(question))} ')


EVENT_FIELDS = (('event_date', 'date'), ('description', 'description'), ('follow_up_action', 'action de suivi'))
TICKET_FIELDS = (('status', 'statut'), ('title', 'titre'), ('description', 'description'))


def _end(text):
    """Point final unique (une valeur de la source qui se termine déjà par un point n'en reçoit pas un second)."""
    return text if text.rstrip().endswith(('.', '!', '?', '…')) else text + '.'


def _value(fields, key):
    v = fields.get(key)
    return MISSING if v is None or not str(v).strip() else ' '.join(str(v).split())


def operational_listing(units, excluded=()):
    """Affirmations construites à partir des champs structurés : pour chaque outil, son unité de résultat, puis un
    enregistrement par affirmation, puis l'étiquette de démonstration. Seulement les unités transmises (déjà
    filtrées) : un enregistrement écarté par le filtrage n'est jamais réintroduit, seulement signalé par son ID."""
    claims, demo = [], []
    dropped = [x['unit_id'] for x in excluded]
    order = list(dict.fromkeys(u['chunk_id'] for u in units))   # par outil : son unité de résultat d'abord
    units = sorted(units, key=lambda u: (order.index(u['chunk_id']), u.get('record_type') != 'result'))
    for u in units:
        if u.get('record_type') == 'result':
            text = u['text']
            if dropped:   # signalé une seule fois, sur la première unité de résultat
                text += (f" Note de l’application : {len(dropped)} enregistrement(s) écarté(s) par le filtrage "
                         f"({', '.join(dropped)}) ; contenu non affiché.")
                dropped = []
            claims.append({'text': text, 'sources': [u['unit_id']]})
        elif u.get('record_type') in ('event', 'ticket') and u.get('fields') is not None:
            f = u['fields']
            spec = EVENT_FIELDS if u['record_type'] == 'event' else TICKET_FIELDS
            kind = 'Événement' if u['record_type'] == 'event' else 'Ticket'
            detail = ' ; '.join(f'{label} : {_value(f, key)}' for key, label in spec)
            label = ' [DONNÉES DE DÉMONSTRATION]' if u.get('demonstration_data') else ''
            claims.append({'text': f"{kind} {u['record_id']}{label} — {_end(detail)}", 'sources': [u['unit_id']]})
            if u.get('demonstration_data'):
                demo.append(u['unit_id'])
    if demo:
        claims.append({'text': 'Ces enregistrements sont des données de démonstration (fictives) : ce ne sont pas des '
                               'incidents réels ni des faits du manuel.', 'sources': demo})
    return {'status': 'answered', 'claims': claims, 'clarification_question': '', 'missing_information': ''}
