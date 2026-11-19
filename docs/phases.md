# VERITY+ — verdicts des phases

## Phase 0 — Comptes et squelette

**Verdict : NON VALIDÉE** (18.11.2026)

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

### Diagnostic

Les douze fournisseurs sont à l'état `absent` : aucun secret n'est défini dans le
Codespace. Le code de doctor n'est pas en cause : les 34 tests simulent chaque
fournisseur et passent, sans aucun appel réseau.

La route `ablitere` (abliteration.ai) est refusée parce que son ZDR ne se vérifie pas par
API. C'est voulu : elle sert en phase 9 et son contrat sera consigné dans
`config/conformite.yaml` en phase 8. Elle ne compte pas dans le critère de la phase 0.

### Hypothèse de correction (une seule)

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

## Verdict phase 0 : VALIDÉE (19 novembre 2026)
- Fournisseurs exigés qui répondent : 12/12 (100 %), commit 9599ff1
- Routes confidentielles : 9/10 ; ablitere refusée comme prévu, contrat à consigner en phase 8
- Tests : 57 réussis ; aucune valeur de secret dans la sortie du doctor
- gitleaks : pre-commit réussi, CI au vert sur tout l'historique
- Double authentification activée, codes de secours rangés hors ligne
- Incident : clé Refuseless exposée dans une sortie, révoquée puis remplacée ; doctor corrigé, test ajouté
