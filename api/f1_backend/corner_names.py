"""Iconic F1 corner/section names and automatic track section clustering."""

from __future__ import annotations

import math
from typing import Any

# Canonical circuit keys mapped to substrings that identify them in FastF1
# EventName, OfficialEventName, Location, or event_key query parameters.
CIRCUIT_ALIASES: dict[str, tuple[str, ...]] = {
    "suzuka": ("suzuka", "japanese", "japan"),
    "spa": ("spa", "francorchamps", "belgian", "belgium"),
    "monza": ("monza", "italian", "italy"),
    "silverstone": ("silverstone", "british", "great britain"),
    "monaco": ("monaco", "monte carlo"),
    "interlagos": ("interlagos", "sao paulo", "são paulo", "brazilian", "brazil"),
    "red_bull_ring": ("red bull ring", "spielberg", "austrian", "austria", "styrian"),
    "bahrain": ("bahrain", "sakhir"),
    "albert_park": ("albert park", "melbourne", "australian", "australia"),
    "cota": ("cota", "americas", "austin", "united states"),
    "zandvoort": ("zandvoort", "dutch", "netherlands"),
    "imola": ("imola", "emilia romagna", "dino ferrari"),
    "montreal": ("montreal", "montréal", "villeneuve", "canadian", "canada"),
    "singapore": ("singapore", "marina bay"),
}

# Iconic corner / section names keyed by canonical circuit -> (start_turn, end_turn).
ICONIC_CORNERS: dict[str, dict[tuple[int, int], str]] = {
    "suzuka": {
        (1, 2): "First Corner",
        (3, 7): "Esses",
        (8, 9): "Degner Curves",
        (11, 11): "Hairpin",
        (13, 14): "Spoon Curve",
        (15, 15): "130R",
        (16, 18): "Casio Chicane",
    },
    "spa": {
        (1, 1): "La Source",
        (2, 4): "Eau Rouge / Raidillon",
        (5, 7): "Les Combes",
        (8, 8): "Bruxelles",
        (10, 11): "Pouhon",
        (12, 13): "Campus / Stavelot",
        (14, 15): "Stavelot",
        (17, 17): "Blanchimont",
        (18, 19): "Bus Stop Chicane",
    },
    "monza": {
        (1, 2): "Variante del Rettifilo",
        (3, 3): "Curva Grande",
        (4, 5): "Variante della Roggia",
        (6, 6): "Curva di Lesmo 1",
        (7, 7): "Curva di Lesmo 2",
        (8, 10): "Variante Ascari",
        (11, 11): "Parabolica",
    },
    "silverstone": {
        (1, 2): "Abbey / Farm",
        (3, 5): "Village / The Loop",
        (6, 6): "Brooklands",
        (7, 7): "Luffield",
        (9, 9): "Copse",
        (10, 14): "Maggotts / Becketts / Chapel",
        (15, 15): "Stowe",
        (16, 18): "Vale / Club",
    },
    "monaco": {
        (1, 1): "Sainte Dévote",
        (3, 4): "Massenet / Casino",
        (5, 5): "Mirabeau Haute",
        (6, 6): "Grand Hotel Hairpin",
        (7, 7): "Mirabeau Bas",
        (8, 8): "Portier",
        (10, 11): "Nouvelle Chicane",
        (12, 12): "Tabac",
        (13, 16): "Swimming Pool",
        (17, 17): "La Rascasse",
        (18, 18): "Anthony Noghes",
    },
    "interlagos": {
        (1, 3): "Senna S",
        (4, 5): "Descida do Lago",
        (6, 7): "Ferradura",
        (8, 9): "Laranjinha / Pinheirinho",
        (10, 10): "Bico de Pato",
        (11, 11): "Mergulho",
        (12, 12): "Junção",
        (13, 15): "Subida dos Boxes",
    },
    "red_bull_ring": {
        (1, 1): "Niki Lauda Kurve",
        (3, 3): "Remus",
        (4, 4): "Schlossgold",
        (6, 7): "Rauch",
        (9, 10): "Rindt / Red Bull Mobile",
    },
    "bahrain": {
        (1, 3): "Michael Schumacher",
        (5, 7): "Esses",
        (8, 8): "Hairpin",
        (14, 15): "Final Complex",
    },
    "albert_park": {
        (9, 10): "Lakeside Chicane",
        (13, 14): "Prost / Final Complex",
    },
    "cota": {
        (1, 1): "Big Red",
        (2, 6): "Esses",
        (11, 11): "Hairpin",
        (12, 15): "Stadium Section",
        (16, 18): "Triple Apex",
    },
    "zandvoort": {
        (1, 1): "Tarzan",
        (2, 3): "Gerlach / Hugenholtz",
        (4, 6): "Hunserug / Rob Slotemaker",
        (7, 7): "Scheivlak",
        (8, 10): "Masters / Hans Ernst",
        (11, 12): "Hans Ernst Chicane",
        (13, 13): "Kumho",
        (14, 14): "Arie Luyendyk",
    },
    "imola": {
        (2, 4): "Variante Tamburello",
        (5, 6): "Variante Villeneuve",
        (7, 7): "Tosa",
        (9, 9): "Piratella",
        (11, 13): "Acque Minerali",
        (14, 15): "Variante Alta",
        (17, 18): "Rivazza",
    },
    "montreal": {
        (1, 2): "Senna Corner",
        (10, 10): "L'Épingle",
        (13, 14): "Wall of Champions",
    },
    "singapore": {
        (1, 3): "Sheares",
        (5, 5): "Raffles Boulevard",
        (7, 7): "Memorial",
        (8, 9): "Stamford",
        (10, 12): "Singapore Sling",
        (13, 13): "Anderson Bridge",
        (14, 15): "Esplanade",
    },
}


