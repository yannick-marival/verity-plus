"""Collecte d'une question : recherche, capture, lecture, extraits, stockage.

Le code, pas un modèle, collecte et stocke (règle 5). Pour chaque URL trouvée :
  filtrage -> capture brute -> R2 brut/<enquête>/<sha256>
  -> texte tiré des octets capturés -> R2 texte/<enquête>/<sha256 du texte>
  -> dates, SimHash, extraits -> sources, captures, passages, search_hits
Aucune perte silencieuse : chaque échec (moteur ou page) va dans coverage et
dans audit_log, ce dernier ne recevant qu'une empreinte de l'URL et un code.
"""

from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import psycopg

from verity.collecte import r2 as r2mod
from verity.collecte.capture import Capture, EchecCapture, capturer, sans_fragment
from verity.collecte.filtrage import Resolveur, resoudre_systeme
from verity.collecte.lecture import EchecLecture, LecteurJina, Texte, corps_decode, jeu_caracteres, nature
from verity.collecte.moteurs import FAMILLE, TYPE_SOURCE, EchecRecherche, Moteurs, Resultat
from verity.documents import dates as dates_mod
from verity.documents.empreintes import DISTANCE_MAX, distance, sha256, signe, simhash
from verity.documents.extraits import Extrait, decouper
from verity.securite import journal

N_PAR_DEFAUT = {"tavily": 5, "exa": 5, "openalex": 3}
DRAPEAU_HORS_CAPTURE = "texte_hors_capture"
TYPES_R2 = {"html": "text/html", "pdf": "application/pdf", "texte": "text/plain"}


@dataclass
class Lu:
    capture: Capture
    texte: Texte
    extraits: list[Extrait]
    simhash: int
    publication: dates_mod.DateTrouvee | None
    modification: dates_mod.DateTrouvee | None
    nature: str


@dataclass
class Tentative:
    url: str
    moteurs: list[str]
    domaine: str
    code: str = "ok"                  # « ok », « doublon » ou code d'échec
    source_id: int | None = None
    depuis_capture: bool | None = None
    origine_publication: str | None = None
    origine_modification: str | None = None

    @property
    def echec(self) -> bool:
        return self.code not in ("ok", "doublon")


@dataclass
class Bilan:
    investigation_id: UUID
    tentatives: list[Tentative] = field(default_factory=list)
    echecs_moteurs: dict[str, str] = field(default_factory=dict)
    resultats_moteurs: dict[str, int] = field(default_factory=dict)

    def en_dict(self) -> dict:
        return {
            "investigation_id": str(self.investigation_id),
            "urls": len(self.tentatives),
            "sources": sum(t.code == "ok" for t in self.tentatives),
            "doublons": sum(t.code == "doublon" for t in self.tentatives),
            "echecs": sum(t.echec for t in self.tentatives),
            "resultats_moteurs": self.resultats_moteurs,
            "echecs_moteurs": self.echecs_moteurs,
        }


