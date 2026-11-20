"""Filtrage des URL avant lecture (règle 8).

Deux barrières :
1. `verifier_url` avant chaque requête et chaque redirection : http(s) seulement,
   aucun identifiant dans l'URL, ports usuels, nom résolu et chaque adresse
   obtenue doit être publique ;
2. `ReseauFiltre`, le moteur réseau du client : il résout lui-même le nom au
   moment de se connecter, refuse toute adresse non publique et se connecte à
   l'adresse vérifiée. Un DNS qui change de réponse entre les deux (rebinding)
   ne mène donc jamais à une adresse interne.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

import httpcore

PORTS_ADMIS = {80, 443, 8080, 8443}
NOMS_INTERDITS = {"localhost", "localhost.localdomain", "metadata", "metadata.google.internal"}
SUFFIXES_INTERDITS = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".intranet")

Resolveur = Callable[[str, int], list[str]]


class UrlRefusee(ValueError):
    """`code` est un code court, sans contenu (il peut aller dans audit_log)."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def resoudre_systeme(hote: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(hote, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise UrlRefusee("dns_echec", "nom introuvable") from e
    return list(dict.fromkeys(i[4][0] for i in infos))


def adresse_publique(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address):
        # ::ffff:10.0.0.1, 64:ff9b::/96 (NAT64), 6to4, Teredo : on juge l'IPv4 embarquée.
        if a.ipv4_mapped is not None:
            return adresse_publique(str(a.ipv4_mapped))
        if a in ipaddress.ip_network("64:ff9b::/96"):
            return adresse_publique(str(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)))
        if a.sixtofour is not None:
            return adresse_publique(str(a.sixtofour))
        if a.teredo is not None:
            return False
    return a.is_global and not a.is_multicast and not a.is_reserved


def verifier_adresses(ips: list[str]) -> list[str]:
    """Toutes les adresses doivent être publiques : une seule interne suffit à refuser."""
    if not ips:
        raise UrlRefusee("dns_echec", "aucune adresse")
    for ip in ips:
        if not adresse_publique(ip):
            raise UrlRefusee("adresse_interne", "adresse privée, locale ou réservée")
    return ips


def verifier_url(url: str, resoudre: Resolveur = resoudre_systeme) -> str:
    """Renvoie l'URL si elle est admise ; lève UrlRefusee sinon."""
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError as e:
        raise UrlRefusee("url_invalide", "URL mal formée") from e
    if u.scheme not in ("http", "https"):
        raise UrlRefusee("schema_interdit", "seuls http et https sont admis")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise UrlRefusee("identifiants_dans_url", "identifiants dans l'URL")
    hote = (u.hostname or "").rstrip(".").lower()
    if not hote:
        raise UrlRefusee("url_invalide", "hôte absent")
    if hote in NOMS_INTERDITS or hote.endswith(SUFFIXES_INTERDITS):
        raise UrlRefusee("nom_interne", "nom d'hôte interne")
    port = port or (443 if u.scheme == "https" else 80)
    if port not in PORTS_ADMIS:
        raise UrlRefusee("port_interdit", "port non admis")
    # Adresse littérale (y compris 2130706433, 0x7f.1, 017700000001) : getaddrinfo
    # la normalise comme le ferait la pile réseau, puis on juge le résultat.
    verifier_adresses(resoudre(hote, port))
    return url


class ReseauFiltre(httpcore.SyncBackend):
    """Moteur réseau qui ne se connecte qu'à une adresse publique vérifiée."""

    def __init__(self, resoudre: Resolveur = resoudre_systeme):
        self.resoudre = resoudre

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            ips = verifier_adresses(self.resoudre(host, port))
        except UrlRefusee as e:
            raise httpcore.ConnectError(f"refusé : {e.code}") from e
        derniere: Exception | None = None
        for ip in ips:
            try:
                return super().connect_tcp(ip, port, timeout, local_address, socket_options)
            except httpcore.ConnectError as e:
                derniere = e
        raise derniere or httpcore.ConnectError("aucune adresse joignable")

    def connect_unix_socket(self, *args, **kwargs):  # pragma: no cover
        raise httpcore.ConnectError("socket unix refusée")
