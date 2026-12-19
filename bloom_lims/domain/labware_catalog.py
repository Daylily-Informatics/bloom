"""Exact coordinates for the fresh, immutable Bloom business catalog."""

CATALOG_VERSION = "2.1"
CONTRACT = "bloom.labware/v2"
RECEIPT_TEMPLATE = "data/operation/lab-action/2.1"
GENERIC_TUBE = "container/tube/generic/2.1"
MAWI_TUBE = "container/tube/mawi-isd-t-250-iswab-dna-collection-tube-buccal/2.1"
FIXED_WELL = "container/well/fixed-plate-well/2.1"
SINGLE_SLOT = "container/rack-slot/single-occupant-rack-slot/2.1"
MULTIPLE_SLOT = "container/rack-slot/multiple-occupant-rack-slot/2.1"
SPECIMEN_TEMPLATES = {
    "blood": "material/specimen/blood/2.1",
    "saliva": "material/specimen/saliva/2.1",
    "buccal": "material/specimen/buccal/2.1",
    "gdna": "material/sample/gdna/2.1",
    "plasma": "material/specimen/plasma/2.2",
    "ffpe": "material/specimen/ffpe/2.2",
}

COLLECTION_CONTENTS = {
    GENERIC_TUBE: tuple(SPECIMEN_TEMPLATES),
    "container/tube/generic-1-5-ml-microtube/2.3": ("gdna",),
    MAWI_TUBE: ("buccal",),
    "container/tube/blood-edta-k2/2.2": ("blood", "plasma"),
    "container/tube/blood-edta-k3/2.2": ("blood", "plasma"),
    "container/tube/blood-sodium-citrate/2.2": ("blood", "plasma"),
    "container/tube/blood-lithium-heparin/2.2": ("blood", "plasma"),
    "container/tube/blood-sodium-heparin/2.2": ("blood", "plasma"),
    "container/tube/blood-plain-serum/2.2": ("blood",),
    "container/tube/blood-serum-separator/2.2": ("blood",),
    "container/tube/saliva-collection/2.2": ("saliva",),
}
