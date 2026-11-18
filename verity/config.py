"""Chargement validé de config/modeles.yaml (règles 2 et 6).

Une configuration invalide est rejetée en bloc, jamais corrigée en silence.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RACINE = Path(__file__).resolve().parent.parent
CHEMIN_MODELES = RACINE / "config" / "modeles.yaml"

SONDES = Literal[
    "anthropic_modeles",
    "gemini_modeles",
    "openai_modeles",
    "openrouter",
    "tavily_usage",
    "exa_recherche",
    "jina_lecture",
    "openalex",
    "postgres",
    "cloudflare_r2",
]

_NOM_SECRET = re.compile(r"^[A-Z][A-Z0-9_]*$")
_MODELE = re.compile(r"^[a-z0-9_]+/\S+$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fournisseur(Strict):
    phase: int = Field(ge=0, le=10)
    secrets: list[str] = Field(min_length=1)
    base_url: str | None
    sonde: SONDES
    cout_sonde: Literal["nul", "quota_gratuit"]

    @field_validator("secrets")
    @classmethod
    def _noms(cls, v: list[str]) -> list[str]:
        for nom in v:
            if not _NOM_SECRET.match(nom):
                raise ValueError(f"nom de secret invalide : {nom!r}")
        return v

    @field_validator("base_url")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        # Une clé ne part jamais en clair ni vers une adresse arbitraire.
        if v is not None and not v.startswith("https://"):
            raise ValueError("base_url doit être en https://")
        return v.rstrip("/") if v else v


class Role(Strict):
    principal: str
    secours: str


class Synthese(Strict):
    principal: str
    niveau_3: str
    secours_niveau_3: str


class ProviderOpenRouter(Strict):
    zdr: Literal[True]
    data_collection: Literal["deny"]


class RoutesConfidentielles(Strict):
    researcher: str
    analyst: str
    adversarial: str
    auditor: str
    verificateur_2: list[str] = Field(min_length=1)
    synthesizer: str
    synthesizer_niveau_3: str

    def toutes(self) -> dict[str, str]:
        r = {
            "researcher": self.researcher,
            "analyst": self.analyst,
            "adversarial": self.adversarial,
            "auditor": self.auditor,
            "synthesizer": self.synthesizer,
            "synthesizer_niveau_3": self.synthesizer_niveau_3,
        }
        for i, m in enumerate(self.verificateur_2, 1):
            r[f"verificateur_2[{i}]"] = m
        return r


class ModeConfidentiel(Strict):
    via: Literal["openrouter"]
    provider: ProviderOpenRouter
    ablitere: str
    routes: RoutesConfidentielles


class ConfigModeles(Strict):
    researcher: Role
    analyst: Role
    independent: Role
    adversarial: Role
    auditor: Role
    verificateur_2: list[str] = Field(min_length=1)
    synthesizer: Synthese
    reprise_refus: str
    mode_confidentiel: ModeConfidentiel
    fournisseurs: dict[str, Fournisseur]

    def modeles(self) -> dict[str, str]:
        """Chaque emplacement de modèle -> « fournisseur/identifiant »."""
        r: dict[str, str] = {}
        for role in ("researcher", "analyst", "independent", "adversarial", "auditor"):
            obj: Role = getattr(self, role)
            r[f"{role}.principal"] = obj.principal
            r[f"{role}.secours"] = obj.secours
        for i, m in enumerate(self.verificateur_2, 1):
            r[f"verificateur_2[{i}]"] = m
        r["synthesizer.principal"] = self.synthesizer.principal
        r["synthesizer.niveau_3"] = self.synthesizer.niveau_3
        r["synthesizer.secours_niveau_3"] = self.synthesizer.secours_niveau_3
        r["reprise_refus"] = self.reprise_refus
        r["mode_confidentiel.ablitere"] = self.mode_confidentiel.ablitere
        return r

    @model_validator(mode="after")
    def _fournisseurs_declares(self) -> "ConfigModeles":
        for place, ref in self.modeles().items():
            if not _MODELE.match(ref):
                raise ValueError(f"{place} : {ref!r} n'est pas de la forme fournisseur/modele")
            f = ref.split("/", 1)[0]
            if f not in self.fournisseurs:
                raise ValueError(f"{place} : fournisseur {f!r} absent de la section fournisseurs")
        if self.mode_confidentiel.via not in self.fournisseurs:
            raise ValueError("mode_confidentiel.via : fournisseur non déclaré")
        return self


def decouper(ref: str) -> tuple[str, str]:
    """« deepinfra/deepseek-ai/X » -> (« deepinfra », « deepseek-ai/X »)."""
    f, m = ref.split("/", 1)
    return f, m


def charger(chemin: Path = CHEMIN_MODELES) -> ConfigModeles:
    with open(chemin, encoding="utf-8") as fh:
        brut = yaml.safe_load(fh)
    return ConfigModeles.model_validate(brut)
