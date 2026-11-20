# VERITY+ — verdicts des phases

## Phase 0 — Comptes et squelette

**Verdict : VALIDÉE** (19.11.2026)

- Fournisseurs exigés qui répondent : 12/12 (100 %), commit 9599ff1
- Routes confidentielles : 9/10 ; ablitere refusée comme prévu, contrat à consigner en phase 8
- Tests : 57 réussis ; aucune valeur de secret dans la sortie du doctor
- gitleaks : pre-commit réussi, CI au vert sur tout l'historique
- Double authentification : reportée à la fin, cases à cocher au fur et à mesure
- Incident : clé Refuseless exposée dans une sortie, révoquée puis remplacée ; doctor corrigé, test ajouté

### Premier passage : NON VALIDÉE (18.11.2026)

Critère du plan : « 100 % des fournisseurs répondent et gitleaks ne trouve aucun secret ».

| Mesure | Résultat | Seuil | État |
|---|---|---|---|
| Fournisseurs exigés en phase 0 qui répondent (`python -m verity doctor`) | 0/12 (0 %) | 12/12 (100 %) | échec |
| gitleaks, historique git | 0 secret | 0 | OK |
| gitleaks, arbre de travail (`--no-git`) | 0 secret | 0 | OK |
| gitleaks bloque un faux jeton (test) | détecté | détecté | OK |
| pytest | 34/34 verts | 100 % | OK |
| Routes du mode Confidentiel avec hébergeur ZDR (API publique OpenRouter) | 9/10 | — | information |

Commande : `python -m bench.run --phase 0`.

#### Diagnostic

Les douze fournisseurs sont à l'état `absent` : aucun secret n'est défini dans le
Codespace. Le code de doctor n'est pas en cause : les 34 tests simulent chaque
fournisseur et passent, sans aucun appel réseau.

La route `ablitere` (abliteration.ai) est refusée parce que son ZDR ne se vérifie pas par
API. C'est voulu : elle sert en phase 9 et son contrat sera consigné dans
`config/conformite.yaml` en phase 8. Elle ne compte pas dans le critère de la phase 0.

#### Hypothèse de correction (une seule)

Créer les douze comptes et ranger leurs clés dans les secrets du Codespace :

ANTHROPIC_API_KEY, GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY,
DEEPINFRA_API_KEY, REFUSELESS_API_KEY, TAVILY_API_KEY, EXA_API_KEY, JINA_API_KEY,
OPENALEX_API_KEY, NEON_DATABASE_URL, CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID,
CLOUDFLARE_ACCESS_KEY_ID, CLOUDFLARE_SECRET_ACCESS_KEY, CLOUDFLARE_BUCKET_NAME,
CLOUDFLARE_ENDPOINT_URL.

Relever aussi la `base_url` de Refuseless dans sa console et la noter dans
`config/modeles.yaml`. Reconstruire ensuite le Codespace et relancer
`python -m bench.run --phase 0`.

### Double authentification (à cocher à la main)

- [ ] GitHub
- [ ] Google (AI Studio, puis Cloud)
- [ ] Cloudflare
- [ ] OpenRouter
- [ ] Anthropic
- [ ] DeepInfra
- [ ] Neon
- [ ] Groq, Tavily, Exa, Jina, OpenAlex, Refuseless (quand le service le propose)
- [ ] Codes de secours rangés hors ligne

## Phase 1 — Socle documentaire

**Verdict : VALIDÉE** (20.11.2026)

Critère du plan : « sur 20 questions, au moins 95 % des sources complètes (URL, dates,
empreinte, extraits, en-têtes), aucun extrait orphelin et une chaîne d'audit vérifiée ».

Commande : `python -m bench.run --phase 1` (20.11.2026, 00:33–00:42 UTC), puis
`python -m verity audit verifier`. Toutes les mesures du verdict sont relues par une
connexion neuve, ouverte après la fermeture de celle de la collecte. Résultats bruts :
`bench/resultats/phase1.json`.

