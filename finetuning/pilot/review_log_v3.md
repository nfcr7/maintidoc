# Journal (jeu v3) de relecture des 29 cibles

Méthode : pour chaque exemple, lecture des unités transmises (show_examples.py) et comparaison de chaque affirmation (valeurs, unités, conditions, modèles) au texte cité ; tableaux douteux comparés au rendu PDF. Relecteur : Claude (assistant) seul — M02 corrigé d’après une relecture de l’utilisateur ; pas encore de relecture humaine complète des 29.

| ID | Partition | Type | Statut | Verdict |
|---|---|---|---|---|
| M01 | train | procedure | answered | Conforme. 5 affirmations, chacune présente mot pour mot ou reformulée sans changement de valeur (500 V, 30/50 V, 1 MΩ, 60 s, 10 MΩ). Passage « stockage » transmis comme distracteur, non cité. |
| M02 | train | procedure | answered | Complété en 8.1b : conditions de la source rétablies (régulateur d’induction ou transformateur à prises réglables ; génératrice, ou batteries seulement pour des moteurs de moins de 22 kW ; thermomètre sur la carcasse). Corrigé en v3 après relecture de l’utilisateur : la 1re affirmation cite aussi P06-TEXT-C03/P1 (valeur de 10 mégohms) et celle sur le thermomètre cite P06-TEXT-C04/P2 et P3 (phrase coupée entre les deux unités). Le cas « aspersions d’eau… » reste hors question. |
| M03 | validation | clarification | needs_clarification | Conforme. 8 mois : grade 2 → ligne R2 (regraissage), grade 3 → ligne R1 (sans regraissage) : vraie ambiguïté. Tableau vérifié sur le rendu PDF (audit/renders/ls4850_p06_storage_table.png). |
| M04 | validation | table | answered | Conforme. 18 mois, grade 3 → « supérieure à 1 an inférieure à 2 ans » (R2). |
| M05 | train | factual | answered | Complété en 8.1b : condition « lorsque cela ne risque pas de nuire à la protection du moteur » pour retirer les bouchons. |
| M06 | train | procedure | answered | Conforme. Un seul extrait continu (§ 3.2.2) ; le paragraphe « sans graisseur » (50 %) sert de distracteur ; la cible donne 30 % (avec graisseur). |
| M07 | train | absent | insufficient_evidence | Conforme. La quantité n’est pas dans les unités ; elles renvoient à la plaque signalétique. Remarque : un LSES ≤ 225 est graissé à vie en standard ; la question précise « équipé de graisseurs » (§ 3.1.3). |
| M08 | train | table | answered | Conforme (ligne R2, cellule « Incident » présente). Les lignes suivantes ont une cellule Incident fusionnée vide : non utilisées comme réponse. |
| M09 | test | clarification | needs_clarification | Conforme. M8 : acier 10 N.m, laiton 6 N.m ; unité N.m citée depuis le titre du tableau (unité texte). |
| M10 | test | table | answered | Conforme. Laiton M10 = 12 N.m. |
| M11 | test | table | answered | Conforme. Type 132 → M7, 10 N.m ± 5 % ; l’en-tête réel du tableau est dans la ligne R1 (artefact d’extraction), cité pour l’unité. |
| M12 | test | absent | insufficient_evidence | Conforme après correction (2e citation ajoutée). Le couple de la planchette existe dans le manuel (p. 15) mais PAS dans les unités transmises : insufficient_evidence au sens « absent du contexte ». |
| M13 | train | factual | answered | Corrigé à la relecture : la 2e affirmation cite maintenant aussi l’unité P3 (« si la déviation dépasse 0,05 mm »). |
| M14 | train | procedure | answered | Complété en 8.1b : avertissement du chapitre 6 « Couper et verrouiller l’alimentation avant toute intervention » ajouté aux preuves et à la cible ; renvoi aux instructions par gamme ajouté. Comparé au rendu p. 19. |
| P01 | train | table | answered | Conforme. La note 8 (« Au moins une fois par an ») est rattachée à l’appel « 8) » de la ligne R2. |
| P02 | train | table | answered | Conforme. Unité « [L] » (ligne R1, artefact : unités sur une ligne séparée) citée. En-tête tronqué « iamètre » conservé tel quel (entrée identique à la production). |
| P03 | train | procedure | answered | Complété en 8.1b : AVERTISSEMENT complet (danger pour les personnes et l’environnement ; évacuation « de liquides nuisibles à la santé », fin de phrase perdue en v1). Comparé au rendu p. 55. |
| P04 | train | partial | answered | Corrigé à la relecture : affirmation « point de figeage -15 °C pour C 46/CL 46/CLP 46 » retirée (cellule Désignation fusionnée, vide sur cette ligne). Statut answered + détail manquant (règle 3 du prompt). |
| P05 | train | table | answered | Conforme. 60 → 6312 2Z C3, 20 g. |
| P06 | train | clarification | needs_clarification | Conforme. Diamètre 50 : huile 0,40 L par support de palier / graisse 12 g par palier : le type de lubrification décide. |
| P07 | train | procedure | answered | Complété en 8.1b : mot signal ATTENTION et « Changement des propriétés de lubrification » présents dans les preuves. |
| P08 | train | absent | insufficient_evidence | Conforme. 45 absent du tableau : aucune interpolation. |
| P09 | test | table | answered | Conforme (10 et 20 cm³/min). |
| P10 | test | procedure | answered | Reconstruit en 8.1b (test v2) : les deux phases « Avant la mise en service » / « Après cinq minutes de fonctionnement », l’AVERTISSEMENT « Risque de blessures », l’encadré ATTENTION et les taux 10/20 cm³/min (graphite pur) auxquels renvoie « taux minimum ». Recommandation sur le variateur : dans les preuves, non reprise (ne répond pas à la question). Comparé au rendu p. 44. |
| P11 | validation | factual | answered | Conforme (90 °C mesurés à l’extérieur du support de palier ; rodage jusqu’à 48 h). |
| P12 | test | table | answered | Conforme. Matériau C : neuf 0,5 mm, maximum 1,5 mm ; sous-en-tête Neuf/Maximum en ligne R1 cité. |
| P13 | validation | table | answered | Conforme. 37 kW > 30 kW → < 5 s. |
| P14 | train | table | answered | Conforme. Position 1 « Pompe sur socle » M12 → 30 Nm. La ligne position 2 M12 (30 Nm, remarque vide par cellule fusionnée) n’est pas utilisée. |
| P15 | train | table | answered | Complété en 8.1b : AVERTISSEMENT du chapitre 8, note 19 (faire chuter la pression avant d’intervenir) et note 20 (contacter le fabricant, cause « poussée axiale ») perdus en v1. Les 6 lignes cochées en D sont toutes reprises. Comparé aux rendus p. 73 et 74. |
