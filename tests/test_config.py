import copy

import pytest
from pydantic import ValidationError

from tests.conftest import PHASE0
from verity import config


def test_config_reelle_valide():
    cfg = config.charger()
    assert cfg.mode_confidentiel.provider.zdr is True
    assert cfg.mode_confidentiel.provider.data_collection == "deny"


def test_fournisseurs_phase0_conformes_au_plan():
    cfg = config.charger()
    assert {n for n, f in cfg.fournisseurs.items() if f.phase == 0} == PHASE0


def test_chaque_modele_a_un_fournisseur_declare():
    cfg = config.charger()
    for ref in cfg.modeles().values():
        assert config.decouper(ref)[0] in cfg.fournisseurs


def _rejet(brut, modif):
    d = copy.deepcopy(brut)
    modif(d)
    with pytest.raises(ValidationError):
        config.ConfigModeles.model_validate(d)


def test_champ_inattendu_rejete(brut):
    _rejet(brut, lambda d: d["analyst"].__setitem__("temperature", 0.2))


def test_fournisseur_non_declare_rejete(brut):
    _rejet(brut, lambda d: d["analyst"].__setitem__("principal", "inconnu/modele-x"))


def test_base_url_http_rejetee(brut):
    _rejet(brut, lambda d: d["fournisseurs"]["groq"].__setitem__("base_url", "http://api.groq.com/openai/v1"))


def test_zdr_obligatoire_en_mode_confidentiel(brut):
    _rejet(brut, lambda d: d["mode_confidentiel"]["provider"].__setitem__("zdr", False))
    _rejet(brut, lambda d: d["mode_confidentiel"]["provider"].__setitem__("data_collection", "allow"))


def test_nom_de_secret_invalide_rejete(brut):
    _rejet(brut, lambda d: d["fournisseurs"]["groq"].__setitem__("secrets", ["gsk_valeur_collee_par_erreur"]))


def test_sonde_inconnue_rejetee(brut):
    _rejet(brut, lambda d: d["fournisseurs"]["groq"].__setitem__("sonde", "chat_completions"))