def normalize_circuit_key(event_name: str | None) -> str | None:
    """Resolve an event or circuit name to a canonical key in ICONIC_CORNERS."""
    if not event_name:
        return None
    normalized = str(event_name).lower().strip()
    for circuit_key, aliases in CIRCUIT_ALIASES.items():
        if any(alias in normalized for alias in aliases):
            return circuit_key
    return None


def _lookup_iconic_name(
    circuit_key: str | None, start_num: int | None, end_num: int | None
) -> str | None:
    """Find an iconic corner/section name for a turn number range."""
    if not circuit_key or start_num is None or end_num is None:
        return None
    circuit_map = ICONIC_CORNERS.get(circuit_key)
    if not circuit_map:
        return None

    # Exact range match first
    if (start_num, end_num) in circuit_map:
        return circuit_map[(start_num, end_num)]

    # Fallback: check if any iconic entry sits cleanly inside [start_num, end_num]
    matches: list[str] = []
    for (k_start, k_end), label in circuit_map.items():
        if start_num <= k_start and k_end <= end_num:
            if label not in matches:
                matches.append(label)
    if matches:
        return " / ".join(matches[:2])

    # Fallback: check if the cluster is a subset of an iconic multi-turn section
    for (k_start, k_end), label in circuit_map.items():
        if k_start <= start_num and end_num <= k_end:
            return label

    return None


def _extract_turn_list(corners: Any) -> list[dict[str, Any]]:
    """Normalize corners from a DataFrame or list of dicts into sorted turn records."""
    if corners is None:
        return []
    records = corners.to_dict("records") if hasattr(corners, "to_dict") else corners
    if not isinstance(records, (list, tuple)):
        return []

    raw_items: list[dict[str, Any]] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        dist = item.get("distance", item.get("Distance"))
        try:
            dist_f = float(dist)
        except (TypeError, ValueError):
            continue
        if math.isnan(dist_f):
            continue
        letter_raw = item.get("letter", item.get("Letter", ""))
        letter = (
            ""
            if letter_raw is None
            or (isinstance(letter_raw, float) and math.isnan(letter_raw))
            else str(letter_raw).strip()
        )
        if letter.lower() == "nan":
            letter = ""
        raw_items.append(
            {
                "number": str(item.get("number", item.get("Number", ""))).strip(),
                "letter": letter,
                "distance": dist_f,
            }
        )

    raw_items.sort(key=lambda c: c["distance"])
    return raw_items


def _parse_int(val: str) -> int | None:
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def build_track_sections(
    corners: Any,
    track_length: float = 0.0,
    event_name: str | None = None,
    cluster_threshold_m: float = 250.0,
) -> list[dict[str, Any]]:
    """Cluster consecutive corners within ~250m into named track sections.

    Args:
        corners: FastF1 ``circuit_info.corners`` DataFrame or list of turn dicts.
        track_length: Estimated track length in meters (used to clamp end_distance).
        event_name: Event or circuit name for optional iconic corner enrichment.
        cluster_threshold_m: Maximum distance gap between consecutive turns in a cluster.

    Returns:
        List of section dicts with ``name``, ``start_distance``, ``end_distance``,
        and ``turns`` (list of turn labels like ``["T1", "T2"]``).
    """
    turns = _extract_turn_list(corners)
    if not turns:
        return []

    clusters: list[list[dict[str, Any]]] = [[turns[0]]]
    for turn in turns[1:]:
        if turn["distance"] - clusters[-1][-1]["distance"] <= cluster_threshold_m:
            clusters[-1].append(turn)
        else:
            clusters.append([turn])

    circuit_key = normalize_circuit_key(event_name)
    pad_before = 80.0
    pad_after = 60.0
    max_len = float(track_length) if track_length and track_length > 0 else None

    sections: list[dict[str, Any]] = []
    for idx, cluster in enumerate(clusters):
        turn_labels = [f"T{c['number']}{c['letter']}" for c in cluster]
        base_label = (
            turn_labels[0]
            if len(turn_labels) == 1
            else f"{turn_labels[0]}–{turn_labels[-1]}"
        )

        start_num = _parse_int(cluster[0]["number"])
        end_num = _parse_int(cluster[-1]["number"])
        iconic = _lookup_iconic_name(circuit_key, start_num, end_num)
        name = f"{base_label} · {iconic}" if iconic else base_label

        start_dist = max(0.0, cluster[0]["distance"] - pad_before)
        end_dist = cluster[-1]["distance"] + pad_after
        if max_len is not None:
            end_dist = min(end_dist, max_len)

        # Prevent overlap with the previous section by splitting at the midpoint
        if sections and start_dist < sections[-1]["end_distance"]:
            prev_last_turn = clusters[idx - 1][-1]["distance"]
            curr_first_turn = cluster[0]["distance"]
            midpoint = round((prev_last_turn + curr_first_turn) / 2.0, 1)
            sections[-1]["end_distance"] = midpoint
            start_dist = midpoint

        sections.append(
            {
                "name": name,
                "start_distance": round(start_dist, 1),
                "end_distance": round(end_dist, 1),
                "turns": turn_labels,
            }
        )

    return sections
