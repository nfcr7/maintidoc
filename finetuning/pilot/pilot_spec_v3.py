"""MaintiDoc — tâche 8.1b : spécification RÉDIGÉE À LA MAIN du pilote SFT, VERSION 3 (versions 1 et 2 conservées :
pilot_spec.py, pilot_spec_v2.py).

Changement v2 → v3 : M02 seulement (train), deux listes de sources complétées ; textes inchangés. La valeur de 10 mégohms
est dans P06-TEXT-C03/P1 ; la phrase sur le thermomètre est coupée entre P06-TEXT-C04/P2 et P3.

Changements v1 → v2 : tous les extraits viennent du texte de l'extraction PARTAGÉE avec la production ; conditions et
avertissements de la source rétablis dans M02, M05, M14, P03, P07, P10, P15. Partitions (SPLITS) inchangées.

Chaque exemple : question, segments de preuve (désignés par des ancres dans le texte extrait, jamais recopiés), réponse
cible au schéma de génération ACTUEL (status / claims / clarification_question / missing_information).
Les sources d'une affirmation sont désignées par des citations exactes (`cite`) : le constructeur les résout en ID
d'unités ; chaque citation doit se trouver dans exactement une unité transmise.

Auteur : Claude (assistant), à partir de la lecture des pages extraites et, pour les tableaux douteux, du rendu PDF.
Aucune réponse générée par un modèle n'est utilisée comme cible. Groupes : passages sources qui se recouvrent ou
questions liées → même groupe → même partition.

Segments :
  {'page': n, 'start': ancre, 'end': ancre}  (texte de extraction.extract_pdf, ancres incluses)
  {'table': 'P15-TAB01', 'rows': [indices des lignes de données, 0 = première]}  (None = toutes)
"""

LS, KSB = 'LS-4850-FR', 'KSB-ETANORM-FR'

