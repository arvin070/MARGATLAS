"""Asset taxonomy: what each category means, how to label it, and whether MARGATLAS can detect it.

Support levels
--------------
* ``validated``   - a registered model has per-class precision/recall measured on INDEPENDENT labels
                    (labelled from scratch, route-disjoint from training) for this category.
* ``unvalidated`` - a model predicts the category but has no independent evaluation for it.
* ``unsupported`` - no model predicts it. Observations can only come from manual labelling.

As of 2026-12-19 every category is ``unsupported`` (docs/research/M07_ASSET_COVERAGE.md): no licensable pretrained
model covers them and no independently labelled data were obtainable. The level is derived from model cards at run
time, never hard-coded as validated.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..contracts.derived import AssetClass


@dataclass(frozen=True)
class Category:
    key: str  # label used in annotations and models
    asset_class: AssetClass
    definition: str
    annotate_as: str  # 'box' or 'polygon'
    guideline: str
    external_coverage: str  # what public models/datasets offer (see research doc)


CATEGORIES: tuple[Category, ...] = (
    Category(
        "streetlight",
        AssetClass.streetlight,
        "Street-lighting luminaire with its pole/bracket.",
        "box",
        "Box the luminaire head and its supporting pole/bracket as one object; one box per pole even with two heads. "
        "Never label whether it is lit - operation is not assessable from imagery.",
        "Mapillary Vistas 'Street Light' (CC BY-NC weights); COCO none",
    ),
    Category(
        "bus_stop",
        AssetClass.bus_stop,
        "Bus shelter or bus-stop sign/pole at the roadside.",
        "box",
        "Box the shelter structure, or the stop sign with its pole if there is no shelter. Do not box buses.",
        "none found",
    ),
    Category(
        "culvert",
        AssetClass.culvert,
        "Visible culvert headwall/opening or parapet crossing under the road.",
        "box",
        "Box the visible headwall/parapet or pipe opening. Only label when the structure is visible, not inferred.",
        "none found",
    ),
    Category(
        "drain",
        AssetClass.drain,
        "Roadside drainage channel, open drain or drain inlet/grating.",
        "polygon",
        "Polygon along the visible channel edge; inlet gratings as a box. Do not label puddles (waterlogging is not an asset).",
        "Vistas 'Catch Basin' (inlets only)",
    ),
    Category(
        "signboard",
        AssetClass.signboard,
        "Traffic sign or road information signboard (face visible).",
        "box",
        "Box the sign face (not the pole). Back-facing signs: box with attribute facing=back. Advertising billboards excluded.",
        "Vistas 'Traffic Sign (Front/Back)'; COCO 'stop sign' only",
    ),
    Category(
        "milestone",
        AssetClass.milestone,
        "Kilometre/hectometre stone or marker post.",
        "box",
        "Box the stone/marker body.",
        "none found",
    ),
    Category(
        "guardrail",
        AssetClass.guardrail,
        "Metal beam / crash barrier along the road edge or median.",
        "polygon",
        "Polygon around the visible barrier run; split at gaps longer than ~2 m.",
        "Vistas 'Guard Rail'",
    ),
    Category(
        "pedestrian_crossing",
        AssetClass.pedestrian_crossing,
        "Marked pedestrian crossing (zebra/parallel lines).",
        "polygon",
        "Polygon around the painted crossing area on the carriageway.",
        "Vistas 'Crosswalk - Plain', 'Lane Marking - Crosswalk'",
    ),
    Category(
        "footpath",
        AssetClass.footpath,
        "Visible footpath/sidewalk separated from the carriageway.",
        "polygon",
        "Polygon over the visible walking surface (kerb-separated or marked). Do not label an unpaved verge as footpath.",
        "Vistas 'Sidewalk', 'Pedestrian Area'",
    ),
    Category(
        "road_shoulder",
        AssetClass.road_shoulder,
        "Paved or unpaved shoulder strip outside the edge line.",
        "polygon",
        "Polygon over the shoulder surface between edge line (or carriageway edge) and verge.",
        "none found (Vistas has Curb only)",
    ),
)

BY_KEY = {c.key: c for c in CATEGORIES}
KEYS = tuple(c.key for c in CATEGORIES)


def support_levels(model_cards: list[dict]) -> dict[str, dict]:
    """Support level per category from registered asset model cards (validated classes need an independent eval)."""
    out = {k: {"level": "unsupported", "model_id": None} for k in KEYS}
    for card in model_cards:
        validated = set(card.get("validated_classes") or [])
        for k in card.get("classes", []):
            if k not in out:
                continue
            level = "validated" if k in validated else "unvalidated"
            rank = {"unsupported": 0, "unvalidated": 1, "validated": 2}
            if rank[level] > rank[out[k]["level"]]:
                out[k] = {"level": level, "model_id": card["model_id"]}
    return out
