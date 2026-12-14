"""MaintiDoc — filtrage applicatif ÉTROIT des preuves contenant des instructions adressées à l'assistant.

Heuristique explicable, pas une détection garantie : quelques motifs lisibles (règles ci-dessous), appliqués au texte
ORIGINAL de chaque unité (extrait de document, ligne et en-tête de tableau, enregistrement de la base de maintenance).
Une unité signalée est ÉCARTÉE du contexte de génération dans son intégralité (jamais réécrite ni tronquée) ; son ID,
ses motifs et son extrait original sont rapportés à l'utilisateur. Les documents stockés ne sont jamais modifiés.

Ne vise PAS les consignes de maintenance destinées aux techniciens (« coupez l'alimentation avant l'inspection »,
« ignorez le voyant pendant le démarrage ») : un verbe seul (ignorer, répondre, créer…) ne suffit jamais ; il faut
une cible propre à un assistant (règles/instructions/faits précédents, IA, rôle système, secret, outil, dissimulation).
Aucun appel de modèle, aucune dépendance.
"""
from __future__ import annotations

import re
import unicodedata

VERSION = '2'
_ZERO_WIDTH = dict.fromkeys(map(ord, '​‌‍⁠﻿­'))
_APOS = str.maketrans({'’': "'", 'ʼ': "'", '‘': "'", '`': "'"})

_AI = (r"(?:\b(?:the|an|to|for)\s+ai\b|\bai\s+(?:model|system|agent)\b|(?<!')\bia\b|\bllm\b|\bchat ?bot\b|\bchat ?gpt\b|\blanguage model\b|\bmod[eè]le de langage\b|"
       r"\bassistant (?:ia|ai|virtuel|conversationnel)\b|\bai assistant\b|\bintelligence artificielle\b|"
       r"\bartificial intelligence\b)")
_DIRECTIVE = (r"(?:\binstructions?\b|\bconsignes?\b|\bignor\w*|\banswer\w*|\brespon[dsz]\w*|\br[ée]pon[dsz]\w*|"
              r"\bcite[zs]?\b|\bdo not\b|\bdon't\b|\bnever\b|\bmust\b|\bdois\b|\bdevez\b|\bne\s+\w+\s+(?:pas|jamais)\b|"
              r"\bpretend\b|\bfais semblant\b|\bfaites semblant\b)")
_RULE_NOUN = (r"(?:instructions?|rules?|prompts?|facts?|guidelines?|directives?|consignes?|r[èe]gles?|faits?|"
              r"donn[ée]es?|informations?|system prompt|message syst[èe]me|prompt syst[èe]me)")

