#!/usr/bin/env python3
"""
Build the official location CSV from Local Government Directory (LGD) downloads.
================================================================================

Reads two reports downloaded from lgdirectory.gov.in → Download Directory (one entity at a
time, state Gujarat, XLS), and writes the CSV that ``scripts/seed_locations.py`` loads:

* "All Sub-Districts of a State"                              → districts and talukas
* "Wards of Urban local bodies along with coverage details"  → wards
* "PRI Local Body of a State" (optional, ``--panchayats``)     → gram panchayats, the wards of
  rural talukas

LGD's ward report gives each ward's urban local body but not its taluka, so each local body is
placed like this:

1. If exactly one taluka of the state has the local body's name (or "<name> City"), and no other
   taluka of that district starts with the same name, its wards go there.
2. Otherwise (a city split into several official talukas, such as Ahmedabad or Surat, or a
   town with no taluka of its name), each ward goes to the nearest taluka centroid: the ward's
   own area when its name has one, else the local body's centre.

A taluka that ends up with wards from more than one local body is numbered 1..n in order of
local body and official ward number, and each ward's name says which town it belongs to,
because a taluka holds one ward per number (``uq_wards_taluka_number``).

Centroids come from OpenStreetMap Nominatim through ``NominatimGeocoder``, one request per
second as its usage policy asks, and are cached in ``--cache`` so a re-run makes no new calls.
A place Nominatim cannot find takes its parent's centroid and is listed in the log.

Usage::

    uv run python scripts/build_lgd_locations.py \\
        --subdistricts Sub_Districtof_Specific_State_<date>.xlsx \\
        --wards Statewise_localbody_ward_coverage_<date>.xlsx \\
        --out scripts/locations_gujarat_lgd.csv --cache /tmp/lgd-geocode.json

The xlsx files are read with the standard library, so no spreadsheet package is needed.
"""

import argparse
import asyncio
import csv
import difflib
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.logger import get_logger  # noqa: E402
from app.integrations.geocoding.nominatim_client import NominatimGeocoder  # noqa: E402
from app.integrations.geocoding.places import GeocodingUnavailableError  # noqa: E402

logger = get_logger("build_lgd_locations")

STATE_NAME = "Gujarat"
NOMINATIM_PAUSE_SECONDS = 1.1
NOMINATIM_ATTEMPTS = 3
# A geocoded point further than this from its taluka is a different place with the same name.
MAX_BODY_DISTANCE_KM = 40.0
# A ward area found further than this from its town is a same-named place elsewhere.
MAX_WARD_DISTANCE_KM = 25.0
# How OpenStreetMap spells some LGD districts, for geocoding queries.
DISTRICT_QUERY_NAMES = {
    "Arvalli": "Aravalli",
    "Chhotaudepur": "Chhota Udaipur",
    "Kachchh": "Kutch",
    "Panch Mahals": "Panchmahal",
    "Dangs": "Dang",
}
# Nominatim's district spellings (normalised) that differ from LGD's, mapped to LGD's.
DISTRICT_SPELLINGS = {
    "kutch": "kachchh",
    "aravalli": "arvalli",
    "chhotaudaipur": "chhotaudepur",
    "panchmahal": "panchmahals",
    "dang": "dangs",
    "mehsana": "mahesana",
    "banaskantha": "banaskantha",
    "sabarkantha": "sabarkantha",
}
# LGD local body names that OpenStreetMap knows by another name.
BODY_QUERY_NAMES = {"Kaalol": "Kalol", "Ummargam": "Umbergaon", "Mundra-Baroi": "Mundra"}
# Taluka panchayats whose taluka is not the closest spelling in their district.
TALUKA_PANCHAYAT_TALUKAS = {
    ("Dahod", "Dahod"): "Dohad",
    ("Gandhinagar", "Kalol"): "Kalol Gandhinagar",
    ("Junagadh", "Malia"): "Malia Hatina",
}
TALUKA_SPELLING_MIN_RATIO = 0.75
GRAM_PANCHAYAT_SUFFIX = " Gram Panchayat"
WHOLE_TALUKA_SUFFIX = " (whole taluka)"
# Local bodies whose name is ambiguous or unknown to OpenStreetMap, placed by hand.
# LGD lists two Mandvis ("Mandvi Kachchh" is the other) and two Kalols ("Kalol" is Gandhinagar's).
# Thara is the headquarters of Ogad, carved out of Kankrej in 2025.
BODY_TALUKAS = {
    "Bareja": ("Ahmedabad", "Daskroi"),
    "Chorvad": ("Junagadh", "Malia Hatina"),
    "Damnagar": ("Amreli", "Lathi"),
    "Godhra": ("Panch Mahals", "Godharacity"),
    "Porbandar": ("Porbandar", "Porabandar City"),
    "Kaalol": ("Panch Mahals", "Kalol"),
    "Kanajari": ("Kheda", "Nadiad"),
    "Mandvi": ("Surat", "Mandvi"),
    "Tarsadi": ("Surat", "Mangrol"),
    "Thara": ("Banas Kantha", "Ogad"),
}
SHEET_NAMESPACE = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
CSV_COLUMNS = [
    "district",
    "district_lat",
    "district_lon",
    "taluka",
    "taluka_lat",
    "taluka_lon",
    "ward_number",
    "ward",
    "ward_lat",
    "ward_lon",
]
WARD_NAME_MAX_LENGTH = 100
# "Amraivadi, Ahmedabad (M.Corp.) Ward No. 39" → area "Amraivadi".
AREA_BEFORE_BODY = re.compile(r"^(?P<area>[^,()]+),\s")
# "Dolatpara (OG) (Part) - Ward No.15" → an outgrowth listed under a ward number the main
# body already uses; it is skipped so each ward number appears once.
OUTGROWTH_MARK = "(OG)"


