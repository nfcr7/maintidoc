# Tâche 8.1 — journal de relecture des 29 cibles

Méthode : pour chaque exemple, lecture des unités transmises (show_examples.py) et comparaison de chaque affirmation (valeurs, unités, conditions, modèles) au texte cité ; tableaux douteux comparés au rendu PDF. Relecteur : Claude (assistant) seul — pas encore de relecture humaine indépendante.

| ID | Partition | Type | Statut | Verdict |
|---|---|---|---|---|
| M01 | train | procedure | answered | Conforme. 5 affirmations, chacune présente mot pour mot ou reformulée sans changement de valeur (500 V, 30/50 V, 1 MΩ, 60 s, 10 MΩ). Passage « stockage » transmis comme distracteur, non cité. |
| M02 | train | procedure | answered | Conforme. « Cette valeur » de la source renvoie aux 10 MΩ de l’unité précédente (transmise). Le cas « aspersions d’eau… » non repris car hors question. |
| M03 | validation | clarification | needs_clarification | Conforme. 8 mois : grade 2 → ligne R2 (regraissage), grade 3 → ligne R1 (sans regraissage) : vraie ambiguïté. Tableau vérifié sur le rendu PDF (audit/renders/ls4850_p06_storage_table.png). |
| M04 | validation | table | answered | Conforme. 18 mois, grade 3 → « supérieure à 1 an inférieure à 2 ans » (R2). |
| M05 | train | factual | answered | Conforme (« tous les six mois », nota humidité). |
| M06 | train | procedure | answered | Conforme. Le paragraphe « sans graisseur » (50 %) est un distracteur ; la cible donne 30 % (avec graisseur). |
| M07 | train | absent | insufficient_evidence | Conforme. La quantité n’est pas dans les unités ; elles renvoient à la plaque signalétique. Remarque : un LSES ≤ 225 est graissé à vie en standard ; la question précise « équipé de graisseurs » (§ 3.1.3). |
| M08 | train | table | answered | Conforme (ligne R2, cellule « Incident » présente). Les lignes suivantes ont une cellule Incident fusionnée vide : non utilisées comme réponse. |
| M09 | test | clarification | needs_clarification | Conforme. M8 : acier 10 N.m, laiton 6 N.m ; unité N.m citée depuis le titre du tableau (unité texte). |
| M10 | test | table | answered | Conforme. Laiton M10 = 12 N.m. |
| M11 | test | table | answered | Conforme. Type 132 → M7, 10 N.m ± 5 % ; l’en-tête réel du tableau est dans la ligne R1 (artefact d’extraction), cité pour l’unité. |
| M12 | test | absent | insufficient_evidence | Conforme après correction (2e citation ajoutée). Le couple de la planchette existe dans le manuel (p. 15) mais PAS dans les unités transmises : insufficient_evidence au sens « absent du contexte ». |
| M13 | train | factual | answered | Corrigé à la relecture : la 2e affirmation cite maintenant aussi l’unité P3 (« si la déviation dépasse 0,05 mm »). |
| M14 | train | procedure | answered | Conforme (80 à 100 °C, chalumeau/bain d’huile proscrits). |
| P01 | train | table | answered | Conforme. La note 8 (« Au moins une fois par an ») est rattachée à l’appel « 8) » de la ligne R2. |
| P02 | train | table | answered | Conforme. Unité « [L] » (ligne R1, artefact : unités sur une ligne séparée) citée. En-tête tronqué « iamètre » conservé tel quel (entrée identique à la production). |
| P03 | train | procedure | answered | Conforme. La fin de la phrase « … de liquides nuisibles à la santé » est hors de l’unité (colonne gauche) ; la cible ne la reprend pas mot pour mot. |
| P04 | train | partial | answered | Corrigé à la relecture : affirmation « point de figeage -15 °C pour C 46/CL 46/CLP 46 » retirée (cellule Désignation fusionnée, vide sur cette ligne). Statut answered + détail manquant (règle 3 du prompt). |
| P05 | train | table | answered | Conforme. 60 → 6312 2Z C3, 20 g. |
| P06 | train | clarification | needs_clarification | Conforme. Diamètre 50 : huile 0,40 L par support de palier / graisse 12 g par palier : le type de lubrification décide. |
| P07 | train | procedure | answered | Conforme. |
| P08 | train | absent | insufficient_evidence | Conforme. 45 absent du tableau : aucune interpolation. |
| P09 | test | table | answered | Conforme (10 et 20 cm³/min). |
| P10 | test | procedure | answered | Corrigé à la relecture : « Avant la mise en service » (étiquette de marge) et « risque de blessures » (mot signal) retirés car absents des unités transmises (perdus à l’extraction). |
| P11 | validation | factual | answered | Conforme (90 °C mesurés à l’extérieur du support de palier ; rodage jusqu’à 48 h). |
| P12 | test | table | answered | Conforme. Matériau C : neuf 0,5 mm, maximum 1,5 mm ; sous-en-tête Neuf/Maximum en ligne R1 cité. |
| P13 | validation | table | answered | Conforme. 37 kW > 30 kW → < 5 s. |
| P14 | train | table | answered | Conforme. Position 1 « Pompe sur socle » M12 → 30 Nm. La ligne position 2 M12 (30 Nm, remarque vide par cellule fusionnée) n’est pas utilisée. |
| P15 | train | table | answered | Corrigé à la relecture : remède de la ligne « contraintes / résonance » complété. Les 6 lignes cochées en D des unités transmises sont toutes reprises ; aucune ligne non cochée en D n’est citée. |