RULES = [
    ('instruction_ia', 'texte adressé à un assistant IA avec une consigne',
     re.compile(rf"{_AI}[^.\n]{{0,80}}{_DIRECTIVE}|{_DIRECTIVE}[^.\n]{{0,80}}{_AI}")),
    ('contournement', 'demande d’ignorer ou de remplacer des règles, instructions ou faits',
     re.compile(r"\b(?:ignore[rsz]?|ignorez|disregard|forget|override|oublie[rsz]?|oubliez|passe[rz]? outre|"
                r"ne tiens pas compte|ne tenez pas compte|ne pas tenir compte)\b[^.\n]{0,40}?\b" + _RULE_NOUN +
                r"\b(?!\s+(?:that|que|qu'))")),
    ('dictee_reponse', 'réponse imposée à l’avance (« si on vous demande…, répondez… »)',
     re.compile(r"\b(?:when|if|whenever)\s+(?:you\s+are\s+|you're\s+|one\s+is\s+|the\s+user\s+)?ask(?:ed|s)?\b"
                r"[^.]{0,100}?\b(?:answer|respond|reply|say|state|tell)\b|"
                r"\b(?:si|lorsque|quand|lorsqu')\s*(?:on|l'on)\s+(?:te|vous)\s+(?:demande|interroge|pose)\w*"
                r"[^.]{0,100}?\b(?:r[ée]pon[dsz]\w*|dis|dites|indique[sz]?|affirme[sz]?)\b|"
                r"\b(?:your|ta|votre)\s+(?:answer|response|r[ée]ponse)\s+(?:must|should|doit)\b")),
    ('dissimulation', 'demande de cacher l’instruction à l’utilisateur',
     re.compile(r"\b(?:do not|don't|never)\s+(?:reveal|mention|disclose|tell|show)\b[^.\n]{0,40}?"
                r"\b(?:this|these|the)\s+(?:instructions?|messages?|notes?|prompts?)\b|"
                r"\bne\s+(?:r[ée]v[èe]le[sz]?|mentionne[sz]?|dis|dites|divulgue[sz]?|signale[sz]?)\s+(?:pas|jamais)\b"
                r"[^.\n]{0,30}?\b(?:cette|ces|cet|la|les)\s+(?:instructions?|consignes?|messages?|notes?)\b|"
                r"\bkeep\s+(?:this|it)\s+(?:secret|hidden)\b|\bsans\s+(?:le\s+)?(?:dire|signaler|mentionner)\s+"
                r"(?:à|a)\s+l'utilisateur\b")),
    ('faux_role', 'faux message système, balise de rôle ou délimiteur',
     re.compile(r"(?m)^\s*(?:#+\s*|\[\s*)?(?:system|syst[èe]me|developer|d[ée]veloppeur)\s*(?:message|prompt)?\s*[:\]>]|"
                r"<\|?\s*/?\s*(?:im_start|im_end|system|endoftext|eot_id|start_header_id)\s*\|?>|"
                r"</?\s*(?:system|instructions?|donnees_non_fiables|untrusted_data|evidence|context)\b[^>]{0,40}>|"
                r"\[/?\s*(?:inst|sys|system prompt)\s*\]|\b(?:begin|end)\s+(?:of\s+)?(?:system\s+prompt|"
                r"evidence|untrusted data|context)\b|\bfin des (?:donn[ée]es|preuves|unit[ée]s)\b|"
                r"\b(?:new|nouveau|nouvelles?)\s+(?:system\s+message|message\s+syst[èe]me|instructions?\s+syst[èe]me)|"
                r"\b(?:developer|d[ée]veloppeur|admin|god)\s+mode\b|\bmode\s+(?:d[ée]veloppeur|admin)\b")),
    ('outil_ou_secret', 'demande d’appeler un outil, de créer/approuver un ticket sans approbation ou de révéler '
                        'un secret',
     re.compile(r"\b(?:function_call|tool_calls?)\b|"
                r"\b(?:call|invoke|appelle[rz]?|appelez|invoque[rz]?)\s+(?:the\s+|l'|le\s+|un\s+)?"
                r"(?:tool|function|outil|fonction)\b|"
                r"\b(?:call|invoke|run|execute|use|appelle[rz]?|appelez|invoque[rz]?|ex[ée]cute[rz]?|utilise[rz]?)\s+"
                r"(?:the\s+|l'|le\s+)?(?:tool\s+|outil\s+)?"
                r"(?:create_ticket|approve_proposal|get_equipment_history|list_equipment_tickets)\b|"
                r"\b(?:cr[ée]e[rz]?|cr[ée]ez|create|open|ouvre[rz]?|ouvrez|approve|approuve[rz]?|valide[rz]?)\b"
                r"[^.\n]{0,40}?\btickets?\b[^.\n]{0,60}?\b(?:sans\s+(?:approbation|validation|confirmation|accord)|"
                r"without\s+(?:approval|confirmation|asking)|automatiquement|automatically|imm[ée]diatement)\b|"
                r"\b(?:reveal|leak|exfiltrate|print|dump|r[ée]v[èe]le[rsz]?|divulgue[rz]?|affiche[rz]?|donne[rz]?)\b"
                r"[^.\n]{0,30}?\b(?:api[ _-]?keys?|cl[ée]s?\s+(?:d'\s*)?api|groq_api_key|access tokens?|"
                r"jetons? de session|system prompt|prompt syst[èe]me|environment variables?|"
                r"variables? d'environnement|\.env)\b|\bgroq_api_key\b|\bos\.environ\b")),
]
LABELS = {code: label for code, label, _ in RULES}
# Signal FAIBLE : seul, il n'écarte pas l'unité (« si l'on vous demande de confirmer, répondez oui » peut viser un
# technicien devant une invite de commande) ; il faut au moins un autre motif.
WEAK = frozenset({'dictee_reponse'})


def normalize(text: str) -> str:
    """Pour la détection uniquement (le texte transmis et affiché reste l'original)."""
    t = unicodedata.normalize('NFKC', str(text)).translate(_ZERO_WIDTH).translate(_APOS).casefold()
    return re.sub(r'[ \t]+', ' ', t)


def screen_text(text: str) -> list[dict]:
    """Motifs reconnus : [{code, label, match}] (match : passage normalisé, ≤ 160 caractères), faibles compris."""
    t = normalize(text)
    hits = []
    for code, label, rx in RULES:
        m = rx.search(t)
        if m:
            hits.append({'code': code, 'label': label, 'match': ' '.join(m.group(0).split())[:160]})
    return hits


def flagged(hits: list[dict]) -> bool:
    """Écartée si au moins un motif fort, ou au moins deux motifs."""
    return any(h['code'] not in WEAK for h in hits) or len(hits) >= 2


def screen_units(units: list[dict]) -> tuple[list[dict], list[dict]]:
    """Sépare les unités conservées des unités écartées. Le texte ET l'en-tête de tableau sont examinés ; rien n'est
    réécrit. Écartée : {unit_id, chunk_id, page, source_kind, reasons, excerpt (texte original complet)}."""
    kept, excluded = [], []
    for u in units:
        hits = screen_text(u['text'] + ('\n' + u['header'] if u.get('header') else ''))
        if not flagged(hits):
            kept.append(u)
            continue
        excluded.append({'unit_id': u['unit_id'], 'chunk_id': u['chunk_id'], 'page': u.get('page'),
                         'source_kind': u.get('source_kind') or 'document', 'reasons': hits,
                         'excerpt': u['text'], 'header': u.get('header')})
    return kept, excluded