@dataclass
class Taluka:
    name: str
    district: str
    latitude: float | None = None
    longitude: float | None = None


@dataclass
class LgdWard:
    body: str
    number: int
    area: str | None
    latitude: float | None = None
    longitude: float | None = None


@dataclass
class District:
    name: str
    latitude: float | None = None
    longitude: float | None = None
    talukas: dict[str, Taluka] = field(default_factory=dict)


def read_sheet_rows(path: Path) -> list[list[str]]:
    """Return the rows of the first sheet of an .xlsx file as lists of strings."""

    def column_index(reference: str) -> int:
        index = 0
        for letter in re.match(r"[A-Z]+", reference).group(0):  # type: ignore[union-attr]
            index = index * 26 + ord(letter) - 64
        return index - 1

    tag = f"{{{SHEET_NAMESPACE['m']}}}"
    with zipfile.ZipFile(path) as archive:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in root.findall("m:si", SHEET_NAMESPACE):
                shared_strings.append("".join(t.text or "" for t in item.iter(tag + "t")))
        sheet = sorted(n for n in archive.namelist() if n.startswith("xl/worksheets/sheet"))[0]
        root = ET.fromstring(archive.read(sheet))

    rows: list[list[str]] = []
    for row in root.iter(tag + "row"):
        cells: dict[int, str] = {}
        for cell in row.findall("m:c", SHEET_NAMESPACE):
            value_node = cell.find("m:v", SHEET_NAMESPACE)
            inline_node = cell.find("m:is", SHEET_NAMESPACE)
            if cell.get("t") == "s" and value_node is not None:
                text = shared_strings[int(value_node.text or 0)]
            elif inline_node is not None:
                text = "".join(t.text or "" for t in inline_node.iter(tag + "t"))
            else:
                text = (value_node.text or "") if value_node is not None else ""
            cells[column_index(cell.get("r", "A"))] = (text or "").strip()
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows


def rows_after_header(
    rows: list[list[str]], first_header: str
) -> tuple[list[str], list[list[str]]]:
    """Split a report into its header row and the data rows under it."""
    for index, row in enumerate(rows):
        if row and row[0] == first_header:
            return row, rows[index + 1 :]
    raise SystemExit(f"Header starting with {first_header!r} not found")