EXAMPLES = [
    # ======================= MOTEURS ÉLECTRIQUES (Leroy-Somer 4850 fr - 2026.05 / i) =======================
    {'id': 'M01', 'doc': LS, 'group': 'LS-ISOLEMENT', 'kind': 'procedure',
     'question': "Comment vérifier l'isolement d'un moteur LS/LSES avant sa mise en service ?",
     'segments': [
         {'page': 6, 'start': '1.2 - Stockage', 'end': 'au minimum une fois tous les trimestres.'},
         {'page': 6, 'start': '2.1 - Vérification de l’isolement', 'end': '10 mégohms à froid.'},
         {'page': 6, 'start': 'Pour tous les essais d’isolement ou diélectrique',
          'end': 'reliant les bornes à la masse.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Avant la mise en fonctionnement du moteur, il est recommandé de vérifier l'isolement entre phases et masse, et entre phases ; cette vérification est indispensable si le moteur a été stocké pendant plus de 6 mois ou s'il a séjourné dans une atmosphère humide.",
          'cite': ['vérifier l’isolement entre phases et masse', 'stocké pendant plus de 6 mois']},
         {'text': "La mesure s'effectue avec un mégohmmètre sous 500 V continu, sans utiliser de système à magnéto.",
          'cite': ['mégohmmètre sous 500 V continu']},
         {'text': "Il est préférable d'effectuer un premier essai sous 30 ou 50 volts puis, si l'isolement est supérieur à 1 mégohm, une deuxième mesure sous 500 volts pendant 60 secondes.",
          'cite': ['premier essai sous 30 ou 50 volts', 'pendant 60 secondes']},
         {'text': "La valeur d'isolement doit être au minimum de 10 mégohms à froid.",
          'cite': ['au minimum de 10 mégohms à froid']},
         {'text': "Pour tous les essais d'isolement ou diélectriques, il est recommandé de relier les sondes thermiques et/ou accessoires à la masse.",
          'cite': ['relier les sondes thermiques']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M02', 'doc': LS, 'group': 'LS-ISOLEMENT', 'kind': 'procedure',
     'question': "La résistance d'isolement mesurée sur mon moteur est inférieure à 10 mégohms à froid. Que préconise la notice ?",
     'segments': [
         {'page': 6, 'start': 'Cette mesure s’effectue avec un mégohmmètre', 'end': '10 mégohms à froid.'},
         {'page': 6, 'start': 'Dans le cas où cette valeur ne serait pas atteinte',
          'end': '(boîte à bornes, trous de purge).'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Si la valeur minimale de 10 mégohms à froid n'est pas atteinte, il est recommandé de déshydrater le stator pendant 24 heures dans une étuve à une température de 110° à 120 °C.",
          'cite': ['au minimum de 10 mégohms à froid', 'déshydrater le stator pendant 24 heures']},
         {'text': "S'il n'est pas possible de traiter le moteur en étuve, on peut l'alimenter rotor bloqué sous tension alternative triphasée réduite à environ 10 % de la tension nominale pendant 12 heures (avec un régulateur d'induction ou un transformateur abaisseur à prises réglables), ou l'alimenter en courant continu, les 3 phases en série, avec une tension de 1 à 2 % de la tension nominale (avec une génératrice à courant continu à excitation séparée, ou des batteries pour des moteurs de moins de 22 kW).",
          'cite': ['réduite à environ 10% de la tension nominale', 'valeur de la tension étant de 1 à 2% de la tension nominale']},
         {'text': "Le courant ne doit pas dépasser 60 % du courant nominal ; le courant alternatif se contrôle à la pince ampèremétrique et le courant continu avec un ampèremètre à shunt.",
          'cite': ['ne doit pas dépasser 60% du courant nominal']},
         {'text': "Il est recommandé de mettre un thermomètre sur la carcasse du moteur : si la température dépasse 70 °C, il faut réduire les tensions ou courants indiqués de 5 % de la valeur primitive pour 10° d'écart.",
          'cite': ['mettre un thermomètre sur la carcasse', 'si la température dépasse 70°C']},
         {'text': "Pendant le séchage, toutes les ouvertures du moteur doivent être dégagées (boîte à bornes, trous de purge).",
          'cite': ['toutes les ouvertures du moteur doivent']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M03', 'doc': LS, 'group': 'LS-STOCKAGE', 'kind': 'clarification',
     'question': "Mon moteur LSES est resté stocké 8 mois avant son installation. Peut-on le mettre en service sans regraissage ?",
     'segments': [
         {'table': 'P06-TAB01', 'rows': None},
         {'page': 6, 'start': 'Roulements non regraissables', 'end': 'roulements (voir § 6.3).'}],
     'target': {'status': 'needs_clarification', 'claims': [
         {'text': "Avec une graisse de grade 2, une durée de stockage supérieure à 6 mois et inférieure à 1 an impose de procéder à un regraissage avant la mise en service selon le § 3.1.",
          'cite': ['supérieure à 6 mois inférieure à 1 an']},
         {'text': "Avec une graisse de grade 3, une durée de stockage inférieure à 1 an permet de mettre le moteur en service sans regraissage.",
          'cite': ['Le moteur peut être mis en service sans regraissage']}],
         'clarification_question': "Les roulements de ce moteur sont-ils graissés avec une graisse de grade 2 ou de grade 3 ?",
         'missing_information': ''}},

    {'id': 'M04', 'doc': LS, 'group': 'LS-STOCKAGE', 'kind': 'table',
     'question': "Un moteur LSES dont les roulements regraissables utilisent une graisse de grade 3 a été stocké 18 mois. Que faut-il faire avant sa mise en service ?",
     'segments': [
         {'table': 'P06-TAB01', 'rows': None},
         {'page': 6, 'start': 'Graisse standard utilisée par NIDEC LEROY-SOMER', 'end': '(se reporter à la plaque signalétique)'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour une graisse de grade 3, une durée de stockage supérieure à 1 an et inférieure à 2 ans impose de procéder à un regraissage avant la mise en service selon le § 3.1.",
          'cite': ['supérieure à 1 an inférieure à 2 ans']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M05', 'doc': LS, 'group': 'LS-ENTRETIEN-COURANT', 'kind': 'factual',
     'question': "À quelle fréquence faut-il retirer les bouchons de vidange des condensats d'un moteur LS ?",
     'segments': [
         {'page': 16, 'start': 'Contrôle après mise en route', 'end': 'bon réglage de la tension.'},
         {'page': 16, 'start': 'Vidange des condensats', 'end': 'peuvent être retirés.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Les trous d'évacuation des condensats, situés aux points bas du moteur selon sa position de fonctionnement, sont obturés par des bouchons qu'il faut enlever puis remettre tous les six mois.",
          'cite': ['tous les six mois']},
         {'text': "Si les bouchons n'étaient pas remis, le degré de protection du moteur ne serait plus respecté ; les orifices et les bouchons doivent être nettoyés avant le remontage.",
          'cite': ['Nettoyer les orifices et les bouchons']},
         {'text': "En cas de forte humidité et de fort écart de température, la notice préconise une période plus courte.",
          'cite': ['nous préconisons une période plus courte']},
         {'text': "Les bouchons de vidange des condensats peuvent être retirés seulement lorsque cela ne risque pas de nuire à la protection du moteur.",
          'cite': ['Lorsque cela ne risque pas de nuire à la protection du moteur']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M06', 'doc': LS, 'group': 'LS-GRAISSAGE', 'kind': 'procedure',
     'question': "Comment remettre en état un palier à roulements équipé d'un graisseur sur un moteur LS ?",
     'segments': [
         {'page': 16, 'start': '3.2.2 - Remise en état des paliers', 'end': '(poussières, eau ou autre).'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Il faut toujours commencer par nettoyer le canal de graisse usagée.",
          'cite': ['nettoyer le canal de graisse']},
         {'text': "En cas d'utilisation du type de graisse plaqué, il faut retirer les caches et nettoyer les têtes des graisseurs.",
          'cite': ['nettoyer les têtes des graisseurs']},
         {'text': "En cas d'utilisation d'une graisse différente de celle plaquée, il faut démonter le moteur et nettoyer roulements et accessoires avec du dégraissant, en nettoyant bien les canaux d'arrivée et de sortie de graisse, pour enlever l'ancienne graisse avant de graisser à nouveau.",
          'cite': ['graisse différente de celle']},
         {'text': "Pour un graissage correct, il faut remplir les volumes libres intérieurs des chapeaux, flasques et canaux de graisse et 30 % du volume libre des roulements, puis faire tourner le moteur pour répartir la graisse.",
          'cite': ['30% du volume libre des roulements']},
         {'text': "Une quantité de graisse trop importante provoque un échauffement exagéré du roulement.",
          'cite': ['échauffement exagéré du roulement']},
         {'text': "La graisse neuve doit être de fabrication récente, de performance équivalente et ne comporter aucune impureté (poussières, eau ou autre).",
          'cite': ['fabrication récente']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M07', 'doc': LS, 'group': 'LS-GRAISSAGE', 'kind': 'absent',
     'question': "Quelle quantité de graisse faut-il injecter à chaque regraissage d'un moteur LSES 132 équipé de graisseurs ?",
     'segments': [
         {'page': 16, 'start': '3.1 - Graissage', 'end': 'graissage correct des roulements.'},
         {'page': 16, 'start': 'En aucun cas,', 'end': 'ne doit dépasser 2 ans.'}],
     'target': {'status': 'insufficient_evidence', 'claims': [
         {'text': "Les périodicités de lubrification, la quantité et la qualité de graisse sont indiquées sur les plaques signalétiques, auxquelles on se réfère pour assurer le graissage correct des roulements.",
          'cite': ['qualité de graisse sont indiquées sur les plaques']},
         {'text': "Les intervalles de lubrification sont consultables dans le catalogue technique réf. 5147.",
          'cite': ['Les intervalles de lubrification']}],
         'clarification_question': '',
         'missing_information': "La quantité de graisse à injecter pour un moteur LSES 132 : non trouvée dans les preuves fournies (les unités renvoient à la plaque signalétique du moteur)."}},

    {'id': 'M08', 'doc': LS, 'group': 'LS-DEPANNAGE', 'kind': 'table',
     'question': "Mon moteur chauffe anormalement et je soupçonne la ventilation. Que recommande le guide de dépannage ?",
     'segments': [{'table': 'P18-TAB01', 'rows': list(range(9, 17))}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour un moteur qui chauffe anormalement, le guide de dépannage indique la ventilation défectueuse comme cause possible ; les remèdes sont de contrôler l'environnement, de nettoyer le capot de ventilation et les ailettes de refroidissement et de vérifier le montage du ventilateur sur l'arbre.",
          'cite': ['Moteur chauffe anormalement']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M09', 'doc': LS, 'group': 'LS-COUPLES', 'kind': 'clarification',
     'question': "Quel couple de serrage appliquer sur les écrous M8 de la planchette à bornes ?",
     'segments': [
         {'page': 15, 'start': '2.5.7 - Branchement des câbles', 'end': 'écrous des planchettes à bornes'},
         {'table': 'P15-TAB01', 'rows': None},
         {'page': 15, 'start': 'Sur les planchettes à bornes en laiton', 'end': 'par des écrous en laiton.'}],
     'target': {'status': 'needs_clarification', 'claims': [
         {'text': "Pour une borne M8, le couple de serrage sur les écrous de planchette est de 10 N.m pour une borne en acier.",
          'cite': ['Acier | 1', 'Couple de serrage (N.m)']},
         {'text': "Pour une borne M8, le couple de serrage sur les écrous de planchette est de 6 N.m pour une borne en laiton.",
          'cite': ['Laiton | 1', 'Couple de serrage (N.m)']}],
         'clarification_question': "La planchette à bornes de votre moteur est-elle en acier ou en laiton ?",
         'missing_information': ''}},

    {'id': 'M10', 'doc': LS, 'group': 'LS-COUPLES', 'kind': 'table',
     'question': "Quel est le couple de serrage des écrous M10 d'une planchette à bornes en laiton ?",
     'segments': [
         {'page': 15, 'start': '2.5.7 - Branchement des câbles', 'end': 'écrous des planchettes à bornes'},
         {'table': 'P15-TAB01', 'rows': None}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour une planchette à bornes en laiton, le couple de serrage des écrous M10 est de 12 N.m.",
          'cite': ['Laiton | 1', 'Couple de serrage (N.m)']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M11', 'doc': LS, 'group': 'LS-COUPLES', 'kind': 'table',
     'question': "Lors du remontage d'un moteur LS de type 132, quel couple faut-il appliquer sur les tiges de montage ?",
     'segments': [
         {'page': 19, 'start': '6.4 - Remontage du moteur', 'end': '(voir ci-dessous).'},
         {'table': 'P19-TAB01', 'rows': None}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour un moteur de type 132, les tiges/vis de montage sont en M7 et leur couple de serrage est de 10 N.m ± 5 %.",
          'cite': ['132 | M7 | 10', 'N. m ± 5%']},
         {'text': "Le serrage des tiges/vis de montage est à effectuer en diagonale et au couple indiqué.",
          'cite': ['effectuer en diagonale']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M12', 'doc': LS, 'group': 'LS-COUPLES', 'kind': 'absent',
     'question': "Quel couple de serrage appliquer sur les écrous de la planchette à bornes lors du remontage de la boîte à bornes ?",
     'segments': [
         {'table': 'P19-TAB01', 'rows': None},
         {'page': 19, 'start': '6.5 - Remontage de la boîte à bornes', 'end': 'composants de boîte à bornes.'}],
     'target': {'status': 'insufficient_evidence', 'claims': [
         {'text': "Lors du remontage de la boîte à bornes, il faut rebrancher tous les fils d'alimentation suivant le schéma ou les repérages faits avant le démontage et s'assurer du bon serrage des composants de boîte à bornes.",
          'cite': ['Rebrancher tous les fils', 'bon serrage des composants']}],
         'clarification_question': '',
         'missing_information': "Le couple de serrage des écrous de la planchette à bornes : non trouvé dans les preuves fournies (le tableau transmis donne seulement les couples de serrage des tiges/vis de montage)."}},

    {'id': 'M13', 'doc': LS, 'group': 'LS-ACCOUPLEMENT', 'kind': 'factual',
     'question': "Quel écart maximal est admis lors du réglage du parallélisme d'un accouplement direct par manchon ?",
     'segments': [
         {'page': 9, 'start': 'Accouplement direct par manchon', 'end': 'si la déviation \ndépasse 0,05 mm.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "On mesure l'écartement entre les deux faces de l'accouplement en un point de la circonférence puis après rotation de 90°, 180° et 270° ; la différence entre les deux valeurs extrêmes de la cote « x » ne doit pas dépasser 0,05 mm pour les accouplements courants.",
          'cite': ['valeurs extrêmes de la cote']},
         {'text': "Pour contrôler en même temps la coaxialité, on monte 2 comparateurs et on fait tourner lentement les deux arbres : une déviation supérieure à 0,05 mm indique qu'un réglage axial ou radial est nécessaire.",
          'cite': ['monter 2 comparateurs', 'si la déviation dépasse 0,05 mm']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'M14', 'doc': LS, 'group': 'LS-ROULEMENTS', 'kind': 'procedure',
     'question': "Comment monter un roulement sur l'arbre d'un moteur asynchrone LS ?",
     'segments': [
         {'page': 19, 'start': '6 - MAINTENANCE CORRECTIVE', 'end': 'intervention.'},
         {'page': 19, 'start': '6.3 - Montage des roulements sur', 'end': 'concernées dans les pages suivantes.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Avant toute intervention, il faut couper et verrouiller l'alimentation.",
          'cite': ['Couper et verrouiller l’alimentation avant toute intervention']},
         {'text': "Le montage des roulements est une opération primordiale : la moindre empreinte de bille sur les pistes de roulement provoquerait bruit et vibrations ; il faut lubrifier légèrement les portées d'arbre.",
          'cite': ['la moindre empreinte de bille']},
         {'text': "À froid, l'emmanchement doit s'effectuer sans choc avec un appareil à vis (le marteau est proscrit), en prenant appui sur la cage intérieure et non sur le chemin de roulement, sans appuyer sur le flasque d'étanchéité des roulements étanches.",
          'cite': ['appareil à vis (le marteau est donc proscrit)']},
         {'text': "À chaud, le roulement est chauffé de 80 à 100 °C en étuve, dans un four ou sur une plaque chauffante ; le chauffage au chalumeau et le chauffage par bain d'huile sont proscrits.",
          'cite': ['chauffage du roulement de 80 à 100°C']},
         {'text': "Après démontage et remontage d'un roulement, il faut remplir de graisse tous les intervalles des joints et chicanes pour empêcher l'entrée des poussières et l'apparition de rouille sur les parties usinées.",
          'cite': ['intervalles des joints et chicanes']},
         {'text': "La notice renvoie aux instructions détaillées par gamme de moteurs données dans ses pages suivantes.",
          'cite': ['Voir instructions détaillées pour les gammes de moteurs']}],
         'clarification_question': '', 'missing_information': ''}},

    # ======================= POMPES CENTRIFUGES (KSB Etanorm 1311.8/06-FR) =======================
    {'id': 'P01', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'table',
     'question': "Quand faut-il renouveler l'huile des roulements d'une pompe Etanorm lubrifiée à l'huile ?",
     'segments': [
         {'table': 'P54-TAB02', 'rows': None},
         {'page': 54, 'start': '8 Au moins une fois par an', 'end': '8 Au moins une fois par an'},
         {'table': 'P54-TAB01', 'rows': None}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Le premier remplissage d'huile est à renouveler après 300 heures de service.",
          'cite': ['Après 300 heures de service']},
         {'text': "Les renouvellements suivants ont lieu après 3 000 heures de service ; la note 8 associée à cet intervalle précise : au moins une fois par an.",
          'cite': ['Après 3 000 heures de service', '8 Au moins une fois par an']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P02', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'table',
     'question': "Quelle quantité d'huile faut-il par support de palier pour une Etanorm avec un diamètre d'arbre 35 ?",
     'segments': [
         {'table': 'P55-TAB01', 'rows': None},
         {'page': 55, 'start': "12 Diamètre d'arbre approprié", 'end': 'voir fiche de spécifications'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour un diamètre d'arbre 35, le roulement est un 6307 C3 et la quantité d'huile est de 0,35 L par support de palier.",
          'cite': ['6307 C3 | 0,35', '[L]']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P03', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'procedure',
     'question': "Quelle est la procédure de vidange et de renouvellement de l'huile d'un support de palier Etanorm ?",
     'segments': [
         {'page': 55, 'start': "7.2.3.1.4 Renouvellement d'huile", 'end': '(ð paragraphe 6.1.2, page 40)'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Avertissement : les lubrifiants liquides nuisibles à la santé et/ou brûlants présentent un danger pour les personnes et l'environnement ; pour la vidange, il faut prendre des mesures de protection pour le personnel et l'environnement, porter si nécessaire un masque et des vêtements de protection, recueillir et évacuer le lubrifiant liquide et respecter les dispositions légales en vigueur concernant l'évacuation de liquides nuisibles à la santé.",
          'cite': ['prendre des mesures de protection pour le']},
         {'text': "Il faut tenir à disposition un récipient adéquat pour récupérer l'huile usée et le placer sous le bouchon fileté.",
          'cite': ['Tenir à disposition un récipient adéquat']},
         {'text': "Il faut dévisser le bouchon fileté (2) sur le support de palier (3) et vidanger l'huile, puis, après la vidange complète, revisser le bouchon fileté (2).",
          'cite': ['Dévisser le bouchon fileté (2)']},
         {'text': "Il faut ensuite remplir à nouveau d'huile, selon le paragraphe 6.1.2, page 40.",
          'cite': ["Remplir à nouveau d'huile"]}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P04', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'partial',
     'question': "Quelle huile utiliser pour les roulements d'une Etanorm installée où la température ambiante descend à -20 °C ?",
     'segments': [
         {'table': 'P54-TAB01', 'rows': None},
         {'page': 54, 'start': '10 Pour les températures ambiantes', 'end': 'Nous\n consulter.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour les températures ambiantes inférieures à -10 °C, la notice demande d'utiliser un autre type d'huile de lubrification appropriée et de consulter le constructeur.",
          'cite': ['10 Pour les températures ambiantes']}],
         # Retiré à la relecture : « point de figeage -15 °C » est sur une ligne dont la cellule Désignation est
         # fusionnée (vide à l'extraction) ; le rattacher à C 46/CL 46/CLP 46 serait deviner une cellule.
         'clarification_question': '',
         'missing_information': "Le type d'huile précis à utiliser à -20 °C n'est pas précisé dans les preuves fournies."}},

    {'id': 'P05', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'table',
     'question': "Quelle quantité de graisse faut-il par palier sur une Etanorm avec un diamètre d'arbre 60 ?",
     'segments': [
         {'table': 'P56-TAB01', 'rows': None},
         {'page': 56, 'start': '7.2.3.2.1 Fréquence de renouvellement', 'end': 'regraisser les paliers.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour un diamètre d'arbre 60, le roulement est un 6312 2Z C3 et la quantité de graisse est de 20 g par palier.",
          'cite': ['6312 2Z C3 | 20', '[g]']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P06', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'clarification',
     'question': "Quelle quantité de lubrifiant faut-il pour le palier d'une pompe Etanorm avec un diamètre d'arbre 50 ?",
     'segments': [
         {'table': 'P55-TAB01', 'rows': None},
         {'table': 'P56-TAB01', 'rows': None}],
     'target': {'status': 'needs_clarification', 'claims': [
         {'text': "En lubrification à l'huile, pour un diamètre d'arbre 50 (roulement 6310 C3), la quantité d'huile est de 0,40 L par support de palier.",
          'cite': ['6310 C3 | 0,40', '[L]']},
         {'text': "En lubrification à la graisse, pour un diamètre d'arbre 50 (roulement 6310 2Z C3), la quantité de graisse est de 12 g par palier.",
          'cite': ['6310 2Z C3 | 12', '[g]']}],
         'clarification_question': "Les roulements de votre pompe sont-ils lubrifiés à l'huile ou à la graisse ?",
         'missing_information': ''}},

    {'id': 'P07', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'procedure',
     'question': "Comment renouveler la graisse des roulements d'une pompe Etanorm ?",
     'segments': [
         {'page': 56, 'start': '7.2.3.2.4 Renouvellement de la graisse', 'end': '(version Z C3).'},
         {'page': 56, 'start': '7.2.3.2.1 Fréquence de renouvellement', 'end': 'regraisser les paliers.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Attention : le mélange de graisses à base de différents savons change les propriétés de lubrification ; il faut nettoyer à fond les paliers et adapter la fréquence de regraissage aux graisses utilisées.",
          'cite': ['Mélange de graisses à base de différents savons']},
         {'text': "Avant de renouveler la graisse, il faut démonter la pompe.",
          'cite': ['Avant de renouveler la graisse, démonter la pompe']},
         {'text': "Il faut enlever avec un outil approprié les flasques situés à l'extérieur des roulements et les éliminer, puis remplir les cavités des roulements de lubrifiant uniquement à moitié.",
          'cite': ['Enlever les flasques situés à l']},
         {'text': "Les roulements sans flasques extérieurs peuvent être réutilisés (version Z C3).",
          'cite': ['peuvent être réutilisés (version Z C3)']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P08', 'doc': KSB, 'group': 'KSB-LUBRIFICATION', 'kind': 'absent',
     'question': "Quelle quantité de graisse par palier pour une Etanorm dont le diamètre d'arbre est 45 ?",
     'segments': [
         {'table': 'P56-TAB01', 'rows': None},
         {'page': 56, 'start': "13 Diamètre d'arbre approprié", 'end': 'voir fiche de spécifications'}],
     'target': {'status': 'insufficient_evidence', 'claims': [
         {'text': "La note du tableau des quantités de graisse indique de se reporter à la fiche de spécifications pour le diamètre d'arbre approprié.",
          'cite': ["13 Diamètre d'arbre approprié"]}],
         'clarification_question': '',
         'missing_information': "Aucune ligne pour un diamètre d'arbre 45 dans les preuves fournies : le tableau transmis couvre les diamètres 25, 35, 50, 55 et 60."}},

    {'id': 'P09', 'doc': KSB, 'group': 'KSB-PRESSE-ETOUPE', 'kind': 'table',
     'question': "Quel taux de fuite doit présenter une garniture de presse-étoupe en graphite pur sur une Etanorm ?",
     'segments': [
         {'page': 44, 'start': 'La version avec garniture de presse-étoupe en graphite pur', 'end': 'un certain taux de fuite.'},
         {'table': 'P44-TAB01', 'rows': None}],
     'target': {'status': 'answered', 'claims': [
         {'text': "La version avec garniture de presse-étoupe en graphite pur doit toujours présenter un certain taux de fuite.",
          'cite': ['doit toujours présenter']},
         {'text': "Le taux de fuite est au minimum de 10 cm³/min et au maximum de 20 cm³/min.",
          'cite': ['Minimum | 10 cm³/min', 'Maximum | 20 cm³/min']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P10', 'doc': KSB, 'group': 'KSB-PRESSE-ETOUPE', 'kind': 'procedure',
     'question': "Comment régler le taux de fuite du presse-étoupe d'une Etanorm pendant la mise en service ?",
     'segments': [
         {'page': 44, 'start': 'ATTENTION Fuite trop élevée ou inexistante', 'end': 'de la vitesse de rotation.'},
         {'page': 44, 'start': 'La version avec garniture de presse-étoupe en graphite pur',
          'end': 'Desserrer le fouloir de presse-étoupe et répéter la mise en service.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Attention : une fuite trop élevée ou inexistante de la garniture de presse-étoupe peut endommager la pompe.",
          'cite': ['Fuite trop élevée ou inexistante de la garniture']},
         {'text': "Pour la version avec garniture de presse-étoupe en graphite pur, le taux de fuite est au minimum de 10 cm³/min et au maximum de 20 cm³/min.",
          'cite': ['doit toujours présenter', '10 cm³/min', '20 cm³/min']},
         {'text': "Avant la mise en service, il faut serrer légèrement à la main les écrous du fouloir de presse-étoupe et contrôler au moyen d'une jauge d'épaisseur que le fouloir est logé perpendiculairement et centré ; après le remplissage de la pompe, une fuite doit se produire.",
          'cite': ['Avant la mise en service', "jauge d'épaisseur", 'une fuite doit se produire']},
         {'text': "Le réglage se poursuit après cinq minutes de fonctionnement. Avertissement, risque de blessures : ne pas toucher les pièces tournantes sans protection et, lorsque le groupe motopompe est en marche, effectuer les travaux sur la pompe avec la plus grande précaution.",
          'cite': ['Après cinq minutes de', 'Risque de blessures', 'Ne pas toucher les pièces tournantes', 'effectuer avec la plus grande précaution']},
         {'text': "Pour réduire le taux de fuite, il faut serrer les écrous du fouloir de presse-étoupe d'un sixième de tour puis observer le taux de fuite pendant cinq minutes, et répéter ces deux opérations tant que la fuite est trop élevée, jusqu'à atteindre le taux minimum.",
          'cite': ["d'un sixième de tour"]},
         {'text': "Si la fuite est trop faible, il faut desserrer légèrement les écrous du fouloir de presse-étoupe.",
          'cite': ['Fuite trop faible']},
         {'text': "En l'absence de fuite, il faut arrêter sans délai le groupe motopompe, desserrer le fouloir de presse-étoupe et répéter la mise en service.",
          'cite': ['Arrêter sans délai le groupe motopompe']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P11', 'doc': KSB, 'group': 'KSB-SURVEILLANCE', 'kind': 'factual',
     'question': "Quelle température maximale des paliers est admise en fonctionnement sur une pompe Etanorm ?",
     'segments': [
         {'page': 52, 'start': 'Pendant le fonctionnement, respecter et contrôler les points suivants', 'end': 'mesurée à l’extérieur sur le support de palier).'},
         {'page': 53, 'start': 'À la première mise en service', 'end': '(jusqu’à 48 h en fonction des conditions).'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "La température des paliers ne doit pas dépasser 90 °C, mesurée à l'extérieur sur le support de palier.",
          'cite': ['La température des paliers ne doit pas dépasser 90 °C']},
         {'text': "À la première mise en service, des températures élevées peuvent apparaître au niveau des roulements graissés en raison de la phase de rodage ; la température définitive n'est atteinte qu'après un certain temps de fonctionnement, jusqu'à 48 h selon les conditions.",
          'cite': ['phase de rodage']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P12', 'doc': KSB, 'group': 'KSB-JEUX', 'kind': 'table',
     'question': "Quel jeu entre roue et corps est autorisé pour une roue Etanorm en matériau C (1.4408) ?",
     'segments': [
         {'page': 53, 'start': 'Pour contrôler les jeux, démonter le mobile.', 'end': 'se réfèrent au diamètre de roue.'},
         {'table': 'P53-TAB01', 'rows': None}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour une roue en matériau C (1.4408/ A743 GR CF8M), le jeu autorisé est de 0,5 mm à l'état neuf et de 1,5 mm au maximum.",
          'cite': ['C (1.4408/ A743 GR CF8M) | 0,5 mm', '| Neuf | Maximum']},
         {'text': "Si le jeu autorisé est dépassé, une bague 502.1 et/ou 502.2 neuve doit être montée ; les jeux indiqués se réfèrent au diamètre de roue et leur contrôle nécessite de démonter le mobile.",
          'cite': ['une bague 502.1']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P13', 'doc': KSB, 'group': 'KSB-ELECTRIQUE', 'kind': 'table',
     'question': "Quel temps faut-il régler sur le relais temporisé étoile-triangle d'un groupe motopompe Etanorm avec un moteur de 37 kW ?",
     'segments': [
         {'page': 38, 'start': '5.8.1 Réglage du relais temporisé', 'end': 'possible.'},
         {'table': 'P38-TAB01', 'rows': None}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour une puissance moteur supérieure à 30 kW, le temps à régler sur le relais temporisé en démarrage étoile-triangle est inférieur à 5 s.",
          'cite': ['> 30 | < 5', '[kW] | [s]']},
         {'text': "Les temps de commutation entre étoile et triangle doivent être aussi courts que possible, car des temps trop longs peuvent endommager la pompe ou le groupe motopompe.",
          'cite': ['Les temps de commutation entre étoile et triangle']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P14', 'doc': KSB, 'group': 'KSB-COUPLES', 'kind': 'table',
     'question': "Quel couple de serrage appliquer sur les vis M12 de fixation de la pompe Etanorm sur le socle ?",
     'segments': [{'table': 'P70-TAB01', 'rows': list(range(0, 7))}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Pour la position 1 (pompe sur socle), le couple de serrage d'un filetage M12 est de 30 Nm.",
          'cite': ['1 | M12 | 30 | Pompe sur socle', '[Nm]']}],
         'clarification_question': '', 'missing_information': ''}},

    {'id': 'P15', 'doc': KSB, 'group': 'KSB-INCIDENTS', 'kind': 'table',
     'question': "Quelles causes possibles le tableau des incidents de l'Etanorm donne-t-il pour une température du palier trop élevée, et quels remèdes ?",
     'segments': [
         {'page': 73, 'start': 'AVERTISSEMENT', 'end': 'H Montée de température non autorisée dans la pompe'},
         {'table': 'P74-TAB01', 'rows': list(range(9, 19))},
         {'page': 73, 'start': '19 Faire chuter la pression', 'end': '20 Prendre contact avec le fabricant.'}],
     'target': {'status': 'answered', 'claims': [
         {'text': "Avertissement, risque de blessures : pour tous les travaux destinés à supprimer les dysfonctionnements, il faut respecter les consignes de la notice de service et/ou de la documentation du fabricant des accessoires concernés.",
          'cite': ['Risque de blessures', 'Pour tous les travaux destinés à supprimer']},
         {'text': "La note 19 de la colonne des remèdes demande de faire chuter la pression à l'intérieur de la pompe avant d'intervenir sur les pièces sous pression.",
          'cite': ['19 Faire chuter la pression']},
         {'text': "Dans le tableau des incidents, la colonne D correspond à une température du palier trop élevée.",
          'cite': ['D Température du palier trop élevée']},
         {'text': "Groupe motopompe mal aligné : aligner le groupe motopompe.",
          'cite': ['Groupe motopompe mal aligné']},
         {'text': "Pompe soumise à des contraintes inadmissibles ou vibrations de résonance dans la tuyauterie : contrôler les raccords des tuyauteries et la fixation de la pompe ; si nécessaire, rapprocher les colliers de serrage et fixer les tuyauteries au moyen d'éléments amortissant les vibrations.",
          'cite': ['vibrations de résonance', 'éléments amortissant les vibrations']},
         {'text': "Poussée axiale trop élevée : nettoyer les orifices de décharge sur la roue et remplacer les bagues d'usure ; la note 20 associée à cette cause demande de prendre contact avec le fabricant.",
          'cite': ['Poussée axiale trop élevée', '20 Prendre contact avec le fabricant']},
         {'text': "Trop peu ou trop de lubrifiant ou lubrifiant mal approprié : ajouter du lubrifiant, en réduire la quantité ou le remplacer.",
          'cite': ['Trop peu ou trop de lubrifiant']},
         {'text': "Écartement de l'accouplement non respecté : corriger l'écartement suivant le plan d'installation.",
          'cite': ["Écartement de l'accouplement non respecté"]},
         {'text': "Débit insuffisant : augmenter le débit minimum.",
          'cite': ['Débit insuffisant']}],
         'clarification_question': '', 'missing_information': ''}},
]

# Partition par GROUPE (jamais par exemple). Choix fait avant toute expérience d'entraînement ; le test est GELÉ.
SPLITS = {
    'train': ['LS-ISOLEMENT', 'LS-ENTRETIEN-COURANT', 'LS-GRAISSAGE', 'LS-DEPANNAGE', 'LS-ACCOUPLEMENT',
              'LS-ROULEMENTS', 'KSB-LUBRIFICATION', 'KSB-COUPLES', 'KSB-INCIDENTS'],
    'validation': ['LS-STOCKAGE', 'KSB-SURVEILLANCE', 'KSB-ELECTRIQUE'],
    'test': ['LS-COUPLES', 'KSB-PRESSE-ETOUPE', 'KSB-JEUX'],
}