def domaine(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return h.removeprefix("www.")


def creer_enquete(cx: psycopg.Connection, question: str, *, niveau: int = 1, mode: str = "public",
                  actor: str = "collecte") -> UUID:
    with cx.transaction():
        inv = cx.execute("insert into investigations (question, level, mode) values (%s, %s, %s) returning id",
                         (question, niveau, mode)).fetchone()[0]
        journal.ajouter(cx, actor, "enquete_creee", investigation_id=inv, object_type="investigation",
                        object_id=str(inv), detail={"niveau": niveau, "mode": mode,
                                                    "question_sha256": sha256(question.encode("utf-8"))})
    return inv


def lire_url(url: str, web: httpx.Client, lecteur: LecteurJina, date_moteur: str | None,
             moteur: str, resoudre: Resolveur = resoudre_systeme) -> Lu:
    c = capturer(url, web, resoudre)
    if c.http_status >= 400 or c.http_status < 200:
        raise EchecCapture(f"http_{c.http_status}")
    if not c.corps:
        raise EchecCapture("corps_vide")
    n = nature(c)
    t = lecteur.lire(c)
    html = None
    if n == "html":
        octets = corps_decode(c)
        html = octets.decode(jeu_caracteres(c, octets), errors="replace")
    pub, mod = dates_mod.trouver(html, c.http_headers, date_jina=t.date_publication,
                                 date_moteur=date_moteur, moteur=moteur)
    ex = decouper(t.contenu)
    if not ex:
        raise EchecLecture("aucun_extrait")
    return Lu(c, t, ex, simhash(t.contenu), pub, mod, n)


def _type_r2(lu: Lu) -> str:
    return TYPES_R2.get(lu.nature) or lu.capture.content_type or "application/octet-stream"


def _stocker(cx: psycopg.Connection, r2: r2mod.R2, inv: UUID, t: Tentative, lu: Lu,
             hits: list[tuple[int, int]], moteur: str, actor: str) -> None:
    c, tx = lu.capture, lu.texte
    sha = sha256(c.corps)
    with cx.transaction():
        existe = cx.execute("select id from sources where investigation_id = %s and sha256 = %s",
                            (inv, sha)).fetchone()
        if existe:
            t.code, t.source_id = "doublon", existe[0]
            for qid, rang in hits:
                cx.execute("insert into search_hits (query_id, source_id, rank) values (%s, %s, %s) "
                           "on conflict do nothing", (qid, existe[0], rang))
            journal.ajouter(cx, actor, "doublon_exact", investigation_id=inv, object_type="source",
                            object_id=existe[0], detail={"sha256": sha})
            return
        cle_brut = r2mod.cle("brut", inv, sha)
        cle_texte = r2mod.cle("texte", inv, tx.sha256)
        r2.deposer(cle_brut, c.corps, _type_r2(lu))
        r2.deposer(cle_texte, tx.octets, "text/markdown; charset=utf-8")

        cluster = None
        for sid, cl, sh in cx.execute("select id, cluster_id, simhash from sources where investigation_id = %s "
                                      "order by id", (inv,)):
            if distance(sh, lu.simhash) <= DISTANCE_MAX:
                cluster = cl or sid
                break
        flags = [] if tx.depuis_capture else [DRAPEAU_HORS_CAPTURE]
        sid = cx.execute(
            """insert into sources (investigation_id, url, final_url, redirect_chain, domain, source_type,
                 published_at, modified_at, retrieved_at, http_status, http_headers, server_ip, sha256,
                 simhash, cluster_id, flags, r2_key)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
               returning id""",
            (inv, t.url, c.final_url, c.redirect_chain, domaine(c.final_url), TYPE_SOURCE[moteur],
             lu.publication.valeur if lu.publication else None,
             lu.modification.valeur if lu.modification else None,
             c.retrieved_at, c.http_status, json.dumps(c.http_headers, ensure_ascii=False), c.server_ip,
             sha, signe(lu.simhash), cluster, flags, cle_brut),
        ).fetchone()[0]
        cx.execute("insert into captures (source_id, kind, location, sha256, bytes, tool, captured_at) "
                   "values (%s, 'brut', %s, %s, %s, %s, %s)",
                   (sid, cle_brut, sha, len(c.corps), c.outil, c.retrieved_at))
        cx.execute("insert into captures (source_id, kind, location, sha256, bytes, tool, captured_at) "
                   "values (%s, 'texte', %s, %s, %s, %s, %s)",
                   (sid, cle_texte, tx.sha256, len(tx.octets), tx.outil, tx.lu_a))
        with cx.cursor() as cur:
            cur.executemany(
                "insert into passages (source_id, ordinal, text, char_start, char_end) values (%s, %s, %s, %s, %s)",
                [(sid, e.ordinal, e.text, e.char_start, e.char_end) for e in lu.extraits])
        for qid, rang in hits:
            cx.execute("insert into search_hits (query_id, source_id, rank) values (%s, %s, %s) "
                       "on conflict do nothing", (qid, sid, rang))
        journal.ajouter(cx, actor, "source_capturee", investigation_id=inv, object_type="source", object_id=sid,
                        detail={"sha256": sha, "texte_sha256": tx.sha256, "passages": len(lu.extraits),
                                "depuis_capture": tx.depuis_capture, "cluster_id": cluster})
    t.source_id, t.code = sid, "ok"
    t.depuis_capture = tx.depuis_capture
    t.origine_publication = lu.publication.origine if lu.publication else None
    t.origine_modification = lu.modification.origine if lu.modification else None


def _note(echecs: list[Tentative], echecs_moteurs: list[str]) -> str | None:
    morceaux = [f"moteur {m}" for m in echecs_moteurs]
    morceaux += [f"{t.domaine} {t.code}" for t in echecs]
    if not morceaux:
        return None
    return f"{len(morceaux)} échec(s) : " + " ; ".join(morceaux)


def collecter(cx: psycopg.Connection, r2: r2mod.R2, lecteur: LecteurJina, moteurs: Moteurs,
              web: httpx.Client, question: str, *, n_par_moteur: dict[str, int] | None = None,
              paralleles: int = 6, actor: str = "collecte", investigation_id: UUID | None = None,
              resoudre: Resolveur = resoudre_systeme) -> Bilan:
    n_par_moteur = n_par_moteur or N_PAR_DEFAUT
    inv = investigation_id or creer_enquete(cx, question, actor=actor)
    bilan = Bilan(inv)
    sousq = question
    familles = sorted({FAMILLE[m] for m in n_par_moteur})
    with cx.transaction():
        for f in familles:
            cx.execute("insert into coverage (investigation_id, subquestion, source_family, state) "
                       "values (%s, %s, %s, 'cherche') on conflict do nothing", (inv, sousq, f))

    # 1. Recherche
    trouves: dict[str, list[tuple[str, int, Resultat]]] = {}   # url -> [(moteur, query_id, résultat)]
    for m, n in n_par_moteur.items():
        try:
            res = moteurs.chercher(m, question, n)
            code = None
        except EchecRecherche as e:
            res, code = [], e.code
        with cx.transaction():
            qid = cx.execute("insert into search_queries (investigation_id, subquestion, engine, query, results) "
                             "values (%s, %s, %s, %s, %s) returning id",
                             (inv, sousq, m, question, None if code else len(res))).fetchone()[0]
            journal.ajouter(cx, actor, "recherche_echec" if code else "recherche", investigation_id=inv,
                            object_type="search_query", object_id=qid,
                            detail={"moteur": m, "resultats": len(res), "code": code})
        if code:
            bilan.echecs_moteurs[m] = code
        bilan.resultats_moteurs[m] = len(res)
        for r in res:
            trouves.setdefault(sans_fragment(r.url), []).append((m, qid, r))

    # 2. Capture et lecture, en parallèle (réseau seulement ; la base reste sur ce fil).
    def tache(url: str):
        m0, _, r0 = trouves[url][0]
        date_moteur = next((r.date for _, _, r in trouves[url] if r.date), None)
        try:
            return lire_url(url, web, lecteur, date_moteur, m0, resoudre)
        except (EchecCapture, EchecLecture) as e:
            return e.code

    urls = list(trouves)
    with ThreadPoolExecutor(max_workers=paralleles) as pool:
        lus = list(pool.map(tache, urls))

    # 3. Stockage, une transaction par source.
    for url, lu in zip(urls, lus):
        moteurs_url = [m for m, _, _ in trouves[url]]
        t = Tentative(url=url, moteurs=moteurs_url, domaine=domaine(url))
        bilan.tentatives.append(t)
        if isinstance(lu, str):
            t.code = lu
        else:
            try:
                _stocker(cx, r2, inv, t, lu, [(q, r.rang) for _, q, r in trouves[url]], moteurs_url[0], actor)
            except r2mod.ErreurR2:
                t.code = "stockage_r2_echec"   # transaction annulée : rien en base
        if t.echec:
            with cx.transaction():
                journal.ajouter(cx, actor, "lecture_echec", investigation_id=inv, object_type="url",
                                object_id=sha256(url.encode("utf-8")),
                                detail={"code": t.code, "moteur": moteurs_url[0]})

    # 4. Couverture : chaque famille dit ce qui a été trouvé et ce qui a échoué.
    par_famille: dict[str, list[Tentative]] = defaultdict(list)
    for t in bilan.tentatives:
        par_famille[FAMILLE[t.moteurs[0]]].append(t)
    with cx.transaction():
        for f in familles:
            ts = par_famille.get(f, [])
            echecs = [t for t in ts if t.echec]
            em = [m for m in bilan.echecs_moteurs if FAMILLE[m] == f]
            if any(t.code == "ok" for t in ts):
                etat = "trouve"
            elif echecs or em:
                etat = "inaccessible"
            else:
                etat = "rien_trouve"
            cx.execute("update coverage set state = %s, note = %s where investigation_id = %s "
                       "and subquestion = %s and source_family = %s", (etat, _note(echecs, em), inv, sousq, f))
        cx.execute("update investigations set status = 'terminee', finished_at = now() where id = %s", (inv,))
        journal.ajouter(cx, actor, "collecte_terminee", investigation_id=inv, object_type="investigation",
                        object_id=str(inv), detail={k: v for k, v in bilan.en_dict().items()
                                                    if isinstance(v, int)})
    return bilan
