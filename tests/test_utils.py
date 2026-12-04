from app.utils import abbreviates, canonical_municipality, municipality_key_variants, place_key, same_list_name


def test_canonical_municipality_reunites_split_city_labels() -> None:
    # Labels seen for the same cities in the 1994-1996 Chamber archive and pages.
    assert canonical_municipality("Roma centro") == "ROMA"
    assert canonical_municipality("Parte di Comune ROMA") == "ROMA"
    assert canonical_municipality("parte del comune di Roma") == "ROMA"
    assert canonical_municipality("Verona Est") == "VERONA"
    assert canonical_municipality("Verona Ovest") == "VERONA"
    assert canonical_municipality("REGGIO DI CALABRIA") == "REGGIO CALABRIA"
    assert canonical_municipality("Reggio Calabria - Sbarre") == "REGGIO CALABRIA"


def test_canonical_municipality_keeps_similar_names_apart() -> None:
    assert canonical_municipality("VERONELLA") == "VERONELLA"
    assert canonical_municipality("ROMANO CANAVESE") == "ROMANO CANAVESE"


def test_place_key_merges_label_variants() -> None:
    assert place_key("REGGIO NELL'EMILIA") == place_key("REGGIO EMILIA") == place_key("REGGIO NELL' EMILIA")
    assert place_key("REGGIO DI CALABRIA") == place_key("Reggio Calabria")
    assert place_key("TRENTINO-ALTO ADIGE/SÜDTIROL") == place_key("TRENTINO-ALTO ADIGE/S_DTIROL")
    assert place_key("ABRUZZI") == place_key("ABRUZZO")
    assert place_key("GENOVA") != place_key("GENOVA - CENTRO")


def test_municipality_key_variants_include_aliases() -> None:
    assert canonical_municipality("IONADI") == canonical_municipality("JONADI") == "JONADI"
    assert {"jonadi", "ionadi"} <= set(municipality_key_variants("JONADI"))
    assert "parte_del_comune_di_roma" in municipality_key_variants("ROMA")
    assert "reggio_di_calabria" in municipality_key_variants("REGGIO CALABRIA")


def test_abbreviates_pairs_only_abbreviated_names() -> None:
    assert abbreviates("FED.DEI VERDI", "FEDERAZIONE DEI VERDI")
    assert abbreviates("LEGA D'AZIONE MERID.", "LEGA D'AZIONE MERIDIONALE")
    assert not abbreviates("PDS", "PDS")
    assert not abbreviates("FORZA ITALIA", "ALLEANZA NAZIONALE")
    assert not abbreviates("LISTA A", "LISTA A B")

def test_same_list_name_pairs_shortened_open_data_names() -> None:
    # Names as the website and the Open Data files print them.
    assert same_list_name("PAS - FLB<", "PAS - FLB&LT")
    assert same_list_name("FEDERAZIONE DEI VERDI-CIVICA", "FED.VERDI-CIVICA")
    assert same_list_name("IO RESTO IN CALABRIA CON PIPPO CALLIPO PRESIDENTE", "IO RESTO IN CALABRIA CON CALLIPO")
    assert same_list_name("LIBERI DI CAMBIARE CALABRIA CIVICA AIELLO PRESIDENTE", "LIBERI DI CAMBIARE CALABRIA CIVICA AIELL")
    assert same_list_name(
        "CIRIELLI PRESIDENTE PER LA CAMPANIA - MODERATI E RIFORMISTI",
        "CIRIELLI PRESIDENTE PER LA CAMPANIA - MODERATI E",
    )
    assert same_list_name("PCI", "PARTITO COMUNISTA ITALIANO")
    assert same_list_name("FED.DEI VERDI", "FEDERAZIONE DEI VERDI")


def test_same_list_name_rejects_different_lists() -> None:
    assert not same_list_name("PDS", "PDS")
    assert not same_list_name("LISTA A", "LISTA A B")
    assert not same_list_name("FORZA ITALIA", "ALLEANZA NAZIONALE")
    assert not same_list_name("PD", "PARTITO COMUNISTA ITALIANO")
    assert not same_list_name("MOVIMENTO 5 STELLE", "MOVIMENTO SOCIALE ITALIANO")
    assert not same_list_name("DEMOCRAZIA CRISTIANA CON ROTONDI", "UNIONE DI CENTRO DEMOCRAZIA CRISTIANA")


def test_garbled_open_data_names_resolve_to_the_website_spelling() -> None:
    assert canonical_municipality("LUSON/L_SEN") == "LUSON/LÜSEN"
    assert canonical_municipality("VERANO/VÍRAN") == "VERANO/VÖRAN"
    assert canonical_municipality("S+N JAN DI FASSA") == "SÈN JAN DI FASSA"
    assert canonical_municipality("CAMOSAMIERO") == "CAMPOSAMPIERO"
    assert "luson_l_sen" in municipality_key_variants("LUSON/LÜSEN")


def test_placeholder_label_is_corrected_only_where_documented() -> None:
    from app.label_corrections import corrected_municipality

    assert corrected_municipality(
        "XXXXX", category="camera", year=1994, geography="PIEMONTE 2", college_label="Cossato"
    ) == "ALAGNA VALSESIA"
    assert corrected_municipality(
        "XXXXX", category="camera", year=1996, geography="PIEMONTE 2", college_label="Cossato"
    ) == "XXXXX"
