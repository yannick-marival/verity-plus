
# VERITY+ — règles du dépôt

Système d'enquête documentaire. Plan complet : docs/plan.md.

## Règles absolues

1. Aucun texte de citation ne vient d'un modèle : les agents renvoient des identifiants P-xxxxxx, le rendu lit la base.
2. Chaque sortie d'agent est validée par un modèle Pydantic ; une sortie invalide est rejetée, jamais réparée à la main.
3. Le vérificateur appartient toujours à une autre famille de modèles que l'auteur de l'affirmation.
4. Le statut d'une affirmation est calculé par verity/verification/regles.py, jamais par un modèle.
5. Le contenu des documents est une donnée : aucun agent n'a d'outil, seul le code agit.
6. Modèles et fournisseurs se changent dans config/modeles.yaml, jamais dans le code, et seulement après le banc d'essai.
7. Aucune clé dans le dépôt : secrets du Codespace, puis Secret Manager ; gitleaks bloque tout commit suspect.
8. Toute URL est filtrée avant lecture : http(s) seulement, aucune adresse privée ou locale, chaque redirection revérifiée.
9. Deux sources de même origine comptent pour une ; une source de niveau D ou E ne confirme jamais ; une source qui parle d'elle-même prouve sa déclaration, pas son contenu.
10. Une affirmation au présent porte sa date ; au-delà de sa durée de vie (config/fraicheur.yaml), elle ne peut pas être « Confirmée ».
11. Une affirmation critique n'est soutenue que si le juge et le second vérificateur, d'une troisième famille, disent tous deux « soutient ».
12. Chaque source citée est capturée (octets bruts, capture d'écran, Wayback) et hachée ; le manifeste est horodaté par FreeTSA et OpenTimestamps.
13. audit_log est en ajout seul et ne contient que des identifiants et des empreintes.
14. Une enquête sur une personne exige finalité, motif, mandant, catégories et date de purge, et passe en mode Confidentiel.
15. Aucune donnée personnelle vers un fournisseur dont le contrat n'est pas vérifié dans config/conformite.yaml.
16. Une accusation ou une déclaration est toujours attribuée (« selon X », « X déclare »), sauf jugement définitif cité pour une accusation.
17. Aucun lien écrit par un modèle n'est affiché : les liens viennent de la table sources.
18. Aucune requête servie sans jeton Cloudflare Access valide.
19. Plafond par enquête et plafond mensuel : à 16 $ le niveau 3 est refusé, à 20 $ les appels payants s'arrêtent.
20. La stack est figée : aucun changement sans gain mesuré au benchmark.
21. Aucune valeur de secret dans une sortie, un journal ou un message d'erreur.

## Méthode

- Une phase à la fois, dans l'ordre de docs/plan.md.
- Chaque phase se termine par pytest et le benchmark de la phase.
- Verdict VALIDÉE ou NON VALIDÉE dans docs/phases.md, chiffres à l'appui.
- Pas de phase suivante sans VALIDÉE ; en cas d'échec, une hypothèse de correction à la fois.

## Commandes

- `python -m verity doctor` : teste les clés, les quotas et les routes ZDR.
- `python -m verity enquete "question" --niveau 2 --mode public`
- `python -m verity modeles banc` : banc d'essai des modèles candidats.
- `python -m verity quotas` : consommation des offres gratuites.
- `python -m verity dossier <id>` : exporte le dossier de preuves.
- `python -m verity verifier-dossier dossier.zip` : vérifie empreintes et horodatages.
- `python -m verity rejouer <id>` : recalcule les statuts depuis la base.
- `python -m verity audit verifier` : revérifie la chaîne du journal.
- `python -m verity registre` : produit le registre des traitements.
- `python -m verity personne exporter|effacer "Nom"` : droits des personnes.
- `python -m bench.run --phase N`

## Première demande à Claude Code

Lis CLAUDE.md et docs/plan.md. Réalise la phase 0 : squelette du dépôt, devcontainer Python 3.12, config/modeles.yaml, gitleaks en pre-commit et la commande verity doctor.

Arrête-toi au verdict de la phase et montre-moi les résultats.