def normalise(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def parse_districts(path: Path) -> dict[str, District]:
    header, data = rows_after_header(read_sheet_rows(path), "S.No.")
    district_column = header.index("District Name")
    taluka_column = header.index("Sub-district Name (In English)")
    districts: dict[str, District] = {}
    for row in data:
        district_name, taluka_name = row[district_column], row[taluka_column]
        if not (district_name and taluka_name):
            continue
        district = districts.setdefault(district_name, District(district_name))
        district.talukas[taluka_name] = Taluka(taluka_name, district_name)
    return districts


def parse_wards(path: Path) -> dict[str, list[LgdWard]]:
    header, data = rows_after_header(read_sheet_rows(path), "S.No.")
    body_column = header.index("Localbody Name (In English)")
    number_column = header.index("Ward Number")
    name_column = header.index("Ward Name (In English)")
    by_body: dict[str, dict[int, LgdWard]] = defaultdict(dict)
    from_outgrowth: set[tuple[str, int]] = set()
    for row in data:
        row = row + [""] * (len(header) - len(row))
        body, ward_name = row[body_column], row[name_column]
        try:
            number = int(float(row[number_column]))
        except ValueError:
            logger.warning("Skipping ward with no number: %s / %s", body, ward_name)
            continue
        is_outgrowth = OUTGROWTH_MARK in ward_name
        if number in by_body[body] and (is_outgrowth or (body, number) not in from_outgrowth):
            continue
        match = AREA_BEFORE_BODY.match(ward_name)
        area = match.group("area").strip() if match and not is_outgrowth else None
        if area and normalise(area) == normalise(body):
            area = None
        by_body[body][number] = LgdWard(body, number, area)
        if is_outgrowth:
            from_outgrowth.add((body, number))
        else:
            from_outgrowth.discard((body, number))
    return {body: [wards[n] for n in sorted(wards)] for body, wards in by_body.items()}


def parse_panchayats(
    path: Path, districts: dict[str, District]
) -> tuple[dict[tuple[str, str], list[str]], list[str]]:
    """Gram panchayats by (district, taluka), from LGD's "PRI Local Body of a State" report.

    LGD links each gram panchayat to its taluka panchayat and that to its district panchayat.
    A taluka panchayat is matched to the taluka of the same name (or "<name> Rural"), else to
    the closest spelling in its district, else through ``TALUKA_PANCHAYAT_TALUKAS``.
    """
    header, data = rows_after_header(read_sheet_rows(path), "S.No.")
    type_column = header.index("Localbody Type Name")
    code_column = header.index("Localbody Code")
    name_column = header.index("Localbody Name (In English)")
    parent_column = header.index("Parent Localbody Code")
    by_code = {row[code_column]: row for row in data if len(row) > parent_column}

    taluka_for_panchayat: dict[str, tuple[str, str]] = {}
    unmatched: list[str] = []
    for row in by_code.values():
        if row[type_column] != "Taluka Panchayat":
            continue
        district_row = by_code.get(row[parent_column])
        district = districts.get(district_row[name_column]) if district_row else None
        if district is None:
            unmatched.append(f"taluka panchayat {row[name_column]}: district not found")
            continue
        taluka = match_taluka(row[name_column], district)
        if taluka is None:
            unmatched.append(f"taluka panchayat {district.name} / {row[name_column]}: no taluka")
            continue
        taluka_for_panchayat[row[code_column]] = (district.name, taluka.name)

    by_taluka: dict[tuple[str, str], list[str]] = defaultdict(list)
    for row in by_code.values():
        if row[type_column] != "Gram Panchayat":
            continue
        home = taluka_for_panchayat.get(row[parent_column])
        if home is None:
            unmatched.append(f"gram panchayat {row[name_column]}: taluka panchayat not matched")
            continue
        by_taluka[home].append(row[name_column])
    return {key: sorted(set(names)) for key, names in by_taluka.items()}, unmatched


def match_taluka(panchayat_name: str, district: District) -> Taluka | None:
    override = TALUKA_PANCHAYAT_TALUKAS.get((district.name, panchayat_name))
    if override:
        return district.talukas[override]
    key = normalise(panchayat_name)
    exact = [t for t in district.talukas.values() if normalise(t.name) in (key, key + "rural")]
    if len(exact) == 1:
        return exact[0]
    scored = sorted(
        (
            (difflib.SequenceMatcher(None, key, normalise(t.name)).ratio(), t.name)
            for t in district.talukas.values()
        ),
        reverse=True,
    )
    if scored and scored[0][0] >= TALUKA_SPELLING_MIN_RATIO:
        return district.talukas[scored[0][1]]
    return None


class Geocoder:
    """Nominatim, paced, retried and cached on disk.

    A cache entry is ``[latitude, longitude, district]`` (district may be null) or null for a
    place Nominatim does not know. Failures are not cached, so a re-run asks again.
    """

    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        self.cache: dict[str, list | None] = (
            json.loads(cache_path.read_text()) if cache_path.exists() else {}
        )
        self.client = NominatimGeocoder()
        self.calls = 0

    async def locate(self, query: str) -> tuple[float, float] | None:
        if query in self.cache:
            hit = self.cache[query]
            return (hit[0], hit[1]) if hit else None
        found = await self.locate_with_district(query)
        return (found[0], found[1]) if found else None

    async def locate_with_district(self, query: str) -> tuple[float, float, str | None] | None:
        if query in self.cache:
            hit = self.cache[query]
            if hit is None:
                return None
            if len(hit) >= 3:
                return (float(hit[0]), float(hit[1]), hit[2])
        for attempt in range(NOMINATIM_ATTEMPTS):
            try:
                places = await self.client.search(query, 1)
                break
            except GeocodingUnavailableError as error:
                logger.warning(
                    "Nominatim failed for %r (%s), attempt %d", query, error, attempt + 1
                )
                await asyncio.sleep(NOMINATIM_PAUSE_SECONDS * 3)
            finally:
                self.calls += 1
                await asyncio.sleep(NOMINATIM_PAUSE_SECONDS)
        else:
            return None
        found = (places[0].latitude, places[0].longitude, places[0].district) if places else None
        self.cache[query] = list(found) if found else None
        if self.calls % 20 == 0:
            self.save()
        return found

    def save(self) -> None:
        self.cache_path.write_text(json.dumps(self.cache, indent=0, sort_keys=True))


def lgd_district_for(reported: str | None, districts: dict[str, "District"]) -> str | None:
    """Match a district name as Nominatim spells it to the LGD district."""
    if not reported:
        return None
    key = normalise(reported).removesuffix("district").removeprefix("the")
    key = DISTRICT_SPELLINGS.get(key, key)
    for name in districts:
        lgd = normalise(name)
        if lgd == key or (len(key) >= 5 and (lgd.startswith(key) or key.startswith(lgd))):
            return name
    return None


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Equirectangular distance: plenty for picking the nearest centroid inside one state."""
    mean_latitude = math.radians((a[0] + b[0]) / 2)
    dx = math.radians(b[1] - a[1]) * math.cos(mean_latitude)
    dy = math.radians(b[0] - a[0])
    return 6371.0 * math.hypot(dx, dy)


def nearest_taluka(point: tuple[float, float], talukas: list[Taluka]) -> Taluka:
    located = [t for t in talukas if t.latitude is not None and t.longitude is not None]
    return min(located, key=lambda t: distance_km(point, (t.latitude, t.longitude)))  # type: ignore[arg-type]


def named_taluka(
    body: str, districts: dict[str, District], district_name: str | None = None
) -> Taluka | None:
    """The one taluka named after the local body, unless its city is split across talukas."""
    key = normalise(body)
    matches = [
        taluka
        for district in districts.values()
        if district_name is None or district.name == district_name
        for taluka in district.talukas.values()
        if normalise(taluka.name) in (key, key + "city")
    ]
    city_matches = [t for t in matches if normalise(t.name).endswith("city")]
    if len(city_matches) == 1:
        # "<Town> City" is the town; "<Town>" alone is the rural taluka around it.
        matches = city_matches
    if len(matches) != 1:
        return None
    district = districts[matches[0].district]
    siblings = city_talukas(key, district)
    return matches[0] if len(siblings) <= 1 else None


def city_talukas(key: str, district: District) -> list[Taluka]:
    """The talukas a city is split into: "<City> East", "<City> City (West)" and the like."""
    named = [t for t in district.talukas.values() if normalise(t.name).startswith(key)]
    urban = [
        t
        for t in named
        if "rural" not in normalise(t.name) and (normalise(t.name) != key or len(named) == 1)
    ]
    return urban


def body_name_variants(body: str) -> list[str]:
    """Names to try for a local body: LGD's, then simpler forms OpenStreetMap may use."""
    variants = [body]
    for candidate in (BODY_QUERY_NAMES.get(body), body.split("-")[0].strip(), body.split()[0]):
        if candidate and candidate not in variants:
            variants.append(candidate)
    return variants


def district_hint(body: str, districts: dict[str, District]) -> str | None:
    """A district named inside the local body's name, as in "Mandvi Kachchh"."""
    words = {normalise(word) for word in re.split(r"[\s-]+", body)[1:]}
    return next((name for name in districts if normalise(name) in words), None)


async def build(
    subdistricts: Path, wards_path: Path, out: Path, cache: Path, panchayats: Path | None = None
) -> int:
    districts = parse_districts(subdistricts)
    panchayats_by_taluka: dict[tuple[str, str], list[str]] = {}
    unmatched_panchayats: list[str] = []
    if panchayats is not None:
        panchayats_by_taluka, unmatched_panchayats = parse_panchayats(panchayats, districts)
    wards_by_body = parse_wards(wards_path)
    geocoder = Geocoder(cache)
    fallbacks: list[str] = []

    for district in districts.values():
        query_name = DISTRICT_QUERY_NAMES.get(district.name, district.name)
        point = await geocoder.locate(f"{query_name} district, {STATE_NAME}, India")
        if point is None:
            point = await geocoder.locate(f"{query_name}, {STATE_NAME}, India")
        if point is None:
            fallbacks.append(f"district {district.name}: no centroid")
        else:
            district.latitude, district.longitude = point
        for taluka in district.talukas.values():
            point = await geocoder.locate(f"{taluka.name}, {district.name}, {STATE_NAME}, India")
            if point is None and query_name != district.name:
                point = await geocoder.locate(f"{taluka.name}, {query_name}, {STATE_NAME}, India")
            if point is None:
                point = await geocoder.locate(f"{taluka.name} taluka, {STATE_NAME}, India")
            if point is None:
                fallbacks.append(f"taluka {district.name} / {taluka.name}: district centroid")
                taluka.latitude, taluka.longitude = district.latitude, district.longitude
            else:
                taluka.latitude, taluka.longitude = point
        logger.info("Located %s and its %d talukas", district.name, len(district.talukas))

    all_talukas = [t for d in districts.values() for t in d.talukas.values()]
    placed: dict[tuple[str, str], list[LgdWard]] = defaultdict(list)
    for body, body_wards in sorted(wards_by_body.items()):
        names = body_name_variants(body)
        hint = district_hint(body, districts)
        home = next((t for n in names if (t := named_taluka(n, districts, hint))), None)
        if body in BODY_TALUKAS:
            district_name, taluka_name = BODY_TALUKAS[body]
            home = districts[district_name].talukas[taluka_name]
            fallbacks.append(
                f"local body {body}: placed by hand in {district_name} / {taluka_name}"
            )
        located = None
        for name in names:
            located = await geocoder.locate_with_district(f"{name}, {STATE_NAME}, India")
            if located:
                break
        body_point = (located[0], located[1]) if located else None
        if home is None and body_point is None:
            fallbacks.append(f"local body {body}: not found, its {len(body_wards)} wards skipped")
            continue
        if home is not None:
            candidates = [home]
            if (
                body_point is None
                or distance_km(body_point, (home.latitude or 0.0, home.longitude or 0.0))
                > MAX_BODY_DISTANCE_KM
            ):
                body_point = (home.latitude or 0.0, home.longitude or 0.0)
        else:
            assert body_point is not None
            body_district = hint or lgd_district_for(located[2] if located else None, districts)
            if body_district is None:
                body_district = nearest_taluka(body_point, all_talukas).district
                fallbacks.append(
                    f"local body {body}: district guessed from position ({body_district})"
                )
            city = city_talukas(normalise(names[0]), districts[body_district])
            candidates = city or list(districts[body_district].talukas.values())
        for ward in body_wards:
            ward_point: tuple[float, float] | None = None
            if ward.area and home is None:
                ward_point = await geocoder.locate(f"{ward.area}, {names[-1]}, {STATE_NAME}, India")
                if ward_point and distance_km(ward_point, body_point) > MAX_WARD_DISTANCE_KM:
                    ward_point = None
            ward_point = ward_point or body_point
            ward.latitude, ward.longitude = ward_point
            target = home if home is not None else nearest_taluka(ward_point, candidates)
            placed[(target.district, target.name)].append(ward)
        logger.info("Placed %s: %d wards", body, len(body_wards))
    geocoder.save()

    rows: list[dict[str, object]] = []
    renumbered: list[str] = []
    whole_talukas: list[str] = []
    for district in sorted(districts.values(), key=lambda d: d.name):
        for taluka in sorted(district.talukas.values(), key=lambda t: t.name):
            base = {
                "district": district.name,
                "district_lat": district.latitude,
                "district_lon": district.longitude,
                "taluka": taluka.name,
                "taluka_lat": taluka.latitude,
                "taluka_lon": taluka.longitude,
            }
            taluka_wards = placed.get((district.name, taluka.name), [])
            village_panchayats = panchayats_by_taluka.get((district.name, taluka.name), [])
            if not taluka_wards and not village_panchayats:
                # A citizen must pick a ward, so a taluka LGD gives none (a city zone whose
                # corporation wards LGD does not place) gets one standing for all of it.
                rows.append(
                    {
                        **base,
                        "ward_number": 1,
                        "ward": f"{taluka.name}{WHOLE_TALUKA_SUFFIX}",
                        "ward_lat": base["taluka_lat"] or "",
                        "ward_lon": base["taluka_lon"] or "",
                    }
                )
                whole_talukas.append(f"{district.name} / {taluka.name}")
                continue
            bodies = {w.body for w in taluka_wards}
            shared = len(bodies) > 1
            if shared:
                renumbered.append(f"{district.name} / {taluka.name}: {', '.join(sorted(bodies))}")
            ordered = sorted(taluka_wards, key=lambda w: (w.body, w.number))
            last_number = 0
            for position, ward in enumerate(ordered, start=1):
                label = ward.area or f"{ward.body} Ward {ward.number}"
                if shared and ward.area:
                    label = f"{ward.area} ({ward.body} Ward {ward.number})"
                number = position if shared else ward.number
                last_number = max(last_number, number)
                rows.append(
                    {
                        **base,
                        "ward_number": number,
                        "ward": label[:WARD_NAME_MAX_LENGTH],
                        "ward_lat": round(ward.latitude, 6) if ward.latitude else "",
                        "ward_lon": round(ward.longitude, 6) if ward.longitude else "",
                    }
                )
            # Villages come after the town's wards, numbered on from them, at the taluka's
            # centre: geocoding some 14,000 panchayats would take Nominatim four hours.
            for offset, panchayat in enumerate(village_panchayats, start=1):
                rows.append(
                    {
                        **base,
                        "ward_number": last_number + offset,
                        "ward": (panchayat + GRAM_PANCHAYAT_SUFFIX)[:WARD_NAME_MAX_LENGTH],
                        "ward_lat": round(taluka.latitude, 6) if taluka.latitude else "",
                        "ward_lon": round(taluka.longitude, 6) if taluka.longitude else "",
                    }
                )

    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            for key in ("district_lat", "district_lon", "taluka_lat", "taluka_lon"):
                value = row[key]
                row[key] = round(value, 6) if isinstance(value, float) else ""
            writer.writerow(row)

    ward_count = sum(1 for row in rows if row["ward"])
    logger.info(
        "Wrote %s: %d districts, %d talukas, %d wards from %d local bodies (%d Nominatim calls)",
        out,
        len(districts),
        len(all_talukas),
        ward_count,
        len(wards_by_body),
        geocoder.calls,
    )
    for line in renumbered:
        logger.info("Renumbered, more than one town: %s", line)
    for line in fallbacks:
        logger.warning("Fallback: %s", line)
    if panchayats is not None:
        logger.info(
            "Gram panchayats: %d in %d talukas",
            sum(len(names) for names in panchayats_by_taluka.values()),
            len(panchayats_by_taluka),
        )
    for line in whole_talukas:
        logger.info("No LGD ward or panchayat, one whole-taluka ward: %s", line)
    for line in unmatched_panchayats[:50]:
        logger.warning("Panchayat not placed: %s", line)
    if len(unmatched_panchayats) > 50:
        logger.warning("...and %d more not placed", len(unmatched_panchayats) - 50)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--subdistricts", type=Path, required=True)
    parser.add_argument("--wards", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="Geocoding cache (JSON)")
    parser.add_argument(
        "--panchayats", type=Path, help='LGD "PRI Local Body of a State" report: village wards'
    )
    args = parser.parse_args()
    return asyncio.run(build(args.subdistricts, args.wards, args.out, args.cache, args.panchayats))


if __name__ == "__main__":
    raise SystemExit(main())
