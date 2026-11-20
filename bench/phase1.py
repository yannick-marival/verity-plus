"""Benchmark de la phase 1 — socle documentaire.

Critère du plan : « sur 20 questions, au moins 95 % des sources complètes (URL,
dates, empreinte, extraits, en-têtes), aucun extrait orphelin et une chaîne
d'audit vérifiée ».

Source complète (précision du 19.11.2026) : url et final_url, retrieved_at,
http_status, http_headers, sha256 et au moins un extrait. published_at et
modified_at ne sont pas exigés : leur taux de présence est rapporté.

Extrait orphelin : extrait dont la source manque, dont la capture « texte »
manque ou ne correspond pas à son empreinte, ou dont le texte n'est pas
exactement texte[char_start:char_end] du texte stocké dans R2. Les octets
bruts de chaque source sont aussi relus dans R2 et rehachés.

Verdict (précision du 20.11.2026) : fondé uniquement sur des relectures par une
connexion neuve, ouverte après la fermeture de celle de la collecte, et sur le
code de sortie de `python -m verity audit verifier`.

Le benchmark écrit dans la base principale (NEON_DATABASE_URL) et dans R2 ;
les enquêtes restent consultables et se purgent avec verity.conformite.purge.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from verity import config, db
from verity.collecte.capture import client_web
from verity.collecte.lecture import LecteurJina
from verity.collecte.moteurs import Moteurs
from verity.collecte.pipeline import DRAPEAU_HORS_CAPTURE, N_PAR_DEFAUT, collecter
from verity.collecte.r2 import R2
from verity.securite import journal

RACINE = config.RACINE
QUESTIONS = RACINE / "bench" / "questions" / "phase1.yaml"
SEUIL_COMPLETES = 95.0


def charger_questions(chemin: Path = QUESTIONS) -> list[dict]:
    qs = yaml.safe_load(chemin.read_text(encoding="utf-8"))["questions"]
    if len(qs) != 20 or len({q["id"] for q in qs}) != 20:
        raise ValueError("20 questions d'identifiants distincts attendues")
    return qs


def pct(a: int, b: int) -> float:
    return round(100 * a / b, 1) if b else 0.0


def controler(cx, r2: R2, invs: list) -> dict:
    """Complétude, extraits orphelins et empreintes, relus depuis la base et R2."""
    sources = cx.execute("""
        select s.id, s.url, s.final_url, s.retrieved_at, s.http_status, s.http_headers, s.sha256, s.r2_key,
               s.published_at, s.modified_at, s.flags, s.domain,
               (select count(*) from passages p where p.source_id = s.id) as n_passages
        from sources s where s.investigation_id = any(%s) order by s.id""", (invs,)).fetchall()
    incompletes: list[dict] = []
    brut_ko: list[int] = []
    for sid, url, final, quand, statut, entetes, sha, cle, pub, mod, flags, dom, n in sources:
        manque = [nom for nom, ok in (("url", bool(url)), ("final_url", bool(final)), ("retrieved_at", quand is not None),
                                      ("http_status", statut is not None), ("http_headers", bool(entetes)),
                                      ("sha256", bool(sha) and len(sha) == 64), ("extraits", n >= 1)) if not ok]
        if manque:
            incompletes.append({"source_id": sid, "domaine": dom, "manque": manque})
        if hashlib.sha256(r2.lire(cle)).hexdigest() != sha:
            brut_ko.append(sid)

    # Extraits : chaque texte stocké est relu une fois.
    orphelins: list[dict] = []
    n_passages = 0
    textes = cx.execute("""
        select s.id, c.location, c.sha256 from sources s
        left join captures c on c.source_id = s.id and c.kind = 'texte'
        where s.investigation_id = any(%s)""", (invs,)).fetchall()
    for sid, cle, sha in textes:
        ps = cx.execute("select id, text, char_start, char_end from passages where source_id = %s order by ordinal",
                        (sid,)).fetchall()
        n_passages += len(ps)
        if cle is None:
            orphelins += [{"passage_id": p[0], "raison": "capture_texte_absente"} for p in ps]
            continue
        octets = r2.lire(cle)
        if hashlib.sha256(octets).hexdigest() != sha:
            orphelins += [{"passage_id": p[0], "raison": "texte_altere"} for p in ps]
            continue
        texte = octets.decode("utf-8")
        orphelins += [{"passage_id": pid, "raison": "position_fausse"}
                      for pid, t, a, z in ps if texte[a:z] != t]
    sans_source = cx.execute("select count(*) from passages p left join sources s on s.id = p.source_id "
                             "where s.id is null").fetchone()[0]
    orphelins += [{"passage_id": None, "raison": "source_absente"}] * sans_source

    n = len(sources)
    return {
        "sources": n,
        "sources_completes": n - len(incompletes),
        "sources_completes_pct": pct(n - len(incompletes), n),
        "incompletes": incompletes[:20],
        "octets_bruts_rehaches_ko": brut_ko,
        "extraits": n_passages,
        "extraits_orphelins": len(orphelins),
        "orphelins": orphelins[:20],
        "published_at_pct": pct(sum(s[8] is not None for s in sources), n),
        "modified_at_pct": pct(sum(s[9] is not None for s in sources), n),
        "textes_hors_capture": sum(DRAPEAU_HORS_CAPTURE in (s[10] or []) for s in sources),
        "textes_hors_capture_domaines": sorted({s[11] for s in sources if DRAPEAU_HORS_CAPTURE in (s[10] or [])}),
    }


def audit_verifier() -> dict:
    """Code de sortie et sortie de `python -m verity audit verifier --json`."""
    r = subprocess.run([sys.executable, "-m", "verity", "audit", "verifier", "--json"], cwd=RACINE,
                       capture_output=True, text=True, timeout=600)
    try:
        sortie = json.loads(r.stdout)
    except json.JSONDecodeError:
        sortie = (r.stdout + r.stderr).strip()[-500:]
    return {"code": r.returncode, "sortie": sortie}


def phase1(pytest_resultats) -> dict:
    qs = charger_questions()
    cfg = config.charger()
    cx = db.connecter(db.url_depuis_env())
    db.preparer(cx)
    r2 = R2.depuis_env(os.environ)
    lecteur = LecteurJina((os.environ.get("JINA_API_KEY") or "").strip(), cfg.fournisseurs["jina"].base_url)
    moteurs = Moteurs(cfg)
    web = client_web()
    debut = datetime.now(timezone.utc)

    bilans = []
    for q in qs:
        b = collecter(cx, r2, lecteur, moteurs, web, q["question"], n_par_moteur=N_PAR_DEFAUT, actor="bench")
        bilans.append((q, b))
        d = b.en_dict()
        print(f"{q['id']} : {d['sources']} sources, {d['echecs']} échecs, {d['doublons']} doublons", flush=True)

    invs = [b.investigation_id for _, b in bilans]
    cx.close()
    # Le verdict ne lit que par une connexion neuve : ce qui n'est pas validé
    # en base n'existe pas pour lui.
    neuve = db.connecter(db.url_depuis_env())
    try:
        ctrl = controler(neuve, r2, invs)
        enquetes_relues = neuve.execute("select count(*) from investigations where id = any(%s)",
                                        (invs,)).fetchone()[0]
        chaine = journal.verifier(neuve)
    finally:
        neuve.close()
    audit = audit_verifier()

    tentatives = [t for _, b in bilans for t in b.tentatives]
    par_dom: dict[str, Counter] = defaultdict(Counter)
    for t in tentatives:
        par_dom[t.domaine]["tentatives"] += 1
        if t.echec:
            par_dom[t.domaine]["echecs"] += 1
            par_dom[t.domaine][t.code] += 1
    echecs_domaines = sorted(
        ({"domaine": d, "tentatives": c["tentatives"], "echecs": c["echecs"], "taux_pct": pct(c["echecs"], c["tentatives"]),
          "codes": {k: v for k, v in c.items() if k not in ("tentatives", "echecs")}}
         for d, c in par_dom.items() if c["echecs"]),
        key=lambda x: (-x["echecs"], x["domaine"]))
    ok = [t for t in tentatives if t.code == "ok"]
    tests = pytest_resultats()

    critere_completes = ctrl["sources_completes_pct"] >= SEUIL_COMPLETES and ctrl["sources"] > 0
    critere_orphelins = ctrl["extraits_orphelins"] == 0 and not ctrl["octets_bruts_rehaches_ko"]
    critere_relues = enquetes_relues == len(qs)
    # La chaîne compte si la commande du dépôt la juge intacte et si elle n'est pas vide.
    critere_audit = audit["code"] == 0 and chaine.ok and chaine.lignes > 0
    return {
        "phase": 1,
        "debut": debut.isoformat(timespec="seconds"),
        "fin": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "questions": len(qs),
        "enquetes": [str(i) for i in invs],
        "urls_tentees": len(tentatives),
        "doublons_exacts": sum(t.code == "doublon" for t in tentatives),
        "echecs": sum(t.echec for t in tentatives),
        "echecs_pct": pct(sum(t.echec for t in tentatives), len(tentatives)),
        "echecs_par_code": dict(Counter(t.code for t in tentatives if t.echec).most_common()),
        "echecs_par_domaine": echecs_domaines,
        "echecs_moteurs": {q["id"]: b.echecs_moteurs for q, b in bilans if b.echecs_moteurs},
        "origine_published_at": dict(Counter(t.origine_publication or "absente" for t in ok).most_common()),
        "origine_modified_at": dict(Counter(t.origine_modification or "absente" for t in ok).most_common()),
        **ctrl,
        "relecture": "connexion neuve, après fermeture de la connexion de collecte",
        "enquetes_relues": enquetes_relues,
        "chaine_audit": chaine.en_dict(),
        "audit_verifier": audit,
        "pytest": tests,
        "critere_enquetes_relues": critere_relues,
        "critere_sources_completes": critere_completes,
        "critere_aucun_orphelin": critere_orphelins,
        "critere_chaine_audit": critere_audit,
        "verdict": "VALIDÉE" if (critere_relues and critere_completes and critere_orphelins and critere_audit
                                 and tests["code"] == 0) else "NON VALIDÉE",
    }