| Mesure | Résultat | Seuil | État |
|---|---|---|---|
| pytest (branche de test Neon, connexion directe) | 171/171 réussis | 100 % | OK |
| Enquêtes relues par une connexion neuve | 20/20 | 20 | OK |
| Sources complètes | 186/186 (100 %) | ≥ 95 % | OK |
| Extraits orphelins | 0 sur 63 500 | 0 | OK |
| Octets bruts relus dans R2 et rehachés | 0 écart sur 186 | 0 | OK |
| `python -m verity audit verifier` | code 0, chaîne intacte, 340 lignes | code 0 | OK |
| Présence de published_at | 112/186 (60,2 %) | — | information |
| Présence de modified_at | 96/186 (51,6 %) | — | information |
| Écarts entre Jina et la capture (texte relu par Jina depuis l'URL) | 0/186 | — | information |
| URL tentées en échec | 52/240 (21,7 %) | — | information |
| Objets R2 sans ligne en base, après le banc | 0 sur 368 | — | information |

Base principale après le banc (connexion neuve) : 20 enquêtes, 186 sources, 63 500 extraits,
372 captures, 340 lignes d'audit.

Origine de published_at : JSON-LD 49, OpenAlex 30, Exa 11, meta citation 7, meta article 5,
balise time 5, meta datepublished 3, Tavily 1, Jina 1, absente 74.

Échecs par code : http_403 36, delai_depasse 10, http_404 3, http_401 1, http_402 1,
trop_gros 1. Aucun moteur en échec. 41 domaines touchés. Les plus touchés
(échecs/tentatives) : cairn.info 3/3 (délai), doi.org 3/6 (403), fr.wikipedia.org 3/3 (403),
de.wikipedia.org 2/2 (403), hdl.handle.net 2/6, nejm.org 2/2, news.sbb.ch 2/2,
onlinelibrary.wiley.com 2/2 (403) ; 33 autres domaines à 1 échec. Liste complète dans le JSON.

### Corrections de ce passage

- `db.connecter` ouvre les connexions en autocommit. Deux tests ont été ajoutés ; ils
  échouent sans autocommit (vérifié) et le second relit les données par une seconde connexion.
- Migration de la base principale relancée ; une connexion neuve voit 19 tables et 2 vues.
- Le verdict du banc se fonde sur une connexion neuve et sur le code de sortie de
  `verity audit verifier`, et exige un journal non vide.
- Purge R2 : 718 objets orphelins listés (364 bruts, 354 textes, 40 enquêtes des deux
  lancements annulés). Aucun n'avait de ligne en base. Les 718 ont été supprimés ; il en reste 0.

### Pistes pour plus tard (échecs de lecture, non traités)

- Wikipédia (403) : User-Agent conforme à sa politique, avec un moyen de contact.
- doi.org et éditeurs (403) : lire la version en libre accès indiquée par OpenAlex plutôt que doi.org.
- ipcc.ch (trop_gros) : limite de 20 Mo pour les PDF du GIEC.

### Premier passage : NON VALIDÉE (20.11.2026, 00:14 UTC)

Critère du plan : « sur 20 questions, au moins 95 % des sources complètes (URL, dates,
empreinte, extraits, en-têtes), aucun extrait orphelin et une chaîne d'audit vérifiée ».

Commande : `python -m bench.run --phase 1` (20.11.2026, 00:14–00:23 UTC), puis
`python -m verity audit verifier`. Résultats bruts : `bench/resultats/phase1.json`.

| Mesure | Résultat | Seuil | État |
|---|---|---|---|
| pytest (branche de test Neon, connexion directe) | 169/169 réussis | 100 % | OK |
| Sources complètes (mesurées dans la transaction du banc) | 183/183 (100 %) | ≥ 95 % | OK |
| Extraits orphelins | 0 sur 63 513 | 0 | OK |
| Octets bruts relus dans R2 et rehachés | 0 écart sur 183 | 0 | OK |
| Chaîne d'audit vérifiée par le banc, dans sa transaction | intacte, 341 lignes | intacte | OK |
| `python -m verity audit verifier` (base principale) | « schéma absent », code 2 | intacte | **échec** |
| Sources enregistrées dans la base principale après le banc | 0 (aucune table) | 183 | **échec** |
| Présence de published_at | 110/183 (60,1 %) | — | information |
| Présence de modified_at | 96/183 (52,5 %) | — | information |
| Écarts entre Jina et la capture (texte relu par Jina depuis l'URL) | 0/183 | — | information |
| URL tentées en échec | 56/241 (23,2 %) | — | information |

Origine de published_at : JSON-LD 50, OpenAlex 29, Exa 9, meta article 6, meta citation 7,
balise time 5, meta datepublished 3, Jina 1, absente 73.

Échecs par code : http_403 37, delai_depasse 9, http_404 4, http_500 2, http_401 1,
http_402 1, http_503 1, trop_gros 1 (ipcc.ch). Aucun moteur en échec.

Domaines les plus touchés (échecs/tentatives) : hdl.handle.net 4/6 (67 %), cairn.info 3/3
(délai), doi.org 3/7 (403), fr.wikipedia.org 3/3 (403), bfs.admin.ch 2/2 (404),
ensi.admin.ch 2/2, nejm.org 2/2, news.sbb.ch 2/2, onlinelibrary.wiley.com 2/2 (403) ;
32 autres domaines à 1 échec. Liste complète dans le JSON.

#### Correction apportée pendant ce passage

Premier lancement arrêté à Q1-20 : un texte lu contenait le caractère NUL, refusé par
Postgres. Le NUL est désormais retiré du texte avant découpage
(`verity/collecte/lecture.py`), test `test_caractere_nul_retire` ajouté. Question Q1-04
corrigée (« 13a mensilità AVS ») ; Q1-02, Q1-07 et Q1-15 étaient déjà correctes dans le fichier.

#### Diagnostic

Le banc a travaillé dans une seule transaction jamais validée. `db.preparer` lance un
`select` qui ouvre une transaction implicite (psycopg, autocommit désactivé) ; chaque
`cx.transaction()` suivant n'est plus qu'un point de sauvegarde. Aucun `commit()` n'a lieu,
et tout est annulé à la fermeture : schéma, enquêtes, sources, extraits et journal. Les
contrôles du banc lisaient cette même transaction, d'où leurs résultats au vert.
Les objets R2 des deux lancements sont restés, sans ligne en base qui les référence.

#### Hypothèse de correction (une seule)

Ouvrir les connexions en autocommit dans `db.connecter`, pour que chaque `cx.transaction()`
soit une vraie transaction validée. Ajouter un test qui relit les données par une seconde
connexion. Puis supprimer les objets R2 orphelins, relancer pytest et
`python -m bench.run --phase 1`, et terminer par `python -m verity audit verifier`.
