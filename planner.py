"""MaintiDoc — planification structurée bornée (tâches 3.2, 4.2) : UN appel fournisseur, sortie validée.

Tâche 4.2 : le même appel peut choisir la consultation de la base de maintenance (outils MCP en lecture seule
get_equipment_history, list_equipment_tickets ; au plus les deux, chacun une fois). L'identifiant d'équipement doit
figurer tel quel dans la question ou la réponse de clarification : sinon, clarification déterministe (jamais d'ID
inventé ni de correspondance vers un autre identifiant).

Tâche 4.3 : action « ticket_draft » pour une demande EXPLICITE de création de ticket. Le plan ne fait que proposer
un brouillon (équipement, titre, description) : il ne crée rien et ne peut rien approuver (aucun champ
d'approbation). Identifiant repris tel quel de la question ; titre et description doivent reprendre les mots de
l'utilisateur (contrôle déterministe ground_ticket) ; sinon clarification. L'utilisateur relit, modifie, approuve
ou annule ensuite le brouillon dans l'application.

Tâche 6.2 : la consigne reçoit aussi un CONTEXTE DES SOURCES de confiance (document autorisé sélectionné ou non,
base de maintenance disponible ou non ; ni contenu, ni identifiant de document, ni identité). Trois champs justifient
la décision (operational_request — trace seulement —, clarification_reason, unresolved_reference) ; la garde
déterministe guard_sources décide sur la QUESTION de l'utilisateur, jamais sur l'affirmation du modèle. Avec un
document sélectionné, une consultation sans demande explicite de la base devient une recherche dans le document
(directe, ou après une consultation de l'identifiant écrit par l'utilisateur s'il est inconnu de la base), toujours
étiquetée ; une clarification n'est gardée que pour un identifiant manquant d'une demande opérationnelle explicite
ou une référence non résolue recopiée de la question. Aucun appel fournisseur supplémentaire.

Le planificateur ne reçoit que la question et une description courte des outils et des sources (jamais le corpus). Il ne choisit
qu'une action (search / ask_clarification), un outil parmi deux (text / multimodal) et des requêtes de recherche.
Il ne peut pas désigner de document, de version, de réglage ni d'outil inexistant : le schéma strict ne contient
aucun de ces champs et la validation refuse tout champ supplémentaire. Les requêtes reformulées servent à la
recherche seulement ; la génération reçoit la question d'origine.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata

import generation as g

ACTIONS = ('search', 'ask_clarification', 'maintenance_lookup', 'ticket_draft')
TOOLS = ('text', 'multimodal')
MAINTENANCE_TOOLS = ('get_equipment_history', 'list_equipment_tickets')
TICKET_STATUSES = ('open', 'in_progress', 'closed', 'all')
MAX_MAINTENANCE_CALLS = 2
CLARIFICATION_REASONS = ('none', 'missing_identifier', 'unresolved_reference', 'ambiguous_source', 'other')
EQUIPMENT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
MISSING_ID_QUESTION = ('Quel est l’identifiant exact de l’équipement concerné, tel qu’il est enregistré dans la base '
                       'de maintenance ?')
MISSING_TICKET_QUESTION = ('Pour préparer le brouillon de ticket, décrivez le problème constaté sur cet équipement '
                           '(symptômes observés, messages affichés), avec vos propres mots.')
UNGROUNDED_TICKET_QUESTION = ('Le brouillon proposé contenait des éléments absents de votre demande. Décrivez '
                              'vous-même le problème constaté (symptômes observés, messages affichés).')
MAX_TICKET_TITLE, MAX_TICKET_DESCRIPTION = 120, 2000
TICKET_GROUNDING = {'ticket_title': 0.5, 'ticket_description': 0.7}   # part minimale de mots repris de l'utilisateur
PLAN_MAX_COMPLETION = 400      # plan JSON court (raisonnement low compris) : ménage la limite de tokens/minute
PLAN_NUM_CTX, PLAN_NUM_PREDICT = 2048, 256
MAX_QUERY_CHARS, MAX_CLARIFICATION_CHARS = 300, 300

PLANNER_PROMPT = '''Tu prépares la recherche de MaintiDoc dans UN manuel de maintenance déjà choisi par l'application. Tu ne vois pas son contenu et tu ne réponds jamais à la question toi-même.

Outils disponibles :
- text : recherche dans le texte et les tableaux du manuel (procédures, tableaux de codes, historiques, définitions).
- multimodal : la même recherche texte, plus une recherche visuelle parmi les figures, schémas et photos du manuel. Choisis-le quand localiser un schéma, une figure, une vue ou une image aiderait à répondre.
- get_equipment_history : base de maintenance opérationnelle (hors manuel) ; historique des interventions enregistrées pour UN équipement désigné par son identifiant.
- list_equipment_tickets : base de maintenance opérationnelle (hors manuel) ; tickets enregistrés pour UN équipement désigné par son identifiant, filtrés par statut.

Rends un objet JSON :
- action : "search" pour une question sur le contenu du manuel. "maintenance_lookup" seulement quand la question demande explicitement les enregistrements de la base de maintenance (tickets ouverts ou en cours, interventions enregistrées dans la base) pour un équipement précis. "ask_clarification" UNIQUEMENT si une recherche utile est impossible sans une information que seul l'utilisateur possède (par exemple la question désigne « ceci », « cet élément », « ce message » sans l'identifier, ou demande l'historique ou les tickets d'un équipement sans donner son identifiant, ou en cite plusieurs sans préciser lequel). Si la documentation peut répondre ou présenter les possibilités, choisis "search".
- tool : "text" ou "multimodal".
- search_query : requête de recherche en français reprenant les termes clés de la question ; recopie exactement les identifiants, codes et termes techniques.
- visual_query : si tool = "multimodal", courte description EN ANGLAIS de l'image recherchée (ex. "storage network diagram") ; sinon chaîne vide.
- alternative_query : une reformulation réellement différente (synonymes, terme plus général ou plus précis), utilisable si la première recherche ne trouve rien ; chaîne vide si aucune n'est pertinente.
- clarification_question : si action = "ask_clarification", une question courte qui demande précisément l'information manquante ; sinon chaîne vide.
- maintenance_tools : si action = "maintenance_lookup", la liste des outils nécessaires : ["get_equipment_history"], ["list_equipment_tickets"] ou les deux si la question demande l'historique ET les tickets ; sinon liste vide.
- equipment_id : si action = "maintenance_lookup", l'identifiant d'équipement recopié EXACTEMENT tel qu'il apparaît dans la question ou la réponse de l'utilisateur ; ne l'invente jamais, ne le complète pas, ne le traduis pas vers un autre identifiant ; sinon chaîne vide.
- ticket_status : statut de tickets demandé : "open" (par défaut, tickets ouverts), "in_progress", "closed" ou "all".
- also_needs_manual : true si la question demande AUSSI une information du manuel en plus des données de maintenance ; sinon false.
- action "ticket_draft" : UNIQUEMENT quand l'utilisateur demande explicitement de créer, ouvrir ou déclarer un ticket de maintenance pour un équipement. Tu prépares seulement un brouillon que l'utilisateur relira et approuvera lui-même ; tu ne crées rien. equipment_id : recopié EXACTEMENT de la question.
- ticket_title : si action = "ticket_draft", titre court (≤ 120 caractères) composé des mots de l'utilisateur ; sinon chaîne vide.
- ticket_description : si action = "ticket_draft", le problème décrit par l'utilisateur, reformulé au minimum avec SES mots ; n'ajoute jamais de symptôme, de cause, d'urgence, d'action de maintenance ni d'équipement qu'il n'a pas mentionnés ; chaîne vide s'il ne décrit aucun problème ; sinon chaîne vide.
- operational_request : si action = "maintenance_lookup" (ou clarification faute d'identifiant pour une telle demande), recopie seulement les mots EXACTS de la question qui désignent la base de maintenance ou ses enregistrements actuels (la base, des enregistrements, un statut de ticket ouvert/en cours/fermé) ; jamais toute la question. Les mots « historique », « incident », « ticket » ou un identifiant seuls ne sont pas une demande explicite. Sinon chaîne vide.
- clarification_reason : si action = "ask_clarification" : "missing_identifier" (demande opérationnelle explicite sans identifiant d'équipement), "unresolved_reference" (la question renvoie à « ceci », « ce code », « cette alerte »… sans l'identifier), "ambiguous_source" (impossible de savoir si l'utilisateur veut le document ou la base) ou "other" ; sinon "none".
- unresolved_reference : si clarification_reason = "unresolved_reference", les mots EXACTS de la question qui désignent l'élément non identifié ; sinon chaîne vide.

Règles de source (voir CONTEXTE DES SOURCES) :
- Avec un document sélectionné, les procédures, exemples, figures, tableaux et historiques ou incidents décrits dans le manuel se cherchent dans le document ("search"). Les mots « ticket », « historique », « incident » ou un identifiant de matériel ne suffisent pas à choisir la base de maintenance.
- Une question sur une règle ou une procédure générale (qui, quand, comment, quelles étapes) ne demande ni équipement ni contexte : "search", pas "ask_clarification".
- En cas de doute entre le document sélectionné et la base, choisis le document.'''

PLAN_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {'action': {'type': 'string', 'enum': list(ACTIONS)},
                   'tool': {'type': 'string', 'enum': list(TOOLS)},
                   'search_query': {'type': 'string'}, 'visual_query': {'type': 'string'},
                   'alternative_query': {'type': 'string'}, 'clarification_question': {'type': 'string'},
                   'maintenance_tools': {'type': 'array', 'items': {'type': 'string', 'enum': list(MAINTENANCE_TOOLS)}},
                   'equipment_id': {'type': 'string'},
                   'ticket_status': {'type': 'string', 'enum': list(TICKET_STATUSES)},
                   'also_needs_manual': {'type': 'boolean'},
                   'ticket_title': {'type': 'string'}, 'ticket_description': {'type': 'string'},
                   # tâche 6.2 : justification vérifiable du choix de source et de la clarification
                   'operational_request': {'type': 'string'},
                   'clarification_reason': {'type': 'string', 'enum': list(CLARIFICATION_REASONS)},
                   'unresolved_reference': {'type': 'string'}},
    'required': ['action', 'tool', 'search_query', 'visual_query', 'alternative_query', 'clarification_question',
                 'maintenance_tools', 'equipment_id', 'ticket_status', 'also_needs_manual', 'ticket_title',
                 'ticket_description', 'operational_request', 'clarification_reason', 'unresolved_reference']}
STRING_FIELDS = ('action', 'tool', 'search_query', 'visual_query', 'alternative_query', 'clarification_question',
                 'equipment_id', 'ticket_status', 'ticket_title', 'ticket_description', 'operational_request',
                 'clarification_reason', 'unresolved_reference')


def _norm(text):
    text = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode().casefold()
    # pluriel simple retiré (« switches » ≈ « switch ») : un simple réordonnancement n'est pas une reformulation
    return {re.sub(r'(es|s)$', '', w) if len(w) > 3 else w for w in re.findall(r'[a-z0-9]+', text)}


def meaningfully_different(a, b, threshold=0.8):
    """Vrai si les deux requêtes diffèrent réellement (Jaccard des mots normalisés < seuil ; vide → faux)."""
    sa, sb = _norm(a), _norm(b)
    if not sa or not sb:
        return False
    return len(sa & sb) / len(sa | sb) < threshold


def validate_plan(raw):
    """(plan, erreurs). Champs exacts, action/outil dans les listes, requêtes non vides et bornées."""
    try:
        out = json.loads(raw)
    except (TypeError, ValueError) as exc:
        return None, [f'plan : JSON invalide ({exc})']
    if not isinstance(out, dict):
        return None, ['plan : objet attendu']
    errors = []
    if set(out) != set(PLAN_SCHEMA['properties']):
        return None, [f'plan : champs inattendus ou manquants {sorted(set(out) ^ set(PLAN_SCHEMA["properties"]))}']
    if any(not isinstance(out[k], str) for k in STRING_FIELDS):
        errors.append('plan : valeurs textuelles attendues')
    if not isinstance(out['maintenance_tools'], list) or not all(isinstance(t, str) for t in out['maintenance_tools']):
        errors.append('plan : maintenance_tools doit être une liste de noms d’outils')
    if not isinstance(out['also_needs_manual'], bool):
        errors.append('plan : also_needs_manual doit être un booléen')
    if errors:
        return None, errors
    plan = {k: (v.strip() if isinstance(v, str) else v) for k, v in out.items()}
    plan['maintenance_tools'] = list(dict.fromkeys(plan['maintenance_tools']))   # jamais deux fois le même outil
    if plan['clarification_reason'] not in CLARIFICATION_REASONS:
        errors.append(f"plan : raison de clarification inconnue {plan['clarification_reason']!r}")
    if len(plan['operational_request']) > MAX_QUERY_CHARS or len(plan['unresolved_reference']) > MAX_QUERY_CHARS:
        errors.append('plan : justification trop longue')
    if plan['ticket_status'] not in TICKET_STATUSES:
        errors.append(f"plan : statut de ticket inconnu {plan['ticket_status']!r}")
    if any(t not in MAINTENANCE_TOOLS for t in plan['maintenance_tools']):
        errors.append(f"plan : outil de maintenance inconnu {plan['maintenance_tools']}")
    if plan['action'] not in ACTIONS:
        errors.append(f"plan : action inconnue {plan['action']!r}")
    if plan['tool'] not in TOOLS:
        errors.append(f"plan : outil inconnu {plan['tool']!r}")
    if plan['action'] == 'ask_clarification':
        if not plan['clarification_question']:
            errors.append('plan : clarification demandée sans question')
        elif len(plan['clarification_question']) > MAX_CLARIFICATION_CHARS:
            errors.append('plan : question de clarification trop longue')
    elif plan['action'] == 'maintenance_lookup':
        if not plan['maintenance_tools']:
            errors.append('plan : consultation de maintenance sans outil')
        elif len(plan['maintenance_tools']) > MAX_MAINTENANCE_CALLS:
            errors.append('plan : plus de deux outils de maintenance')
        if plan['equipment_id'] and not EQUIPMENT_ID_RE.match(plan['equipment_id']):
            errors.append('plan : identifiant d’équipement mal formé')
        plan['clarification_question'] = ''
    elif plan['action'] == 'ticket_draft':
        if plan['equipment_id'] and not EQUIPMENT_ID_RE.match(plan['equipment_id']):
            errors.append('plan : identifiant d’équipement mal formé')
        if len(plan['ticket_title']) > MAX_TICKET_TITLE or len(plan['ticket_description']) > MAX_TICKET_DESCRIPTION:
            errors.append('plan : titre ou description de ticket trop long')
        plan['clarification_question'] = ''
    elif plan['action'] == 'search':
        if not plan['search_query']:
            errors.append('plan : requête de recherche vide')
        if plan['tool'] == 'multimodal' and not plan['visual_query']:
            errors.append('plan : outil multimodal sans requête visuelle')
        plan['clarification_question'] = ''
    for k in ('search_query', 'visual_query', 'alternative_query'):
        if len(plan[k]) > MAX_QUERY_CHARS:
            errors.append(f'plan : {k} trop longue')
    if plan['tool'] == 'text':
        plan['visual_query'] = ''
    if plan['action'] != 'maintenance_lookup':   # champs de maintenance sans objet hors consultation
        plan.update(maintenance_tools=[], ticket_status='open', also_needs_manual=False)
        if plan['action'] != 'ticket_draft':
            plan['equipment_id'] = ''
    if plan['action'] != 'ticket_draft':
        plan.update(ticket_title='', ticket_description='')
    if plan['action'] != 'ask_clarification':
        plan.update(clarification_reason='none', unresolved_reference='')
    if plan['action'] not in ('maintenance_lookup', 'ask_clarification'):
        plan['operational_request'] = ''
    return (None, errors) if errors else (plan, [])


def find_in_question(equipment_id, question):
    """Forme exacte de l'identifiant telle qu'écrite par l'utilisateur (question ou réponse de clarification), ou
    None. Frontières strictes : « A1 » ne correspond pas à « X-A1 » ; un point final est toléré."""
    if not equipment_id:
        return None
    m = re.search(rf'(?<![A-Za-z0-9_.-]){re.escape(equipment_id)}(?![A-Za-z0-9_-])(?!\.[A-Za-z0-9])', question,
                  re.IGNORECASE)
    return m.group(0) if m else None


def ground_equipment(plan, question):
    """Consultation de maintenance ou brouillon de ticket : l'identifiant doit venir de l'utilisateur. Sinon
    clarification déterministe (0 appel d'outil). Renvoie (plan, note)."""
    if plan['action'] not in ('maintenance_lookup', 'ticket_draft'):
        return plan, None
    found = find_in_question(plan['equipment_id'], question)
    if found:
        return {**plan, 'equipment_id': found}, None
    why = ('identifiant d’équipement absent du plan' if not plan['equipment_id'] else
           f"identifiant {plan['equipment_id']!r} absent de la question : refusé (jamais d'identifiant inventé)")
    return {**plan, 'action': 'ask_clarification', 'clarification_question': MISSING_ID_QUESTION,
            'grounding': 'equipment_id'}, why


def user_text(question):
    """Texte écrit par l'utilisateur : la question de clarification posée par MaintiDoc est retirée."""
    return '\n'.join(l for l in question.splitlines() if not l.startswith('Précision demandée par MaintiDoc'))


def _content_words(text):
    return {w for w in _norm(text) if len(w) > 3 or w.isdigit()}


def grounded_share(text, question):
    """Part des mots significatifs de « text » présents dans le texte de l'utilisateur (1.0 si aucun mot)."""
    words = _content_words(text)
    return len(words & _content_words(user_text(question))) / len(words) if words else 1.0


def ground_ticket(plan, question):
    """Brouillon de ticket : description requise et composée des mots de l'utilisateur (sinon clarification
    déterministe) ; titre vide → début de la description. N'empêche pas une reformulation : l'utilisateur relit
    et modifie le brouillon avant toute approbation. Renvoie (plan, note)."""
    if plan['action'] != 'ticket_draft':
        return plan, None
    if not plan['ticket_description']:
        return {**plan, 'action': 'ask_clarification', 'clarification_question': MISSING_TICKET_QUESTION,
                'grounding': 'ticket_content'}, 'description du problème absente de la demande'
    if not plan['ticket_title']:
        plan = {**plan, 'ticket_title': plan['ticket_description'].split('\n')[0][:MAX_TICKET_TITLE].strip()}
    for k, minimum in TICKET_GROUNDING.items():
        share = grounded_share(plan[k], question)
        if share < minimum:
            return {**plan, 'action': 'ask_clarification', 'clarification_question': UNGROUNDED_TICKET_QUESTION,
                    'grounding': 'ticket_content'}, \
                f'{k} : {share:.0%} seulement des mots repris de la demande (minimum {minimum:.0%}) : refusé'
    return plan, None


def fallback_plan(question):
    """Plan déterministe étiqueté : recherche texte avec la question d'origine, sans requête alternative."""
    return {'action': 'search', 'tool': 'text', 'search_query': question.strip(), 'visual_query': '',
            'alternative_query': '', 'clarification_question': '', 'maintenance_tools': [], 'equipment_id': '',
            'ticket_status': 'open', 'also_needs_manual': False, 'ticket_title': '', 'ticket_description': '',
            'operational_request': '', 'clarification_reason': 'none', 'unresolved_reference': ''}


# --- Tâche 6.2 : contexte des sources et garde de routage (déterministes, aucun appel supplémentaire) ---

DEMONSTRATIVE_RE = re.compile(r"(?<![a-z])(ce|cet|cette|ces|ceci|cela|ca|celui|celle|ceux|celles|this|that|these|those|it)(?![a-z])")
SOURCE_NOTE_DOCUMENT = ('Source : manuel sélectionné. La demande ne désignait pas explicitement la base de '
                        'maintenance ; pour ses enregistrements, demandez-les explicitement (ex. « dans la base »).')
SOURCE_NOTE_UNKNOWN = ('Source : manuel sélectionné. L’identifiant {eid} est inconnu de la base de maintenance '
                       '(consultée une fois) ; la réponse est cherchée dans le manuel.')


def source_context_text(source_context):
    """Description courte et de confiance des sources (aucun contenu, nom ni identifiant de document, aucun
    identifiant utilisateur) ajoutée à la consigne du planificateur."""
    doc = ('oui : un manuel de maintenance que l’utilisateur est autorisé à lire (contenu non transmis ici). Il '
           'peut contenir procédures, tableaux, figures, historiques et incidents décrits.'
           if source_context.get('document_selected') else
           'non : aucun manuel sélectionné ; une question qui exige le manuel recevra une demande de choisir un document.')
    ops = ('disponible : enregistrements ACTUELS (tickets, interventions enregistrées) par identifiant d’équipement '
           'exact ; données distinctes du manuel.' if source_context.get('operational_tools') else
           'indisponible pour cette demande.')
    return f'CONTEXTE DES SOURCES (fourni par l’application) :\n- Document sélectionné : {doc}\n- Base de maintenance opérationnelle : {ops}'


def _grounded_phrase(phrase, question):
    """Vrai si la phrase (≥ 1 mot) figure telle quelle dans le texte écrit par l'utilisateur (casse et accents
    ignorés, espaces normalisés)."""
    p = _flat(phrase)
    return bool(p) and f' {p} ' in f' {_flat(user_text(question))} '


# Marqueurs génériques de la SOURCE opérationnelle (la base, ses enregistrements, l'état courant d'un ticket). Les
# mots « ticket », « historique », « incident », « intervention » ou un identifiant seuls n'en font pas partie.
OPERATIONAL_MARKERS = re.compile(
    r'(?<![a-z0-9])(base|bases|database|gmao|enregistre|enregistree|enregistres|enregistrees|recorded|registered|'
    r'ouvert|ouverts|ouverte|ouvertes|open|en cours|in progress|ferme|fermes|fermee|fermees|closed|statut|status|'
    r'actuel|actuels|actuelle|actuelles|current|currently|actuellement)(?![a-z0-9])')


def _flat(text):
    """Minuscules ASCII, ponctuation (dont l'apostrophe typographique) remplacée par une espace."""
    t = ''.join(c if c.isalnum() or c in '-_.' else ' ' for c in text or '')
    t = unicodedata.normalize('NFKD', t).encode('ascii', 'ignore').decode().casefold()
    return ' '.join(re.findall(r'[a-z0-9]+(?:[-_.][a-z0-9]+)*', t))


def explicit_operational(plan, question):
    """Demande opérationnelle explicite : le texte ÉCRIT PAR L'UTILISATEUR nomme la source opérationnelle (base,
    enregistrements, statut courant d'un ticket). Décidé sur la question, jamais sur l'affirmation du modèle
    (operational_request n'est qu'une trace : sa citation s'est révélée peu fiable en direct)."""
    return bool(OPERATIONAL_MARKERS.search(_flat(user_text(question))))


def document_search_plan(plan, question):
    tool = plan['tool'] if plan['tool'] == 'text' or plan['visual_query'] else 'text'
    # Requête de recherche = question d'origine : la requête du plan visait une autre source (ou était vide).
    return {**fallback_plan(question), 'search_query': question.strip(),
            'alternative_query': plan['alternative_query'], 'tool': tool,
            'visual_query': plan['visual_query'] if tool == 'multimodal' else ''}


def guard_sources(plan, question, source_context):
    """Garde déterministe du choix de source et des clarifications (tâche 6.2). Renvoie (plan, garde) où garde
    vaut None (plan inchangé) ou {'decision', 'reason'} (changement étiqueté). Aucun appel ; n'ajoute jamais de
    consultation MCP ni de recherche d'équipement.

    Avec un document sélectionné :
    - maintenance_lookup sans demande explicite de la base DANS LA QUESTION (OPERATIONAL_MARKERS) : si
      l'identifiant est écrit par l'utilisateur et l'outil disponible, la consultation a lieu avec repli ÉTIQUETÉ
      vers le document si l'équipement est inconnu ; sinon recherche directe dans le document (étiquetée) ;
    - demande explicite : plan inchangé (un équipement inconnu reste unknown_equipment) ;
    - clarification gardée seulement pour un identifiant manquant d'une demande opérationnelle explicite, ou une
      référence non résolue (« ce code »…) recopiée de la question ; sinon recherche d'abord dans le document.
    Sans document : plan inchangé (consultations opérationnelles et contrôles d'identifiant conservés ; une
    recherche documentaire aboutit à document_required)."""
    if source_context is None or not source_context.get('document_selected'):
        return plan, None
    action = plan['action']
    if action == 'maintenance_lookup' and not explicit_operational(plan, question):
        if find_in_question(plan['equipment_id'], question) and source_context.get('operational_tools'):
            # Source ambiguë avec un identifiant écrit par l'utilisateur : la consultation prévue a lieu (mêmes
            # limites MCP) ; si la base ne connaît pas cet équipement, recherche étiquetée dans le document.
            return {**plan, 'unknown_equipment_fallback': True}, {
                'decision': 'maintenance_then_document', 'from': 'maintenance_lookup',
                'reason': 'source ambiguë (aucune demande explicite de la base) : identifiant consulté ; s’il est '
                          'inconnu de la base, recherche dans le document sélectionné'}
        return document_search_plan(plan, question), {
            'decision': 'document_search', 'from': 'maintenance_lookup',
            'reason': 'document sélectionné et aucune demande explicite des enregistrements opérationnels'}
    if action == 'ask_clarification':
        reason = plan.get('clarification_reason', 'none')
        if reason == 'missing_identifier' and explicit_operational(plan, question):
            return plan, None
        ref = plan.get('unresolved_reference', '')
        if reason == 'unresolved_reference' and _grounded_phrase(ref, question) and DEMONSTRATIVE_RE.search(_flat(ref)):
            return plan, None
        return document_search_plan(plan, question), {
            'decision': 'document_search', 'from': f'ask_clarification:{reason}',
            'reason': 'document sélectionné : recherche avant toute clarification non indispensable'}
    return plan, None


def make_plan(question, *, provider, groq_model, ollama_model, settings, max_calls=1, source_context=None,
              call_groq=g.call_groq, call_ollama=g.call_ollama, check_groq_model=g.check_groq_model):
    """Un appel de planification au plus. Renvoie {plan, source, errors, calls, error_kind, note}.

    source : 'planner' (plan validé), 'fallback' (plan déterministe étiqueté : sortie invalide, ou Groq indisponible
    ou limité en mode auto) ou 'provider_error' (mêmes règles que la génération : jamais de repli silencieux
    après une erreur d'authentification/configuration/requête, ni en mode groq explicite).
    """
    res = {'plan': None, 'source': None, 'errors': [], 'calls': [], 'error_kind': None, 'note': None,
           'source_guard': None}
    if max_calls < 1:
        res.update(plan=fallback_plan(question), source='fallback', note='budget épuisé : planification non appelée')
        return res
    current = 'ollama' if provider == 'ollama' else 'groq'
    if provider == 'auto' and not settings['groq_configured']:
        current, res['note'] = 'ollama', 'Groq non configuré : planification locale Ollama'
    elif current == 'groq' and not settings['groq_configured']:
        res.update(source='provider_error', error_kind='config', errors=['config : GROQ_API_KEY absente.'])
        return res
    model = groq_model if current == 'groq' else ollama_model
    system = PLANNER_PROMPT if source_context is None else f'{PLANNER_PROMPT}\n\n{source_context_text(source_context)}'
    messages = [{'role': 'system', 'content': system}, {'role': 'user', 'content': f'QUESTION : {question}'}]
    def failed(exc):
        if provider == 'auto' and exc.kind in ('unavailable', 'rate_limit'):
            res.update(plan=fallback_plan(question), source='fallback', error_kind=exc.kind, errors=[str(exc)],
                       note=f'planificateur indisponible ({exc.kind}) : recherche texte déterministe')
        else:
            res.update(source='provider_error', error_kind=exc.kind, errors=[str(exc)])
        return res

    try:   # vérification de la liste des modèles (requête légère, pas une inférence : non comptée)
        if current == 'groq':
            check_groq_model(settings['groq_key'], model)
    except g.ProviderError as exc:
        return failed(exc)
    t = time.time()
    try:
        if current == 'groq':
            raw, meta = call_groq(messages, model, PLAN_SCHEMA, key=settings['groq_key'],
                                  max_completion=PLAN_MAX_COMPLETION, schema_name='maintidoc_plan')
        else:
            raw, meta = call_ollama(messages, model, PLAN_SCHEMA, num_ctx=PLAN_NUM_CTX, num_predict=PLAN_NUM_PREDICT)
    except g.ProviderError as exc:   # tentative d'inférence : comptée
        res['calls'].append({'provider': current, 'model': model, 'attempt': 'planification',
                             'seconds': round(time.time() - t, 1), 'error': str(exc), 'kind': exc.kind})
        return failed(exc)
    res['calls'].append({'provider': current, 'model': model, 'attempt': 'planification', **meta})
    plan, errors = validate_plan(raw)
    if meta.get('finish') == 'length':
        plan, errors = None, ['plan : sortie coupée (limite de tokens)']
    if plan is None:
        res.update(plan=fallback_plan(question), source='fallback', errors=errors,
                   note='plan invalide : recherche texte déterministe (non planifiée)')
    else:
        plan, guard = guard_sources(plan, question, source_context)
        if guard:
            res['source_guard'] = guard
        plan, why = ground_equipment(plan, question)
        if not why:
            plan, why = ground_ticket(plan, question)
        res.update(plan=plan, source='planner')
        notes = ([f"garde de source : {guard['reason']}"] if guard else []) + \
            ([why] if why else [])
        if notes:
            res['note'] = ' ; '.join(notes)
    res['raw'] = raw
    return res
