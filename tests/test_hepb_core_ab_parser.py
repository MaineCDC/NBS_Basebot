from HepBnotificationreview_files.HepBnotificationreview import contains_keyword


def test_hep_b_core_ab_tot_is_recognized():
    text = "Hep B Core Ab, Tot: reactive"
    keywords = [
        "hepatitis b virus core ab",
        "hepatitis b virus core ab ",
        "Hep B Core Ab, Tot",
        "core antibody",
    ]

    assert contains_keyword(text, keywords) is True


def test_surface_antigen_does_not_match_e_antigen():
    text = "Hepatitis B virus Surface Antigen (HBsAg): non-reactive"

    assert contains_keyword(text, ["e antigen"]) is False
    assert contains_keyword(text, ["surface antigen", "hbsag"]) is True


def test_little_e_antibody_does_not_match_e_antigen():
    text = "Hepatitis B virus LITTLE E AB: Positive"

    assert contains_keyword(text, ["e antigen"]) is False
