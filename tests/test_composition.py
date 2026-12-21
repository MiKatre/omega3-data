import pytest

from omega.composition import daily_dose, kind_of, pack_size, resolve

CAP = {"count": 120, "unit": "capsule", "multi": 1}

CASES = [
    # Row table with a "pour 4 capsules" header and "750 mg EPA" that must not be read backwards.
    ("Arkogélules Oméga 3",
     "INFORMATION NUTRITIONNELLE MOYENNE : pour 4 capsules Huile de poisson : 2080 mg "
     "Concentration en : Oméga 3 : 750 mg EPA : 400 mg DHA : 250 mg Vitamine E",
     CAP, 100, 62.5),
    # Column table: labels first, then values.
    ("Granions Oméga 3 1000 mg capsules",
     "Actifs Teneur pour 2 capsules AR* Huile de poisson 1000 mg Oméga 3 Dont EPA Dont DHA "
     "800 mg 400 mg 300 mg -",
     CAP, 200, 150),
    ("Super Strength Omega 3", "Chaque capsule contient 330 mg d’EPA et 220 mg de DHA.", CAP, 330, 220),
    ("Natural Health Omega 3 35 Dha/25 Epa Tg Ifos 1000 mg",
     "Cada cápsula de 1.000 mg contiene un 35 % de EPA y un 25 % de DHA.", CAP, 350, 250),
    ("Omega 3 para el Corazón Natural EPA",
     "INFORMACIÓN NUTRICIONAL Ingrediente Por 2 perlas Omega-3 total* 1.600 mg — EPA (ácido "
     "eicosapentaenoico) 1000 mg — DHA (ácido docosahexaenoico) 500 mg", CAP, 500, 250),
    ("Omega-3 infantil líquido",
     "INFORMACIÓN NUTRICIONAL Ingrediente Por 5 mL (1 cucharada de postre) Omega-3 total* 1.390 mg "
     "— EPA (ácido eicosapentaenoico) 740 mg — DHA (ácido docosahexaenoico) 460 mg",
     {"count": 150, "unit": "ml", "multi": 1}, 148, 92),
    ("Eglé Docovision DHA",
     "Tomar de 1 a 4 cápsulas al día. Composición por 4 cápsulas: 3840mg DHA TG, 240mg EPA TG, "
     "4mg astaxantina", CAP, 60, 960),
    ("Omega 3 1000 mg Drasanvi",
     "El efecto beneficioso se obtiene con una ingesta diaria de 250 mg de EPA y DHA. "
     "Las perlas aportan 180 mg de EPA y 120 mg de DHA por perla.", CAP, 180, 120),
    ("Oméga 3 origine 2000mg - 120 capsules",
     "Liste des ingrédients Huile de poisson source d'omega 3 2 000 mg EPA (acide "
     "eicosapentaénoïque) 600 mg DHA (acide docosahexaénoïque) 400 mg Voici ce que contient "
     "chaque gélule. Conseils d'utilisation 2 à 4 capsules par jour, à avaler avec un verre d'eau.",
     CAP, 150, 100),
    ("Norsan Omega-3 Total 120 capsules",
     "4 capsules par jour à prendre pendant ou après un repas. Une dose journalière contient 1500 mg "
     "d’acides gras oméga-3, dont 707 mg d’EPA et 368 mg de DHA", CAP, 176.8, 92),
]


@pytest.mark.parametrize("name,text,pack,epa,dha", CASES, ids=[c[0][:30] for c in CASES])
def test_resolve(name, text, pack, epa, dha):
    c = resolve(name, None, text, pack)
    assert c, "no reading"
    assert c["epa"] == pytest.approx(epa, abs=0.6)
    assert c["dha"] == pytest.approx(dha, abs=0.6)


def test_boilerplate_only_gives_nothing():
    text = "El efecto beneficioso se obtiene con una ingesta diaria de 250 mg de EPA y DHA."
    assert resolve("Omega 3", None, text, CAP) is None


@pytest.mark.parametrize("name,count,unit", [
    ("Pranarôm Omega 3 Forte, 2X60 Cápsulas", 120, "capsule"),
    ("Arkopharma Arkogélules Oméga 3 180 Capsules + 60 Capsules Offertes", 240, "capsule"),
    ("Möller's Omega-3 Aceite Hígado De Bacalao 250ml", 250, "ml"),
    ("Zenement Omega-3 Premium, Pack 2 x 120 cápsulas blandas", 240, "capsule"),
    ("Oméga 3 premium Epax® - 180 capsules - Onatera", 180, "capsule"),
    ("Omega 3 Gummies 60 gominolas", 60, "gummy"),
])
def test_pack_size(name, count, unit):
    p = pack_size(name)
    assert p["count"] == count and p["unit"] == unit


def test_basis_after_amounts():
    text = ("Huile de poisson ultra pure (90% de triglycérides). 800 mg d’EPA et 600 mg de DHA par dose "
            "journalière (4 capsules).")
    c = resolve("Oméga 3 Epax", None, text, CAP)
    assert (c["epa"], c["dha"], c["confidence"]) == (200, 150, "high")


def test_oil_weight_is_not_epa_dha_total():
    text = ("Ingrédients pour 4 capsules : Huile de poisson Omegavie concentrée riche en acides gras "
            "essentiels (EPA et DHA) 2708 mg, capsule (gélatine de poisson).")
    assert resolve("Fleurance Nature Oméga 3 60 Capsules", None, text, CAP) is None


def test_pair_beats_combined_label():
    text = ("Ingredientes por cápsula blanda: Aceite de pescado azul rico en Omega 3 35/25 E.P.A/DHA EE "
            "(1000 mg): EPA (ácido eicosapentaenoico, 350mg), DHA (acido docosahexaenoico, 250mg).")
    c = resolve("H4U Omega 3 Concentrado 30 cápsulas", None, text, CAP)
    assert (c["epa"], c["dha"]) == (350, 250)


