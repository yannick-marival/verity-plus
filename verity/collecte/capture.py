"""Capture brute d'une page : octets, en-têtes, statut, redirections, IP, date UTC.

Garanties (docs/plan.md, « Lecteur d'URL détourné ») : http(s) seulement, chaque
redirection revérifiée, 20 Mo et 30 s au plus, aucun proxy hérité de
l'environnement, aucune décompression (Accept-Encoding: identity) : les octets
stockés sont ceux que le serveur a envoyés.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpcore
import httpx

from verity import USER_AGENT
from verity.collecte.filtrage import ReseauFiltre, Resolveur, UrlRefusee, resoudre_systeme, verifier_url

TAILLE_MAX = 20 * 1024 * 1024
DELAI_TOTAL_S = 30.0
REDIRECTIONS_MAX = 10
OUTIL = f"{USER_AGENT} httpx/{httpx.__version__}"
ACCEPT = "text/html,application/xhtml+xml,application/pdf;q=0.9,text/plain;q=0.8,*/*;q=0.5"


class EchecCapture(Exception):
    """`code` : code court sans contenu (audit_log, coverage)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


@dataclass
class Capture:
    url: str
    final_url: str
    redirect_chain: list[str]
    http_status: int
    http_headers: dict[str, str]
    corps: bytes
    server_ip: str | None
    retrieved_at: datetime
    outil: str = OUTIL
    statuts_intermediaires: list[int] = field(default_factory=list)

    @property
    def content_type(self) -> str:
        return self.http_headers.get("content-type", "").split(";", 1)[0].strip().lower()


class TransportFiltre(httpx.HTTPTransport):
    """Transport httpx dont le moteur réseau est ReseauFiltre."""

    def __init__(self, resoudre: Resolveur = resoudre_systeme):
        super().__init__(retries=0, trust_env=False)
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            max_connections=20,
            max_keepalive_connections=10,
            keepalive_expiry=5.0,
            retries=0,
            network_backend=ReseauFiltre(resoudre),
        )


def client_web(transport: httpx.BaseTransport | None = None, resoudre: Resolveur = resoudre_systeme) -> httpx.Client:
    return httpx.Client(
        transport=transport or TransportFiltre(resoudre),
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(15.0, connect=10.0),
        headers={"User-Agent": USER_AGENT, "Accept": ACCEPT, "Accept-Encoding": "identity"},
    )


def sans_fragment(url: str) -> str:
    u = urlsplit(url)
    return urlunsplit((u.scheme, u.netloc, u.path or "/", u.query, ""))


def _entetes(r: httpx.Response) -> dict[str, str]:
    h: dict[str, str] = {}
    for k, v in r.headers.multi_items():
        k = k.lower()
        h[k] = f"{h[k]}, {v}" if k in h else v
    return h


def _ip(r: httpx.Response) -> str | None:
    flux = r.extensions.get("network_stream")
    try:
        adresse = flux.get_extra_info("server_addr") if flux is not None else None
    except Exception:  # pragma: no cover - dépend du moteur réseau
        adresse = None
    return adresse[0] if adresse else None


def capturer(url: str, client: httpx.Client, resoudre: Resolveur = resoudre_systeme,
             horloge=time.monotonic) -> Capture:
    debut = horloge()
    courant = sans_fragment(url)
    chaine: list[str] = []
    statuts: list[int] = []
    for _ in range(REDIRECTIONS_MAX + 1):
        try:
            verifier_url(courant, resoudre)
        except UrlRefusee as e:
            raise EchecCapture(f"url_refusee_{e.code}") from None
        reste = DELAI_TOTAL_S - (horloge() - debut)
        if reste <= 0:
            raise EchecCapture("delai_depasse")
        try:
            with client.stream("GET", courant, timeout=httpx.Timeout(min(15.0, reste), connect=min(10.0, reste))) as r:
                if r.is_redirect and "location" in r.headers:
                    chaine.append(courant)
                    statuts.append(r.status_code)
                    courant = sans_fragment(urljoin(courant, r.headers["location"]))
                    continue
                corps = bytearray()
                # Une réponse déjà chargée (transport de test) se lit d'un bloc.
                flux = [r.content] if r.is_stream_consumed else r.iter_raw()
                for morceau in flux:
                    corps += morceau
                    if len(corps) > TAILLE_MAX:
                        raise EchecCapture("trop_gros")
                    if horloge() - debut > DELAI_TOTAL_S:
                        raise EchecCapture("delai_depasse")
                return Capture(
                    url=url, final_url=courant, redirect_chain=chaine, http_status=r.status_code,
                    http_headers=_entetes(r), corps=bytes(corps), server_ip=_ip(r),
                    retrieved_at=datetime.now(timezone.utc), statuts_intermediaires=statuts,
                )
        except EchecCapture:
            raise
        except httpx.TimeoutException:
            raise EchecCapture("delai_depasse") from None
        except httpx.ConnectError as e:
            # Le message vient de ReseauFiltre ou de la pile réseau ; il ne contient pas de secret.
            code = "url_refusee_adresse_interne" if "refusé" in str(e) else "connexion_echec"
            raise EchecCapture(code) from None
        except httpx.HTTPError as e:
            raise EchecCapture(f"reseau_{type(e).__name__}") from None
    raise EchecCapture("redirections_excessives")
