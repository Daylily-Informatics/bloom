"""Index fields supported by the pilot's platform-specific demultiplexing profiles."""

PROFILES = {
    "ilmn-dual": ("ILMN", ("i7_id", "i7_sequence", "i5_id", "i5_sequence")),
    "ilmn-single-i7": ("ILMN", ("i7_id", "i7_sequence")),
    "ont-barcode": ("ONT", ("barcode_id", "barcode_sequence")),
    "ultima-primary": ("ULTIMA", ("Index_Barcode_Num", "Index_Barcode_Sequence")),
}
SEQUENCE_FIELDS = {
    "ILMN": ("i7_sequence", "i5_sequence"),
    "ONT": ("barcode_sequence",),
    "ULTIMA": ("Index_Barcode_Sequence",),
}
LABEL_FIELDS = {"ONT": "barcode_id", "ULTIMA": "Index_Barcode_Num"}
REAGENT_FIELDS = {
    "ILMN": {"i7_id", "i7_sequence", "i5_id", "i5_sequence"},
    "ONT": {"barcode_id", "barcode_sequence"},
    "ULTIMA": {"Index_Barcode_Num", "Index_Barcode_Sequence"},
}


def effective_index(platform, data):
    if not isinstance(data, dict) or platform not in SEQUENCE_FIELDS:
        raise ValueError("The index profile or reagent identity is missing")
    default_profile = {
        "ILMN": "ilmn-dual",
        "ONT": "ont-barcode",
        "ULTIMA": "ultima-primary",
    }[platform]
    profile = data.get("profile", default_profile)
    if profile not in PROFILES or PROFILES[profile][0] != platform:
        raise ValueError("Index profile and sequencing platform do not agree")
    if any(
        not isinstance(data.get(k), str) or not data[k].strip()
        for k in PROFILES[profile][1]
    ):
        raise ValueError(f"Missing the documented label or sequence for {profile}")
    if profile == "ilmn-single-i7" and (data.get("i5_sequence") or data.get("i5_id")):
        raise ValueError("A single-i7 reagent must not declare an i5 identity")
    if platform == "ULTIMA" and (
        data.get("Index2_Barcode_Num") or data.get("Index2_Barcode_Sequence")
    ):
        raise ValueError(
            "Secondary UG barcodes need an explicitly supported demultiplexing profile"
        )
    fields = (
        ("i7_sequence",) if profile == "ilmn-single-i7" else SEQUENCE_FIELDS[platform]
    )
    seqs = tuple(data[key].strip().upper() for key in fields)
    if any(set(seq) - set("ACGT") for seq in seqs):
        raise ValueError(
            "An exact documented index sequence in the platform demultiplexing orientation is required"
        )
    label = (
        data[LABEL_FIELDS[platform]].strip().casefold()
        if platform in LABEL_FIELDS
        else None
    )
    return profile, seqs, label


def index_match(platform, observed, intended):
    if not isinstance(intended, dict) or platform not in SEQUENCE_FIELDS:
        return False
    profile = intended.get("profile")
    if profile is not None and (
        profile not in PROFILES or PROFILES[profile][0] != platform
    ):
        return False
    sequences = (
        {"i7_sequence"}
        if profile == "ilmn-single-i7"
        else set(SEQUENCE_FIELDS[platform])
    )
    fields = sequences | (
        {LABEL_FIELDS[platform]} if platform in LABEL_FIELDS else set()
    )
    if not observed or not set(observed) <= fields:
        return False
    if platform in {"ILMN", "ULTIMA"} and set(observed) != fields:
        return False
    for key, value in observed.items():
        actual, expected = str(value).strip(), str(intended.get(key) or "").strip()
        if not actual or (
            actual.upper() != expected.upper()
            if key in sequences
            else actual != expected
        ):
            return False
    return True