@pytest.mark.parametrize("name,expected", [
    ("Omega 3 60 cápsulas", "fish"),
    ("Oméga 3 60 gélules", "fish"),
    ("Omega-3 690mg", "fish"),
    ("Arkopharma Arkogélules Oméga 3 60caps", "fish"),
    ("Omega 3-6-9 1000mg 120 Perlas", "blend"),
    ("Omega 3679 60 cápsulas", "blend"),
    ("Omega 3/6/9 90 Caps", "blend"),
    ("Omega 3-6 60 Capsules", "blend"),
])
def test_kind_of_blend_boundaries(name, expected):
    assert kind_of(name) == expected


@pytest.mark.parametrize("name,text,epa,dha,per", [
    ("Physalis Omega 3 Forte EPA + DHA 60 caps",
     "Por cada tres cápsulas aporta 540 mg de EPA y 360 mg de DHA.",
     180, 120, 3.0),
    ("Fish Oil Omega 3 120 perlas",
     "Información nutricional Por dos perlas: 1200 mg Omega 3, 200 mg ácido Eicosapentaenoico "
     "y 100 mg ácido Docosahexaenoico.",
     100, 50, 2.0),
    ("Pharma Nord Active Complex Omega 3 180comp",
     "Cada dos cápsulas aportan 180 mg de EPA y 120 mg de DHA.",
     90, 60, 2.0),
    ("Natural Elements Omega 3 Premium Vegano 60 VegCaps",
     "Cada dosis diaria de dos cápsulas aporta 1.300 mg de omega-3, incluyendo 800 mg de DHA "
     "y 400 mg de EPA en forma de triglicéridos.",
     200, 400, 2.0),
    ("Möller's omega-3 Double - 112 capsules",
     "La composition de Möller's omega-3 Double - 112 capsules Contenu dans une dose quotidienne "
     "de deux capsules Acide gras oméga-3 640 mg - dont DHA 250 mg - dont EPA 280 mg",
     140, 125, 2.0),
    ("English Omega 3",
     "Per daily dose of three softgels: 900 mg EPA and 600 mg DHA.",
     300, 200, 3.0),
])
def test_spelled_out_dose_counts(name, text, epa, dha, per):
    c = resolve(name, None, text, CAP)
    assert c, "no reading"
    assert (c["epa"], c["dha"], c["per_label"], c["confidence"]) == (epa, dha, per, "high")


def test_daily_dose_ignores_pack_count_digits_and_reads_words():
    assert daily_dose("Möller's omega-3 Double - 112 capsules Contenu dans une dose quotidienne") is None
    assert daily_dose("Tomar dos cápsulas al día con comida.") == (2.0, "capsule")
    assert daily_dose("Prendre trois gélules par jour.") == (3.0, "capsule")
    assert daily_dose("Take two softgels daily.") == (2.0, "capsule")
    assert daily_dose("Tomar una cucharadita de 5 ml al día.") == (5.0, "ml")
    c = resolve(
        "Norsan Omega-3 Vegan Aceite 100 ml",
        None,
        "Por dosis diaria (una cucharadita de 5 ml): 609 mg EPA y 1158 mg DHA.",
        {"count": 100, "unit": "ml", "multi": 1},
    )
    assert c and (c["epa"], c["dha"], c["per_label"], c["unit"]) == (121.8, 231.6, 5.0, "ml")


@pytest.mark.parametrize("name,count,unit", [
    ("Enerzona oméga 3 RX 48càps", 48, "capsule"),
    ("Enerzona oméga 3 RX 48càpsulas", 48, "capsule"),
    ("PHARMASCIENCE Oméga 3 x60 capsules", 60, "capsule"),
    ("PHARMASCIENCE Om&eacute;ga 3 x60 capsules", 60, "capsule"),
    ("PHARMASCIENCE Oméga 3 x 60 capsules", 60, "capsule"),
    ("THERALICA Omega 3 poisson OM3 x30 capsules", 30, "capsule"),
    ("OENOBIOL Derma expert - Omega 3 et 6 x30 capsules", 30, "capsule"),
    ("prescription nature omega 3 x90 capsules", 90, "capsule"),
    ("Oméga-3 Vegan 3 x 60 capsules", 180, "capsule"),
    ("Omega 3 - 2x60 capsules", 120, "capsule"),
    ("Omega 3, 2x60 capsules", 120, "capsule"),
    ("Omega 3 - 3x60 capsules", 180, "capsule"),
    ("Omega 3 - 2x250 ml", 500, "ml"),
    ("Oméga 3 x 250 ml", 250, "ml"),
    ("Superdiet Omega 3 Lot de 3 x 120 capsules", 360, "capsule"),
    ("inMe LAB Omega 3 2x60 Perlas", 120, "capsule"),
    ("WeightWorld Omega 3 de Aceite de Pescado 1000mg 2x400 Cápsulas", 800, "capsule"),
    ("ZENement Omega 3 Aceite Pescado Salvaje 1000 Mg 3x200 Perlas", 600, "capsule"),
])
def test_pack_size_regressions(name, count, unit):
    p = pack_size(name)
    assert p is not None and p["count"] == count and p["unit"] == unit


def test_pack_size_ignores_omega_369_and_common_packs_sizes():
    from omega.composition import COMMON_PACKS, pack_from_text

    assert pack_size("arkogelules omega 369 capsules") is None
    for count in (15, 20, 48):
        assert count in COMMON_PACKS
        p = pack_from_text(f"Boîte de {count} capsules. Conditionnement: {count} capsules.")
        assert p is not None and p["count"] == count and p["unit"] == "capsule"
